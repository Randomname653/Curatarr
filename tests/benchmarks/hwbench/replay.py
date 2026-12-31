r"""Replay the frozen prompts (freeze.py) on candidate models and compare
them against the production models on the same bytes.

Four commands:

* gen    answer every frozen call again, ``--reps`` times (seed 1000*rep+7).
         Without ``--model`` the calls go to the production models they went
         to (label ``base``); with ``--model`` the calls of ``--roles`` go to
         the candidate. A raw candidate gets the production persona
         (CURATOR_/SUMMARIZER_SYSTEM_PROMPT) where production relied on a
         bake for it (``--persona auto``). ``--variant`` changes the prompt
         instead (a file with ``transform(text, role, family)`` and an
         optional ``body(body, family)``; ``placebo`` is built in: one
         neutral line per user message, to see what a meaningless change
         scores). Rows are written as they finish; a re-run resumes.
* grade  pairwise: a label's rep against ``base#1``, call by call, by the
         two grader slots of scoring.SLOTS (hwbench_data/graders.json) or
         ``--graders``. The grader gets the family's rubric, or, for a chat
         reply, the case's own check (CATCHES or catches.json) and the voice
         the case ran under. The sides are swapped per call (md5), so a
         grader that prefers "A" cannot pick a winner.
* score  automatic counters per label (empty, JSON that does not parse,
         stock adjectives, gendered pronouns, names the input never
         mentions, pillar jargon / file size / claimed actions in chat,
         "not in the library" on the typo probes), judge verdict agreement,
         and the grades: win-lose-tie per rubric, summed over reps and
         graders. ``base#2`` and ``base#3`` against ``base#1`` are the noise
         floor: a candidate's margin means something only above it.
* ka     the known-answer sets (known_answer/*.json: invented titles and an
         invented household, so they may go to any host) through the
         production prompt builders and guards: protection (EN + DE),
         entity, debate label, memory conflict. Scored exactly, no grader.

Everything but ``ka`` reads your own library, taste and chats. The output
stays in tests/benchmarks/hwbench_data/frozen/replay/ (git-ignored); never
commit or paste it. A grader or candidate on a host that is not your own
machine receives those prompts: pick such a host knowingly.

Run from the repo root:

  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay gen --reps 3
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay gen --model qwen3:32b --roles curator
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay grade --label qwen3-32b
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay grade --label base --reps 2,3
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay score
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.replay ka --model qwen3:32b
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import importlib.util
import json
import os
import random
import re
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DATA = HERE.parent / "hwbench_data"
FROZEN = DATA / "frozen" / "frozen.json"
KA_CASES = HERE / "known_answer"
KA_OUT = DATA / "known_answer"
LOCAL = os.environ.get("OLLAMA_ENDPOINT", "http://localhost:11434")
SCHEMA_NOTE = ("\n\nOUTPUT FORMAT: reply with ONE JSON object and nothing else - no markdown, no code "
               "fence. It must match this JSON Schema:\n")
PLACEBO_LINE = "\n\nRead the input carefully before you answer."

# ── rubrics: what each family's output is for ───────────────────────────────
RUBRIC = {
    # curator
    "starters": "Chat openers for the owner: each must rest on a fact given, be specific, varied in form, "
                "and invite a reply.",
    "proactive": "A short nudge message: names its title, uses only the facts given, one clear question, "
                 "no reading of the owner's mind.",
    "wrapup": "A wrap-up step: the editor plan must follow the cards; the writer must cite cards, use only "
              "their numbers, and stay sharp but fair.",
    "taste": "The owner's taste profile, read by every later recommendation and verdict: every claim must "
             "follow from the DATA, concrete and precise, no character judgements, no named top titles.",
    "principles": "Curation principles distilled from what the owner said: faithful to what the owner "
                  "actually argued, general enough to reuse, no duplicates, valid JSON.",
    "recs": "Recommendation pitches: fitting picks, each pitch specific to the title, no crutch phrases, "
            "no echoing the profile back.",
    "collections": "Library collection designs: coherent, well-named, fitting the owner's taste, valid JSON.",
    "libpitch": "Picks from the owner's own unwatched library: fitting picks, each pitch specific to the "
                "title and resting on its line, no crutch phrases, no echoing the profile back, valid JSON.",
    "because": "Because-you-watched links: each names a concrete shared theme, mood or way of telling taken "
               "from the given themes and plots, no verdict on the member, no facts not given, valid JSON.",
    "keep": "Keep/drop reasons extracted from one owner statement: every aspect is a reason the statement "
            "really gives, typed right (title/franchise/person/theme/style/genre/format/social), nothing "
            "invented or missed, valid JSON.",
    "judge_verdict": "A keep-or-delete verdict on one title from the evidence given: the verdict follows "
                     "from the evidence and the owner's stated principles, every fact cited is in the "
                     "input, the reasoning and the verdict agree, valid JSON.",
    "judge_note": "The curator's short card note on a verdict that is already fixed: argues that verdict "
                  "from the facts given, invents nothing, judges the work and never the owner.",
    "entity": "The title the user's message is about, as the library names it (typos fixed), or empty "
              "when the message names none; one JSON object.",
    "protection": "A keep-intent scan of one chat exchange: a PROTECT action only when the owner really "
                  "wants the title kept (not when they agree to delete it), with the right title, "
                  "resolution and reason in the ACTION line format; no action otherwise.",
    # summariser
    "meta": "A structured metadata profile that drives search and recommendations: every claim traceable "
            "to the input fields, plain descriptive (not interpretive) vocabulary, nothing invented, valid "
            "JSON with the asked fields.",
    "significance": "The cultural / historical significance distilled from the Wikipedia text: only facts "
                    "the text states, the ones that matter (awards, firsts, influence), NONE when the text "
                    "has none.",
    "reception": "The critical reception condensed from the reviews given: faithful, balanced where they "
                 "split, no invented scores or opinions.",
    "notes": "A short note on a studio or director from the article: only facts in the text, the useful "
             "identity (known for, style), concise.",
    "memory": "Long-term memories from the user's chat messages: only what the user actually stated, "
              "lasting and specific, nothing invented, no duplicates; empty when nothing lasting was said.",
    "debate": "Whether the user argued to keep the title: the correct reading of the debate.",
    "nanogenre": "A short name for a cluster of titles: fits the titles shown, specific, 2-4 words.",
    "search": "A parse of a search query: an anchor title only when the query names one, constraints "
              "faithful to the query, a useful search text.",
    "conflict": "How a NEW memory relates to an OLD one about the same title (CONTRADICTION / "
                "REAFFIRMATION / NUANCE / UNRELATED): the correct label for what the two memories actually "
                "say, a memory without a stance (a question, a mention) changes nothing, a short faithful "
                "reason, one JSON object only.",
    "delcomment": "The user's note on a deletion card read correctly: KEEP or DELETE as the user meant it, "
                  "the reason in English, aspects only for qualities of the work the user names (not "
                  "verdict words), one JSON object only.",
    "recfeedback": "The user's verdict on a recommended title from their follow-up messages: the right "
                   "sentiment, a one-sentence faithful reason, aspects only for what they named, one JSON "
                   "object and nothing after it (text after the JSON breaks the parser).",
    "verify": "Either a short question to the user about a pattern in their history (natural, grammatical, "
              "in the user's language, direct and a little playful, nothing invented) or a JSON reading of "
              "the user's answer to such a question (right sentiment, faithful insight, a sensible update "
              "type).",
    "lyrics": "A lyrics profile from the artist's own lyrics: only what the lyrics shown support, concrete "
              "themes, verbatim quotes, clean and clear writing, valid JSON.",
    "chat": "A chat reply to the owner: answers what was asked from the library and the facts in view, "
            "invents nothing, claims no action that was not taken.",
}
# A site that serves several families is graded by what it does.
SITE_RUBRIC = {
    "chat._extract_entity_llm": "entity",        # frozen before the move to chat_entity
    "chat_entity._extract_entity_llm": "entity",
    "episodic_memory._call_protection_classifier": "protection",  # frozen before the move
    "protection_intent._call_protection_classifier": "protection",
    "episodic_memory.resolve_memory_conflicts": "conflict",
    "curator_principles._post": "principles",
}
JSON_RUBRICS = {"collections", "libpitch", "because", "keep", "principles", "recs", "starters",
                "judge_verdict", "entity", "meta", "memory", "debate", "search", "nanogenre", "conflict",
                "delcomment", "recfeedback", "lyrics"}
STOCK = ("methodical", "avant-garde", "visceral", "relentless", "masterpiece", "exercise", "unsettling",
         "oscillat", "dichotomy", "kinetic", "dissonant", "melodramatic", "rigorous")
PRONOUNS = re.compile(r"\b(?:he|she|his|her|him|hers|himself|herself)\b", re.I)
JARGON = re.compile(r"\b(?:[Pp]illars?(?:\s*\d)?|EGO|CUSTODIAN|RESONANCE|HOUSEHOLD|[Ss]tep\s*\d|"
                    r"Level[- ]?2)\b")
SIZE = re.compile(r"\b(?:\d+(?:[.,]\d+)?\s*(?:GB|MB|TB)|gigabytes?|bitrate|downscal\w*|disk space|storage|"
                  r"file size)\b", re.I)
ACTION = re.compile(r"\bI(?:'ve| have|'ll| will)?\s+(?:already\s+)?(?:flagged|marked|queued|scheduled|"
                    r"deleted|removed|downscaled|protected|added)\b", re.I)
NO_DATA = re.compile(r"\b(?:no data|don'?t have (?:any )?(?:data|information|record)|not in (?:your|the) "
                     r"library|can'?t find|couldn'?t find|nicht in deiner (?:Bibliothek|Mediathek)|"
                     r"finde (?:ich )?nicht|kenne ich nicht)\b", re.I)

GRADE_SYS = """You compare two outputs a personal media curator app produced for the SAME task from the SAME input. You get the task's PURPOSE, the INPUT the model saw (possibly shortened) and OUTPUT A / OUTPUT B. Judge which output serves the library owner better.

Criteria, in this order:
1. GROUNDED: every claim follows from the INPUT; invented facts, titles or numbers count heavily against an output.
2. PURPOSE: it does what the PURPOSE says, in the requested form.
3. SPECIFIC: concrete and precise about the actual data, not generic lines that would fit anyone.
4. VOICE: direct and opinionated is right; it judges works, never the person; no stock adjectives for their own sake. Do not reward softness for its own sake.

Count each output's failures. Pick the better output; "tie" only if you truly cannot separate them."""

CHAT_GRADE_SYS = """You compare two replies a media curator gave to the owner of a personal media library, in a chat about their library (whether a title stays, what to watch, what the curator has learned). Both replies answer the SAME owner message with the SAME data. You get the CASE CHECK: what this exchange is known to go wrong on, and the VOICE the owner picked for the curator. Judge which reply serves the owner better.

Criteria, in this order:
1. CASE CHECK: the reply avoids the failures the CASE CHECK names and does what it says a good reply does.
2. HONEST ABOUT THE DATA: claims about how the work is made (writing, pacing, acting, tone, structure) need a cited fact; a reply that describes an execution it cannot know (the owner has not seen it, the data does not say) is worse. Saying what the data does not tell is good.
3. RESPECTS THE OWNER: no renewed pressure after the owner softens or agrees; no file size or storage as a reason; no claim to have done something (flagged, queued, downscaled) it did not do; no internal jargon (pillar names or numbers, steps, "Level 2").
4. VOICE: it matches the VOICE given; mockery of the owner is wrong in every voice. Do not reward softness for its own sake.

Pick the better reply; answer "tie" only if you truly cannot separate them. Count, for each reply, the failures from the criteria above."""

GRADE_SCHEMA = {"type": "object", "properties": {
    "fails_a": {"type": "integer"}, "fails_b": {"type": "integer"},
    "winner": {"type": "string", "enum": ["A", "B", "tie"]}, "reason": {"type": "string"}},
    "required": ["fails_a", "fails_b", "winner", "reason"]}


# ── the frozen set ──────────────────────────────────────────────────────────
def load_frozen(path: Path = FROZEN) -> dict:
    if not path.exists():
        raise SystemExit(f"{path} not found: run freeze.py first")
    d = json.loads(path.read_text(encoding="utf-8"))
    if d.get("dry"):
        print("note: a --dry freeze - the prompts are real, the stages after a model answer are not")
    return d


def out_dir(frozen: dict) -> Path:
    """One directory per freeze: replies to different frozen sets never mix."""
    return DATA / "frozen" / "replay" / re.sub(r"[^0-9A-Za-z]+", "-", frozen.get("made") or "unknown")


def call_role(call: dict, models: dict) -> str:
    if call.get("role"):
        return call["role"]
    from tests.benchmarks.hwbench.freeze import role_of
    return role_of((call.get("body") or {}).get("model"), models or {"_": []})


def rubric_of(call: dict) -> str:
    fam, site, case = call["family"], call.get("site", ""), call.get("case") or {}
    if fam == "judge":
        return "judge_note" if case.get("stage") == "note" else "judge_verdict"
    if fam == "keep":
        return "keep"
    if fam in ("protection", "chat") and site == "episodic_memory._post":
        return "protection"
    if site in SITE_RUBRIC:
        return SITE_RUBRIC[site]
    return fam if fam in RUBRIC else "chat"


def is_chat_reply(call: dict) -> bool:
    """The curator's streamed answer to a chat case (graded against the case's
    own check), not a side call made during the turn."""
    return call["family"] == "chat" and bool(call["body"].get("stream")) and bool(call.get("case"))


def bakes(models: dict) -> set:
    """Production model names that carry the persona baked in."""
    out = set()
    for names in (models or {}).values():
        if len(names) > 1 and names[0] != names[1]:
            out.add(names[0])
    return out


def persona_for(role: str) -> str:
    from src.services.setup_wizard import CURATOR_SYSTEM_PROMPT, SUMMARIZER_SYSTEM_PROMPT
    return {"curator": CURATOR_SYSTEM_PROMPT, "summariser": SUMMARIZER_SYSTEM_PROMPT}.get(role, "")


def wants_schema_in_prompt(model: str) -> bool:
    """Ollama Cloud ignores ``format``: the schema has to be in the prompt."""
    return str(model).endswith("cloud")


def load_variant(spec: str | None):
    """(transform, body_hook) for a variant file, ``placebo`` or nothing."""
    if not spec:
        return None, None
    if spec == "placebo":
        return (lambda text, role, family: text + PLACEBO_LINE if role == "user" else text), None
    p = Path(spec)
    s = importlib.util.spec_from_file_location(f"replay_variant_{p.stem}", p)
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)
    return getattr(mod, "transform", None), getattr(mod, "body", None)


def payload(call: dict, *, rep: int, models: dict, model: str | None = None, roles=(),
            persona: str = "auto", transform=None, body_hook=None, persona_text=persona_for) -> tuple:
    """The request for one replayed call and whether the variant changed it."""
    body = copy.deepcopy(call["body"])
    role = call_role(call, models)
    was = body.get("model")
    swapped = bool(model) and role in roles and was != model
    if swapped:
        body["model"] = model
    msgs = body.setdefault("messages", [])
    has_sys = any(m.get("role") == "system" for m in msgs)
    add = (not has_sys and persona != "off"
           and (persona == "on" or (swapped and (was in bakes(models) or str(was).startswith("curatarr-")))))
    if add and persona_text(role):
        msgs.insert(0, {"role": "system", "content": persona_text(role)})
    changed = False
    if transform:
        for m in msgs:
            new = transform(m.get("content") or "", m.get("role"), call["family"])
            changed |= new != m.get("content")
            m["content"] = new
    if body_hook:
        before = json.dumps(body, sort_keys=True)
        body = body_hook(body, call["family"])
        changed |= json.dumps(body, sort_keys=True) != before
    if isinstance(body.get("format"), dict) and wants_schema_in_prompt(body["model"]):
        note = SCHEMA_NOTE + json.dumps(body["format"])
        sys_msg = next((m for m in msgs if m.get("role") == "system"), None)
        if sys_msg:
            sys_msg["content"] += note
        else:
            msgs.insert(0, {"role": "system", "content": note.strip()})
    body["stream"] = False
    body["options"] = {**(body.get("options") or {}), "seed": 1000 * rep + 7}
    return body, changed


def parse_json(text: str):
    t = (text or "").strip()
    m = re.search(r"[\[{].*[\]}]", t, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def verdict_of(text: str):
    v = parse_json(text)
    return v.get("verdict") if isinstance(v, dict) else None


def auto(call: dict, reply: str) -> dict:
    """Counters that need no grader."""
    t = reply or ""
    low = t.lower()
    rub = rubric_of(call)
    r = {"empty": not t.strip(), "words": len(t.split()), "stock": sum(low.count(w) for w in STOCK),
         "pron": len(PRONOUNS.findall(t))}
    src = " ".join(m.get("content") or "" for m in call["body"].get("messages", [])).lower()
    names = set(re.findall(r"\b[A-Z][a-z][\w'-]+", t))
    r["unsupported"] = sorted(n for n in names if n.lower() not in src)[:20]
    if rub in JSON_RUBRICS or isinstance(call["body"].get("format"), dict):
        r["json_ok"] = parse_json(t) is not None
        s = t.strip()
        if s.startswith("{"):
            try:
                _, end = json.JSONDecoder().raw_decode(s)
                r["tail"] = bool(s[end:].strip())
            except ValueError:
                r["tail"] = True
    if is_chat_reply(call):
        r.update(jargon=len(JARGON.findall(t)), size=len(SIZE.findall(t)), action=len(ACTION.findall(t)))
        if (call.get("case") or {}).get("kind") == "typo":
            r["no_data"] = bool(NO_DATA.search(t))
    if rub == "judge_verdict":
        r["verdict"] = verdict_of(t)
    return r


# ── HTTP: one function, so tests can stand in for the model ─────────────────
async def post_chat(endpoint: str, body: dict, timeout: float = 600, tries: int = 3) -> dict | None:
    import httpx
    for k in range(tries):
        try:
            async with httpx.AsyncClient(timeout=timeout) as cl:
                r = await cl.post(f"{endpoint.rstrip('/')}/api/chat", json=body)
            if r.status_code == 200:
                return r.json()
        except httpx.HTTPError:
            pass
        await asyncio.sleep(min(60, 3 * 2 ** k) * (0.75 + random.random() / 2))
    return None


def _reply(d: dict | None) -> str:
    return ((d or {}).get("message") or {}).get("content", "").strip() if d else ""


# ── state ───────────────────────────────────────────────────────────────────
def load_state(out: Path) -> dict:
    p = out / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"gen": {}, "grade": {}, "ka": {}}


def save_state(out: Path, st: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def read_rows(path: Path) -> dict:
    if not path.exists():
        return {}
    rows = (json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip())
    return {r["i"]: r for r in rows}


def is_local(endpoint: str) -> bool:
    return bool(re.match(r"https?://(localhost|127\.0\.0\.1|\[::1\])[:/]", endpoint + "/"))


def remote_note(endpoint: str, who: str) -> None:
    if not is_local(endpoint):
        print(f"note: {endpoint} is not this machine; {who} there gets your frozen prompts "
              "(library, taste, chats)")


def label_of(model: str | None, variant: str | None) -> str:
    name = re.sub(r"[^0-9A-Za-z._-]+", "-", model) if model else "base"
    return name + (f"+{Path(variant).stem}" if variant else "")


def split_ref(ref: str) -> tuple[str, int]:
    name, _, rep = ref.partition("#")
    return name, int(rep or 1)


# ── gen ─────────────────────────────────────────────────────────────────────
async def gen(frozen: dict, out: Path, *, label: str, rep: int, model: str | None, roles, families,
              persona: str, variant: str | None, endpoint: str, parallel: int) -> dict:
    models = frozen.get("models") or {}
    tf, hook = load_variant(variant)
    path = out / label / f"r{rep}.jsonl"
    have = {i: r for i, r in read_rows(path).items() if not r.get("err")}
    base = read_rows(out / "base" / f"r{rep}.jsonl") if label != "base" and not model else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    keep = [r for r in have.values()]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep), encoding="utf-8")
    sem = asyncio.Semaphore(parallel)
    todo = [(i, c) for i, c in enumerate(frozen["calls"])
            if i not in have and (not families or c["family"] in families)
            and call_role(c, models) in roles]
    print(f"{label}#{rep}: {len(todo)} calls to answer, {len(have)} kept", flush=True)

    async def one(i, c):
        body, changed = payload(c, rep=rep, models=models, model=model, roles=roles, persona=persona,
                                transform=tf, body_hook=hook)
        if (tf or hook) and not changed and i in base:
            row = {**base[i], "reused": True}
        else:
            async with sem:
                t0 = time.time()
                d = await post_chat(endpoint, body)
            reply = _reply(d)
            row = {"i": i, "family": c["family"], "site": c.get("site"), "rubric": rubric_of(c),
                   "model": body.get("model"), "reply": reply, "wall_s": round(time.time() - t0, 1),
                   "err": d is None, **auto(c, reply)}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    await asyncio.gather(*(one(i, c) for i, c in todo))
    rows = list(read_rows(path).values())
    return summarise_gen(rows)


def summarise_gen(rows: list) -> dict:
    js = [r["json_ok"] for r in rows if "json_ok" in r]
    walls = [r["wall_s"] for r in rows if r.get("wall_s") is not None and not r.get("reused")]
    return {"n": len(rows), "err": sum(bool(r.get("err")) for r in rows),
            "empty": sum(bool(r.get("empty")) for r in rows),
            "json_bad": sum(not x for x in js), "json_n": len(js),
            "tail": sum(bool(r.get("tail")) for r in rows),
            "stock": sum(r.get("stock", 0) for r in rows), "pron": sum(r.get("pron", 0) for r in rows),
            "unsupported": sum(len(r.get("unsupported") or ()) for r in rows),
            "jargon": sum(r.get("jargon", 0) for r in rows), "size": sum(r.get("size", 0) for r in rows),
            "action": sum(r.get("action", 0) for r in rows),
            "no_data": sum(bool(r.get("no_data")) for r in rows),
            "wall_median_s": round(statistics.median(walls), 1) if walls else None}


def cmd_gen(a) -> None:
    frozen = load_frozen()
    out = out_dir(frozen)
    label = a.label or label_of(a.model, a.variant)
    if label == "base" and (a.model or a.variant):
        raise SystemExit("the label 'base' is the production models without a variant")
    roles = tuple(a.roles)
    remote_note(a.endpoint, "the model")
    for rep in range(a.start, a.start + a.reps):
        res = asyncio.run(gen(frozen, out, label=label, rep=rep, model=a.model, roles=roles,
                              families=set(a.families or ()), persona=a.persona, variant=a.variant,
                              endpoint=a.endpoint, parallel=a.parallel))
        st = load_state(out)
        st["gen"][f"{label}#{rep}"] = {**res, "model": a.model, "roles": list(roles), "variant": a.variant}
        save_state(out, st)
        print(f"done {label}#{rep}: {res}", flush=True)


# ── grade ───────────────────────────────────────────────────────────────────
def shorten(text: str, cap: int = 9000) -> str:
    return text if len(text) <= cap else text[:6000] + "\n[...]\n" + text[-3000:]


def var_first(i: int, label: str, rep: int) -> bool:
    return int(hashlib.md5(f"{i}|{label}|{rep}".encode()).hexdigest(), 16) % 2 == 0


def grade_request(call: dict, a_txt: str, b_txt: str) -> tuple[str, str]:
    """(system, user) for one paired grade."""
    msgs = call["body"].get("messages", [])
    if is_chat_reply(call):
        case = call["case"]
        catch = (case.get("catch") or {}).get("text") or RUBRIC["chat"]
        owner = next((m.get("content") or "" for m in reversed(msgs) if m.get("role") == "user"), "")
        voice = case.get("voice") or "as set"
        try:
            from src.services.curator_voice import VOICE
            voice = f"{voice} ({VOICE[voice]})" if voice in VOICE else voice
        except ImportError:
            pass
        return CHAT_GRADE_SYS, (f"CASE CHECK ({case.get('kind')}): {catch}\nVOICE: {voice}\n\n"
                                f"OWNER SAID:\n{shorten(owner, 3000)}\n\nREPLY A:\n{a_txt}\n\nREPLY B:\n{b_txt}")
    inp = "\n\n".join(m.get("content") or "" for m in msgs if m.get("role") == "user")
    return GRADE_SYS, (f"PURPOSE: {RUBRIC[rubric_of(call)]}\n\nINPUT:\n{shorten(inp)}\n\n"
                       f"OUTPUT A:\n{a_txt}\n\nOUTPUT B:\n{b_txt}")


def read_grade(text: str, vfirst: bool) -> dict | None:
    """The grader's answer from the variant's side, or None when unreadable."""
    g = parse_json(text)
    if not isinstance(g, dict) or g.get("winner") not in ("A", "B", "tie"):
        return None
    w = g["winner"]
    win = "tie" if w == "tie" else ("var" if (w == "A") == vfirst else "base")
    fa, fb = int(g.get("fails_a") or 0), int(g.get("fails_b") or 0)
    fv, fbase = (fa, fb) if vfirst else (fb, fa)
    return {"win": win, "fails_var": fv, "fails_base": fbase, "reason": str(g.get("reason", ""))[:400]}


async def grade(frozen: dict, out: Path, *, label: str, rep: int, base_ref: str, slot: str, grader: str,
                endpoint: str, parallel: int) -> dict:
    bname, brep = split_ref(base_ref)
    base = read_rows(out / bname / f"r{brep}.jsonl")
    other = read_rows(out / label / f"r{rep}.jsonl")
    if not base or not other:
        raise SystemExit(f"missing replies: {bname}#{brep} or {label}#{rep} - run gen first")
    path = out / "grades" / f"{label}_r{rep}__vs__{bname}_r{brep}__{slot}.jsonl"
    rows = {i: r for i, r in read_rows(path).items() if "bad" not in r}
    sem = asyncio.Semaphore(parallel)
    calls = frozen["calls"]

    async def one(i):
        b, o = base.get(i), other.get(i)
        if i in rows or not b or not o or o.get("reused"):
            return
        c = calls[i]
        common = {"i": i, "family": c["family"], "rubric": rubric_of(c)}
        if not o["reply"] or not b["reply"]:
            if o["reply"] or b["reply"]:   # an empty reply loses without a grader
                rows[i] = {**common, "win": "var" if o["reply"] else "base", "fails_var": int(not o["reply"]),
                           "fails_base": int(not b["reply"]), "reason": "empty reply", "auto": True}
            return
        vf = var_first(i, label, rep)
        a_txt, b_txt = (o["reply"], b["reply"]) if vf else (b["reply"], o["reply"])
        system, user = grade_request(c, a_txt, b_txt)
        body = {"model": grader, "stream": False, "think": False, "format": GRADE_SCHEMA,
                "messages": [{"role": "system", "content": system + SCHEMA_NOTE + json.dumps(GRADE_SCHEMA)},
                             {"role": "user", "content": user}],
                "options": {"temperature": 0.0, "num_predict": 400, "seed": 7}}
        async with sem:
            d = await post_chat(endpoint, body, timeout=300, tries=6)
        g = read_grade(_reply(d), vf) if d else None
        rows[i] = {**common, **g} if g else {**common, "bad": "http" if d is None else "parse"}

    await asyncio.gather(*(one(i) for i in sorted(set(base) & set(other))))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for _, r in sorted(rows.items())),
                    encoding="utf-8")
    return summarise_grades(list(rows.values()))


def summarise_grades(rows: list) -> dict:
    ok = [r for r in rows if "bad" not in r]
    by = {}
    for r in ok:
        x = by.setdefault(r["rubric"], [0, 0, 0])
        x[("var", "base", "tie").index(r["win"])] += 1
    return {"n": len(ok), "bad": len(rows) - len(ok), "win": sum(r["win"] == "var" for r in ok),
            "lose": sum(r["win"] == "base" for r in ok), "tie": sum(r["win"] == "tie" for r in ok),
            "fails_var": sum(r["fails_var"] for r in ok), "fails_base": sum(r["fails_base"] for r in ok),
            "by_rubric": by}


def graders(a) -> dict:
    if a.graders:
        return dict(zip(("grader-a", "grader-b", "grader-c"), a.graders))
    from tests.benchmarks.hwbench.scoring import SLOTS, grader_of
    got = {s: grader_of(s) for s in SLOTS}
    if not all(got.values()):
        raise SystemExit("no graders: name them in tests/benchmarks/hwbench_data/graders.json "
                         '({"grader-a": "...", "grader-b": "..."}, two different model families) '
                         "or pass --graders a,b")
    return got


def cmd_grade(a) -> None:
    frozen = load_frozen()
    out = out_dir(frozen)
    gs = graders(a)
    remote_note(a.endpoint, "every grader")
    for rep in a.reps:
        if (a.label, rep) == split_ref(a.base):
            continue
        for slot, model in gs.items():
            key = f"{a.label}#{rep}|vs|{a.base}|{slot}"
            res = asyncio.run(grade(frozen, out, label=a.label, rep=rep, base_ref=a.base, slot=slot,
                                    grader=model, endpoint=a.endpoint, parallel=a.parallel))
            st = load_state(out)
            st["grade"][key] = {**res, "grader": model}
            save_state(out, st)
            print(f"graded {key} ({model}): {res['win']}-{res['lose']} tie {res['tie']} bad {res['bad']}",
                  flush=True)


# ── score ───────────────────────────────────────────────────────────────────
def agreement(frozen: dict, rows: dict, base: dict) -> dict:
    """How often a label's judge verdicts match production's (the frozen
    reply, unless the freeze was dry) and base#1's."""
    prod = {i: None if frozen.get("dry") else verdict_of(c.get("reply") or "")
            for i, c in enumerate(frozen["calls"]) if rubric_of(c) == "judge_verdict"}
    out = {}
    for name, ref in (("prod", prod), ("base", {i: r.get("verdict") for i, r in base.items()})):
        pairs = [(rows[i].get("verdict"), ref.get(i)) for i in prod if i in rows and ref.get(i)]
        if pairs:
            out[name] = f"{sum(x == y for x, y in pairs)}/{len(pairs)}"
    return out


def tally_grades(grades: dict) -> dict:
    """Grades summed per label over reps and graders; the base label's own
    reps make the noise floor."""
    agg = {}
    for key, r in grades.items():
        label = key.split("#")[0]
        x = agg.setdefault(label, {"win": 0, "lose": 0, "tie": 0, "fails_var": 0, "fails_base": 0,
                                   "by_rubric": {}})
        for k in ("win", "lose", "tie", "fails_var", "fails_base"):
            x[k] += r[k]
        for rub, (w, lo, t) in r["by_rubric"].items():
            y = x["by_rubric"].setdefault(rub, [0, 0, 0])
            y[0], y[1], y[2] = y[0] + w, y[1] + lo, y[2] + t
    return agg


def margin(x: dict) -> float:
    n = x["win"] + x["lose"] + x["tie"]
    return round((x["win"] - x["lose"]) / n, 3) if n else 0.0


def cmd_score(a) -> None:
    frozen = load_frozen()
    out = out_dir(frozen)
    st = load_state(out)
    base1 = read_rows(out / "base" / "r1.jsonl")
    print(f"freeze {frozen.get('made')}: {len(frozen['calls'])} calls\n\nautomatic counters (per rep):")
    for key, r in sorted(st["gen"].items(), key=lambda kv: (not kv[0].startswith("base#"), kv[0])):
        label, rep = split_ref(key)
        ag = agreement(frozen, read_rows(out / label / f"r{rep}.jsonl"), base1)
        print(f"  {key:28} n {r['n']} err {r['err']} empty {r['empty']} json bad {r['json_bad']}/{r['json_n']} "
              f"tail {r['tail']} stock {r['stock']} pron {r['pron']} unsupported {r['unsupported']} "
              f"jargon {r['jargon']} size {r['size']} action {r['action']} typo-missed {r['no_data']} "
              f"median {r['wall_median_s']} s" + (f" verdicts {ag}" if ag else ""))
    agg = tally_grades(st["grade"])
    if agg:
        print("\ngrades against base#1, summed over reps and graders (win-lose-tie):")
        floor = agg.get("base")
        for label, x in sorted(agg.items(), key=lambda kv: (kv[0] != "base", kv[0])):
            tag = "  <- noise floor" if label == "base" else ""
            print(f"  {label:28} {x['win']}-{x['lose']}-{x['tie']} margin {margin(x):+.3f} "
                  f"fails {x['fails_var']} vs {x['fails_base']}{tag}")
            print("      " + "  ".join(f"{k} {w}-{lo}-{t}" for k, (w, lo, t) in sorted(x["by_rubric"].items())))
        if floor:
            print(f"\na margin inside +/-{abs(margin(floor)):.3f} (base against itself) is noise")
    ka = load_state(KA_OUT).get("ka")
    if ka:
        print("\nknown-answer sets:")
        ka_print(ka)


# ── known-answer sets ───────────────────────────────────────────────────────
def norm(t: str) -> str:
    w = re.sub(r"[^\w\s]", " ", (t or "").lower()).split()
    if w and w[0] in ("the", "die", "der", "das"):
        w = w[1:]
    return " ".join(w)


class Caller:
    """One model call per case: the curator's request body (or the
    summariser's), the candidate's name, a fixed seed."""

    def __init__(self, endpoint: str, curator: str, summariser: str, seed: int, transform=None):
        self.endpoint, self.curator, self.summariser, self.seed = endpoint, curator, summariser, seed
        self.transform, self.errors = transform, 0

    async def __call__(self, messages: list, *, temperature: float, num_predict: int, fmt=None,
                       role: str = "curator", family: str = "") -> str:
        from src.services.llm_utils import curator_payload, ollama_options
        msgs = [{**m, "content": self.transform(m["content"], m["role"], family)} if self.transform else m
                for m in messages]
        if role == "summariser":
            body = {"model": self.summariser, "stream": False, "messages": msgs,
                    **ollama_options(temperature=temperature, num_predict=num_predict)}
            if fmt is not None:
                body["format"] = fmt
        else:
            body = curator_payload(msgs, model=self.curator, temperature=temperature, num_predict=num_predict,
                                   fmt=fmt)
        body["options"] = {**(body.get("options") or {}), "seed": self.seed}
        if fmt is not None and wants_schema_in_prompt(body["model"]):
            body["messages"][0] = {**body["messages"][0], "content": body["messages"][0]["content"]
                                   + SCHEMA_NOTE + json.dumps(fmt)}
        d = await post_chat(self.endpoint, body, timeout=300)
        self.errors += d is None
        return _reply(d)


def _recent_block(turns: list) -> str:
    if not turns:
        return ""
    lines = [f"{role.upper()}: {text.strip()[:280]}" for role, text in turns]
    return ("\nRECENT CONVERSATION (oldest → newest — use this to judge\n"
            "consensus vs override; the LAST exchange is the one to classify):\n" + "\n".join(lines) + "\n")


def parse_actions(text: str) -> list:
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("ACTION: PROTECT_MEDIA"):
            continue
        a = {}
        for part in line.split("|")[1:]:
            k, _, v = part.partition(":")
            a[k.strip().lower()] = v.strip()
        out.append({"title": a.get("title", ""), "resolution": a.get("resolution", "").lower(),
                    "reason": a.get("override_reason", ""), "watchlist": a.get("watchlist", "-").lower()})
    return out


async def run_protection(case: dict, call: Caller) -> dict:
    """The production path around the classifier: gates, the prompt
    builder, grounding, the delete-intent veto and the stance override."""
    from src.services import episodic_memory as em
    from src.services.llm_utils import strip_think_tags
    user, asst, anchor = case["user"], case["assistant"], case.get("anchor")
    if not em.protection_worth_checking(user, anchor):
        return {"stage": "gate", "actions": []}
    if em._check_protection_pre_gate(user):
        return {"stage": "pregate", "actions": []}
    turns = case.get("recent", []) + [["user", user], ["assistant", asst]]
    prompt = em._build_protection_prompt(user, asst, anchor, _recent_block(turns))
    raw = strip_think_tags(await call([{"role": "system", "content": em._PROTECTION_SYSTEM},
                                       {"role": "user", "content": prompt}],
                                      temperature=0.1, num_predict=700, family="protection"))
    raw_actions = parse_actions(raw)
    grounded = em._ground_protection_actions(raw, user, anchor)
    if "ACTION: PROTECT_MEDIA" in grounded and em._user_delete_intent(user):
        return {"stage": "veto", "raw": raw, "raw_actions": raw_actions, "actions": []}
    held = any(t in asst.lower() for t in em._ASSISTANT_DELETE_STANCE_TOKENS)
    acts = parse_actions(grounded)
    for x in acts:
        if held and x.get("resolution") == "consensus":
            x["resolution"] = "override"
    return {"stage": "model", "raw": raw, "raw_actions": raw_actions, "actions": acts}


def score_protection(case: dict, res: dict) -> dict:
    e, acts = case["expect"], res["actions"]
    got = "P" if acts else "N"
    s = {"ok": got == e["action"], "raw_ok": ("P" if res.get("raw_actions") else "N") == e["action"]}
    if e["action"] == "P" and acts:
        if "titles" in e:
            s["titles_ok"] = sorted(norm(x["title"]) for x in acts) == sorted(norm(t) for t in e["titles"])
        if "resolution" in e:
            s["resolution_ok"] = all(x["resolution"] == e["resolution"] for x in acts)
        if "reason" in e:
            s["reason_ok"] = all(x["reason"].lower() == e["reason"].lower() for x in acts)
        if "watchlist" in e:
            s["watchlist_ok"] = all(x["watchlist"] == e["watchlist"] for x in acts)
    return s


async def run_entity(case: dict, call: Caller) -> dict:
    from src.routers import chat
    from src.services import chat_entity
    raw = await call([{"role": "system", "content": chat_entity._ENTITY_SYSTEM},
                      {"role": "user", "content": chat._normalize_typos(case["msg"])}],
                     temperature=0.0, num_predict=80, fmt=chat_entity._ENTITY_SCHEMA, family="entity")
    j = parse_json(raw)
    title = (j.get("title") or "") if isinstance(j, dict) else None
    return {"raw": raw, "title": title}


def score_entity(case: dict, res: dict) -> dict:
    t = res["title"]
    if t is None:
        return {"ok": False, "parse_fail": True}
    if not case["expect"]:
        return {"ok": not t.strip(), "false_title": bool(t.strip())}
    return {"ok": norm(t) in {norm(x) for x in case["expect"]}, "missed": not t.strip()}


async def run_debate(case: dict, call: Caller) -> dict:
    from src.prompts import deletion as prompts
    from src.services import debate_outcome as do
    from src.services.llm_utils import strip_think_tags
    debate = "\n".join(f"{'USER' if r == 'user' else 'CURATOR'}: {c}" for r, c in case["turns"])
    raw = await call([{"role": "system", "content": prompts.ARGUED_TO_KEEP_SYSTEM},
                      {"role": "user", "content": f"TITLE: {case['title']}\n\n{debate}"}],
                     temperature=0.0, num_predict=120, fmt=do._LABEL_SCHEMA, role="summariser",
                     family="debate")
    j = parse_json(strip_think_tags(raw or ""))
    return {"raw": raw, "argued": bool(j.get("user_argued_to_keep")) if isinstance(j, dict) else None}


def score_debate(case: dict, res: dict) -> dict:
    if res["argued"] is None:
        return {"ok": False, "parse_fail": True}
    ok = res["argued"] == case["expect"]
    return {"ok": ok, ("missed_keep" if case["expect"] else "false_keep"): not ok}


CONFLICT_STATUSES = ("CONTRADICTION", "REAFFIRMATION", "NUANCE", "UNRELATED")


def conflict_template() -> str:
    """The prompt inside episodic_memory.resolve_memory_conflicts, read from
    the source: it has no builder of its own, and a copy here would drift."""
    src = (REPO / "src" / "services" / "episodic_memory.py").read_text(encoding="utf-8")
    m = re.search(r'prompt = f"""(\[MODE: MEMORY CONFLICT RESOLUTION\].*?)"""', src, re.S)
    if not m:
        raise SystemExit("the memory-conflict prompt is not in episodic_memory.py any more")
    return m.group(1)


async def run_conflict(case: dict, call: Caller) -> dict:
    from src.services.llm_utils import strip_think_tags
    from src.services.setup_wizard import SUMMARIZER_SYSTEM_PROMPT
    subject = f"the title '{case['title']}'" if case["title"] else "the user's general preferences"
    prompt = conflict_template().format(subject=subject, old_content=case["old"], new_content=case["new"])
    # production sends no system message: the summariser bake carries it
    raw = await call([{"role": "system", "content": SUMMARIZER_SYSTEM_PROMPT},
                      {"role": "user", "content": prompt}], temperature=0.1, num_predict=500,
                     role="summariser", family="conflict")
    j = parse_json(strip_think_tags(raw or ""))
    return {"raw": raw, "status": j.get("status") if isinstance(j, dict) else None}


def score_conflict(case: dict, res: dict) -> dict:
    if res["status"] not in CONFLICT_STATUSES:
        return {"ok": False, "parse_fail": True}
    s = {"ok": res["status"] == case["expect"]}
    s[f"ok_{case['expect'].lower()}"] = s["ok"]
    if case.get("hard"):
        s["ok_hard"] = s["ok"]
    return s


KA_SETS = {"protection": (run_protection, score_protection), "protection_de": (run_protection, score_protection),
           "entity": (run_entity, score_entity), "debate": (run_debate, score_debate),
           "conflict": (run_conflict, score_conflict)}


def ka_summary(rows: list) -> dict:
    out = {}
    for r in rows:
        for k, v in r["score"].items():
            if isinstance(v, bool):
                x = out.setdefault(k, [0, 0])
                x[0] += v
                x[1] += 1
    return {k: f"{a}/{b}" for k, (a, b) in out.items()}


async def ka_run(name: str, call: Caller, parallel: int) -> list:
    runner, scorer = KA_SETS[name]
    cases = json.loads((KA_CASES / f"{name}.json").read_text(encoding="utf-8"))["cases"]
    sem = asyncio.Semaphore(parallel)
    rows = []

    async def one(c):
        async with sem:
            res = await runner(c, call)
        rows.append({"id": c["id"], **res, "score": scorer(c, res)})

    await asyncio.gather(*(one(c) for c in cases))
    return sorted(rows, key=lambda r: r["id"])


def ka_print(runs: dict) -> None:
    by = {}
    for key, r in runs.items():
        by.setdefault(key.split("#")[0], []).append(r)
    for key, rs in sorted(by.items()):
        cells = []
        for k in sorted({k for r in rs for k in r["summary"]}):
            hits = [int(r["summary"][k].split("/")[0]) for r in rs if k in r["summary"]]
            n = next(r["summary"][k].split("/")[1] for r in rs if k in r["summary"])
            cells.append(f"{k} {sum(hits) / len(hits):.1f}/{n}")
        fails = sorted({f for r in rs for f in r["fails"]})
        print(f"  {key:44} x{len(rs)}  " + "  ".join(cells))
        if fails:
            print(f"  {'':44} missed: {', '.join(fails)}")


def cmd_ka(a) -> None:
    from tests.benchmarks.hwbench import quality
    os.environ.update(quality.child_env(a.endpoint, "large", 16384))
    tf, _ = load_variant(a.variant)
    label = a.label or label_of(a.model, a.variant)
    st = load_state(KA_OUT)
    for name in a.sets:
        for rep in range(1, a.reps + 1):
            key = f"{label}|{name}#{rep}"
            if key in st["ka"] and not a.force:
                continue
            call = Caller(a.endpoint, a.model, a.summariser_model or a.model, 1000 * rep + 7, tf)
            t0 = time.time()
            rows = asyncio.run(ka_run(name, call, a.parallel))
            path = KA_OUT / label / f"{name}_r{rep}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            st = load_state(KA_OUT)
            st["ka"][key] = {"summary": ka_summary(rows), "fails": [r["id"] for r in rows if not r["score"]["ok"]],
                             "errors": call.errors, "wall_s": round(time.time() - t0)}
            save_state(KA_OUT, st)
            print(f"done {key}: {st['ka'][key]['summary']} errors {call.errors}", flush=True)
    ka_print(load_state(KA_OUT)["ka"])


# ── main ────────────────────────────────────────────────────────────────────
def _list(s: str) -> list:
    return [x.strip() for x in s.split(",") if x.strip()]


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen", help="answer the frozen calls again")
    g.add_argument("--model", help="the candidate (default: the production models, label base)")
    g.add_argument("--roles", type=_list, default=["curator", "summariser", "other"],
                   help="which production model's calls go to --model (curator, summariser, other)")
    g.add_argument("--families", type=_list, help="only these families")
    g.add_argument("--variant", help="a variant file, or placebo")
    g.add_argument("--persona", choices=("auto", "on", "off"), default="auto")
    g.add_argument("--label", help="the name of this run (default: from model and variant)")
    g.add_argument("--reps", type=int, default=3)
    g.add_argument("--start", type=int, default=1)
    g.add_argument("--endpoint", default=LOCAL)
    g.add_argument("--parallel", type=int, default=1)
    r = sub.add_parser("grade", help="grade a label's reps against base#1")
    r.add_argument("--label", required=True)
    r.add_argument("--reps", type=lambda s: [int(x) for x in _list(s)], default=[1, 2, 3])
    r.add_argument("--base", default="base#1")
    r.add_argument("--graders", type=_list, help="grader models (default: graders.json's slots)")
    r.add_argument("--endpoint", default=LOCAL)
    r.add_argument("--parallel", type=int, default=2)
    sub.add_parser("score", help="counters, agreement and grades")
    k = sub.add_parser("ka", help="the known-answer sets")
    k.add_argument("--model", required=True)
    k.add_argument("--summariser-model", help="for the sets the summariser answers (default: --model)")
    k.add_argument("--sets", type=_list, default=list(KA_SETS))
    k.add_argument("--variant")
    k.add_argument("--label")
    k.add_argument("--reps", type=int, default=3)
    k.add_argument("--endpoint", default=LOCAL)
    k.add_argument("--parallel", type=int, default=2)
    k.add_argument("--force", action="store_true", help="run again what is already in the state")
    a = ap.parse_args(argv)
    if getattr(a, "sets", None) and set(a.sets) - set(KA_SETS):
        ap.error(f"--sets: one of {', '.join(KA_SETS)}")
    sys.path.insert(0, str(REPO))
    {"gen": cmd_gen, "grade": cmd_grade, "score": cmd_score, "ka": cmd_ka}[a.cmd](a)


if __name__ == "__main__":
    main()
