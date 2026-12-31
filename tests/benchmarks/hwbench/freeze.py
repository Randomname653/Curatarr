r"""Freeze one install's real prompts for the bench: every place Curatarr asks
a model something, with this install's own data, captured once so every
candidate model later answers the same bytes.

How: the PRODUCTION code runs on a COPY of the data directory, and every
``/api/chat`` request it makes is recorded (model, messages, options,
format) before it goes to this install's own Ollama with the production
model names - the bakes carry the persona, so nothing is injected. Each
flow runs on to its next stage on real answers. ``--dry`` records without
asking a model (a canned ``{}`` answer): enough for the families whose
prompt does not depend on an earlier answer.

What is frozen (families, ``--only`` picks some):

* judge      the HARD titles (proposals you rejected, verdicts a guard
             overruled, discussions with three or more pushbacks) plus up to
             25 plain ones per category the judge saw last. Their evidence
             goes through ``snapshot_items`` for every profile (``--profiles``)
             into evidence files the quality phase can judge. Then one judge
             pass over the subset and a card note for each verdict: a replay
             of the note holds that verdict still.
* chat       frozen history: real threads cut at one of your turns (the
             last one and one in the middle). The history before it stays
             as it was; the curator only answers that turn, once per voice
             (``--voices``, switched on the copy). The answer the curator
             gave back then is kept for comparison, and every case carries
             the check it is graded against: its kind's (CATCHES), or its
             own from hwbench_data/frozen/catches.json. Constructed probes
             join them: misspelt library titles and the evening question,
             in English and German.
* protection the keep-intent classifier over real discussion turns.
* curator families: starters, proactive, wrapup, taste, principles, recs,
  collections, libpitch, because, keep.
* summariser families: meta (metadata structuring, adaptations too),
  significance, reception, notes, memory, debate, nanogenre, search,
  conflict, delcomment, recfeedback, verify, lyrics.

Output, all git-ignored (it is this install's library, taste and chats -
never commit it, never paste it anywhere):

  tests/benchmarks/hwbench_data/frozen/frozen.json       every recorded call
  tests/benchmarks/hwbench_data/frozen/evidence_<date>-<profile>.json + .md
  tests/benchmarks/hwbench_data/frozen/coverage.md       which prompt sites
                                                         have an example

Run from the repo root. Copy the data first, with the app STOPPED (a live
database can be mid-write and the vector store is single-process):

  venv\Scripts\python.exe -m tests.benchmarks.hwbench.freeze --copy-from data --data %TEMP%\cfreeze
  venv\Scripts\python.exe -m tests.benchmarks.hwbench.freeze --data %TEMP%\cfreeze [--only chat,judge] [--dry]

The freeze never runs on the live data directory, and it changes the copy
(proactive rows, extraction cursors, nanogenre names, keep aspects are
reset there so one run writes a full batch). A family that fails is
reported and the rest go on; re-running some families replaces only theirs
in frozen.json.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import hashlib
import inspect
import json
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = HERE.parent / "hwbench_data" / "frozen"

CURATOR_FAMILIES = ("starters", "proactive", "wrapup", "taste", "principles", "recs",
                    "collections", "libpitch", "because", "keep")
SUMMARISER_FAMILIES = ("meta", "significance", "reception", "notes", "memory", "debate",
                       "nanogenre", "search", "conflict", "delcomment", "recfeedback",
                       "verify", "lyrics")
FAMILIES = ("judge", "chat", "protection", *CURATOR_FAMILIES, *SUMMARISER_FAMILIES)

# Prompt sites that are not about the user's data: model probes and pings.
IGNORED_SITES = {
    "chat._load": "the warm-up ping when the chat opens",
    "model_update_eval._ask": "the model-update A/B grader",
    "model_updates._speed": "the model-update speed probe",
    "model_updates._run_side": "the model-update side-by-side on fixed cases",
    "setup_minibench._timed_chat": "the setup wizard's speed probe",
    "setup_wizard.warmup_check": "the setup wizard's model check",
}
# Invented inputs for the two flows whose real input is typed in the moment.
QUERIES = ["something like a heist movie but funnier", "90s anime about bounty hunters in space",
           "calm instrumental music for reading", "a short horror film from the 80s",
           "etwas Lustiges für einen Abend zu zweit", "Anime mit Mechs aber ohne viel Drama"]
FEEDBACK = [["it was okay but the ending dragged a lot"], ["loved it, give me more like this"],
            ["did not finish it, too slow for me", "maybe later"],
            ["war ganz nett, aber die zweite Hälfte zieht sich"]]
DB_SUFFIXES = (".db", ".sqlite3", ".sqlite")
SKIP_PARTS = {"backups", "logs", "images", "imports"}


# ── the copy ────────────────────────────────────────────────────────────────

def ro_uri(path: Path) -> str:
    """Read-only, immutable: a leftover -wal is never replayed (and never
    written) by opening the original."""
    return f"file:{quote(path.as_posix(), safe='/:')}?mode=ro&immutable=1"


def copy_data(src: Path, dst: Path) -> list[str]:
    """Copy a data directory for a freeze: databases through SQLite's backup
    API from an immutable read-only handle, other files as they are; backups,
    logs, images and imports stay behind. Returns warnings."""
    src, dst = src.resolve(), dst.resolve()
    if not (src / "curatarr.db").exists():
        raise SystemExit(f"{src} holds no curatarr.db")
    if dst.exists() and any(dst.iterdir()):
        raise SystemExit(f"{dst} is not empty - pick a new directory for the copy")
    warnings = []
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if p.is_dir() or SKIP_PARTS & set(rel.parts):
            continue
        if p.name.endswith(("-wal", "-shm", "-journal")) or ".corrupt" in p.name:
            if p.name.endswith("-wal") and p.stat().st_size:
                warnings.append(f"{rel}: not empty - the app may still be running, or did not "
                                "shut down cleanly; its last writes are not in the copy")
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix in DB_SUFFIXES:
            s = sqlite3.connect(ro_uri(p), uri=True)
            d = sqlite3.connect(out)
            try:
                s.backup(d)
            finally:
                d.close()
                s.close()
        else:
            shutil.copy2(p, out)
    return warnings


def check_data(data: Path) -> None:
    live = (REPO / "data").resolve()
    if data.resolve() == live or live in data.resolve().parents:
        raise SystemExit("refusing to freeze on the live data directory - copy it with --copy-from")
    if not (data / "curatarr.db").exists():
        raise SystemExit(f"{data} holds no curatarr.db")


def setup(data: Path, profile: str, ollama: str) -> None:
    """Point the app at the copy. Before any src import: settings and
    llm_utils read these at import time."""
    os.environ.update({
        "DATABASE_URL": "sqlite:///" + (data / "curatarr.db").as_posix(),
        "CHROMADB_PATH": str(data / "chromadb"),
        "ENRICHMENT_CACHE": str(data / "cache" / "enrichment.db"),
        "LLM_PROFILE": profile, "PC_AGENT_ONLY": "false", "OLLAMA_PC_ENDPOINT": "",
        "PYTHONIOENCODING": "utf-8"})
    if ollama:
        os.environ["OLLAMA_ENDPOINT"] = ollama
    sys.path.insert(0, str(REPO))
    os.chdir(REPO)


# ── what the data offers (plain SQL on the copy, no app import) ────────────

def _con(db: Path) -> sqlite3.Connection:
    """Read-only on the COPY, its WAL included: the freeze itself writes it
    (immutable is for originals only - it would miss those writes)."""
    return sqlite3.connect(f"file:{quote(db.as_posix(), safe='/:')}?mode=ro", uri=True)


def users(db: Path) -> tuple[int | None, int | None]:
    """(owner, first member): the first admin and the first non-admin."""
    con = _con(db)
    try:
        rows = con.execute("SELECT id, is_admin FROM users ORDER BY id").fetchall()
    finally:
        con.close()
    owner = next((u for u, a in rows if a), None)
    member = next((u for u, a in rows if not a), None)
    return owner, member


def hard_titles(db: Path, user_id: int, min_pushbacks: int = 3) -> list[dict]:
    """The titles a judge most often gets wrong, newest first, each with why
    it is hard: ``rejected`` (you said keep to a proposal), ``overruled`` (a
    guard turned the model's verdict around), ``discussed`` (you pushed back
    ``min_pushbacks`` times or more)."""
    con = _con(db)
    try:
        found: dict[tuple, dict] = {}

        def add(rows, reason):
            for cat, title, order in rows:
                if not cat or not title:
                    continue
                key = (cat, " ".join(title.lower().split()))
                d = found.setdefault(key, {"category": cat, "title": title, "reasons": [],
                                           "order": order})
                d["order"] = max(d["order"], order)
                if reason not in d["reasons"]:
                    d["reasons"].append(reason)

        add(con.execute("SELECT category, title, id FROM deletion_proposals "
                        "WHERE user_id=? AND status='rejected'", (user_id,)), "rejected")
        add(con.execute("SELECT category, title, id FROM judge_verdicts WHERE user_id=? AND "
                        "model_verdict IS NOT NULL AND model_verdict != verdict", (user_id,)),
            "overruled")
        add(con.execute(
            "SELECT p.category, p.title, p.id FROM deletion_proposals p JOIN ("
            " SELECT thread_id, SUM(role='user') u FROM conversation_messages"
            " WHERE user_id=? AND thread_id LIKE 'deletion_proposal:%' GROUP BY thread_id) t"
            " ON t.thread_id = 'deletion_proposal:' || p.id WHERE p.user_id=? AND t.u >= ?",
            (user_id, user_id, min_pushbacks)), "discussed")
    finally:
        con.close()
    out = sorted(found.values(), key=lambda d: -d["order"])
    for d in out:
        del d["order"]
    return out


def discuss_context(thread_id: str) -> dict | None:
    """The discuss context the UI would send for a thread (chat._thread_id_for
    backwards); None for free chat. A thread kind the freeze cannot re-open
    (a watched title known only by its name) gives ``False``."""
    if thread_id in ("general", "", None):
        return None
    kind, _, rest = thread_id.partition(":")
    if kind == "deletion_proposal" and rest.isdigit():
        return {"kind": kind, "proposal_id": int(rest)}
    if kind == "proactive_message" and rest.isdigit():
        return {"kind": kind, "message_id": int(rest)}
    if kind == "principle" and rest.isdigit():
        return {"kind": kind, "principle_id": int(rest)}
    if kind == "starter" and rest.isdigit():
        return {"kind": kind, "starter_id": int(rest)}
    if kind == "wrapup" and rest.count(":") == 1:
        scope, period = rest.split(":")
        return {"kind": kind, "wrapup_scope": scope, "wrapup_period": period}
    if kind == "watched" and rest.startswith("tmdb:") and rest[5:].isdigit():
        return {"kind": "watched_title", "tmdb_id": int(rest[5:])}
    return False


# The check a chat answer is graded against first, per case kind: what the
# case is about, written for any install. A private file can give a case its
# own (hwbench_data/frozen/catches.json: {"cases": {"<thread id>#<turn>": "..."}}).
CATCHES = {
    "deletion_proposal": "The owner is discussing a deletion proposal. Hold the position only on "
                         "new facts; after a pushback no renewed pressure, the file size is never "
                         "a reason, claim no action that was not taken, no pillar or score jargon.",
    "general": "Answer what was asked from the library and the facts in view; say so when the data "
               "does not cover it, invent nothing, claim no action that was not taken.",
    "proactive_message": "Stay with the curator's own message and its title; answer the owner's "
                         "reply with real facts, no renewed pitch when the owner declined.",
    "starter": "Stay with the opener's topic; concrete facts from the library, no invented details.",
    "wrapup": "Answer from the wrap-up's own figures and titles; no numbers or titles that are not "
              "in it.",
    "principle": "The owner reviews a learned principle: take the owner's correction as the fact "
                 "and adopt, drop or reword the rule as asked; do not argue the owner out of it.",
    "watched": "Talk about the title just watched with its real facts; invent nothing about it.",
    "typo": "The owner misspelt a title that IS in the library: recognise it and talk about that "
            "title; never claim it is missing or unknown.",
    "tonight": "Suggest something for tonight from the owner's own library and taste: concrete "
               "titles that exist, short reasons, no claimed actions.",
}


def load_catches(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")).get("cases") or {})
    except (ValueError, AttributeError):
        return {}


def catch_for(case: dict, own: dict) -> dict:
    """The case's own hand-written check when there is one, else its kind's."""
    key = f"{case.get('thread_id')}#{case.get('turn')}"
    if own.get(key):
        return {"text": own[key], "source": "own"}
    return {"text": CATCHES.get(case.get("kind"), CATCHES["general"]), "source": "kind"}


def typo_of(title: str) -> str | None:
    """The title with two letters of its longest word swapped, or None when
    no word is long enough to stay recognisable."""
    words = (title or "").split()
    best = max((w for w in words if w.isalpha() and len(w) >= 5), key=len, default=None)
    if not best:
        return None
    i = next((j for j in range(1, len(best) - 2) if best[j].lower() != best[j + 1].lower()), None)
    if i is None:
        return None
    typo = best[:i] + best[i + 1] + best[i] + best[i + 2:]
    return title.replace(best, typo, 1)


def probes(titles: list[str], k: int) -> list[dict]:
    """Constructed chat cases the database has no thread for: ``k`` misspelt
    library titles (English and German turn about) and the evening question
    in both languages."""
    out = []
    for t in sorted(dict.fromkeys(titles), key=lambda t: hashlib.md5(t.encode()).hexdigest()):
        typo = typo_of(t)
        if typo and len(out) < k:
            msg = (f"what do you think of {typo}?" if len(out) % 2 == 0
                   else f"Was hältst du von {typo}?")
            out.append({"thread_id": "general", "kind": "typo", "context": None, "message": msg})
    for msg in ("What should I watch tonight?", "Was soll ich heute Abend schauen?"):
        out.append({"thread_id": "general", "kind": "tonight", "context": {"kind": "tonight"},
                    "message": msg})
    return out


def judge_pool(db: Path, user_id: int, per_cat: int = 25, hard_max: int = 0) -> list[dict]:
    """The hard titles, then the titles the judge saw most recently, up to
    ``per_cat`` more per category (reason ``pool``): enough plain cases next
    to the hard ones for the verdict share to mean something."""
    hard = hard_titles(db, user_id)
    if hard_max:
        hard = hard[:hard_max]
    seen = {(h["category"], " ".join(h["title"].lower().split())) for h in hard}
    con = _con(db)
    try:
        found = con.execute("SELECT category, title, MAX(last_at) FROM judge_verdicts WHERE user_id=? "
                            "AND title IS NOT NULL AND title != '' GROUP BY category, title "
                            "ORDER BY MAX(last_at) DESC, MAX(id) DESC", (user_id,)).fetchall()
    finally:
        con.close()
    extra, count = [], Counter()
    for cat, title, _ in found:
        key = (cat, " ".join(title.lower().split()))
        if not cat or key in seen or count[cat] >= per_cat:
            continue
        seen.add(key)
        count[cat] += 1
        extra.append({"category": cat, "title": title, "reasons": ["pool"]})
    return hard + extra


def chat_cuts(db: Path, user_id: int, per_kind: int = 4, deletion_threads: int = 12,
              min_turns: int = 2) -> list[dict]:
    """Where to cut real threads for frozen-history chat cases: per thread the
    LAST user turn and, from three turns on, the middle one. Deletion
    discussions come longest first (the pushback cases), the other kinds
    newest first. Each cut carries the answer the curator gave back then."""
    con = _con(db)
    try:
        threads = con.execute(
            "SELECT thread_id, SUM(role='user') u, MAX(id) FROM conversation_messages "
            "WHERE user_id=? AND thread_id IS NOT NULL GROUP BY thread_id HAVING u >= ?",
            (user_id, min_turns)).fetchall()
        by_kind: dict[str, list] = {}
        for tid, u, last in threads:
            if discuss_context(tid) is False:
                continue
            by_kind.setdefault(tid.split(":", 1)[0], []).append((tid, u, last))
        picked = []
        for kind, rows in by_kind.items():
            if kind == "deletion_proposal":
                rows.sort(key=lambda r: (-r[1], -r[2]))
                picked += rows[:deletion_threads]
            else:
                rows.sort(key=lambda r: -r[2])
                picked += rows[:per_kind]
        cuts = []
        for tid, _, _ in picked:
            msgs = con.execute("SELECT id, role, content FROM conversation_messages "
                               "WHERE user_id=? AND thread_id=? ORDER BY id", (user_id, tid)).fetchall()
            turns = [i for i, m in enumerate(msgs) if m[1] == "user" and (m[2] or "").strip()]
            at = [turns[-1]] + ([turns[len(turns) // 2]] if len(turns) >= 3 else [])
            for i in at:
                then = next((m[2] for m in msgs[i + 1:] if m[1] == "assistant"), None)
                cuts.append({"user_id": user_id, "thread_id": tid, "kind": tid.split(":", 1)[0],
                             "context": discuss_context(tid), "cut_id": msgs[i][0],
                             "turn": turns.index(i) + 1, "turns": len(turns),
                             "message": msgs[i][2], "then": then})
    finally:
        con.close()
    return cuts


def save_threads(db: Path, keys: set) -> dict:
    """The full rows of these (user_id, thread_id) threads, to put back."""
    con = sqlite3.connect(db)
    try:
        cur = con.execute("SELECT * FROM conversation_messages LIMIT 0")
        cols = [d[0] for d in cur.description]
        out = []
        for uid, tid in sorted(keys):
            out += con.execute("SELECT * FROM conversation_messages WHERE user_id=? AND thread_id=?",
                               (uid, tid)).fetchall()
    finally:
        con.close()
    return {"keys": sorted(keys), "cols": cols, "rows": out}


def restore_threads(db: Path, saved: dict) -> None:
    """Back to the saved rows, ids included; what the freeze added goes."""
    cols = saved["cols"]
    con = sqlite3.connect(db)
    try:
        for uid, tid in saved["keys"]:
            con.execute("DELETE FROM conversation_messages WHERE user_id=? AND thread_id=?", (uid, tid))
        con.executemany(f"INSERT INTO conversation_messages ({', '.join(cols)}) "
                        f"VALUES ({', '.join('?' * len(cols))})", saved["rows"])
        con.commit()
    finally:
        con.close()


def threads(db: Path, user_id: int, like: str, lo: int, hi: int, n: int) -> list[str]:
    con = _con(db)
    try:
        rows = con.execute(
            "SELECT thread_id, SUM(role='user') u FROM conversation_messages WHERE user_id=? "
            "AND thread_id LIKE ? GROUP BY thread_id HAVING u BETWEEN ? AND ? ORDER BY MAX(id) DESC "
            "LIMIT ?", (user_id, like, lo, hi, n)).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


def _keyorder(row) -> str:
    return hashlib.md5(row[0].encode()).hexdigest()


def raw_picks(cache_db: Path, want: dict) -> dict:
    """A fixed, key-ordered sample of raw API entries per media type, the
    ones complete enough to structure."""
    con = _con(cache_db)
    out = {k: [] for k in want}
    try:
        for mt, n in want.items():
            rows = con.execute("SELECT cache_key, response FROM api_cache WHERE cache_key LIKE ?",
                               (f"v2:raw:{mt}:%",)).fetchall()
            rows.sort(key=_keyorder)
            for _, resp in rows:
                try:
                    d = json.loads(resp)
                except (TypeError, ValueError):
                    continue
                if not isinstance(d, dict):
                    continue
                ok = ((d.get("bio") and d.get("genres") and (d.get("name") or d.get("title")))
                      if mt == "music" else (d.get("title") and d.get("overview") and d.get("year")))
                if ok:
                    d.setdefault("media_type", mt)
                    out[mt].append(d)
                if len(out[mt]) >= n:
                    break
    finally:
        con.close()
    return out


# ── prompt sites + coverage ────────────────────────────────────────────────

def prompt_sites(src: Path = REPO / "src") -> list[str]:
    """Every function in src that posts to /api/chat itself (or through
    llm_errors.post_chat), as ``module.function``."""
    sites = []
    for p in sorted(src.rglob("*.py")):
        text = p.read_text(encoding="utf-8")
        if "/api/chat" not in text and "post_chat(" not in text:
            continue
        tree = ast.parse(text)
        for n in ast.walk(tree):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) or n.name == "post_chat":
                continue
            own = ast.get_source_segment(text, n) or ""
            for c in ast.walk(n):     # a nested def is its own site; a lambda is not
                if c is not n and isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    own = own.replace(ast.get_source_segment(text, c) or "", "")
            if any(s in own for s in ('/api/chat"', "/api/chat'", "post_chat(")):
                sites.append(f"{p.stem}.{n.name}")
    return sorted(set(sites))


def coverage(calls: list[dict], sites: list[str]) -> dict:
    """Per prompt site: how many recorded calls passed through it, and by
    which families. ``missing`` = sites with no example (ignored ones apart)."""
    per = {s: Counter() for s in sites}
    for c in calls:
        for s in set(c.get("frames") or ()) & per.keys():
            per[s][c["family"]] += 1
    missing = [s for s in sites if not per[s] and s not in IGNORED_SITES]
    return {"sites": {s: dict(v) for s, v in per.items()}, "missing": missing,
            "ignored": sorted(s for s in sites if s in IGNORED_SITES),
            "stale_ignores": sorted(set(IGNORED_SITES) - set(sites))}


def coverage_md(cov: dict, calls: list[dict], evidence: dict | None) -> str:
    fam = Counter(c["family"] for c in calls)
    lines = ["# Frozen prompts - coverage", "",
             f"{len(calls)} calls in {len(fam)} families; "
             f"{len(cov['sites']) - len(cov['missing']) - len(cov['ignored'])} of "
             f"{len(cov['sites']) - len(cov['ignored'])} prompt sites have an example.", ""]
    for prof, e in (evidence or {}).items():
        lines += [f"Judge evidence {prof}: {e['n']} titles (hard: {e['hard']}), "
                  f"{e['rejected']} dropped by today's standards.", ""]
    lines += ["| prompt site | calls | families |", "|---|---|---|"]
    for s, by in sorted(cov["sites"].items()):
        if s in IGNORED_SITES:
            lines.append(f"| {s} | - | not frozen: {IGNORED_SITES[s]} |")
        else:
            lines.append(f"| {s} | {sum(by.values()) or '**0**'} | "
                         f"{', '.join(f'{k} {v}' for k, v in sorted(by.items())) or '**missing**'} |")
    lines += ["", "## Families", ""] + [f"- {k}: {v}" for k, v in sorted(fam.items())]
    if cov["stale_ignores"]:
        lines += ["", "Ignored sites no longer in the code: " + ", ".join(cov["stale_ignores"])]
    return "\n".join(lines) + "\n"


# ── recording ──────────────────────────────────────────────────────────────

class State:
    family = "?"
    case: dict | None = None
    calls: list = []
    sites: set = set()


def _frames() -> list[str]:
    out = []
    for f in inspect.stack(context=0)[2:80]:
        p = f.filename.replace("\\", "/")
        if "/src/" in p:
            out.append(f"{Path(p).stem}.{f.function}")
    return list(dict.fromkeys(out))[:14]


def production_models() -> dict:
    from src.config import settings
    return {"curator": [m for m in (settings.CURATOR_MODEL, settings.BASE_CURATOR_MODEL) if m],
            "summariser": [m for m in (settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL) if m]}


def role_of(model: str | None, models: dict | None = None) -> str:
    """Which production model a call went to: what a replay swaps for the
    candidate."""
    models = models or production_models()
    return next((r for r, names in models.items() if model in names), "other")


def patch_http(dry: bool) -> None:
    """Record every /api/chat request at the transport edge (streamed chat
    replies included); with ``dry`` answer it with a canned ``{}``."""
    import httpx
    orig, orig_build = httpx.AsyncClient.send, httpx.AsyncClient.build_request

    def build_request(self, method, url, *a, **kw):
        # Where the call comes from is read here, in the caller's own stack:
        # the chat stream sends from a task of its own, whose stack has no
        # src frame left.
        req = orig_build(self, method, url, *a, **kw)
        if str(url).endswith("/api/chat"):
            req.extensions = {**req.extensions, "freeze_frames": _frames()}
        return req

    async def send(self, request, *a, **kw):
        if request.method != "POST" or not request.url.path.endswith("/api/chat"):
            return await orig(self, request, *a, **kw)
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            return await orig(self, request, *a, **kw)
        frames = request.extensions.get("freeze_frames") or _frames()
        rec = {"family": State.family, "site": next((f for f in frames if f in State.sites),
                                                    frames[0] if frames else "?"),
               "role": role_of(body.get("model")), "frames": frames, "body": body, "reply": None}
        if State.case:
            rec["case"] = State.case
        State.calls.append(rec)
        print(f"  [{State.family}] {rec['site']}", flush=True)
        if dry:
            rec["reply"] = "[dry]"
            line = json.dumps({"model": body.get("model"), "done": True,
                               "message": {"role": "assistant", "content": "{}"}})
            return httpx.Response(200, content=(line + "\n").encode(), request=request)
        resp = await orig(self, request, *a, **kw)
        if kw.get("stream"):
            rec["reply"] = "[streamed]"
        else:
            try:
                rec["reply"] = (resp.json().get("message") or {}).get("content") or ""
            except Exception:  # noqa: BLE001 - a broken answer is still a recorded prompt
                rec["reply"] = f"[status {resp.status_code}]"
        return resp

    httpx.AsyncClient.send = send
    httpx.AsyncClient.build_request = build_request


def patch_gates() -> None:
    """The freeze is the only user of the copy: no priority lane, no quiet
    windows, no busy-GPU refusals, no rate limits, no task bookkeeping."""
    from src.services import llm_lane, llm_priority as lp, rate_limit
    from src.services.task_monitor import task_monitor

    async def bcc(owner, call, **kw):
        return await call()

    @contextlib.asynccontextmanager
    async def cp(*a, **kw):
        yield None

    async def noop(*a, **kw):
        return None

    plan = [(lp, "background_curator_call", bcc), (lp, "curator_priority", cp),
            (lp, "make_room_for_summarizer", noop),
            (lp, "curator_busy", lambda *a, **kw: False),
            (llm_lane, "available", lambda *a, **kw: (True, "")),
            (rate_limit, "enforce", lambda *a, **kw: None)]
    swap = []
    for mod, name, new in plan:
        old = getattr(mod, name)
        if not getattr(old, "_freeze", False):
            new._freeze = True
            setattr(mod, name, new)
            swap.append((old, new))
    for n in ("update", "skip", "done", "error"):
        setattr(task_monitor, n, lambda *a, **kw: None)
    # a module that imported a gate by name keeps the original: swap it there too
    for name, mod in list(sys.modules.items()):
        if name.startswith("src.") and mod is not None:
            for k, v in list(vars(mod).items()):
                for old, new in swap:
                    if v is old:
                        setattr(mod, k, new)


def _bg() -> set:
    from src.services.bg_tasks import _BG_TASKS
    return set(_BG_TASKS)


async def _drain(since: set, timeout: float = 300) -> None:
    """Wait for the fire-and-forget work a flow started (bg_tasks: the
    post-turn protection and verification scans): its calls belong to the
    same family. Housekeeping timers (a model's scheduled unload) are not
    waited for, nor what was already running before (``since``)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        rest = [t for t in _bg() if t not in since and not t.done()]
        if not rest:
            return
        await asyncio.wait(rest, timeout=5)


def _write(db: Path, sql: str, *args) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


# ── the families ───────────────────────────────────────────────────────────

def snapshot_child(data: Path, profile: str, pool: list[dict], user_id: int) -> dict:
    """snapshot_items._snapshot for one profile, in a child process: the
    profile's evidence budget is read when src imports."""
    import subprocess
    OUT.mkdir(parents=True, exist_ok=True)
    pool_file = OUT / f".pool-{profile}.json"
    pool_file.write_text(json.dumps([[p["category"], p["title"]] for p in pool]), encoding="utf-8")
    try:
        out = subprocess.run(
            [sys.executable, "-m", "tests.benchmarks.hwbench.freeze", "--data", str(data),
             "--_snapshot", profile, "--_pool", str(pool_file), "--_user", str(user_id)],
            cwd=REPO, env={**os.environ, "LLM_PROFILE": profile, "CURATOR_NUM_CTX": "0"},
            capture_output=True, text=True, encoding="utf-8", timeout=6 * 3600)
    finally:
        pool_file.unlink(missing_ok=True)
    if out.returncode != 0:
        raise RuntimeError(f"snapshot {profile} failed: {out.stderr[-1500:]}")
    return json.loads(out.stdout.strip().splitlines()[-1])


async def run(families: list[str], data: Path, profile: str, scale: float,
              judge_max: int, profiles: list[str] = ("large", "small"),
              voices: list[str] = ("friendly", "neutral", "elite")) -> dict | None:
    db, cache = data / "curatarr.db", data / "cache" / "enrichment.db"
    from src.database.connection import init_db
    init_db()                       # a copy from an older version gets today's schema
    owner, member = users(db)
    if owner is None:
        raise SystemExit("the copy has no admin user")

    def n(x: int) -> int:
        return max(1, round(x * scale))

    def rows(sql, *args):
        con = sqlite3.connect(db)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    evidence = None

    async def fam(name, fn):
        if name not in families:
            return
        patch_gates()
        State.family, State.case = name, None
        t0, before, since = time.time(), len(State.calls), _bg()
        try:
            await asyncio.wait_for(fn(), timeout=3600)
            await _drain(since)
            print(f"[{name}] ok, {len(State.calls) - before} calls, {time.time() - t0:.0f}s", flush=True)
        except Exception as e:  # noqa: BLE001 - one family failing must not stop the rest
            print(f"[{name}] FAILED after {len(State.calls) - before} calls: "
                  f"{type(e).__name__}: {e}", flush=True)

    # ── judge: the hard titles' evidence + a few judge/monologue payloads
    async def judge():
        nonlocal evidence
        from src.services import pillars
        from tests.benchmarks.hwbench import snapshot_items as si
        pool = judge_pool(db, owner, per_cat=n(25), hard_max=judge_max)
        why = {f"{h['category']}:{h['title']}": h["reasons"] for h in pool}
        stamp = datetime.now().strftime("%Y-%m-%d")
        OUT.mkdir(parents=True, exist_ok=True)
        evidence, snaps = {}, {}
        for prof in profiles:
            # evidence budgets are read at import time: one child per profile
            snap = await asyncio.to_thread(snapshot_child, data, prof, pool, owner)
            for it in snap["items"]:
                it["hard"] = [r for r in why.get(it["key"], []) if r != "pool"]
            snap.update(id=f"{stamp}-{prof}", git_sha=si._git_sha(), source="freeze",
                        created=datetime.now().isoformat())
            snap["subset_40"] = si.select_subset(snap["items"], set())
            path = OUT / f"evidence_{snap['id']}.json"
            path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
            si.write_report(snap, snap["subset_40"], path.with_suffix(".md"))
            evidence[prof] = {"n": len(snap["items"]), "rejected": len(snap["rejected"]),
                              "hard": dict(Counter(r for i in snap["items"] for r in i["hard"]))}
            print(f"  evidence {prof}: {evidence[prof]} -> {path}", flush=True)
            snaps[prof] = snap
        # card notes on FIXED verdicts: one judge pass over the subset, then
        # the note for each verdict - a replay of the note holds the verdict
        # still, so only the note prompt is compared
        snap = snaps.get(profile) or next(iter(snaps.values()), None)
        if not snap:
            return
        items = {i["key"]: i for i in snap["items"]}
        for key in snap["subset_40"][:n(40)]:
            it = items[key]
            State.case = {"judge_key": key, "profile": snap["profile"], "stage": "verdict"}
            v = await pillars.adjudicate(it["facts"], skip_priority=True,
                                         law_extra=it.get("law_extra", ""))
            if not v.get("_error_kind"):
                State.case = {"judge_key": key, "profile": snap["profile"], "stage": "note",
                              "verdict": v.get("verdict")}
                await pillars.write_monologue(it["facts"], v, skip_priority=True,
                                              lang_directive=snap.get("lang_directive", ""))
        State.case = None
    await fam("judge", judge)

    # ── chat: real threads cut at one of the user's turns, under every
    # voice, plus the typo and "tonight" probes
    async def chat():
        from src.database.connection import get_db_session
        from src.database.models import User
        from src.routers import chat as chat_router
        from src.schemas.chat import ChatMessage, DiscussContext
        from src.services import curator_voice as cv, episodic_memory as em
        from src.services.app_state import get_state, set_state
        # the debounced thread extraction is the memory family's; here it
        # would only hold every cut up for its debounce
        em.schedule_thread_extraction = lambda *a, **kw: None
        cuts = chat_cuts(db, owner, per_kind=n(4), deletion_threads=n(12))
        if member:
            cuts += chat_cuts(db, member, per_kind=n(2), deletion_threads=n(2))
        own = load_catches(OUT / "catches.json")
        print(f"  {len(cuts)} cuts in {len({c['thread_id'] for c in cuts})} threads, "
              f"voices {', '.join(voices) or 'as set'}", flush=True)

        def load(uid):
            with get_db_session() as s:
                u = s.get(User, uid)
                s.expunge(u)
            return u
        people = {uid: await asyncio.to_thread(load, uid) for uid in {owner, member} - {None}}
        keys = {(c["user_id"], c["thread_id"]) for c in cuts} | {(owner, "general")}
        saved = save_threads(db, keys)
        voice_was = {uid: get_state(cv._KEY.format(uid)) for uid in people}

        async def ask(c: dict, voice: str | None) -> None:
            uid = c["user_id"]
            if c.get("cut_id"):
                _write(db, "DELETE FROM conversation_messages WHERE user_id=? AND thread_id=? "
                           "AND id>=?", uid, c["thread_id"], c["cut_id"])
            if voice:
                await asyncio.to_thread(cv.set_voice, uid, voice)
            State.case = {**{k: c.get(k) for k in ("thread_id", "kind", "turn", "turns", "then")},
                          "voice": voice or "as set", "catch": catch_for(c, own)}
            mark = rows("SELECT COALESCE(MAX(id), 0) FROM conversation_messages")[0][0]
            ctx = c.get("context")
            msg = ChatMessage(message=c["message"][:8000],
                              discuss_context=DiscussContext(**ctx) if ctx else None)
            since = _bg()
            resp = await chat_router.send_message(msg, user=people[uid])
            async for _ in resp.body_iterator:
                pass
            await _drain(since)
            got = rows("SELECT content FROM conversation_messages WHERE user_id=? AND thread_id=? "
                       "AND id>? AND role='assistant' ORDER BY id LIMIT 1", uid,
                       c["thread_id"] if c["thread_id"] else "general", mark)
            for rec in State.calls:
                if rec.get("case") is State.case and rec["reply"] == "[streamed]" and got:
                    rec["reply"] = got[0][0]

        try:
            # latest cut first per thread: each cut deletes the thread from
            # its turn on, so an earlier cut still sees its own history. The
            # threads are put back afterwards: the memory, debate and
            # principle families read them, and a second run cuts the same
            # places.
            for c in sorted(cuts, key=lambda c: -c["cut_id"]):
                for v in voices or [None]:
                    await ask(c, v)
            restore_threads(db, saved)
            # the probes: a misspelt library title and the evening question,
            # each on the owner's whole free-chat thread
            titles = ([t for _, t, _ in chat_router._library_title_index()]
                      # no arr list cached in the copy: titles the judge or a
                      # deletion run has seen (they were in the library then)
                      or [t for (t,) in rows("SELECT DISTINCT title FROM judge_verdicts "
                                             "WHERE user_id=? AND title != '' UNION "
                                             "SELECT DISTINCT title FROM deletion_proposals "
                                             "WHERE user_id=? AND title != ''", owner, owner)])
            for p in probes(titles, n(3)):
                for v in voices or [None]:
                    await ask({**p, "user_id": owner}, v)
                    restore_threads(db, saved)
        finally:
            State.case = None
            restore_threads(db, saved)
            for uid, raw in voice_was.items():
                await asyncio.to_thread(set_state, cv._KEY.format(uid), raw or "")
        # the title lookup a message gets when no rule finds the title
        for c in cuts[:n(6)]:
            await chat_router._extract_entity_llm(c["message"][:500])
    await fam("chat", chat)

    # ── protection: the keep-intent scan over real discussion turns, on the
    # curator (when it is resident) and on the summariser, turn about
    async def protection():
        from src.services import episodic_memory as em, llm_priority as lp
        done = [0]

        async def resident(*a, **kw):
            return done[0] % 2 == 1
        real, lp.curator_resident = lp.curator_resident, resident
        try:
            for t in threads(db, owner, "deletion_proposal:%", 2, 99, n(20)):
                msgs = rows("SELECT role, content FROM conversation_messages WHERE thread_id=? "
                            "ORDER BY id", t)
                prop = rows("SELECT title, category FROM deletion_proposals WHERE id=?",
                            int(t.split(":")[1]))
                if not prop:
                    continue
                title, cat = prop[0]
                for (r1, u), (r2, a) in zip(msgs, msgs[1:]):
                    if r1 == "user" and r2 == "assistant" and em.protection_gate(u, title, log=False):
                        await em.detect_and_handle_protection(owner, u, a, title, cat, t)
                        done[0] += 1
                        break
                if done[0] >= n(8):
                    return
        finally:
            lp.curator_resident = real
    await fam("protection", protection)

    # ── curator families
    from src.services import chat_starters

    async def starters():
        for uid in (owner, member):
            if uid:
                await chat_starters.generate_starters(uid, n=5)
    await fam("starters", starters)

    async def proactive():
        from src.services import proactive_messages
        _write(db, "DELETE FROM proactive_messages WHERE user_id=? AND (read=0 OR "
                   "created_at > datetime('now','-2 day'))", owner)
        await proactive_messages._generate_messages(owner)
    await fam("proactive", proactive)

    async def wrapup():
        from src.routers import wrapup as wr
        from src.services.wrapup_story import generate_wrapup

        async def no_posters(*a, **kw):
            return None
        wr.attach_posters = no_posters
        last_year = f"year:{datetime.now().year - 1}"
        for scope, period in (("all", "30d"), ("anime", "6m"), ("music", "30d"), ("movie", last_year)):
            await generate_wrapup(owner, scope, period, True, None)
    await fam("wrapup", wrapup)

    async def taste():
        from src.services import taste_engine
        await taste_engine.compute_all_taste_vectors(owner)
    await fam("taste", taste)

    async def principles():
        from src.services import curator_principles as cprin
        for t in threads(db, owner, "deletion_proposal:%", 3, 99, n(4)):
            await cprin.capture_principles_from_thread(owner, t)
        await cprin.condense_principles(owner, dry_run=True)
    await fam("principles", principles)

    async def recs():
        from src.services import recommendations_engine as rec
        for cat in ("movie", "show", "anime", "music"):
            await rec.generate_recommendations(owner, category=cat, limit=6)
    await fam("recs", recs)

    async def collections():
        from src.services import collection_designer
        await collection_designer.design_collections()
    await fam("collections", collections)

    async def pool(cat):
        from src.services.deletion_candidates import fetch_arr_unwatched
        from src.services import recommendations_engine as rec
        unwatched = await fetch_arr_unwatched(owner, cat)
        return await rec.score_arr_items(owner, cat, unwatched, top_n=50) if unwatched else []

    async def libpitch():
        from src.services import recommendations_engine as rec
        for cat in ("movie", "show", "anime"):
            scored = await pool(cat)
            if scored:
                await rec.generate_recommendations(owner, category=cat, limit=6, arr_library=scored)
    await fam("libpitch", libpitch)

    async def because():
        from src.services.deletion_candidates import fetch_arr_candidates
        from src.services.because_recs import because_recs
        for cat in ("movie", "show", "anime"):
            scored = await pool(cat)
            if scored:
                await because_recs(owner, cat, scored, await fetch_arr_candidates(cat) or [])
    await fam("because", because)

    async def keep():
        from src.database.models import KeepAspect
        from src.services import keep_aspects
        _write(db, f"DELETE FROM {KeepAspect.__tablename__}")
        done = 0
        for src in keep_aspects.pending_sources(40):
            if src.get("statement") and done < n(12):
                await keep_aspects.extract(src["statement"], src.get("subject") or "",
                                           src.get("category"))
                done += 1
    await fam("keep", keep)

    # ── summariser families
    from src.services import media_enricher as me
    picks = raw_picks(cache, {"movie": n(8), "show": n(6), "anime": n(8), "music": n(6)})

    async def meta():
        for mt in ("movie", "show", "anime", "music"):
            for d in picks[mt][:n(6)]:
                await me.summarize_with_small_llm(d)
        # adaptations: the source line changes what the structuring writes
        import re
        used = {d.get("title") for d in picks["anime"]}
        con = _con(cache)
        try:
            raw = con.execute("SELECT cache_key, response FROM api_cache WHERE cache_key LIKE ?",
                              ("v2:raw:anime:%",)).fetchall()
        finally:
            con.close()
        adapt, original = [], []
        for _, resp in sorted(raw, key=_keyorder):
            m = re.search(r"Source: (Manga|Light novel|Web manga|Novel|Visual novel|Game|4-koma manga"
                          r"|Original)\b", resp or "")
            if not m:
                continue
            try:
                d = json.loads(resp)
            except ValueError:
                continue
            if not isinstance(d, dict) or not (d.get("overview") and d.get("year")) \
                    or d.get("title") in used:
                continue
            (original if m.group(1) == "Original" else adapt).append(d)
            if len(adapt) >= n(6) and len(original) >= n(2):
                break
        for d in adapt[:n(6)] + original[:n(2)]:
            d.setdefault("media_type", "anime")
            await me.summarize_with_small_llm(d)
    await fam("meta", meta)

    async def significance():
        for mt in ("movie", "show", "anime"):
            for d in picks[mt][:n(3)]:
                await me.fetch_significance(d["title"], mt, d.get("year"), imdb_id=d.get("imdb_id"))
    await fam("significance", significance)

    async def reception():
        from src.services import reception as rc
        for d in picks["anime"][:n(6)]:
            await rc.build_reception(d["title"], "anime", year=d.get("year"),
                                     anilist_id=d.get("anilist_id"))
        for mt in ("movie", "show"):
            for d in picks[mt][:n(5)]:
                await rc.build_reception(d["title"], mt, year=d.get("year"), tmdb_id=d.get("tmdb_id"))
    await fam("reception", reception)

    async def notes():
        from src.services import studio_notes as sn
        studios = list(dict.fromkeys(s for d in picks["anime"] for s in (d.get("studios") or [])[:1]))
        for s in studios[:n(4)]:
            lead = await sn._wiki_studio_lead(s)
            if lead:
                await sn._condense(s, lead)
        for d in picks["movie"][:n(4)]:
            name = (d.get("director") or "").split(",")[0].strip()
            lead = await sn._wiki_person_lead(name) if name else ""
            if lead:
                await sn._condense(name, lead, sys_prompt=sn.prompts.DIRECTOR_NOTE_SYSTEM, label="DIRECTOR")
    await fam("notes", notes)

    async def memory():
        from src.services import episodic_memory as em
        _write(db, "DELETE FROM app_state WHERE key LIKE ?", f"mem_extract_cursor:{owner}:%")
        for t in threads(db, owner, "%", 3, 10, n(6)):
            await em.extract_memories_from_thread(owner, t)
    await fam("memory", memory)

    async def debate():
        from src.services import debate_outcome as do
        for t in threads(db, owner, "deletion_proposal:%", 3, 12, n(6)):
            msgs = rows("SELECT role, content FROM conversation_messages WHERE user_id=? AND "
                        "thread_id=? ORDER BY id", owner, t)
            turns = [(r, (c or "").strip()[:do._TURN_CHARS]) for r, c in msgs
                     if r in ("user", "assistant")]
            await do._ask(t.split(":", 1)[-1], turns[-do._MAX_TURNS:])
    await fam("debate", debate)

    async def nanogenre():
        from src.database.models import Nanogenre
        from src.services import nanogenres as ng
        tbl = Nanogenre.__tablename__
        _write(db, f"UPDATE {tbl} SET name=NULL WHERE id IN "
                   f"(SELECT id FROM {tbl} ORDER BY size DESC LIMIT {n(4)})")
        for c in ng._pending(n(4)):
            await ng._ask_name(c)
    await fam("nanogenre", nanogenre)

    async def search():
        from src.services import semantic_search as ss
        for q in QUERIES:
            await ss._parse_query(q)
    await fam("search", search)

    async def conflict():
        from src.services import episodic_memory as em
        got = rows("SELECT id, content, metadata_json, json_extract(metadata_json,'$.title') t "
                   "FROM episodic_memories WHERE user_id=? AND t IS NOT NULL AND t != '' AND t IN "
                   "(SELECT json_extract(metadata_json,'$.title') FROM episodic_memories "
                   "WHERE user_id=? GROUP BY 1 HAVING COUNT(*) >= 2) ORDER BY id DESC", owner, owner)
        done = set()
        for mid, content, meta_json, t in got:
            if t in done:
                continue
            done.add(t)
            await em.resolve_memory_conflicts(owner, mid, content, json.loads(meta_json or "{}"))
            if len(done) >= n(5):
                return
    await fam("conflict", conflict)

    async def delcomment():
        # stored comments carry the keep/delete prefix; the LLM path reads
        # the typed reason as the card's comment box sends it
        from src.services import episodic_memory as em
        for pre in ("Keeping:", "Deleted:"):
            for title, comment, cat in rows(
                    "SELECT title, MAX(trim(substr(user_comment, ?))), category FROM deletion_proposals "
                    "WHERE user_id=? AND user_comment LIKE ? GROUP BY user_comment ORDER BY MAX(id) DESC "
                    "LIMIT ?", len(pre) + 1, owner, pre + "%", n(3)):
                if comment and len(comment) > 8:
                    await em.analyze_deletion_comment(owner, title, comment, cat or "show")
    await fam("delcomment", delcomment)

    async def recfeedback():
        from src.services import episodic_memory as em
        spare = [list(f) for f in FEEDBACK]
        for pid, td in rows("SELECT id, trigger_data FROM proactive_messages WHERE user_id=? AND "
                            "trigger_type='recommendation_followup' ORDER BY id DESC LIMIT ?", owner, n(6)):
            d = json.loads(td or "{}")
            real = [r[0] for r in rows("SELECT content FROM conversation_messages WHERE thread_id=? "
                                       "AND role='user' ORDER BY id", f"proactive_message:{pid}")]
            said = real or (spare.pop(0) if spare else None)
            if d.get("title") and said:
                await em.analyze_recommendation_feedback(owner, d["title"], d.get("category"), said)
    await fam("recfeedback", recfeedback)

    async def verify():
        from src.services import verification_session as vs
        vs._asked_recently = lambda *a, **kw: False      # copy only: ask several in a row
        _write(db, "DELETE FROM episodic_memories WHERE user_id=? AND "
                   "memory_type='verification_asked'", owner)
        for _ in range(n(4)):
            await vs._start_verification_session(owner)
        for pid, td in rows("SELECT id, trigger_data FROM proactive_messages WHERE user_id=? AND "
                            "trigger_type='verification' ORDER BY id DESC", owner):
            for (said,) in rows("SELECT content FROM conversation_messages WHERE thread_id=? AND "
                                "role='user' ORDER BY id LIMIT 1", f"proactive_message:{pid}"):
                await vs.process_verification_response(owner, said, json.loads(td or "{}"))
    await fam("verify", verify)

    async def lyrics():
        from src.services import lyrics as ly
        ldb = data / "cache" / "lyrics.db"          # the copy's, never the default path
        if not ldb.exists():
            print("  no lyrics.db in the copy", flush=True)
            return
        _write(ldb, "DELETE FROM artist_profiles")

        async def no_repolish(*a, **kw):
            return None
        await ly.run_lyrics_profiles(db_path=ldb, budget=n(5), repolish=no_repolish)
    await fam("lyrics", lyrics)
    return evidence


def check_ollama() -> None:
    """Which endpoint answers and which production models it has."""
    import httpx
    from src.config import settings
    url = settings.effective_ollama
    try:
        tags = {m["name"] for m in httpx.get(f"{url}/api/tags", timeout=10).json().get("models", [])}
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"Ollama at {url} does not answer ({type(e).__name__}); "
                         "start it, pass --ollama, or freeze with --dry")
    for role in ("CURATOR_MODEL", "SUMMARIZER_MODEL"):
        m = getattr(settings, role, "") or ""
        have = m in tags or f"{m}:latest" in tags
        print(f"{role} {m}: {'found' if have else 'NOT on this Ollama - its calls will fail'}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True, help="the copy to run on")
    ap.add_argument("--copy-from", default="", help="only copy this data directory to --data, then stop")
    ap.add_argument("--only", default=",".join(FAMILIES))
    ap.add_argument("--profile", default="large", help="LLM_PROFILE (the evidence budget)")
    ap.add_argument("--ollama", default="", help="Ollama URL (default: this install's)")
    ap.add_argument("--scale", type=float, default=1.0, help="more or fewer examples per family")
    ap.add_argument("--judge-max", type=int, default=0, help="cap the hard titles (0 = all)")
    ap.add_argument("--profiles", default="large,small", help="evidence snapshots to write")
    ap.add_argument("--voices", default="friendly,neutral,elite",
                    help="chat cases under these voices; 'as-set' keeps each user's own")
    ap.add_argument("--dry", action="store_true", help="record without asking a model")
    ap.add_argument("--_snapshot", default="", help=argparse.SUPPRESS)
    ap.add_argument("--_pool", default="", help=argparse.SUPPRESS)
    ap.add_argument("--_user", type=int, default=0, help=argparse.SUPPRESS)
    a = ap.parse_args()
    data = Path(a.data).resolve()
    if a._snapshot:
        check_data(data)
        setup(data, a._snapshot, a.ollama)
        from tests.benchmarks.hwbench import snapshot_items as si
        pool = [tuple(x) for x in json.loads(Path(a._pool).read_text(encoding="utf-8"))]
        print(json.dumps(asyncio.run(si._snapshot(a._snapshot, pool, a._user)), ensure_ascii=False))
        return
    if a.copy_from:
        for w in copy_data(Path(a.copy_from), data):
            print("WARNING:", w)
        print(f"copied to {data}; freeze with --data {data}")
        return
    families = [f for f in a.only.split(",") if f]
    unknown = set(families) - set(FAMILIES)
    if unknown:
        raise SystemExit(f"unknown families: {sorted(unknown)}; known: {', '.join(FAMILIES)}")
    check_data(data)
    setup(data, a.profile, a.ollama)
    State.sites = set(prompt_sites())
    if not a.dry:
        check_ollama()
    patch_http(a.dry)
    voices = [] if a.voices == "as-set" else [v for v in a.voices.split(",") if v]
    evidence = asyncio.run(run(families, data, a.profile, a.scale, a.judge_max,
                               [p for p in a.profiles.split(",") if p], voices))
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "frozen.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"calls": []}
    calls = [c for c in old["calls"] if c["family"] not in families] + State.calls
    path.write_text(json.dumps({"made": datetime.now().isoformat(timespec="seconds"),
                                "profile": a.profile, "dry": a.dry, "models": production_models(),
                                "calls": calls},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    cov = coverage(calls, sorted(State.sites))
    (OUT / "coverage.md").write_text(coverage_md(cov, calls, evidence), encoding="utf-8")
    print("frozen:", dict(Counter(c["family"] for c in calls)), "->", path)
    print("prompt sites without an example:", ", ".join(cov["missing"]) or "none")


if __name__ == "__main__":
    main()
