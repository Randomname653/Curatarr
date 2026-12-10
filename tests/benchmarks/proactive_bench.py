"""Proactive bench: the curator's old messages against the new rules, blind.

For each recent message of the pattern types (new genre, genre absence,
low completion, night owl, history, genre rut, attention), the bench goes
back to the moment it was written, from a COPY of the database (opened
read-only, immutable): the history as the new loader reads it, the subjects
asked before. The new detector runs on that; when it fires, the curator
writes the new message with the new prompt and facts. The old message is
the one that really went out.

Everything it reads and writes is private (the owner's history): the copy
stays where it is, the output goes to tests/benchmarks/proactive_data/
(gitignored with the rest of this folder).

    python tests/benchmarks/proactive_bench.py run --db <copy.db>
           [--user 1] [--per-type 3] [--model curatarr-curator:latest]
           [--ollama http://localhost:11434] [--tz Area/City] [--seed 7] [--dry]
    python tests/benchmarks/proactive_bench.py reveal <run.json> "1A 2B 3= ..."

``run`` writes proactive_data/<stamp>.json (cases and the A/B key) and
<stamp>.md (the sheet: pairs in random order, then the old messages the
new rules would not have sent). The owner picks per pair: A, B or = ; and
for each unsent one whether it is missed. ``reveal`` maps the picks back.

Load: one curator call per fired case (8k window, num_gpu 99 like
curator_options). Run with the GPU otherwise idle.
"""
import argparse
import json
import os
import random
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import httpx  # noqa: E402

from src.services import curator_voice as cv  # noqa: E402
from src.services import play_digest  # noqa: E402
from src.services import proactive_messages as pm  # noqa: E402
from src.services.llm_utils import strip_think_tags  # noqa: E402

OUT = Path(__file__).resolve().parent / "proactive_data"
TYPES = ("new_genre", "genre_absence", "low_completion", "night_owl", "history_deep_dive",
         "genre_rut", "attention_deficit")
_COLS = ", ".join(pm._ROW_FIELDS)


def _ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro&immutable=1", uri=True)


def _ts(v) -> datetime:
    return datetime.fromisoformat(str(v).replace("T", " ")[:26])


def _entries(db, uid: int, now: datetime) -> list[dict]:
    """The history as the new loader reads it, as of ``now``."""
    since = now - timedelta(days=pm._HISTORY_DAYS)
    recent = db.execute(f"select {_COLS} from watch_history where user_id=? and viewed_at>=? and viewed_at<? "
                        f"order by viewed_at desc limit ?", (uid, str(since), str(now), pm._HISTORY_ROWS)).fetchall()
    older = db.execute(f"select {_COLS} from watch_history where user_id=? and viewed_at<? "
                       f"and media_type in ('movie','show','anime') order by viewed_at desc limit ?",
                       (uid, str(since), pm._OLDER_VIDEO_ROWS)).fetchall()
    rows = []
    for r in list(recent) + list(older):
        r = list(r)
        r[3] = _ts(r[3])
        rows.append(tuple(r))
    return pm._to_dicts(rows)


def _asked(db, uid: int, now: datetime) -> dict:
    rows = db.execute("select trigger_type, trigger_data, created_at, id from proactive_messages "
                      "where user_id=? and created_at<? order by created_at desc limit 400",
                      (uid, str(now))).fetchall()
    return pm.asked_index([(t, d, _ts(c), i) for t, d, c, i in rows])


def _detect(ttype, entries, now, asked, zone, rng, digest):
    fn = getattr(pm, f"detect_{ttype}")
    if ttype == "night_owl":
        return fn(entries, now, asked, zone)
    if ttype == "history_deep_dive":
        return fn(entries, now, asked, rng, digest)
    if ttype in ("genre_absence", "new_genre"):
        return fn(entries, now, asked, digest)
    return fn(entries, now, asked)


def _voice(db, uid: int) -> str:
    row = db.execute("select value from app_state where key=?", (cv._KEY.format(uid),)).fetchone()
    if row and cv.normalize(row[0]):
        return cv.normalize(row[0])
    admin = db.execute("select is_admin from users where id=?", (uid,)).fetchone()
    return cv.default_voice(bool(admin and admin[0]))


def _generate(args, system: str, prompt: str) -> str:
    r = httpx.post(f"{args.ollama}/api/chat", timeout=300, json={
        # think off, as the app's curator_options sends it: with thinking on the
        # model spent all 800 tokens reasoning and 5 of 9 replies came back empty
        "model": args.model, "stream": False, "keep_alive": "10m", "think": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "options": {"temperature": 0.85, "num_predict": 800, "num_ctx": 8192, "num_gpu": 99}})
    r.raise_for_status()
    return strip_think_tags(r.json().get("message", {}).get("content", "").strip())


def run(args):
    db = _ro(args.db)
    rng = random.Random(args.seed)
    zone = ZoneInfo(args.tz) if args.tz else datetime.now().astimezone().tzinfo
    voice = _voice(db, args.user)
    taste = (db.execute("select summary_text from taste_vectors where user_id=?", (args.user,)).fetchone()
             or [""])[0] or ""
    system = pm._build_system_prompt("Respond in English.", voice)
    picked = []
    for t in TYPES:
        picked += db.execute("select id, trigger_type, trigger_data, message, created_at from proactive_messages "
                             "where user_id=? and trigger_type=? order by created_at desc limit ?",
                             (args.user, t, args.per_type)).fetchall()
    cases, unsent = [], []

    def execute(sql, params):
        return db.execute(sql, params).fetchall()
    for mid, ttype, tdata, old_msg, created in picked:
        now = _ts(created)
        entries = _entries(db, args.user, now)
        digest = play_digest.build(execute, args.user, now)
        trig = _detect(ttype, entries, now, _asked(db, args.user, now), zone, rng, digest)
        if not trig:
            unsent.append({"id": mid, "type": ttype, "when": str(now)[:16], "old": old_msg})
            print(f"  #{mid} {ttype}: the new rules would not send it")
            continue
        target = pm.long_view_target(trig)
        line = target and play_digest.subject_line(execute, args.user, target[0], target[1], now)
        if line:
            trig.setdefault("facts", []).append(f"long view of {target[1]}: {line}")
        trig["register"] = pm._pick_register(None, rng=rng, allowed=cv.REGISTERS[voice])
        prompt = pm._compose_prompt(trig, taste)
        new_msg = "(dry run)" if args.dry else _generate(args, system, prompt)
        old_first = rng.random() < 0.5
        cases.append({"id": mid, "type": ttype, "when": str(now)[:16], "old": old_msg, "new": new_msg,
                      "old_register": json.loads(tdata or "{}").get("register"),
                      "new_register": trig["register"], "facts": trig.get("facts") or [],
                      "a": "old" if old_first else "new"})
        print(f"  #{mid} {ttype}: new message written ({trig['register']})")
    rng.shuffle(cases)
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
    (OUT / f"{stamp}.json").write_text(json.dumps({"voice": voice, "model": args.model, "cases": cases,
                                                   "unsent": unsent}, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    lines = [f"# Curator messages, blind ({stamp})", "",
             "Per pair: which would you rather get? A, B or = (both as good / both bad).", ""]
    for n, c in enumerate(cases, 1):
        a, b = (c["old"], c["new"]) if c["a"] == "old" else (c["new"], c["old"])
        lines += [f"## {n}. {c['type'].replace('_', ' ')} ({c['when'][:10]})", "", f"**A:** {a}", "",
                  f"**B:** {b}", ""]
    if unsent:
        lines += ["---", "", "## Not sent under the new rules", "",
                  "These went out before; the new rules would stay quiet. Missed? yes / no", ""]
        for n, u in enumerate(unsent, 1):
            lines += [f"**U{n}.** {u['type'].replace('_', ' ')} ({u['when'][:10]}): {u['old']}", ""]
    (OUT / f"{stamp}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"{len(cases)} pairs, {len(unsent)} unsent -> {OUT / (stamp + '.md')}")


def reveal(args):
    data = json.loads(Path(args.run).read_text(encoding="utf-8"))
    picks = {}
    for tok in args.picks.split():
        n, choice = tok[:-1], tok[-1].upper()
        picks[int(n)] = choice
    score = {"old": 0, "new": 0, "=": 0}
    for n, c in enumerate(data["cases"], 1):
        p = picks.get(n)
        if not p:
            continue
        side = "=" if p == "=" else (c["a"] if p == "A" else ("new" if c["a"] == "old" else "old"))
        score[side] += 1
        print(f"{n:>2}. {c['type']:<18} picked {side:<3}  (old {c['old_register']}, new {c['new_register']})")
    print(score)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run")
    r.add_argument("--db", required=True)
    r.add_argument("--user", type=int, default=1)
    r.add_argument("--per-type", type=int, default=3)
    r.add_argument("--model", default="curatarr-curator:latest")
    r.add_argument("--ollama", default="http://localhost:11434")
    r.add_argument("--tz", default="")
    r.add_argument("--seed", type=int, default=7)
    r.add_argument("--dry", action="store_true", help="detect only, no model calls")
    v = sp.add_parser("reveal")
    v.add_argument("run")
    v.add_argument("picks")
    a = ap.parse_args()
    run(a) if a.cmd == "run" else reveal(a)
