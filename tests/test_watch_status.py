"""Evidence lines and lookups built from the listening record.

    python tests/run_all.py

format_listening_line assembles its sentence from optional fragments, so
every absent field is its own failure mode; _artist_variants exists because
artist names arrive with typographic dashes that must fold to one form.
"""
import _harness  # noqa: F401,I001 - first: temp stores

from datetime import datetime
from unittest.mock import patch

from src.services.watch_status import (
    _DASHES, _artist_variants, format_listening_line, music_listening_stats,
)

def test_format_listening_line_none():
    assert format_listening_line(None) == "NO recorded plays in the owner's listening history."


def test_format_listening_line_empty():
    assert format_listening_line({}) == "NO recorded plays in the owner's listening history."


def test_format_listening_line_full():
    stats = {
        "plays": 42,
        "tracks": 10,
        "last": datetime(2023, 10, 15),
        "top": [("Track A", 20), ("Track B", 15), ("Track C", 7)]
    }
    expected = "42 plays across 10 distinct tracks, last Oct 2023; top tracks: Track A (20 plays), Track B (15 plays), Track C (7 plays)"
    assert format_listening_line(stats) == expected


def test_format_listening_line_no_last():
    stats = {
        "plays": 12,
        "tracks": 4,
        "last": None,
        "top": [("Track A", 10), ("Track B", 2)]
    }
    expected = "12 plays across 4 distinct tracks; top tracks: Track A (10 plays), Track B (2 plays)"
    assert format_listening_line(stats) == expected


def test_format_listening_line_no_top():
    stats = {
        "plays": 5,
        "tracks": 5,
        "last": datetime(2023, 11, 20),
        "top": []
    }
    expected = "5 plays across 5 distinct tracks, last Nov 2023; top tracks: "
    assert format_listening_line(stats) == expected


def test_format_listening_line_many_top():
    stats = {
        "plays": 100,
        "tracks": 25,
        "last": datetime(2023, 12, 1),
        "top": [("T1", 50), ("T2", 20), ("T3", 10), ("T4", 5), ("T5", 1)]
    }
    expected = "100 plays across 25 distinct tracks, last Dec 2023; top tracks: T1 (50 plays), T2 (20 plays), T3 (10 plays)"
    assert format_listening_line(stats) == expected


def test_artist_variants():
    assert _artist_variants(None) == [""]
    assert _artist_variants("") == [""]
    assert _artist_variants("   ") == [""]
    assert sorted(_artist_variants("Artist")) == ["artist"]

    # Every dash the source folds — read from _DASHES itself, so adding a
    # dash to the source can never leave this test silently behind.
    for dash in (chr(c) for c in _DASHES):
        name = f"Kay{dash}Q"
        variants = _artist_variants(name)
        assert len(variants) == 2, f"expected 2 variants for {dash!r}, got {variants}"
        assert "kay-q" in variants
        assert name.lower() in variants


class _DBTouched(BaseException):
    """Deliberately NOT an Exception: music_listening_stats catches every
    Exception, so a plain AssertionError raised here would be swallowed and
    the guard would still look intact."""


def test_music_listening_stats_early_exit():
    # The guard must return None BEFORE any DB access. Asserting only the
    # return value is not enough: drop the artist/mbid half of the guard and
    # the call falls through to a REAL session, whose failure the function's
    # own broad except turns back into None — green test, live DB hit.
    def _no_db(*a, **k):
        raise _DBTouched("DB touched on an early-exit path")

    with patch("src.database.connection.get_db_session", new=_no_db):
        assert music_listening_stats(0, "Artist") is None
        assert music_listening_stats(None, "Artist") is None
        assert music_listening_stats(1, "") is None
        assert music_listening_stats(1, None) is None
        assert music_listening_stats(1, "", "") is None


def test_music_listening_stats_exception():
    # A DB failure RAISES. It used to be silence rendered as "NO recorded
    # plays" - the judge's strongest CUT signal, for an artist whose history
    # simply could not be read. The deletion evidence turns it into UNKNOWN
    # (deferred); the chat callers say the record is unreadable.
    import contextlib

    @contextlib.contextmanager
    def _boom():
        raise Exception("mock DB connection failure")
        yield

    with patch("src.database.connection.get_db_session", new=_boom):
        try:
            music_listening_stats(1, "Artist")
            raised = False
        except Exception:
            raised = True
        assert raised


# ── watched_lookup / watch_tag: music is plays of tracks, never episodes ────────

class _Row:
    def __init__(self, **kw):
        self.source = None
        self.__dict__.update(kw)


class _Q:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.rows


class _Session:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def query(self, *a, **k):
        return _Q(self.rows)


def test_watched_lookup_counts_music_as_tracks_not_episodes():
    """Plex/Spotify music rows carry season=1 / episode=<track index>. An artist
    matched by series_title read 'N episodes played (M plays)' in chat."""
    from src.services.watch_status import watched_lookup, watch_tag
    when = datetime(2026, 9, 21, 20, 0)
    rows = [
        _Row(title="Track G", series_title="Artist E", completed=True, viewed_at=when, season=1, episode=2, media_type="music"),
        _Row(title="Track H", series_title="Artist E", completed=True, viewed_at=when, season=1, episode=8, media_type="music"),
        _Row(title="Track H", series_title="Artist E", completed=True, viewed_at=when, season=1, episode=8, media_type="music"),
        _Row(title="Track I", series_title="Artist E", completed=True, viewed_at=when, season=1, episode=6, media_type="music"),
        _Row(title="Anime V E1", series_title="Anime V", completed=True, viewed_at=when, season=1, episode=1, media_type="anime"),
        _Row(title="Anime V E2", series_title="Anime V", completed=True, viewed_at=when, season=1, episode=2, media_type="anime"),
        _Row(title="Anime V E2", series_title="Anime V", completed=True, viewed_at=when, season=1, episode=2, media_type="anime"),
    ]
    with patch("src.database.connection.get_db_session", new=lambda: _Session(rows)):
        got = watched_lookup(1, ["Artist E", "Anime V"])
    music, anime_v = got["Artist E"], got["Anime V"]
    assert music["media_type"] == "music" and music["count"] == 4 and music["tracks"] == 3 and music["episodes"] == 0
    assert anime_v["media_type"] == "video" and anime_v["count"] == 3 and anime_v["episodes"] == 2 and anime_v["tracks"] == 0
    assert watch_tag(music) == "4 plays across 3 distinct tracks, last Sep 2026"
    assert watch_tag(anime_v) == "2 episodes played (3 plays), last Sep 2026"
    assert watch_tag(None) == "NOT watched"


# ── a finished series reads as finished; marks and copies are no replays ───────

def _ep(n, when, **kw):
    return _Row(title=f"Episode NO {n}", series_title="Series BF", completed=True, viewed_at=when,
                season=1, episode=n, media_type="anime", view_offset_ms=None, duration_ms=None, **kw)


def test_watch_tag_says_how_much_of_the_library_is_seen():
    """'12 episodes played' never said whether that was all of it; the curator
    offered a finished series as something new. Sonarr counts the
    monitored episodes only: season 1 of six is not 'finished'."""
    from src.services.watch_status import watch_tag
    when = datetime(2026, 3, 1)
    base = {"count": 12, "completed": True, "last": when, "episodes": 12, "main_episodes": 12,
            "media_type": "video"}
    ended = {"total_episodes": 12, "series_episodes": 12, "status": "ended"}
    assert watch_tag({**base, "sonarr": ended}) == "all 12 episodes played, series ended, last Mar 2026"
    assert watch_tag({**base, "sonarr": {**ended, "status": "continuing"}}) ==         "all 12 aired episodes played, series still running, last Mar 2026"
    assert watch_tag({**base, "sonarr": {**ended, "series_episodes": 70}}) ==         "all 12 episodes in the library played (the series has 70), last Mar 2026"
    assert watch_tag({**base, "count": 8, "episodes": 7, "main_episodes": 7,
                      "sonarr": ended}) == "7 of 12 episodes in the library played (8 plays), last Mar 2026"
    assert watch_tag(base) == "12 episodes played, last Mar 2026"      # unknown to Sonarr


def test_a_mark_after_watching_is_no_second_play():
    """A finished series marked as played months later read as a replay of
    every episode ('watched episode 9 many times')."""
    from src.services.watch_status import viewing_pattern, watched_lookup
    watched, marked = datetime(2026, 3, 1, 20, 0), datetime(2026, 10, 23, 22, 0)
    rows = [_ep(1, watched), _ep(2, watched.replace(hour=21)), _ep(2, datetime(2026, 3, 5)),
            _ep(1, marked, source="marked"), _ep(2, marked, source="marked"),
            _ep(3, marked, source="marked"),                                   # only marked
            _ep(1, watched), _ep(1, watched)]                                  # stored copies
    with patch("src.database.connection.get_db_session", new=lambda: _Session(rows)):
        got = watched_lookup(1, ["Series BF"])["Series BF"]
        pattern = viewing_pattern(1, "Series BF")
    assert got["episodes"] == 3 and got["count"] == 6, got        # 8 rows minus 2 marks
    assert got["last"] == datetime(2026, 3, 5), got["last"]          # not the mark's moment
    assert "re-played S1E2 x2" in pattern and "S1E1 x" not in pattern, pattern


def test_one_episode_played_is_not_a_run_up_to_it():
    """"only S1E4; stopped after S1E4" came back in chat as "you stopped after
    episode 4": one episode, months ago, must read as one episode."""
    from src.services.watch_status import viewing_pattern
    rows = [_ep(4, datetime(2025, 5, 1, 20, 0))]
    with patch("src.database.connection.get_db_session", new=lambda: _Session(rows)):
        pattern = viewing_pattern(1, "Series BF")
    assert pattern.startswith("one episode played: S1E4, no other episode"), pattern
    assert "stopped after" not in pattern and "nothing played since (" in pattern, pattern
    rows = [_ep(1, datetime(2025, 5, 1, 20, 0)), _ep(2, datetime(2025, 5, 2, 20, 0))]
    with patch("src.database.connection.get_db_session", new=lambda: _Session(rows)):
        assert "stopped after S1E2" in viewing_pattern(1, "Series BF")   # a run keeps its stop point
