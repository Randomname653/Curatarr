"""The bench replay: requests, counters, paired grades, the score and the
known-answer runners - no model, no GPU (a stand-in answers every call).

    python tests/test_hwbench_replay.py

Pins: which calls a candidate takes over and when the production persona
stands in for a bake, the seed per rep, the schema note for hosts that
ignore ``format``, the rubric each call is graded by, that a grader's
"A"/"B" is read from the variant's side whichever way the pair was shown,
that an empty reply loses without a grader, that gen and grade resume, the
noise floor in the score, and that every known-answer case still runs
through the production prompt builders. Every title and message is invented.
"""
from _harness import TMP, app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from pathlib import Path

from tests.benchmarks.hwbench import replay  # noqa: E402

app_db()
replay.DATA = Path(TMP) / "hwbench_data"
replay.KA_OUT = replay.DATA / "known_answer"
MODELS = {"curator": ["bake-c", "base-c"], "summariser": ["bake-s", "base-s"]}


def persona(role):
    return {"curator": "CURATOR PERSONA", "summariser": "SUMMARISER PERSONA"}.get(role, "")


def call(family, site, *, model="bake-c", system=None, user="Tell me about Series BK.", fmt=None,
         stream=False, case=None, reply=""):
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    body = {"model": model, "messages": msgs, "stream": stream, "options": {"temperature": 0.3, "seed": 1}}
    if fmt:
        body["format"] = fmt
    c = {"family": family, "site": site, "body": body, "reply": reply}
    if case:
        c["case"] = case
    return c


SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string"}}}
CHAT_CASE = {"thread_id": "general", "kind": "typo", "voice": "neutral",
             "catch": {"text": "Recognise the misspelt title.", "source": "kind"}}
CALLS = [
    call("starters", "chat_starters._generate", system="sys"),                             # 0
    call("meta", "media_enricher._summarize_with_small_llm", model="bake-s"),               # 1
    call("reception", "reception._condense", model="base-s", system="sys"),                 # 2
    call("judge", "pillars._ask", system="sys", fmt=SCHEMA, reply='{"verdict": "KEEP"}',
         case={"judge_key": "k1", "stage": "verdict"}),                                    # 3
    call("judge", "pillars._ask", system="sys", case={"judge_key": "k1", "stage": "note"}),  # 4
    call("chat", "chat.generate", system="sys", stream=True, user="what about Flim MC?",
         case=CHAT_CASE),                                                                   # 5
    call("chat", "chat._extract_entity_llm", system="sys", fmt=SCHEMA),                     # 6
    call("keep", "curator_principles._post", system="sys"),                                 # 7
    call("memory", "curator_principles._post", system="sys"),                               # 8
    call("delcomment", "episodic_memory.resolve_memory_conflicts", model="bake-s"),         # 9
    call("protection", "episodic_memory._post", system="sys"),                              # 10
]
FROZEN = {"made": "2026-12-09T01:02:03", "dry": False, "models": MODELS, "calls": CALLS}

# ── which rubric grades a call ──────────────────────────────────────────────
check.table("each call is graded by what it does", [
    ("a curator family", CALLS[0], "starters"),
    ("a summariser family", CALLS[1], "meta"),
    ("a judge verdict", CALLS[3], "judge_verdict"),
    ("a card note on a fixed verdict", CALLS[4], "judge_note"),
    ("the chat reply", CALLS[5], "chat"),
    ("the title lookup during a chat turn", CALLS[6], "entity"),
    ("keep aspects stay keep", CALLS[7], "keep"),
    ("principles from the memory family", CALLS[8], "principles"),
    ("a conflict check inside delcomment", CALLS[9], "conflict"),
    ("the curator route of the keep scan", CALLS[10], "protection"),
], replay.rubric_of)
check("every rubric key exists", all(replay.rubric_of(c) in replay.RUBRIC for c in CALLS))
check("only the streamed chat answer is graded against the case check",
      [replay.is_chat_reply(c) for c in CALLS] == [False] * 5 + [True] + [False] * 5)

# ── the request ─────────────────────────────────────────────────────────────


def pay(c, **kw):
    kw.setdefault("rep", 1)
    return replay.payload(c, models=MODELS, persona_text=persona, **kw)


b, changed = pay(CALLS[1], model="cand", roles=("summariser",))
check("a summariser call goes to the candidate", b["model"] == "cand")
check("the summariser persona stands in for the bake",
      b["messages"][0] == {"role": "system", "content": "SUMMARISER PERSONA"})
check("no variant, nothing changed", changed is False)
b, _ = pay(CALLS[0], model="cand", roles=("summariser",))
check("a curator call stays on production when only summariser calls move",
      b["model"] == "bake-c" and b["messages"][0]["content"] == "sys")
b, _ = pay(CALLS[2], model="cand", roles=("summariser",))
check("a call that has its own system message gets no persona",
      [m["role"] for m in b["messages"]] == ["system", "user"] and b["messages"][0]["content"] == "sys")
b, _ = pay(call("meta", "x", model="base-s"), model="cand", roles=("summariser",))
check("production sent a raw model no persona: neither does the replay", len(b["messages"]) == 1)
b, _ = pay(CALLS[1], model="cand", roles=("summariser",), persona="off")
check("--persona off adds none", len(b["messages"]) == 1)
b, _ = pay(CALLS[1], persona="on")
check("--persona on adds it on production too", b["messages"][0]["content"] == "SUMMARISER PERSONA")
b, _ = pay(CALLS[1])
check("base replays the call as frozen", b["model"] == "bake-s" and len(b["messages"]) == 1)
b, _ = pay(CALLS[5], rep=3)
check("the replay never streams", b["stream"] is False)
check("the seed follows the rep and the other options stay",
      b["options"] == {"temperature": 0.3, "seed": 3007})
check("the frozen call is left alone", CALLS[5]["body"]["stream"] is True
      and CALLS[5]["body"]["options"]["seed"] == 1)
b, _ = pay(CALLS[3], model="x:cloud", roles=("curator",))
check("a cloud host gets the schema in the prompt",
      b["messages"][0]["content"].startswith("sys") and '"verdict"' in b["messages"][0]["content"])
b, _ = pay(CALLS[3], model="local-model", roles=("curator",))
check("a local host keeps the schema in format only", b["messages"][0]["content"] == "sys")
tf, hook = replay.load_variant("placebo")
b, changed = pay(CALLS[0], transform=tf)
check("the placebo changes the user message only",
      changed and b["messages"][0]["content"] == "sys" and b["messages"][1]["content"].endswith(
          replay.PLACEBO_LINE.strip()))
check("no variant, no transform", replay.load_variant(None) == (None, None))
check.table("which endpoints count as this machine", [
    ("localhost", "http://localhost:11434", True), ("loopback", "http://127.0.0.1:11437", True),
    ("a LAN box", "http://192.168.0.5:11434", False), ("a cloud host", "https://ollama.com", False),
    ("a look-alike name", "http://localhost.example.com", False),
], replay.is_local)
check.table("labels", [
    ("production", None, None, "base"),
    ("a candidate", "qwen3:32b", None, "qwen3-32b"),
    ("a variant on production", None, "placebo", "base+placebo"),
], replay.label_of)

# ── automatic counters ──────────────────────────────────────────────────────
a = replay.auto(CALLS[3], '{"verdict": "DELETE"} and then some')
check("a judge verdict is read", a["verdict"] == "DELETE")
check("text after the JSON is counted", a["json_ok"] and a["tail"])
check("broken JSON is counted", replay.auto(CALLS[6], '{"title": ')["json_ok"] is False)
a = replay.auto(CALLS[5], "I've flagged it. Pillar 2 says 40 GB. It's not in your library.")
check("chat: jargon, size, claimed action", (a["jargon"], a["size"], a["action"]) == (1, 1, 1))
check("a typo probe that claims the title is missing", a["no_data"] is True)
a = replay.auto(CALLS[0], "The film is a masterpiece. Ask Device Alpha about it.")
check("stock words", a["stock"] == 1 and a["pron"] == 0)
check("the pronoun counter knows its words, not their neighbours",
      len(replay.PRONOUNS.findall("he she his hers here shed")) == 4)
check("names the input never mentions", {"Device", "Alpha"} <= set(a["unsupported"])
      and "Series" not in a["unsupported"])
check("an empty reply is counted", replay.auto(CALLS[0], "  ")["empty"] is True)

# ── reading a grade ─────────────────────────────────────────────────────────
G = '{"fails_a": 2, "fails_b": 0, "winner": "%s", "reason": "r"}'
check.table("the winner is read from the variant's side", [
    ("variant shown first, A wins", G % "A", True, "var"),
    ("variant shown first, B wins", G % "B", True, "base"),
    ("variant shown second, A wins", G % "A", False, "base"),
    ("variant shown second, B wins", G % "B", False, "var"),
    ("a tie", G % "tie", True, "tie"),
], lambda t, vf: replay.read_grade(t, vf)["win"])
check("failures follow the sides", replay.read_grade(G % "A", False)["fails_var"] == 0
      and replay.read_grade(G % "A", False)["fails_base"] == 2)
check("an unreadable grade is None", replay.read_grade("I think A", True) is None)
check("the side order is fixed per call and run",
      replay.var_first(4, "x", 1) == replay.var_first(4, "x", 1))
check("and differs across calls", len({replay.var_first(i, "x", 1) for i in range(20)}) == 2)
sys_txt, user = replay.grade_request(CALLS[5], "one", "two")
check("a chat reply is graded against its case check and voice",
      sys_txt == replay.CHAT_GRADE_SYS and "Recognise the misspelt title." in user
      and "VOICE: neutral" in user and "what about Flim MC?" in user)
sys_txt, user = replay.grade_request(CALLS[0], "one", "two")
check("other calls by their rubric", sys_txt == replay.GRADE_SYS and replay.RUBRIC["starters"] in user)
check("a long input is shortened in the middle",
      replay.shorten("a" * 6000 + "b" * 5000 + "c" * 3000) == "a" * 6000 + "\n[...]\n" + "c" * 3000)

# ── gen and grade, end to end with a stand-in model ─────────────────────────
asked = []
FAIL = {"once": True}


async def fake(endpoint, body, timeout=600, tries=3):
    asked.append(body)
    if body["model"] == "grader":
        user = body["messages"][1]["content"]
        # this grader always prefers the reply that says "better"
        first = user.split("OUTPUT A:" if "OUTPUT A:" in user else "REPLY A:")[1]
        first = first.split("OUTPUT B:" if "OUTPUT B:" in first else "REPLY B:")[0]
        return {"message": {"content": G % ("A" if "better" in first else "B")}}
    if body["model"] == "cand" and body["messages"][-1]["content"].startswith("Tell") and FAIL["once"]:
        FAIL["once"] = False
        return None
    if body["model"] == "cand" and body["messages"][-1]["content"].startswith("what about"):
        return {"message": {"content": ""}}
    return {"message": {"content": ("better " if body["model"] == "cand" else "plain ") + body["model"]}}

replay.post_chat = fake
out = replay.out_dir(FROZEN)
check("one directory per freeze", out.name == "2026-12-09T01-02-03")


def gen(label, rep, model=None, roles=("curator", "summariser", "other")):
    return asyncio.run(replay.gen(FROZEN, out, label=label, rep=rep, model=model, roles=roles,
                                  families=set(), persona="auto", variant=None, endpoint="e", parallel=2))


s = gen("base", 1)
check("base answers every call", s["n"] == len(CALLS) and s["err"] == 0)
gen("base", 2)
s = gen("cand", 1, model="cand", roles=("curator",))
check("the candidate answers its role's calls; one failed", s["n"] == 8 and s["err"] == 1)
n = len(asked)
s = gen("cand", 1, model="cand", roles=("curator",))
check("a re-run asks only the failed call again", len(asked) == n + 1 and s["err"] == 0)
rows = replay.read_rows(out / "cand" / "r1.jsonl")
check("rows carry family, rubric and model", rows[0]["rubric"] == "starters" and rows[0]["model"] == "cand")


def grade(label, rep):
    return asyncio.run(replay.grade(FROZEN, out, label=label, rep=rep, base_ref="base#1", slot="grader-a",
                                    grader="grader", endpoint="e", parallel=2))


g = grade("cand", 1)
check("the candidate's better replies win, the empty chat reply loses",
      (g["win"], g["lose"], g["bad"]) == (7, 1, 0))
lines = replay.read_rows(out / "grades" / "cand_r1__vs__base_r1__grader-a.jsonl")
check("the empty reply lost without a grader", lines[5]["auto"] is True and lines[5]["win"] == "base")
check("the grade is filed by rubric", g["by_rubric"]["chat"] == [0, 1, 0])
n = len(asked)
grade("cand", 1)
check("a second grade run asks nothing again", len(asked) == n)
f = grade("base", 2)
check("a grader that always says B wins and loses: the sides are swapped",
      f["n"] == len(CALLS) and f["win"] > 0 and f["lose"] > 0 and f["win"] + f["lose"] == f["n"])

st = {"cand#1|vs|base#1|grader-a": g, "cand#1|vs|base#1|grader-b": g, "base#2|vs|base#1|grader-a": f}
agg = replay.tally_grades(st)
check("grades add up over graders", agg["cand"]["win"] == 14 and agg["cand"]["by_rubric"]["chat"] == [0, 2, 0])
check("the base label is the noise floor", agg["base"]["win"] == f["win"])
check("a margin", replay.margin({"win": 3, "lose": 1, "tie": 0}) == 0.5)
check("verdict agreement with production and base#1",
      replay.agreement({**FROZEN, "calls": CALLS}, {3: {"verdict": "KEEP"}}, {3: {"verdict": "DELETE"}})
      == {"prod": "1/1", "base": "0/1"})
check("a dry freeze has no production verdicts",
      "prod" not in replay.agreement({**FROZEN, "dry": True}, {3: {"verdict": "KEEP"}}, {}))

# ── known-answer sets ───────────────────────────────────────────────────────
for name in replay.KA_SETS:
    d = json.loads((replay.KA_CASES / f"{name}.json").read_text(encoding="utf-8"))
    ids = [c["id"] for c in d["cases"]]
    check(f"{name}: cases with unique ids", len(ids) >= 10 and len(ids) == len(set(ids)))
    text = json.dumps(d, ensure_ascii=False)
    check(f"{name}: no gendered pronouns", not replay.PRONOUNS.search(text))

check.table("protection is scored on the guarded actions", [
    ("no keep, none found", {"action": "N"}, {"actions": []}, True),
    ("a keep missed", {"action": "P"}, {"actions": []}, False),
    ("a keep found", {"action": "P"}, {"actions": [{"title": "x"}]}, True),
], lambda e, res: replay.score_protection({"expect": e}, res)["ok"])
s = replay.score_protection({"expect": {"action": "P", "titles": ["The Series BK"], "resolution": "override"}},
                           {"actions": [{"title": "series bk", "resolution": "consensus"}]})
check("titles are compared loosely, the resolution exactly", s["titles_ok"] and not s["resolution_ok"])
check.table("entity", [
    ("the right title", ["Series BK"], "series bk", True),
    ("a title where none was named", [], "Series BK", False),
    ("none where none was named", [], "", True),
    ("unreadable", ["Series BK"], None, False),
], lambda e, t: replay.score_entity({"expect": e}, {"title": t})["ok"])
check("debate: a missed keep is named",
      replay.score_debate({"expect": True}, {"argued": False}) == {"ok": False, "missed_keep": True})
check("conflict: an unknown status is a parse failure",
      replay.score_conflict({"expect": "NUANCE"}, {"status": "MAYBE"})["parse_fail"])
check("conflict: a hard case is counted", replay.score_conflict(
    {"expect": "UNRELATED", "hard": True}, {"status": "UNRELATED"})["ok_hard"])


class Quiet(replay.Caller):
    """A model that never answers anything useful."""

    def __init__(self):
        super().__init__("e", "c", "s", 7)
        self.n = 0

    async def __call__(self, messages, **kw):
        self.n += 1
        return '{"title": "", "user_argued_to_keep": false, "status": "UNRELATED"}'


for name in replay.KA_SETS:
    q = Quiet()
    rows = asyncio.run(replay.ka_run(name, q, 4))
    check(f"{name}: every case runs through the production builders",
          len(rows) == len(json.loads((replay.KA_CASES / f"{name}.json").read_text(encoding="utf-8"))["cases"])
          and all("ok" in r["score"] for r in rows))
check("the memory-conflict prompt is still found in production",
      all(f"{{{k}}}" in replay.conflict_template() for k in ("subject", "old_content", "new_content")))

check.done()
