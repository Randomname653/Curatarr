"""The fact line on a Deletions card (services/deletion_facts):
year, file quality, items held, and plays per household member, read when a
page is served. Titles and names are made up.

    python tests/test_deletion_facts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

conn = app_db()
from src.database.models import (DeletionProposal as P, MediaIdentity as I, MediaTechProfile as T,  # noqa: E402
                                 User, WatchHistoryEntry as W)
from src.routers.recommendations import _proposal_page  # noqa: E402


def play(uid, title, kind, day, **kw):
    return W(user_id=uid, plex_user_id=str(uid), plex_item_id=f"{title}-{day}", title=title, media_type=kind,
             viewed_at=datetime(2026, 11, day), **kw)


with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="Jane Doe", is_admin=True),
                User(id=2, plex_user_id="2", plex_username="Sam"),
                User(id=3, plex_user_id="3", plex_username="Person PA", is_active=False)])
    db.flush()   # foreign keys are on: the members exist before their rows
    db.add_all([
        P(id=1, user_id=1, media_id="11", title="The Example Heist", service="radarr", category="movie",
          tmdb_id=101, storage_mb=20480, confidence=0.9, arr_url="http://arr.test/movie/example-heist",
          file_path="/media/movies/The Example Heist (2014)", added_at=datetime(2025, 3, 4, 21, 30)),
        P(id=2, user_id=1, media_id="22", title="Made-Up Harbour", service="sonarr", category="show",
          tvdb_id=202, storage_mb=10240, confidence=0.8),
        P(id=3, user_id=1, media_id="33", title="Invented Band", service="lidarr", category="music",
          storage_mb=5120, confidence=0.7),
        P(id=4, user_id=1, media_id="44", title="Nobody Saw This", service="radarr", category="movie",
          storage_mb=1024, confidence=0.6),
    ])
    db.add_all([
        I(plex_rating_key="m1", media_type="movie", title="The Example Heist (Director's Cut)", year=2014, tmdb_id=101),
        I(plex_rating_key="s1", media_type="show", title="Made-Up Harbour", year=2019, tvdb_id=202),
        I(plex_rating_key="a1", media_type="music", title="Invented Band", year=1999),
        T(plex_rating_key="m1", media_type="movie", title="The Example Heist", tmdb_id=101, resolution="1080",
          codec="hevc", hdr=True, is_remux=True, item_count=1),
        T(plex_rating_key="s1", media_type="show", title="Made-Up Harbour", tvdb_id=202, resolution="4k",
          codec="h264", item_count=24),
        T(plex_rating_key="a1", media_type="music", title="Invented Band", codec="flac", item_count=120),
    ])
    db.add_all([
        play(1, "The Example Heist", "movie", 1), play(1, "Heist (Extended)", "movie", 9, tmdb_id=101),
        play(2, "The Example Heist", "movie", 3),
        play(3, "The Example Heist", "movie", 4),                          # inactive member
        play(2, "The Example Heist", "music", 5, series_title="Some Artist"),  # a same-named song
        *[play(2, f"Ep {e}", "show", e, series_title="Made-Up Harbour", season=1, episode=e) for e in (1, 2, 3)],
        play(2, "Ep 1", "show", 7, series_title="Made-Up Harbour", season=1, episode=1),
        *[play(1, f"Song {n}", "music", n, series_title="Invented Band") for n in range(1, 6)],
    ])
    db.commit()

page = _proposal_page(1, None, False, 7, 0, 10)
facts = {p["title"]: p.get("facts") for p in page["proposals"]}

heist = facts["The Example Heist"]
check("a film: the year found by its TMDB id though the Plex title differs", heist["year"] == 2014)
check("...its file: resolution, codec in capitals, HDR and remux",
      heist["quality"] == {"resolution": "1080", "codec": "HEVC", "hdr": True, "remux": True, "items": 1}, heist["quality"])
check("...plays per active member, most first; the TMDB-id match counts, the inactive member and the "
      "same-named song do not",
      [(m["name"], m["plays"]) for m in heist["plays"]] == [("Jane Doe", 2), ("Sam", 1)], heist["plays"])
check("...with the last play's day", heist["plays"][0]["last"] == "2026-11-09")
check("...where it lives and when the arr added it",
      heist["path"] == "/media/movies/The Example Heist (2014)" and heist["added"] == "2025-03-04", heist)

harbour = facts["Made-Up Harbour"]
check("a series: year by TVDB id, 4K and the episodes held",
      harbour["year"] == 2019 and harbour["quality"]["resolution"] == "4k" and harbour["quality"]["items"] == 24)
check("...a member's distinct episodes, not the rows (a rewatch is one episode)",
      [(m["name"], m["episodes"], m["plays"]) for m in harbour["plays"]] == [("Sam", 3, 4)], harbour["plays"])

band = facts["Invented Band"]
check("an artist: no year (an artist has none), the codec and tracks, the owner's plays",
      band["year"] is None and band["quality"]["codec"] == "FLAC" and band["quality"]["items"] == 120
      and [(m["name"], m["plays"]) for m in band["plays"]] == [("Jane Doe", 5)], band)

none = facts["Nobody Saw This"]
check("nothing known: no year, no quality, an empty plays list (the card says nobody played it)",
      none == {"year": None, "quality": None, "plays": [], "path": None, "added": None}, none)

# Path and import date come from the arr at analysis time.
from src.services.deletion_facts import arr_time, proposal_place  # noqa: E402
check("the arr's added stamp, Z and offset both, as naive UTC",
      arr_time("2025-03-04T21:30:00Z") == datetime(2025, 3, 4, 21, 30)
      and arr_time("2025-03-04T23:30:00+02:00") == datetime(2025, 3, 4, 21, 30))
check("Sonarr's 0001-01-01 placeholder, junk and nothing: no date",
      arr_time("0001-01-01T00:00:00Z") is None and arr_time("soon") is None and arr_time(None) is None
      and arr_time(5) is None)
check("a candidate's place: path and date for the proposal row",
      proposal_place({"path": "/media/tv/Made-Up Harbour", "added": "2024-01-02T03:04:05Z"})
      == {"file_path": "/media/tv/Made-Up Harbour", "added_at": datetime(2024, 1, 2, 3, 4, 5)})
check("...none known: both empty", proposal_place({}) == {"file_path": None, "added_at": None})


# The card's words in both languages (the card itself: frontend/js/deletions.js
# _factLines, checked in the browser).
import json  # noqa: E402
for lang in ("en", "de"):
    d = json.loads((ROOT / f"frontend/i18n/{lang}.json").read_text(encoding="utf-8"))
    check(f"{lang}: every fact-line key is there",
          all(k in d for k in ("del.facts.episodes", "del.facts.tracks", "del.facts.played", "del.facts.member_plays",
                               "del.facts.member_episodes", "del.facts.last", "del.facts.no_plays", "del.facts.added")))

check.done()
