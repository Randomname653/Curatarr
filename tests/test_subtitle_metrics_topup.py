"""How a title's dialogue numbers are fetched, stored and read back.

``topup_subtitle_metrics`` and ``subtitle_facts`` resolve the Plex key
through the tech profile (by tmdb/tvdb), never from the candidate's own
``plex_rating_key``, which on a deletion candidate holds the enrichment key
("radarr:1234").

``fetch_subtitle_metrics`` is tri-state: numbers, ``{}`` for "definitively
nothing usable" (stamped as checked) and ``None`` for a transient failure
(nothing written, so the next pass asks again).

Runs on the app's own migrated database with invented profiles; only
``acquire_subtitle_text`` is faked.

    python tests/test_subtitle_metrics_topup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

conn = app_db()

import asyncio  # noqa: E402

from src.database.models import MediaSubtitleProfile, MediaTechProfile  # noqa: E402
from src.services import subtitle_signals as ss  # noqa: E402


def _srt(n, step=4):
    def ts(s):
        return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d},000"
    return "".join(f"{i}\n{ts(i * step)} --> {ts(i * step + 2)}\n"
                   f"we keep talking about the plan\n\n" for i in range(1, n + 1))


FULL = _srt(600)                                     # 40 minutes of dialogue
FORCED = _srt(20)                                    # a few signs, nothing more


with conn.get_db_session() as db:
    db.add_all([
        MediaTechProfile(plex_rating_key="4242", media_type="movie", title="Film",
                         tmdb_id=701, resolution="1080", codec="h264",
                         mb_per_min=50.0, duration_min=40.0, size_mb=2000.0),
        MediaTechProfile(plex_rating_key="5151", media_type="show", title="Show",
                         tvdb_id=801, resolution="1080", codec="h264",
                         mb_per_min=50.0, duration_min=40.0, size_mb=2000.0),
        MediaTechProfile(plex_rating_key="6161", media_type="movie", title="Forced",
                         tmdb_id=703, resolution="1080", codec="h264",
                         mb_per_min=50.0, duration_min=40.0, size_mb=2000.0),
        MediaTechProfile(plex_rating_key="7171", media_type="movie", title="Blip",
                         tmdb_id=704, resolution="1080", codec="h264",
                         mb_per_min=50.0, duration_min=40.0, size_mb=2000.0),
    ])
    # A decoy stored under the candidate's enrichment key: reading it would
    # put another title's numbers in front of the judge.
    db.add(MediaSubtitleProfile(plex_rating_key="radarr:1234", media_type="movie",
                                checked=True, metrics_v=ss.METRICS_VERSION,
                                words_per_min=999.0, silent_min=0.0, duration_min=40.0))
    db.commit()


asked = []
answers = {}


async def _acquire(key, **hints):
    asked.append((key, hints))
    return answers.get(key)


ss.acquire_subtitle_text = _acquire


def _topup(**ids):
    asked.clear()
    return asyncio.run(ss.topup_subtitle_metrics("A title", "movie", **ids))


def _row(key):
    with conn.get_db_session() as db:
        r = (db.query(MediaSubtitleProfile)
             .filter(MediaSubtitleProfile.plex_rating_key == key).first())
        return None if r is None else {
            "checked": r.checked, "metrics_v": r.metrics_v,
            "words_per_min": r.words_per_min, "coverage": r.coverage}


# -- the Plex key comes from the tech profile ---------------------------------
answers["4242"] = (FULL, {"duration_min": 40.0, "language": "en", "source": "plex_sidecar"})
landed = _topup(tmdb_id=701)
check("measured numbers land: topup reports True", landed is True)
check("Plex is asked with the tech profile's key",
      [k for k, _ in asked] == ["4242"])
check("the ids travel as hints to the fallbacks",
      asked and asked[0][1].get("tmdb_hint") == 701
      and asked[0][1].get("title_hint") == "A title")
row = _row("4242")
check("the row is stamped under the current formula with numbers",
      row and row["checked"] and row["metrics_v"] == ss.METRICS_VERSION
      and row["words_per_min"] and row["words_per_min"] > 0)

check("a row with numbers under the current formula is not asked again",
      _topup(tmdb_id=701) is False and asked == [])

line = ss.subtitle_facts({"plex_rating_key": "radarr:1234", "tmdb_id": 701}, "movie")
check("the facts line reads the tech profile's row, not the candidate key's",
      "DIALOGUE" in line and "999" not in line)
check("the candidate key alone yields no line",
      ss.subtitle_facts({"plex_rating_key": "radarr:1234"}, "movie") == "")

answers["5151"] = ""                                # no track anywhere
check("a series resolves by tvdb id",
      asyncio.run(ss.topup_subtitle_metrics("Show", "show", tvdb_id=801)) is False
      and [k for k, _ in asked] == ["5151"])

check("no tech profile: nothing is fetched",
      _topup(tmdb_id=999) is False and asked == [])

# -- tri-state ----------------------------------------------------------------
answers["7171"] = None
check("transient: fetch_subtitle_metrics returns None",
      asyncio.run(ss.fetch_subtitle_metrics("7171")) is None)
check("transient: topup reports False", _topup(tmdb_id=704) is False and len(asked) == 1)
check("transient: no row is written", _row("7171") is None)
check("transient: the next pass asks again",
      _topup(tmdb_id=704) is False and [k for k, _ in asked] == ["7171"])

check("no track anywhere: fetch_subtitle_metrics returns {}",
      asyncio.run(ss.fetch_subtitle_metrics("5151")) == {})
check("no track anywhere: the series row is stamped checked without numbers",
      _row("5151") == {"checked": True, "metrics_v": ss.METRICS_VERSION,
                       "words_per_min": None, "coverage": None})

answers["6161"] = (FORCED, {"duration_min": 40.0})
check("forced-only track: fetch_subtitle_metrics returns {}",
      asyncio.run(ss.fetch_subtitle_metrics("6161")) == {})
check("forced-only track: topup reports False", _topup(tmdb_id=703) is False)
check("forced-only track: stamped checked without numbers",
      _row("6161") == {"checked": True, "metrics_v": ss.METRICS_VERSION,
                       "words_per_min": None, "coverage": None})
check("a stamped empty row is not asked again",
      _topup(tmdb_id=703) is False and asked == [])


# -- animated signs and impossible rates ---------------------------------------
def _ass(events):
    def ts(s):
        return f"{int(s) // 3600}:{int(s) // 60 % 60:02d}:{s % 60:05.2f}"
    return ("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "".join(f"Dialogue: 0,{ts(a)},{ts(b)},{style},,0,0,0,,{text}\n"
                      for a, b, style, text in events))


def _rate(events, minutes=40.0):
    return ss.subtitle_metrics(ss.parse_cues(_ass(events)), minutes).get("words_per_min")


spoken = [(i * 4.0, i * 4.0 + 2, "Main", f"we keep talking about plan {chr(97 + i % 26)}x")
          for i in range(600)]
frames = [(100 + i * 0.04, 100 + (i + 1) * 0.04, "board",
           f"{{\\pos({i},5)}}Old Harbour Festival") for i in range(3000)]
plain = _rate(spoken)
check("a sign drawn frame by frame counts once, not once per frame",
      plain and abs(_rate(spoken + frames) - plain) < 1)
check("two people saying the same line later on still count twice",
      len(ss.parse_cues(_ass([(1, 2, "Main", "Yes."), (9, 10, "Main", "Yes.")]))) == 2)
check.table("a style name marks signs and songs also when glued to _ or a digit", [
    ("ED_English", "ED_English", True), ("OP1", "OP1", True),
    ("sign_120_Shop", "sign_120_Shop", True), ("op_romaji", "op_romaji", True),
    ("Subtitles", "Subtitles", False), ("Design", "Design", False),
    ("Default", "Default", False), ("Red_Top", "Red_Top", False),
], lambda name: bool(ss._ASS_NON_DIALOGUE.search(name)))
many = [(i * 1.0, i * 1.0 + 0.9, "Main", f"nobody can ever talk this fast {chr(97 + i % 26)}x")
        for i in range(2400)]
check("a rate nobody can speak is no number at all", _rate(many) is None)


# -- rows measured before that -------------------------------------------------
def _old_row(key, tmdb_id, media_type, source, wpm):
    with conn.get_db_session() as db:
        db.add(MediaTechProfile(plex_rating_key=key, media_type=media_type, title=key, tmdb_id=tmdb_id,
                                resolution="1080", codec="h264", mb_per_min=50.0,
                                duration_min=40.0, size_mb=2000.0))
        db.add(MediaSubtitleProfile(plex_rating_key=key, media_type=media_type, tmdb_id=tmdb_id,
                                    source=source, checked=True, metrics_v="1", words_per_min=wpm,
                                    silent_min=1.0, duration_min=40.0, mattr=0.5))
        db.commit()


def _facts(tmdb_id, media_type):
    return ss.subtitle_facts({"tmdb_id": tmdb_id}, media_type)


def _again(tmdb_id, media_type):
    asked.clear()
    asyncio.run(ss.topup_subtitle_metrics("A title", media_type, tmdb_id=tmdb_id))
    return len(asked) == 1


_old_row("8101", 901, "anime", "provider", 190.0)
_old_row("8102", 902, "anime", "opensubtitles", 90.0)
_old_row("8103", 903, "movie", "plex_sidecar", 90.0)
_old_row("8104", 904, "anime", None, None)
check("an anime file's old numbers are not shown", _facts(901, "anime") == "")
check("old numbers of a public download or a film stay",
      "90 words" in _facts(902, "anime") and "90 words" in _facts(903, "movie"))
check("an anime without a usable track is not asked for again", not _again(904, "anime"))
check("only the anime file is measured again",
      _again(901, "anime") and not _again(902, "anime") and not _again(903, "movie"))
answers["8101"] = ""
_again(901, "anime")
check("measured again without a usable result: the old numbers are cleared",
      _row("8101") == {"checked": True, "metrics_v": ss.METRICS_VERSION,
                       "words_per_min": None, "coverage": None})

check.done()
