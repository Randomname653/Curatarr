"""The bench freeze's pickers, its data copy and its coverage report - no
model, no GPU.

    python tests/test_hwbench_freeze.py

Pins: which titles count as hard and why, where real threads are cut for
frozen-history chat cases (and that one user's cut never touches another
user's thread), the discuss context each thread kind re-opens with, that the
copy never replays or carries a -wal and refuses the live directory, and
how prompt sites are found and counted. Every title and message is invented.
"""
from _harness import TMP, app_db, check  # noqa: I001 - first: temp stores

import sqlite3
import tempfile
import textwrap
from pathlib import Path

from tests.benchmarks.hwbench import freeze  # noqa: E402

conn = app_db()
from src.database.models import (ConversationMessage, DeletionProposal,  # noqa: E402
                                 JudgeVerdict, User)

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="owner", is_admin=True),
                User(id=2, plex_user_id="p2", plex_username="member", is_admin=False)])
    db.flush()
    db.add_all([
        DeletionProposal(id=10, user_id=1, media_id="m10", title="Series BK", service="radarr",
                         category="movie", status="rejected"),
        DeletionProposal(id=11, user_id=1, media_id="m11", title="Artist BN", service="sonarr",
                         category="show", status="pending"),
        DeletionProposal(id=12, user_id=1, media_id="m12", title="Artist AW", service="radarr",
                         category="movie", status="approved"),
        DeletionProposal(id=13, user_id=1, media_id="m13", title="No Category", service="radarr",
                         category=None, status="rejected"),
        DeletionProposal(id=14, user_id=2, media_id="m14", title="Member Pick", service="radarr",
                         category="movie", status="rejected"),
    ])
    db.add_all([
        JudgeVerdict(user_id=1, category="movie", item_key="k1", title="series  bk",
                     verdict="KEEP", model_verdict="DELETE"),
        JudgeVerdict(user_id=1, category="anime", item_key="k2", title="Anime C",
                     verdict="KEEP", model_verdict="DELETE"),
        JudgeVerdict(user_id=1, category="movie", item_key="k3", title="Artist AW",
                     verdict="DELETE", model_verdict="DELETE"),
    ])
    rows = []

    def thread(uid, tid, turns, last_answered=True):
        for i in range(turns):
            rows.append(ConversationMessage(user_id=uid, role="user", content=f"{tid} u{i + 1}",
                                            thread_id=tid))
            if i < turns - 1 or last_answered:
                rows.append(ConversationMessage(user_id=uid, role="assistant",
                                                content=f"{tid} a{i + 1}", thread_id=tid))
    thread(1, "deletion_proposal:11", 4, last_answered=False)
    thread(1, "deletion_proposal:12", 2)
    thread(1, "general", 3)
    thread(1, "proactive_message:7", 1)
    thread(1, "watched:some-name", 3)
    thread(1, "watched:tmdb:800127", 2)
    thread(2, "general", 2)
    db.add_all(rows)
DB = TMP / "curatarr.db"

# ── hard titles ────────────────────────────────────────────────────────────
hard = freeze.hard_titles(DB, 1)
by = {(h["category"], h["title"]): h["reasons"] for h in hard}
check("a rejected proposal the guard also overruled is one title with both reasons",
      by.get(("movie", "Series BK")) == ["rejected", "overruled"])
check("a guard overrule alone is hard", by.get(("anime", "Anime C")) == ["overruled"])
check("three pushbacks or more make a discussion hard",
      by.get(("show", "Artist BN")) == ["discussed"])
check("an agreed verdict on an approved title is not hard", ("movie", "Artist AW") not in by)
check("a title without a category is left out", not any(t == "No Category" for _, t in by))
check("another user's rejection is not the owner's", ("movie", "Member Pick") not in by)
check("newest first", [h["title"] for h in hard][0] == "Artist BN")
check("the threshold is a parameter",
      ("show", "Artist BN") not in {(h["category"], h["title"])
                                       for h in freeze.hard_titles(DB, 1, min_pushbacks=5)})
check("owner and member", freeze.users(DB) == (1, 2))
pool = freeze.judge_pool(DB, 1)
check("the judge pool is the hard titles first, then the plain ones",
      [(p["title"], p["reasons"]) for p in pool][-1] == ("Artist AW", ["pool"])
      and all(p["reasons"] != ["pool"] for p in pool[:-1]))
check("a plain verdict on a hard title is not counted twice",
      sum(p["title"].lower().split() == ["series", "bk"] for p in pool) == 1)
check("the plain share is capped per category",
      [p for p in freeze.judge_pool(DB, 1, per_cat=0) if p["reasons"] == ["pool"]] == [])

# ── probes + case checks ───────────────────────────────────────────────────
check.table("a typo keeps the title recognisable", [
    ("the longest word, its first letters after the initial swapped", "The Series BK",
     "The Sreies BK"),
    ("a double letter is no swap: the next pair is", "Bookshelf", "Bokoshelf"),
    ("short words only: no probe", "Up Go", None),
    ("digits are not a word to misspell", "Area 51234", None),
], freeze.typo_of)
pr = freeze.probes(["Anime C", "Artist BN", "Series BK", "Up"], 2)
check("k typo probes, then the evening question in both languages",
      [p["kind"] for p in pr] == ["typo", "typo", "tonight", "tonight"])
check("the typo probes take turns in English and German",
      pr[0]["message"].startswith("what do you think of ") and pr[1]["message"].startswith("Was hältst"))
check("the evening question goes out as the 'tonight' ask",
      pr[2]["context"] == {"kind": "tonight"} and pr[3]["message"] == "Was soll ich heute Abend schauen?")
check("probes are stable for the same library", freeze.probes(["Artist BN", "Anime C",
                                                               "Series BK", "Up"], 2) == pr)
own = {"deletion_proposal:11#3": "invented own check"}
check("a case's own check wins", freeze.catch_for({"thread_id": "deletion_proposal:11", "turn": 3,
                                                  "kind": "deletion_proposal"}, own)
      == {"text": "invented own check", "source": "own"})
check("else the check of its kind", freeze.catch_for({"thread_id": "deletion_proposal:11", "turn": 4,
                                                     "kind": "deletion_proposal"}, own)["text"]
      == freeze.CATCHES["deletion_proposal"])
check("every chat kind has a check", all(k in freeze.CATCHES for k in (
    "deletion_proposal", "general", "proactive_message", "starter", "wrapup", "principle",
    "watched", "typo", "tonight")))
cf = Path(tempfile.mkdtemp(prefix="freeze-catch-")) / "catches.json"
check("no catches file: no own checks", freeze.load_catches(cf) == {})
cf.write_text('{"cases": {"general#2": "x"}}', encoding="utf-8")
check("the catches file is read", freeze.load_catches(cf) == {"general#2": "x"})
cf.write_text("not json", encoding="utf-8")
check("a broken catches file reads as none", freeze.load_catches(cf) == {})

# ── discuss contexts ───────────────────────────────────────────────────────
check.table("thread id -> discuss context", [(t, t, want) for t, want in [
    ("general", None),
    ("deletion_proposal:11", {"kind": "deletion_proposal", "proposal_id": 11}),
    ("proactive_message:7", {"kind": "proactive_message", "message_id": 7}),
    ("principle:3", {"kind": "principle", "principle_id": 3}),
    ("starter:5", {"kind": "starter", "starter_id": 5}),
    ("wrapup:anime:6m", {"kind": "wrapup", "wrapup_scope": "anime", "wrapup_period": "6m"}),
    ("watched:tmdb:800127", {"kind": "watched_title", "tmdb_id": 800127}),
    ("watched:some-name", False),
    ("deletion_proposal:x", False),
]], freeze.discuss_context)

# ── chat cuts ──────────────────────────────────────────────────────────────
cuts = freeze.chat_cuts(DB, 1)
at = {(c["thread_id"], c["turn"]): c for c in cuts}
check("a four-turn discussion is cut at its last and its middle turn",
      sorted(t for tid, t in at if tid == "deletion_proposal:11") == [3, 4])
check("the cut sends the user's own words", at[("deletion_proposal:11", 3)]["message"]
      == "deletion_proposal:11 u3")
check("the answer given back then is kept", at[("deletion_proposal:11", 3)]["then"]
      == "deletion_proposal:11 a3")
check("a last turn nobody answered has no answer to compare",
      at[("deletion_proposal:11", 4)]["then"] is None)
check("two turns: only the last one", sorted(t for tid, t in at if tid == "deletion_proposal:12") == [2])
check("one turn is no conversation", not any(tid == "proactive_message:7" for tid, _ in at))
check("a watched thread known only by name is skipped",
      not any(tid == "watched:some-name" for tid, _ in at))
check("a watched thread with a tmdb id is re-opened",
      at[("watched:tmdb:800127", 2)]["context"] == {"kind": "watched_title", "tmdb_id": 800127})
check("every cut is the owner's", {c["user_id"] for c in cuts} == {1})
gen = at[("general", 3)]
with conn.get_db_session() as db:
    mine = {m.id for m in db.query(ConversationMessage).filter_by(user_id=1, thread_id="general")}
check("the owner's general cut points into the owner's thread", gen["cut_id"] in mine)
check("the member's own cuts are the member's",
      {c["user_id"] for c in freeze.chat_cuts(DB, 2)} == {2})
check("longest discussions first, capped",
      [c["thread_id"] for c in freeze.chat_cuts(DB, 1, deletion_threads=1)
       if c["kind"] == "deletion_proposal"] == ["deletion_proposal:11"] * 2)
check("threads in a user-turn range",
      freeze.threads(DB, 1, "deletion_proposal:%", 3, 99, 5) == ["deletion_proposal:11"])

def thread_rows(uid, tid):
    con = sqlite3.connect(DB)
    try:
        return con.execute("SELECT * FROM conversation_messages WHERE user_id=? AND thread_id=? "
                           "ORDER BY id", (uid, tid)).fetchall()
    finally:
        con.close()


before = thread_rows(1, "general"), thread_rows(2, "general")
saved = freeze.save_threads(DB, {(1, "general")})
con = sqlite3.connect(DB)
con.execute("DELETE FROM conversation_messages WHERE user_id=1 AND thread_id='general' AND id>=?",
            (gen["cut_id"],))
con.execute("INSERT INTO conversation_messages (user_id, role, content, thread_id) "
            "VALUES (1, 'assistant', 'added by the freeze', 'general')")
con.commit()
con.close()
freeze.restore_threads(DB, saved)
check("a cut thread is put back as it was, ids included", thread_rows(1, "general") == before[0])
check("another user's thread of the same name is never touched", thread_rows(2, "general") == before[1])

# ── the copy ───────────────────────────────────────────────────────────────
src = Path(tempfile.mkdtemp(prefix="freeze-src-"))
(src / "cache").mkdir()
(src / "backups").mkdir()
(src / "logs").mkdir()
live = sqlite3.connect(src / "curatarr.db")
live.execute("PRAGMA journal_mode=WAL")
live.execute("PRAGMA wal_autocheckpoint=0")
live.execute("CREATE TABLE t (v TEXT)")
live.execute("INSERT INTO t VALUES ('checkpointed')")
live.commit()
live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
live.execute("INSERT INTO t VALUES ('only in the wal')")
live.commit()                         # stays open: the -wal holds the second row
(src / "cache" / "notes.txt").write_text("x", encoding="utf-8")
(src / "backups" / "old.db").write_text("x", encoding="utf-8")
(src / "logs" / "app.log").write_text("x", encoding="utf-8")
dst = Path(tempfile.mkdtemp(prefix="freeze-dst-")) / "copy"
warn = freeze.copy_data(src, dst)
live.close()
check("no -wal travels along", not (dst / "curatarr.db-wal").exists())
got = sqlite3.connect(dst / "curatarr.db").execute("SELECT v FROM t").fetchall()
check("the copy holds what was checkpointed, never a replayed -wal", got == [("checkpointed",)])
check("a non-empty -wal is reported", any("curatarr.db-wal" in w for w in warn))
check("other files are copied", (dst / "cache" / "notes.txt").exists())
check("backups and logs stay behind", not (dst / "backups").exists() and not (dst / "logs").exists())
try:
    freeze.copy_data(src, dst)
    check("a non-empty target is refused", False)
except SystemExit:
    check("a non-empty target is refused", True)
try:
    freeze.check_data(freeze.REPO / "data")
    check("the live data directory is refused", False)
except SystemExit as e:
    check("the live data directory is refused", "live data" in str(e))

# ── prompt sites + coverage ────────────────────────────────────────────────
tree = Path(tempfile.mkdtemp(prefix="freeze-sites-"))
(tree / "svc.py").write_text(textwrap.dedent('''
    async def outer():
        async def _post():
            return await client.post(f"{url}/api/chat", json={})
        return await _post()

    async def writer():
        return await gate("w", lambda: post_chat(url, {}))

    async def post_chat(base, payload):
        return await client.post(f"{base}/api/chat", json=payload)

    def unrelated():
        return "/api/tags"
'''), encoding="utf-8")
(tree / "other.py").write_text("def f():\n    return 1\n", encoding="utf-8")
sites = freeze.prompt_sites(tree)
check("a nested def is its own site, a lambda counts for its function, post_chat is plumbing",
      sites == ["svc._post", "svc.writer"])
calls = [{"family": "a", "frames": ["llm_errors.post_chat", "svc.writer", "svc.caller"]},
         {"family": "b", "frames": ["svc.writer"]},
         {"family": "a", "frames": ["chat._load"]}]
cov = freeze.coverage(calls, ["svc._post", "svc.writer", "chat._load"])
check("calls are counted per site and family", cov["sites"]["svc.writer"] == {"a": 1, "b": 1})
check("a site without a call is missing", cov["missing"] == ["svc._post"])
check("an ignored site is not missing", cov["ignored"] == ["chat._load"])
check("ignores the code no longer has are reported",
      "setup_minibench._timed_chat" in cov["stale_ignores"])
md = freeze.coverage_md(cov, calls, {"large": {"n": 3, "rejected": 1, "hard": {"rejected": 2}}})
check("the report names each evidence profile", "Judge evidence large: 3 titles" in md)
check("the report names the missing site", "| svc._post | **0** | **missing** |" in md)
check("every real prompt site is found or knowingly ignored",
      not (set(freeze.IGNORED_SITES) - set(freeze.prompt_sites())))
check("the families are unique", len(freeze.FAMILIES) == len(set(freeze.FAMILIES)))
roles = {"curator": ["bake-c", "base-c"], "summariser": ["bake-s"]}
check.table("a call's role is the production model it went to", [
    ("the curator bake", "bake-c", "curator"), ("the curator base", "base-c", "curator"),
    ("the summariser bake", "bake-s", "summariser"), ("anything else", "embed", "other"),
    ("no model", None, "other"),
], lambda m: freeze.role_of(m, roles))

check.done()
