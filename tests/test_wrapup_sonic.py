"""What the member's music sounded like (services/wrapup_sonic): loudness,
dynamics and album year as the media server analysed them - asked once per
song, kept, and read by the time of day; and the music's year next to the
year of what was watched.

A fake Plex answers over httpx.MockTransport; every title invented.

    python tests/test_wrapup_sonic.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import httpx

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import wrapup_insights as wi  # noqa: E402
from src.services import wrapup_sonic as so  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402
from src.services.wrapup_facts import build_wrapup_facts  # noqa: E402

# ── the server's answer ─────────────────────────────────────────────────────
def _track(key, loudness="-7.99", lra="10.99", year=2017, streams=True):
    md = {"ratingKey": key, "parentYear": year}
    if streams:
        md["Media"] = [{"Part": [{"Stream": [{"streamType": 2, "loudness": loudness, "lra": lra, "peak": "0.95"}]}]}]
    return md


LIB = {"11": _track("11"), "12": _track("12", "-14.5", "4.03", 2025), "13": _track("13", streams=False)}
asked = []


def _plex(request):
    ids = request.url.path.rsplit("/", 1)[1].split(",")
    asked.append(ids)
    have = [LIB[i] for i in ids if i in LIB]
    if len(ids) == 1 and ids[0] == "13":
        have = [_track("13", "-9.0", "6.0", 2020)]           # asked alone, it comes with its streams
    return httpx.Response(200, json={"MediaContainer": {"Metadata": have}}) if have else httpx.Response(404)


async def _ask(keys):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_plex)) as client:
        return await PlexAdapter("http://plex.test", "tok").tracks_sound(client, keys)
got = asyncio.run(_ask(["11", "12", "13", "99", "spotify:track:x"]))
check("loudness, range and album year of each track the server has, as numbers (it sends strings)",
      got["11"] == {"loudness": -7.99, "lra": 10.99, "peak": 0.95, "year": 2017}
      and got["12"]["loudness"] == -14.5 and got["12"]["year"] == 2025, got)
check("...all in one request; an id the server lost is left out, an import's id never asked",
      asked[0] == ["11", "12", "13", "99"] and "99" not in got, asked)
check("...an entry that came without its streams is asked again on its own",
      asked[1] == ["13"] and got["13"]["loudness"] == -9.0, (asked, got.get("13")))
check("a track not analysed has no loudness, not a zero",
      PlexAdapter._sound_of({"Media": [{"Part": [{"Stream": [{"streamType": 2}]}]}], "parentYear": 2001})
      == {"loudness": None, "lra": None, "peak": None, "year": 2001})

# ── a period's plays ────────────────────────────────────────────────────────
H = 3_600_000
with conn.get_db_session() as db:
    u = User(plex_user_id="so-1", plex_username="Listener", timezone="UTC")
    db.add(u)
    db.commit()
    UID = u.id
    day = datetime(2026, 10, 1)

    def play(key, title, artist, hour, n, mt="music"):
        for k in range(n):
            db.add(WatchHistoryEntry(user_id=UID, plex_user_id="so-1", plex_item_id=key, title=title,
                                     series_title=artist if mt == "music" else None, media_type=mt,
                                     duration_ms=H // 10, view_offset_ms=H // 10, completed=True,
                                     viewed_at=day + timedelta(days=k % 20, hours=hour, minutes=k)))
    # loud and tight by day, quiet and wide at night; one song the server never had
    for i in range(6):
        play(str(100 + i), f"Day Song {i}", "The Tidewater Band", 14, 12)
        play(str(200 + i), f"Night Song {i}", "Mira Vale", 23, 12)
    play("spotify:track:zz", "Elsewhere", "Nobody Here", 14, 10)
    db.commit()


class _Fake:
    """An adapter that knows every song's sound."""
    calls = []

    @asynccontextmanager
    async def _client(self):
        yield None

    async def tracks_sound(self, client, keys):
        self.calls.append(list(keys))
        return {k: ({"loudness": -7.0, "lra": 4.0, "peak": 0.99, "year": 2024} if k.startswith("1")
                    else {"loudness": -13.0, "lra": 11.0, "peak": 0.9, "year": 1994}) for k in keys if k != "205"}


NOW = datetime(2026, 12, 4)
want = so.wanted(now=NOW)
check("what is asked next: the most played songs by their server id, an import's id never",
      len(want) == 12 and all(k.isdigit() for k in want), want)
check("the nightly pass asks them and keeps the answers", asyncio.run(so.collect(adapter=_Fake())) == 12)
check("...a second night asks nothing again - a song the server did not answer waits its two weeks too",
      so.wanted(now=NOW) == [] and asyncio.run(so.collect(adapter=_Fake())) == 0)
check("a media server without the analysis: nothing, quietly", asyncio.run(so.collect(adapter=object())) == 0)

s = so.sound_for(UID, "music", "month:2026-10", now=NOW)
check("the sound says how much of the music time it was measured on",
      s["coverage"] == round(13.2 / 15.4, 2) and s["hours"] == 13.2, s)
check("by the time of day: the afternoon loud and tight, the night quiet and wide",
      s["by_daypart"]["afternoon"]["loudness"] == -7.0 and s["by_daypart"]["afternoon"]["lra"] == 4.0
      and s["by_daypart"]["night"]["loudness"] == -13.0 and s["by_daypart"]["night"]["lra"] == 11.0, s["by_daypart"])
check("...and the gap between them", s["gap"] == {"loud": "afternoon", "quiet": "night", "db": 6.0}, s.get("gap"))
check("the loudest and the most dynamic of the most played songs, two different ones",
      s["loudest"]["artist"] == "The Tidewater Band" and s["widest"]["artist"] == "Mira Vale"
      and s["widest"]["lra"] == 11.0, (s.get("loudest"), s.get("widest")))
check("the music's year: the middle of the listening by album year",
      s["year"] in (1994, 2024) and s["year_coverage"] == s["coverage"], s)
check("outside music there is no sound", so.sound_for(UID, "movie", "month:2026-10", now=NOW) == {})


def _third(keys):
    return {k: {"loudness": -7.0, "lra": 4.0, "year": 2024} for k in keys[:2]}
from src.database.models import WatchHistoryEntry as W  # noqa: E402
from src.services.wrapup_facts import played_ms_sql  # noqa: E402
with conn.get_db_session() as db:
    base = (W.user_id == UID, W.viewed_at >= datetime(2026, 10, 1), W.viewed_at < datetime(2026, 11, 1))
    few = so.sound_facts(db, W, played_ms_sql(W), base, W.viewed_at, lookup=_third)
check("under a third of the music time measured, nothing is said: two songs of twelve are not the "
      "member's sound", few == {}, few)

# ── in the facts, and the cards ─────────────────────────────────────────────
f = build_wrapup_facts(UID, "music", "month:2026-10", now=NOW)
check("a wrap-up with music carries its sound in the extras", f["extras"]["sound"]["gap"]["db"] == 6.0)
cards = {c["key"]: c for c in wi.mine({**f, "eras": {"viewing_age_year": 2004}}, floor=0, limit=99)}
check("the curator gets the day against the night",
      cards["sound_daypart"]["claim"] == "Your night music ran 6 dB quieter than your afternoon music."
      and cards["sound_daypart"]["media_type"] == "music", cards.get("sound_daypart"))
year = f["extras"]["sound"]["year"]
check("...and the music's year next to the year of what was watched, when they lie apart",
      cards["music_age"]["claim"] == f"Half your listening is music from {year} or later; your films and series "
                                     "centre on 2004.", cards.get("music_age"))
de = {c["key"]: c for c in wi.mine({**f, "eras": {"viewing_age_year": 2004}}, floor=0, limit=99, lang="de")}
check("...in German too", de["sound_daypart"]["claim"] == "Nachts lief deine Musik 6 dB leiser als nachmittags.",
      de["sound_daypart"]["claim"])
check("years close together are no card",
      "music_age" not in {c["key"] for c in wi.mine({**f, "eras": {"viewing_age_year": year + 2}}, floor=0, limit=99)})

# ── the sound in a word, and a day that does not move ───────────────────────
check("the sound's character: loud and dense, quiet and wide, or only one side, or neither",
      [so.character(-8.6, 6.4), so.character(-15.0, 11.0), so.character(-8.0, 8.5), so.character(-12.0, 8.5)]
      == ["loud_tight", "quiet_wide", "loud", "balanced"])
check("...the period's own", s["character"] == "loud" and s["spread"] == {"db": 6.0, "lu": 7.0}, (s["character"], s.get("spread")))


def _flat(keys):
    return {k: {"loudness": -8.6, "lra": 6.4, "year": 2016} for k in keys}
with conn.get_db_session() as db:
    flat = so.sound_facts(db, W, played_ms_sql(W), base, W.viewed_at, lookup=_flat)
check("the same sound at every hour: the parts of the day lie no distance apart, and no gap is a card",
      flat["spread"] == {"db": 0.0, "lu": 0.0} and "gap" not in flat and flat["character"] == "loud_tight", flat)
check("...so the curator gets no day-against-night card for it",
      "sound_daypart" not in {c["key"] for c in wi.mine({**f, "extras": {"sound": flat}}, floor=0, limit=99)})

# ── a song's id of today: the library's index before the id of its plays ────
import time  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402
ws._library.update(at=time.monotonic(), songs={("the tidewater band", "day song 0"): {"key": "9001", "year": 2020}})
check("a song the library holds goes by the id it has there today, whatever its plays say",
      ws.song_key("Day Song 0", "The Tidewater Band", "100") == "9001")
check("...one the index does not know by the id of its newest play; an import's id is none",
      ws.song_key("Night Song 1", "Mira Vale", "201") == "201" and ws.song_key("Elsewhere", "Nobody Here", "spotify:track:zz") is None)
ws._library.update(at=0.0, songs={})

check.done()
