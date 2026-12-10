"""The proactive detectors (night owl, series completion) on in-memory
history. The real modules are imported — the old preamble swapped sqlalchemy,
httpx, the config and the models for MagicMocks, under which an import-time
or schema problem in proactive_messages could never surface."""
import _harness  # noqa: F401  (first: temp stores, never the live data/)

from datetime import datetime, timedelta, timezone
from src.services.proactive_messages import detect_night_owl, detect_series_completion

def test_detect_night_owl_happy_path():
    now = datetime(2024, 1, 15, 12, 0)
    # 3 AM on two nights within 7 days (one late play is no pattern), UTC clock
    entries = [
        {"title": "Late Night Show", "last_viewed_at": datetime(2024, 1, 14, 3, 0)},
        {"title": "Late Night Show", "last_viewed_at": datetime(2024, 1, 13, 3, 0)},
    ]
    assert detect_night_owl(entries[:1], now, zone=timezone.utc) is None
    result = detect_night_owl(entries, now, zone=timezone.utc)
    assert result is not None
    assert result["trigger_type"] == "night_owl"
    assert result["media_title"] == "Late Night Show"
    assert "Up late watching Late Night Show" in result["context"]

def test_detect_night_owl_outside_window_hour():
    now = datetime(2024, 1, 15, 12, 0)
    # Before 1 AM (too early, window is 1-5) and from 5 AM on (too late), two nights each
    entries = [
        {"title": "Too Early", "last_viewed_at": datetime(2024, 1, 14, 0, 30)},
        {"title": "Too Early", "last_viewed_at": datetime(2024, 1, 13, 0, 30)},
        {"title": "Too Late", "last_viewed_at": datetime(2024, 1, 14, 5, 0)},
        {"title": "Too Late", "last_viewed_at": datetime(2024, 1, 13, 6, 0)},
    ]
    result = detect_night_owl(entries, now, zone=timezone.utc)
    assert result is None

def test_detect_night_owl_outside_window_days():
    now = datetime(2024, 1, 15, 12, 0)
    # Entry at 3 AM but 8 days ago
    entries = [
        {"title": "Too Old", "last_viewed_at": datetime(2024, 1, 7, 3, 0)},
    ]
    result = detect_night_owl(entries, now)
    assert result is None

def test_detect_night_owl_edge_hours():
    now = datetime(2024, 1, 15, 12, 0)
    # 1:00 and 4:59 are inside (1 <= hour < 5), 5:00 is morning
    def two(title, h, m):
        return [{"title": title, "last_viewed_at": datetime(2024, 1, d, h, m)} for d in (13, 14)]

    assert detect_night_owl(two("Edge 1AM", 1, 0), now, zone=timezone.utc) is not None
    assert detect_night_owl(two("Edge 459", 4, 59), now, zone=timezone.utc) is not None
    assert detect_night_owl(two("Edge 5AM", 5, 0), now, zone=timezone.utc) is None

def test_detect_night_owl_missing_timestamp():
    now = datetime(2024, 1, 15, 12, 0)
    entries = [{"title": "No Time"}] # missing last_viewed_at
    result = detect_night_owl(entries, now)
    assert result is None

def test_detect_series_completion_empty_history():
    now = datetime(2024, 1, 15, 12, 0)
    entries = []
    result = detect_series_completion(entries, now)
    assert result is None

def test_detect_series_completion_only_movies():
    now = datetime(2024, 1, 15, 12, 0)
    entries = [
        {"title": "Movie 1", "series_title": None, "media_type": "movie", "viewed_at": now, "episode": None},
        {"title": "Movie 2", "series_title": None, "media_type": "movie", "viewed_at": now, "episode": None},
    ]
    result = detect_series_completion(entries, now)
    assert result is None

def test_detect_series_completion_under_threshold():
    now = datetime(2024, 1, 15, 12, 0)
    entries = [
        {"title": "Show A", "series_title": "Show A", "media_type": "show", "viewed_at": now, "episode": i}
        for i in range(1, 8)  # 7 episodes
    ]
    result = detect_series_completion(entries, now)
    assert result is None
