"""Netflix viewing history for household members
(services/netflix_import + services/netflix_match).

A Netflix play counts like a Plex play: the same watch_history row with
source="netflix", its title matched onto the library, its episodes counted
even without a number, its real watched time in the hours, and no Plex
writer that rewrites or hides it.

    python tests/test_netflix_import.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import asyncio
import csv
import io
import json
import shutil
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from sqlalchemy.orm import sessionmaker  # noqa: E402

import src.database.connection as conn  # noqa: E402
from src.database.models import (ArrEnrichmentStatus as AES, Base, User,  # noqa: E402
                                 WatchHistoryEntry as W)
from src.services import netflix_import as ni, netflix_match as nm  # noqa: E402


# ── the title ───────────────────────────────────────────────────────────────
p = ni.parse_title
check("an episode: show, season, number, episode title",
      p("Series A: Season 1: Pilot Story (Episode 1)")
      == {"media_type": "show", "series_title": "Series A", "season": 1, "episode": 1, "title": "Pilot Story"})
check("German: Staffel and Folge", p("Duskwood: Staffel 2: Neuanfang (Folge 1)")["season"] == 2
      and p("Duskwood: Staffel 2: Neuanfang (Folge 1)")["episode"] == 1)
check("a limited series is season 1",
      p("Series B: Limited Series: First Move (Episode 1)")["season"] == 1)
check("a part / book names the season", p("Serie F: Teil 3: Wir sind zurück")["season"] == 3
      and p("Series C: The Last Tale: Book One: Sea")["series_title"] == "Series C: The Last Tale")
check("a film keeps its colon", p("Film A: The Sequel")
      == {"media_type": "movie", "series_title": None, "season": None, "episode": None,
          "title": "Film A: The Sequel"})
check("a custom season name: the show, no season, the number kept",
      p("Series D: Series D 2: Chapter One: SUBTITLE (Episode 1)")["series_title"] == "Series D"
      and p("Series D: Series D 2: Chapter One: SUBTITLE (Episode 1)")["season"] is None)
check("the Netflix id is stable and case-blind",
      ni.title_ref("Film J") == ni.title_ref(" film j ") and ni.title_ref("Film J").startswith("netflix:"))

# ── the dates of the simple export ──────────────────────────────────────────
check("German dates", ni.date_format(["25.10.26", "24.10.26"]) == "%d.%m.%y")
check("US dates, newest first", ni.date_format(["10/09/26", "10/08/26", "09/30/26"]) == "%m/%d/%y")
check("day-first slashes, newest first", ni.date_format(["09/10/26", "08/10/26", "30/09/26"]) == "%d/%m/%y")

# ── the full export ─────────────────────────────────────────────────────────
FULL = """Profile Name,Start Time,Duration,Attributes,Title,Supplemental Video Type,Device Type,Bookmark,Latest Bookmark,Country
Guest,2026-10-10 20:00:00,00:50:00,,Duskwood: Staffel 1: Auftakt (Folge 1),,Smart TV,00:50:00,00:50:00,DE (Germany)
Guest,2026-10-10 21:00:00,00:48:00,,Duskwood: Staffel 1: Mittelteil (Folge 2),,Smart TV,00:48:00,00:48:00,DE (Germany)
Guest,2026-10-10 22:00:00,00:47:00,,Duskwood: Staffel 1: Finale,,Smart TV,00:47:00,00:47:00,DE (Germany)
Guest,2026-10-09 19:00:00,00:01:30,,Film J,,Smart TV,00:01:30,Not latest view,DE (Germany)
Guest,2026-10-09 19:05:00,02:20:00,,Film J,,Smart TV,02:20:00,02:20:00,DE (Germany)
Guest,2026-10-09 18:00:00,00:02:10,,Duskwood: Staffel 1 (Trailer),TRAILER,Smart TV,00:02:10,00:02:10,DE (Germany)
Person MJ,2026-10-18 22:00:00,00:30:00,,Unknown Film,,iPhone,00:30:00,00:30:00,DE (Germany)
"""
r = ni.read_rows(FULL)
check("the full export: profiles, trailers and short starts left out",
      r["kind"] == ni.FULL and r["profiles"] == {"Guest": 4, "Person MJ": 1}
      and r["dropped"] == {"trailer or preview": 1, "under two minutes": 1})
inc = next(x for x in r["rows"] if x["title"] == "Film J")
check("a play is stamped when it ends, like Plex, with its watched time and device",
      inc["viewed_at"] == datetime(2026, 10, 9, 21, 25) and inc["watched_ms"] == 140 * 60_000
      and inc["device"] == "Smart TV" and not inc["date_only"])
check("watched through: past the estimate, or 90 % of a known runtime",
      ni.completed(inc) and not ni.completed({**inc, "bookmark_ms": 30 * 60_000})
      and ni.completed({**inc, "bookmark_ms": 95 * 60_000}, runtime_ms=100 * 60_000))

SIMPLE = '"Title","Date"\n"Duskwood: Staffel 1: Mittelteil","25.10.26"\n"Film J","24.10.26"\n'
r2 = ni.read_rows(SIMPLE, "NetflixViewingHistory-ab.csv")
check("the simple export: one profile named by its file, the day only",
      r2["kind"] == ni.SIMPLE and r2["profiles"] == {"NetflixViewingHistory-ab.csv": 2}
      and r2["rows"][0]["viewed_at"] == datetime(2026, 10, 25, 12) and r2["rows"][0]["date_only"]
      and ni.completed(r2["rows"][0]))

# ── the upload ──────────────────────────────────────────────────────────────
tmp = Path(tempfile.mkdtemp())
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("netflix-report/CONTENT_INTERACTION/ViewingActivity.csv", FULL)
    z.writestr("netflix-report/ACCOUNT/AccountDetails.csv", "Email\nsomeone\n")
res = ni.save_upload("netflix-report.zip", buf.getvalue(), tmp)
check("the zip: only ViewingActivity.csv is kept, the rest never read",
      len(res["saved"]) == 1 and res["saved"][0].startswith("ViewingActivity-") and not res["rejected"])
res = ni.save_upload("notes.csv", b"a,b\n1,2\n", tmp)
check("a CSV that is not a Netflix history is refused", res["saved"] == [] and len(res["rejected"]) == 1)
ni.save_upload("NetflixViewingHistory.csv", SIMPLE.encode(), tmp)
pend = ni.pending_files(tmp)
check("pending: each file with its kind and profiles",
      sorted(f["kind"] for f in pend) == ["full", "simple"]
      and next(f for f in pend if f["kind"] == "full")["profiles"] == {"Guest": 4, "Person MJ": 1})
stored = next(tmp / f["name"] for f in pend if f["kind"] == "full")
with stored.open(encoding="utf-8", newline="") as fh:
    kept = list(csv.DictReader(fh))
check("the full export is stored with only the columns the import reads (no country of each play)",
      set(kept[0]) == {"Profile Name", "Start Time", "Duration", "Title", "Supplemental Video Type",
                       "Device Type", "Bookmark"} and len(kept) == 7)
check("the stored copy reads exactly like the upload",
      ni.read_rows(stored.read_text(encoding="utf-8-sig")) == ni.read_rows(FULL))
odd = FULL.replace("Profile Name,", "profile name,", 1)
ni.save_upload("odd.csv", odd.encode(), tmp)
check("a header the import cannot read by name is stored as it came",
      any(f.read_text(encoding="utf-8") == odd for f in tmp.glob("ViewingActivity-*.csv")))
for f in tmp.glob("ViewingActivity-*.csv"):
    if f != stored:
        f.unlink()


# ── a damaged or crafted file ───────────────────────────────────────────────
# The admin uploads what a member hands over. One bad row must not hold the
# server up, and one bad file must not hide the list the others are removed from.
def upload_and_list(*rows, header="Title,Date"):
    """(saved, rejected, pending files) for one CSV; an exception in place of
    the part that raised."""
    folder = Path(tempfile.mkdtemp())
    try:
        res = ni.save_upload("history.csv", "\n".join((header, *rows, "")).encode(), folder)
        try:
            return res["saved"], res["rejected"], ni.pending_files(folder)
        except Exception as e:  # noqa: BLE001 - the outcome under test
            return res["saved"], res["rejected"], e
    except Exception as e:  # noqa: BLE001 - the outcome under test
        return e, None, None
    finally:
        shutil.rmtree(folder)


GOOD = '"Film J","1/2/24"'
FULL_HEAD = "Profile Name,Start Time,Duration,Title,Supplemental Video Type,Device Type,Bookmark"
FULL_GOOD = "Guest,2026-10-09 19:05:00,02:20:00,Film J,,Smart TV,02:20:00"
began = time.perf_counter()
_, _, listed = upload_and_list(f'"Film B{" " * 60_000}x","1/2/24"', GOOD)
took = time.perf_counter() - began
check(f"a very long title is read in no time ({took:.2f} s)", took < 1 and listed[0]["plays"] == 2)
for what, title in (("season", f"Series A: Season {'9' * 5000}: Pilot"),
                    ("episode", f"Series A: Pilot (Episode {'9' * 5000})"),
                    ("season the database cannot hold", f"Series A: Season {'9' * 30}: Pilot")):
    _, _, listed = upload_and_list(f'"{title}","1/2/24"', GOOD)
    seasons = ni.parse_title(title)["season"] if not isinstance(listed, Exception) else None
    check(f"an absurd number as the {what} leaves the list readable",
          not isinstance(listed, Exception) and listed[0]["plays"] == 2 and seasons is None)
for what, row in (("duration", f"Guest,2026-10-09 19:05:00,{'9' * 5000}:00:00,Film B,,Smart TV,"),
                  ("end past the last year", "Guest,9999-12-31 23:00:00,02:00:00,Film B,,Smart TV,")):
    _, _, listed = upload_and_list(row, FULL_GOOD, header=FULL_HEAD)
    check(f"a play with an absurd {what} is dropped, the rest is read",
          not isinstance(listed, Exception) and listed[0]["plays"] == 1 and sum(listed[0]["dropped"].values()) == 1)
for what, header, row in (("simple", "Title,Date", f'"{"y" * 140_000}","1/2/24"'),
                          ("full", FULL_HEAD, f"Guest,2026-10-09 19:05:00,02:20:00,{'y' * 140_000},,Smart TV,")):
    saved, rejected, listed = upload_and_list(row, header=header)
    check(f"a {what} export with a field no CSV reader takes is refused at the upload",
          saved == [] and len(rejected) == 1 and listed == [])
mac = Path(tempfile.mkdtemp())
ni.save_upload("mac.csv", SIMPLE.replace("\n", "\r").encode(), mac)
check("a simple export with old Mac line ends is still taken", ni.pending_files(mac)[0]["plays"] == 2)
shutil.rmtree(mac)

# ── the import, against the library ─────────────────────────────────────────
from _checks import memory_engine  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
S = sessionmaker(bind=engine)


@contextmanager
def fake_session():
    db = S()
    try:
        yield db
        db.commit()          # the contract of get_db_session: commit on a clean exit
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


conn.get_db_session = fake_session
db = S()
db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
db.add(User(id=2, plex_user_id="22", plex_username="guest"))
db.add(AES(service="radarr", arr_id=5, category="movie", title="Film J", tmdb_id=900101))
db.add(AES(service="sonarr", arr_id=9, category="show", title="Duskwood", tmdb_id=900103, tvdb_id=900104))
db.add(AES(service="sonarr", arr_id=10, category="show", title="Series F", tmdb_id=900105, tvdb_id=900106))
# the owner's Plex play of Film J: its key is the one a Netflix play takes
db.add(W(user_id=1, plex_user_id="1", plex_item_id="1234", title="Film J", media_type="movie",
         viewed_at=datetime(2026, 9, 1), completed=True))
db.commit()
db.close()

searched = []


async def fake_find(kind, name):
    searched.append(name)
    return {"Serie F": {"tmdb_id": 900105, "tvdb_id": 900106},
            "Unknown Film": {"tmdb_id": 999, "tvdb_id": None}}.get(name)


async def fake_episodes(arr_id):
    return [{"seasonNumber": 1, "episodeNumber": 3, "title": "Finale"}] if arr_id == 9 else []


async def fake_seasons(tmdb_id, season):
    # English and German names of Series F's first season; "Pilot" is both
    if tmdb_id == 900105 and season == 1:
        return [{"seasonNumber": 1, "episodeNumber": 1, "title": "Episode 1"},
                {"seasonNumber": 1, "episodeNumber": 2, "title": "Pilot"},
                {"seasonNumber": 1, "episodeNumber": 1, "title": "Folge 1"},
                {"seasonNumber": 1, "episodeNumber": 2, "title": "Pilot"}]
    return []


ni.save_upload("h.csv", ('"Title","Date"\n"Serie F: Teil 1: Folge 1","20.10.26"\n'
                         '"Serie F: Teil 1: Pilot","19.10.26"\n').encode(), tmp)
assign = {"Guest": 2}                  # the skipped profile and NetflixViewingHistory.csv stay on skip
pend_names = {f["name"]: f for f in ni.pending_files(tmp)}
h_name = next(n for n in pend_names if n.startswith("h-"))
assign[h_name] = 2
stats = asyncio.run(ni.run_import(assign,
                                  import_dir=tmp, find=fake_find, episodes=fake_episodes, seasons=fake_seasons))
db = S()
rows = {(r.series_title or r.title, r.season, r.episode): r for r in db.query(W).filter(W.source == "netflix")}
check("only the assigned profiles are imported (the skipped profile and the skipped file are not)",
      stats["plays"] == 6 and stats["imported"] == 6 and stats["not_assigned"] == 3
      and {r.user_id for r in rows.values()} == {2})
inc_row = rows[("Film J", None, None)]
check("a library film takes the key its Plex plays use, and its TMDB id",
      inc_row.plex_item_id == "1234" and inc_row.tmdb_id == 900101 and inc_row.media_type == "movie")
check("...with the watched time as its played time and the position as its offset",
      inc_row.listened_ms == 140 * 60_000 and inc_row.view_offset_ms == 140 * 60_000
      and inc_row.completed and inc_row.player == "Smart TV" and inc_row.source_ref == ni.title_ref("Film J"))
check("a library series: the library's title, the episode's own id",
      rows[("Duskwood", 1, 1)].plex_item_id == ni.title_ref("Duskwood: Staffel 1: Auftakt (Folge 1)")
      and rows[("Duskwood", 1, 1)].tmdb_id == 900103 and rows[("Duskwood", 1, 1)].media_type == "show")
check("an episode without a number gets it from Sonarr's list",
      ("Duskwood", 1, 3) in rows and rows[("Duskwood", 1, 3)].title == "Finale")
check("a German title found through TMDB lands on the library's English one",
      ("Series F", 1, 1) in rows and rows[("Series F", 1, 1)].date_only
      and "Serie F" in searched and "Duskwood" not in searched)
check("...numbered from TMDB's German list of the season, a name both lists share counted once",
      ("Series F", 1, 2) in rows)
check("files are moved out of pending once imported", ni.pending_files(tmp) == [])
db.close()

# re-import: nothing twice
for f in (tmp / "imported").rglob("*.csv"):
    shutil.copy(f, tmp / f.name)
stats2 = asyncio.run(ni.run_import({"Guest": 2, h_name: 2}, import_dir=tmp, find=fake_find, episodes=fake_episodes, seasons=fake_seasons))
check("importing the same files again adds nothing", stats2["imported"] == 0 and stats2["duplicates"] == 6)

# a dates-only file whose dates no format reads: said so, and kept for another try
bad = tmp / "bad.csv"
bad.write_text('"Title","Date"\n"Film Z","soon"\n"Film Y","later"\n', encoding="utf-8")
before = bad.read_text(encoding="utf-8")
stats3 = asyncio.run(ni.run_import({"bad.csv": 2}, import_dir=tmp, find=fake_find, episodes=fake_episodes, seasons=fake_seasons))
check("a file whose dates cannot be read is refused by name, not imported as zero plays",
      "bad.csv" in str(stats3.get("error")) and stats3.get("error_i18n", {}).get("i18n") == "err.import.netflix_dates")
check("...and stays pending, untouched, instead of being deleted",
      bad.exists() and bad.read_text(encoding="utf-8") == before)
bad.unlink(missing_ok=True)

# ── the readers count Netflix like Plex ─────────────────────────────────────
db = S()
for i, t in enumerate(["Ep A", "Ep B", "Ep C", "Ep D"]):     # no numbers at all
    db.add(W(user_id=2, plex_user_id="22", plex_item_id=f"netflix:x{i}", title=t, series_title="Series E",
             media_type="show", season=1, episode=None, viewed_at=datetime(2026, 10, 1, 20 + i),
             completed=True, source="netflix", listened_ms=50 * 60_000))
db.commit()
from src.services import pillars, watch_status  # noqa: E402
others = pillars._other_users_watch(db, 1, {"title": "Series E"}, "show")
check("a member's Netflix binge counts as distinct episodes, and protects the series",
      others and others[0]["distinct_episodes"] == 4 and pillars._household_claim(others, "show", 9) == "guest")
check("the owner line counts episodes the same way",
      pillars._owner_watch(db, 2, {"title": "Series E"}, "show")["episodes"] == 4)
db.close()
wl = watch_status.watched_lookup(2, ["Series E"])
check("watch status: 4 episodes, not 'watched 4x'", wl["Series E"]["episodes"] == 4)

from src.services import wrapup_facts as wf  # noqa: E402
db = S()
ms = wf.played_ms_sql(W)
from sqlalchemy import func  # noqa: E402
got = db.query(func.sum(ms)).filter(W.user_id == 2, W.series_title == "Series E").scalar()
est = db.query(func.sum(wf._estimated_sql(W))).filter(W.user_id == 2, W.series_title == "Series E").scalar()
check("the hours are Netflix's watched time, not an estimate", got == 4 * 50 * 60_000 and est == 0)
base = (W.user_id == 2, W.viewed_at >= datetime(2026, 10, 1), W.viewed_at < datetime(2026, 11, 1))
t = wf._tempo(db, W, ms, base, W.viewed_at, 1, 0, 1)
noon = sum(row[12] for row in t["clock_h"])
check("a day-only play keeps its day, not a clock hour",
      noon == 0 and t["by_day_h"].get("2026-10-10", 0) > 2.3)
reps = wf._comfort([{"series_title": "Series E", "title": x, "season": 1, "episode": None,
                     "completed": True, "media_type": "show"} for x in ("Ep A", "Ep B")], set())
check("two different Netflix episodes are no replay", reps == {})
db.close()

from src.services.viewing_sessions import episode_id, sittings  # noqa: E402
check("episode identity: the number, else the title, none for a film",
      episode_id(1, 3, "x", "S") == (1, 3) and episode_id(1, None, "Ep A", "S") == (1, "title", "Ep A")
      and episode_id(None, None, "Film J", None) is None)
sit = sittings([{"viewed_at": datetime(2026, 10, 25, 12), "date_only": True, "title": "a", "episode": None},
                {"viewed_at": datetime(2026, 10, 25, 12), "date_only": True, "title": "b", "episode": None}],
               now=datetime(2026, 10, 26))
check("day-only plays make no sitting", sit == [])

# ── the relink and the Plex writers ─────────────────────────────────────────
db = S()
db.add(W(user_id=2, plex_user_id="22", plex_item_id=ni.title_ref("Film AV"), title="Film AV", media_type="movie",
         viewed_at=datetime(2026, 10, 2), completed=True, source="netflix", tmdb_id=900102, source_ref="r"))
db.add(AES(service="radarr", arr_id=77, category="movie", title="Film AV", tmdb_id=900102))
db.commit()
n = nm.relink(db)
db.commit()
arr = db.query(W).filter(W.source_ref == "r").one()
check("a film that arrived in the library later is linked by its TMDB id",
      n >= 1 and arr.plex_item_id == "radarr:77")
db.close()
sync = (ROOT / "src/services/plex_sync.py").read_text(encoding="utf-8")
check("the Plex sync never resumes, advances or finishes a Netflix row",
      # resume an in-progress row, promote a stale one, finish a started one on a mark
      sync.count('func.coalesce(WatchHistoryEntry.source, "") != "netflix"') == 3)
check("...nor re-attributes or hides one",
      sync.count('notin_(("spotify", "netflix"))') == 2)
check("the player backfill and the dedupe script leave them alone",
      'notin_(("spotify", "netflix"))' in (ROOT / "src/services/plex_players.py").read_text(encoding="utf-8")
      and '!= "netflix"' in (ROOT / "scripts/dedupe_watch_history.py").read_text(encoding="utf-8"))
cust = (ROOT / "src/services/data_custodian.py").read_text(encoding="utf-8")
check("the custodian relinks daily", 'Task("netflix_relink"' in cust)

# ── the view ────────────────────────────────────────────────────────────────
JS = (ROOT / "frontend/js/netflix_import.js").read_text(encoding="utf-8")
check("no inline style in the import view", 'style="' not in JS and ".style." not in JS)
node = shutil.which("node")
if node:
    import re  # noqa: E402
    body = re.sub(r"^import .*$", "", JS, flags=re.M).replace("export async function", "async function") \
        .replace("export function", "function")
    harness = i18n_js() + r"""
const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const act = n => `data-action="${n}"`; const actOn = () => ''; const EL = 0; const EVENT = 0; const _errMsg = String;
const api = () => ({}); const state = {}; const dropzoneLeave = () => {};
""" + body + """
_users = [{id: 2, plex_username: 'guest'}];
const html = _netflixPendingHtml({pending: [{kind: 'full', profiles: {Guest: 4, 'Person MJ': 1}, dropped: {'trailer or preview': 2}},
                                            {kind: 'simple', profiles: {'h.csv': 1}, dropped: {}}]});
const assign = _netflixAssign([{value: '2', dataset: {nfProfile: 'Guest'}}, {value: '', dataset: {nfProfile: 'Person MJ'}}]);
console.log(JSON.stringify({html, assign, empty: _netflixPendingHtml({pending: []})}));
"""
    rr = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8")
    if rr.returncode:
        print(rr.stderr[:1500])
    out = json.loads(rr.stdout.strip().splitlines()[-1]) if rr.returncode == 0 else {}
    h = out.get("html", "")
    check("one member picker per profile, the dates-only file said so, skip first",
          h.count("data-nf-profile=") == 3 and "(one profile, dates only)" in h
          and '<option value="">skip</option>' in h and "2 trailers, previews and short starts left out" in h)
    check("the run sends only the attached profiles", out.get("assign") == {"Guest": 2} and out.get("empty") == "")
else:
    print("  (node not installed - checked statically)")

check.done()
