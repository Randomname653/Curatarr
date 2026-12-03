"""Wrap-Up phase 4: what the story's slides put next to a number, and the
all-media story sliced for one medium. Every title invented.

* facts ``extras``: how many titles / series / films / artists / songs /
  albums the period held ("#1 of 48"), the year the number one was first
  played, the first play at all, the top album - kept out of facts_hash;
* milestones: different songs heard (Apple's 1,000 / 2,500 songs);
* slice_story: the all-media story's slides of one medium, no new writing;
* the story: rank line, top five, top album, month by month with phases.

    python tests/test_wrapup_extras.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import milestones  # noqa: E402
from src.services.wrapup_facts import build_wrapup_facts, facts_hash, top_by_type  # noqa: E402
from src.services.wrapup_story import slice_story  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
H = 3_600_000

with conn.get_db_session() as db:
    u = User(plex_user_id="ex-1", plex_username="Viewer", timezone="Europe/Berlin")
    db.add(u)
    db.commit()
    UID = u.id

    def play(at, **kw):
        db.add(WatchHistoryEntry(**{"user_id": UID, "plex_user_id": "ex-1", "plex_item_id": "1",
                                    "completed": True, "viewed_at": at, **kw}))
    play(datetime(2023, 5, 1, 20), title="Pilot", series_title="Starfall Archive", media_type="anime",
         season=1, episode=1, duration_ms=H, view_offset_ms=H)
    base = datetime(2026, 3, 2, 20)
    for k in range(12):
        play(base + timedelta(days=k), title=f"Episode {k + 2}", series_title="Starfall Archive",
             media_type="anime", season=1, episode=k + 2, duration_ms=H, view_offset_ms=H)
    for k in range(3):
        play(base + timedelta(days=20 + k), title=f"Part {k + 1}", series_title="Harbour Lights",
             media_type="show", season=1, episode=k + 1, duration_ms=H, view_offset_ms=H)
    play(base + timedelta(days=30), title="The Lantern Room", media_type="movie", duration_ms=2 * H, view_offset_ms=2 * H)
    songs = [("Glass Harbour", "The Tidewater Band", "Low Tide"), ("Salt Lines", "The Tidewater Band", "Low Tide"),
             ("Low Lanterns", "Mira Vale", "Small Hours")]
    for k in range(9):
        title, artist, album = songs[k % 3]
        play(base + timedelta(days=40, minutes=5 * k), title=title, series_title=artist, album=album,
             media_type="music", duration_ms=H // 15, view_offset_ms=H // 15)
    db.commit()

NOW = datetime(2026, 12, 2, 9)
f = build_wrapup_facts(UID, "all", "year:2026", now=NOW)
ex = f.get("extras") or {}
check("the period's counts: titles, series, films, artists, songs, albums",
      ex.get("counts") == {"titles": 5, "series": 2, "films": 1, "artists": 2, "tracks": 3, "albums": 2},
      ex.get("counts"))
check("the number one was first played years before this one (Apple's \"fan since\")",
      ex.get("since") == {"title": "Starfall Archive", "year": 2023}, ex.get("since"))
check("...and so was the member's first play at all", ex.get("member_since") == 2023)
check("the top album: the most hours, its artist, three plays at least",
      (ex.get("top_album") or {}).get("album") == "Low Tide" and ex["top_album"]["artist"] == "The Tidewater Band"
      and ex["top_album"]["plays"] == 6, ex.get("top_album"))
check("the extras are presentation: a story written before them is not out of date",
      facts_hash({**f, "extras": {"counts": {"titles": 999}}}) == f["facts_hash"])
anime = build_wrapup_facts(UID, "anime", "year:2026", now=NOW).get("extras") or {}
tops = top_by_type(UID, "all", "year:2026", now=NOW)
check("each medium's own top: the anime, the series, the film and the artists, most played first",
      [x["title"] for x in tops.get("anime", [])] == ["Starfall Archive"]
      and [x["title"] for x in tops.get("show", [])] == ["Harbour Lights"]
      and [x["title"] for x in tops.get("movie", [])] == ["The Lantern Room"]
      and tops.get("music") and all(x["media_type"] == "music" for x in tops["music"]), tops)
check("...one medium's story has only its own", set(top_by_type(UID, "anime", "year:2026", now=NOW)) == {"anime"})
check("one medium counts only its own", anime.get("counts") == {"titles": 1, "series": 1}, anime.get("counts"))

# ── milestones: songs ───────────────────────────────────────────────────────
with conn.get_db_session() as db:
    for k in range(101):
        play(datetime(2026, 6, 1) + timedelta(minutes=k), title=f"Song {k}", series_title="Mira Vale",
             media_type="music", duration_ms=H // 20, view_offset_ms=H // 20)
        play(datetime(2026, 6, 2) + timedelta(minutes=k), title=f"Song {k}", series_title="Mira Vale",
             media_type="music", duration_ms=H // 20, view_offset_ms=H // 20)       # heard again: one song
    db.commit()
ms = [m for m in milestones.compute(UID, now=NOW) if m["kind"] == "tracks"]
check("100 different songs heard is a milestone; hearing one again is not another song",
      [m["value"] for m in ms] == [100] and ms[0]["reached_at"].date() == datetime(2026, 6, 1).date(), ms)
check("...phrased in English for the curator", milestones.phrase(ms[0]) == "100 different songs heard")

# ── one medium out of the all-media story ───────────────────────────────────
story = {"version": 2, "archetype_title": "The Night Owl", "roast_and_toast": {"roast": "r", "toast": "t"},
         "refs": {"T1": {"title": "Starfall Archive", "media_type": "anime"},
                  "T2": {"title": "Glass Harbour", "media_type": "music"},
                  "U1": {"title": "Gull Point", "media_type": "anime"}},
         "slides": [{"id": "I1", "item_refs": ["T1"], "text": "anime"},
                    {"id": "I2", "item_refs": ["T2"], "text": "music"},
                    {"id": "I3", "item_refs": [], "text": "everything"},
                    {"id": "I4", "item_refs": ["T1", "T2"], "text": "both"}],
         "look_ahead_hook": {"challenge": "next", "item_ref": "U1"}}
sl = slice_story(story, "anime")
check("the anime story: the curator's anime slides, the anime pick to end on, no archetype or roast",
      [s["id"] for s in sl["slides"]] == ["I1", "I4"] and sl["look_ahead_hook"]["item_ref"] == "U1"
      and "archetype_title" not in sl and "roast_and_toast" not in sl and sl["sliced_from"] == "all", sl)
check("...the music story keeps its slides, but not an anime pick",
      [s["id"] for s in slice_story(story, "music")["slides"]] == ["I2", "I4"]
      and slice_story(story, "music")["look_ahead_hook"] is None)
check("no slide of that medium, or no story: nothing borrowed",
      slice_story(story, "movie") is None and slice_story(None, "anime") is None
      and slice_story(story, "all") is None and slice_story({**story, "version": 1}, "anime") is None)

# ── the slides ──────────────────────────────────────────────────────────────
node = shutil.which("node")
if node:
    js = (ROOT / "frontend/js/wrapup_story.js").read_text(encoding="utf-8")
    body = re.sub(r"^import .*$", "", js, flags=re.M).replace("export function", "function")
    data = {"facts": {
        "period": {"key": "year:2026", "label": "2026 in review", "start": "2026-01-01T00:00:00", "end": "2026-12-02T00:00:00", "closed": False},
        "tempo": {"hours": 40, "plays": 60, "active_days": 30, "by_type": {"anime": 20, "show": 3, "music": 1}},
        "top": [{"title": "Starfall Archive", "media_type": "anime", "hours": 12}, {"title": "Harbour Lights", "media_type": "show", "hours": 3},
                {"title": "The Lantern Room", "media_type": "movie", "hours": 2}],
        "extras": {"top_by_type": {
                       "anime": [{"title": "Starfall Archive", "media_type": "anime", "hours": 12, "overall": 1},
                                 {"title": "Paper Moon Club", "media_type": "anime", "hours": 5, "overall": 2},
                                 {"title": "Glass Garden", "media_type": "anime", "hours": 3, "overall": 4}],
                       "show": [{"title": "Harbour Lights", "media_type": "show", "hours": 3, "overall": 3}],
                       "music": [{"title": "The Tidewater Band", "media_type": "music", "hours": 1, "overall": 9}]},
                   "counts": {"titles": 5, "series": 48, "albums": 2}, "since": {"title": "Starfall Archive", "year": 2023},
                   "member_since": 2023, "top_album": {"album": "Low Tide", "artist": "The Tidewater Band", "plays": 6, "hours": 0.4}},
        "of_the_month": [{"month": "2026-03", "year": 2026, "title": "Starfall Archive"},
                         {"month": "2026-04", "year": 2026, "title": "Harbour Lights"},
                         {"month": "2026-05", "year": 2026, "title": "Low Tide"}],
        "nanogenres": {"by_month": {"2026-03": {"Dark Fantasy": 9, "Cozy Mystery": 1}, "2026-04": {"Dark Fantasy": 1, "Cozy Mystery": 1, "Space Opera": 1}}},
    }, "story": None, "insights": []}
    script = i18n_js() + r"""
const window = {matchMedia: () => ({matches: true})}; const document = {};
const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const act = (n, ...a) => `data-action="${n}"`; const _posterImg = u => `<img src="${u}">`;
const countTo = () => {}; const haptic = () => {}; const loc = () => 'en-US'; const proxyImg = u => u; const hydrateStyles = () => {};
""" + body + ("\nconst s = build(%s);\nconsole.log(JSON.stringify(s.filter(x => x.cls === 'medium' || x.cls === 'top5')"
              ".map(x => [x.cls, x.title || null, x.spot || null, x.dwell || null, x.spotRows || null])));"
              "\nconsole.log(JSON.stringify(s.map(x => [x.cls, x.html])));\n") % json.dumps(data)
    r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    slides = dict(json.loads(r.stdout.strip().splitlines()[-1])) if r.returncode == 0 else {}
    if r.returncode:
        print(r.stderr[:800])
    spots = json.loads(r.stdout.strip().splitlines()[-2]) if r.returncode == 0 else []
    medium_html = "".join(h for c, h in slides_list if c == "medium") if (slides_list := json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else []) else ""
    check("the top five is walked row by row; a medium's slide walks only the titles the story has not "
          "shown yet, on their own rows; a medium of one new title has no walk",
          spots == [["top5", None, ["Starfall Archive", "Harbour Lights", "The Lantern Room"], 9000 + 2 * 4500 + 1500, None],
                    ["medium", "Paper Moon Club", ["Paper Moon Club", "Glass Garden"], 9000 + 4500 + 1500, [1, 2]],
                    ["medium", "The Tidewater Band", None, None, [0]]], spots)
    check("...a medium whose titles were all on the top five has no slide (the series)",
          "Your number one series" not in medium_html)
    check("the number one anime's slide still names it and lists the rest",
          "Starfall Archive" in medium_html and 'data-spot="1"' in medium_html and "Paper Moon Club" in medium_html,
          medium_html[:300])
    check("...with its share of the medium's time; a place among all media only below the first",
          "60% of your anime time" in medium_html and "#1 across" not in medium_html
          and "100% of your music time · #9 across all media" in medium_html, medium_html)
    check("the number one says how many it beat and since when",
          "#1 of 48 · First played in 2023" in slides.get("reveal", ""), slides.get("reveal", "")[-200:])
    check("a year's opening says when the member's story began", "Your story here began in 2023." in slides.get("open", ""))
    check("the top album: its name, its artist, its plays, out of how many albums",
          all(x in slides.get("album", "") for x in ("Low Tide", "The Tidewater Band", "Out of 2 albums")))
    mo = slides.get("months", "")
    check("month by month: each month's title, and a phase where one nanogenre held the month",
          mo.count("<li>") == 3 and "Dark Fantasy phase" in mo and "Cozy Mystery phase" not in mo
          and mo.index("Mar") < mo.index("Apr") < mo.index("May"), mo[:400])
else:
    print("  (node not installed - slides skipped)")

check.done()
