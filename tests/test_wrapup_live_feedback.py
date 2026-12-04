"""What the first evening with the new Wrap-Up showed (owner, 2026-12-04).

* "your years" of a member east of UTC is this year's, not the year before;
* "numbers moved" over a story: a closed period's strictly, a running one's
  only after the week the nightly pass keeps a story;
* "yours alone" needs a title the community is lukewarm on;
* a song has several places to be taken up at, and the story goes through
  them; something watched never gets a pop song laid under it;
  (a cover without colour and its accent: test_wrapup_story_mode).

Every title and name invented.

    python tests/test_wrapup_live_feedback.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.routers import wrapup as rw  # noqa: E402
from src.services import wrapup_sections as sec  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402
from src.services.wrapup_facts import build_wrapup_facts  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
H = 3_600_000

# ── the year the key names ──────────────────────────────────────────────────
with conn.get_db_session() as db:
    u = User(plex_user_id="lf-1", plex_username="Eastward", timezone="Europe/Berlin")
    db.add(u)
    db.commit()
    uid = u.id
    n = 0
    for year, title, hours in ((2024, "Harbour Lights", 30), (2025, "Harbour Lights", 20), (2025, "Starfall Archive", 40),
                               (2026, "Starfall Archive", 25), (2026, "Harbour Lights", 10)):
        for k in range(hours):
            n += 1
            db.add(WatchHistoryEntry(user_id=uid, plex_user_id="lf-1", plex_item_id=f"e{n}", title=f"Episode {k}",
                                     series_title=title, media_type="show", completed=True, duration_ms=H,
                                     viewed_at=datetime(year, 3, 1, 12) + timedelta(days=k)))
    # half past midnight on New Year's Day in Berlin: 23:30 on 31 December in UTC
    db.add(WatchHistoryEntry(user_id=uid, plex_user_id="lf-1", plex_item_id="ny", title="Episode NY",
                             series_title="Starfall Archive", media_type="show", completed=True, duration_ms=H,
                             viewed_at=datetime(2025, 12, 31, 23, 30)))
    db.commit()

facts = build_wrapup_facts(uid, "all", "year:2026", datetime(2026, 12, 4, 12))
rows = (facts.get("extras", {}).get("years") or {}).get("by_year") or []
check("a member east of UTC: 'your years' ends with the year of the wrap-up, with its own number one",
      [r["year"] for r in rows] == [2024, 2025, 2026] and rows[-1]["top"]["title"] == "Starfall Archive"
      and rows[-1]["hours"] == 36.0 and rows[-2]["hours"] == 60.0, rows)
check("...and the hour after their midnight is this year's, in the years and in the months",
      facts["tempo"]["hours"] == 36.0
      and "2025-12" not in ((facts.get("nanogenres") or {}).get("by_month") or {}), facts["tempo"]["hours"])
check("stored facts that carry the year before are given their own year again",
      rw._years_off({"extras": {"years": {"by_year": [{"year": 2025}]}}}, "year:2026")
      and rw._years_off({"extras": {}}, "year:2026")
      and not rw._years_off({"extras": {"years": {"by_year": [{"year": 2026}]}}}, "year:2026")
      and not rw._years_off({"extras": {"years": {}}}, "year:2026"))

# ── "numbers moved" ─────────────────────────────────────────────────────────
NOW = datetime(2026, 12, 4, 12)
running, closed = SimpleNamespace(closed=False), SimpleNamespace(closed=True)
row = lambda at, h="a": {"story": {"slides": []}, "story_hash": h, "story_at": at.isoformat()}  # noqa: E731
check("a running period: a story written a minute ago does not say 'numbers moved'",
      not rw.story_moved(running, row(NOW - timedelta(minutes=1)), {"facts_hash": "b"}, NOW))
check("...nor one of six days; after the week it does",
      not rw.story_moved(running, row(NOW - timedelta(days=6)), {"facts_hash": "b"}, NOW)
      and rw.story_moved(running, row(NOW - timedelta(days=8)), {"facts_hash": "b"}, NOW))
check("a closed period's story is for exactly its numbers",
      rw.story_moved(closed, row(NOW - timedelta(minutes=1)), {"facts_hash": "b"}, NOW)
      and not rw.story_moved(closed, row(NOW - timedelta(days=90)), {"facts_hash": "a"}, NOW))
check("no story: nothing moved", not rw.story_moved(running, {"story": None}, {"facts_hash": "b"}, NOW)
      and not rw.story_moved(running, None, {"facts_hash": "b"}, NOW))

# ── yours alone ─────────────────────────────────────────────────────────────
with conn.get_db_session() as db:
    titles = [{"title": f"T{i}", "media_type": "movie", "hours": h} for i, h in enumerate([9, 8, 7, 3, 2, 1, 0.5, 0.4])]
    loved = {f"T{i}": {"rating": r, "votes": 5000} for i, r in enumerate([8.2, 8.4, 9.0, 9.1, 9.2, 9.3, 8.9, 9.4])}
    c = sec.consensus(db, uid, titles, loved)
    check("well-loved titles under the median of what was played are not 'yours alone'",
          c["yours_alone"] == [] and (c["duel"] is None or c["duel"]["kind"] == "theirs"), c.get("yours_alone"))
    cool = {**loved, "T0": {"rating": 6.2, "votes": 5000}}
    c = sec.consensus(db, uid, titles, cool)
    check("...one the community is lukewarm on is", c["yours_alone"] == ["T0"] and c["duel"]["kind"] == "yours")

# ── several places to take a song up at ─────────────────────────────────────
levels = [-30.0] * 240
for a, v in ((40, -6.0), (120, -8.0), (200, -10.0)):
    for i in range(a, a + 20):
        levels[i] = v
starts = ws.loudest_starts(levels, 240.0)
check("a song's places: the loudest first, each apart from the others, none in its last seconds",
      starts[0] == ws.loudest_start(levels, 240.0) == 40.0 and len(starts) == 3
      and all(abs(a - b) >= ws.STARTS_APART_S for i, a in enumerate(starts) for b in starts[i + 1:])
      and all(s <= 240.0 - ws.MIN_TAIL_S for s in starts), starts)
check("a short song or one without a curve has one place",
      ws.loudest_starts([], 200.0) == [0.0] and ws.loudest_starts([-5.0] * 10, 15.0) == [0.0])
pub = ws.public(1, {"hero": {"kind": "track", "key": "71", "start": 40.0, "starts": [40.0, 120.0], "label": "Song"},
                    "titles": {"Harbour Lights": {"kind": "theme", "key": "81", "start": 0.0, "label": "Harbour Lights"}}},
                now=1_800_000_000) if ws._secret else None
check("the browser's plan carries them, and none for a theme",
      pub["hero"]["starts"] == [40.0, 120.0] and "starts" not in pub["titles"]["Harbour Lights"], pub)

# ── the browser: what plays under what ──────────────────────────────────────
node = shutil.which("node")
if node:
    js = (ROOT / "frontend/js/wrapup_sound.js").read_text(encoding="utf-8")
    body = re.sub(r"^import .*$", "", js, flags=re.M).replace("export function", "function")
    script = "const localStorage = {getItem: () => null};\n" + body + """
const plan = {hero: {url: 'H'}, music_titles: {'Mira Vale': {url: 'POP', kind: 'track'}},
              titles: {'Mira Vale': {url: 'POP', kind: 'track'}, 'Starfall Archive': {url: 'THEME', kind: 'theme'}},
              openings: {'Tidewater': {url: 'OP', kind: 'opening'}}};
const u = e => (e ? e.url : null);
const walk = {cls: 'medium', mt: 'anime', spot: ['Starfall Archive', 'Tidewater', 'Lantern Room']};
console.log(JSON.stringify([
  u(musicFor({...walk, title: 'Starfall Archive'}, 5, plan, {url: 'POP'})),
  u(musicFor({...walk, title: 'Tidewater'}, 5, plan, {url: 'THEME'})),
  u(musicFor({...walk, title: 'Lantern Room'}, 5, plan, {url: 'OP'})),
  u(musicFor({...walk, title: 'Lantern Room'}, 5, plan, {url: 'THEME'})),
  u(musicFor({cls: 'beat', mt: 'show', title: 'Lantern Room'}, 5, plan, {url: 'POP'})),
  u(musicFor({cls: 'beat', mt: 'show', title: 'Lantern Room'}, 5, plan, null)),
  u(musicFor({cls: 'rhythm'}, 5, plan, {url: 'THEME'})),
  [0, 1, 2, 3].map(k => startOf({start: 40, starts: [40, 120, 200]}, k)),
  startOf({start: 12}, 4), startOf({}, 1)]));
"""
    r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    check("an anime's list: its theme, the next one's opening, then a theme of the list - never a pop song; "
          "a series without anything keeps what plays; a song comes back at its next place",
          r.returncode == 0 and r.stdout.strip().splitlines()[-1]
          == '["THEME","OP","THEME",null,null,"H","POP",[40,120,200,40],12,0]',
          (r.stdout[-300:], r.stderr[-300:]))

check.done()
