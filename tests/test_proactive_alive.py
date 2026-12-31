"""Registers, continuity with earlier answers, the morning line.

Every message drew the same provocative voice, never referred to what they
had answered last time, and a nudge about an evening arrived days later.
Real modules, no mocks.

    python tests/test_proactive_alive.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import pathlib
import random
import sys
from datetime import datetime, timedelta, time

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from zoneinfo import ZoneInfo  # noqa: E402

from src.services import proactive_messages as pm  # noqa: E402
from src.services.user_time import to_utc  # noqa: E402

# A fixed member zone: the morning line must not depend on this machine's clock.
BERLIN = ZoneInfo("Europe/Berlin")

EP_MS = 1_440_000


def _row(title, media_type, at, *, series=None, ep=None, dur=EP_MS, off=None, done=True):
    return {"title": title, "series_title": series, "media_type": media_type, "season": 1, "episode": ep,
            "viewed_at": at, "duration_ms": dur, "view_offset_ms": dur if off is None else off,
            "completed": done, "genres": ""}


def test_registers_vary_and_never_repeat_the_previous_one():
    rng = random.Random(3)
    seen = {pm._pick_register(None, rng) for _ in range(400)}
    assert seen == {"provocative", "curious", "dry", "warm", "analytic"}
    assert all(pm._pick_register("dry", rng) != "dry" for _ in range(300))
    assert pm._register_line({"register": "warm"}).startswith("Register: warm")
    assert pm._register_line({}) == pm.messages.REGISTERS["curious"], "unknown or missing register reads as curious"
    assert pm._register_of('{"register": "dry"}') == "dry" and pm._register_of("nope") is None


def test_the_prompt_carries_the_register_and_no_baked_in_tone():
    trigger = {"type": "binge_episode", "series": "Anime V", "count": 4, "rhythm": "4 episodes in one sitting", "register": "warm"}
    p = pm._compose_prompt(trigger, "")
    assert p.endswith(pm.messages.REGISTERS["warm"])
    body = p[: -len(pm.messages.REGISTERS["warm"])]          # the register line is the only tone
    for baked in ("slightly teasing", "maybe provocative", "No filter", "brutally honest", "cheeky", "confrontational"):
        assert baked not in body, baked
    assert "NAME the specific title" in p
    for t in ({"type": "guilty_pleasure", "title": "X", "rating": 4.1}, {"type": "genre_rut", "genre": "horror", "count": 12},
              {"type": "procrastinator", "series": "Y", "days": 120, "episodes": 5},
              {"type": "attention_deficit", "titles": ["A", "B"]}):
        q = pm._compose_prompt(t, "")
        assert "garbage" not in q and "trash" not in q and "confrontational" not in q, t["type"]
    assert pm._compose_prompt({"type": "unknown_type"}, "") is None


def test_the_prompt_builds_on_the_earlier_answer():
    trigger = {"type": "series_completion", "series": "Anime V", "episodes_watched": 9, "rhythm": "9 episodes over 2 sittings",
               "register": "curious",
               "prior": {"asked": "Nine episodes of Anime V?", "answer": "Episode 3 was slow, then it clicked.",
                         "reply": "Fair.", "when": "2026-09-10"}}
    p = pm._compose_prompt(trigger, "")
    assert "EARLIER EXCHANGE about this (2026-09-10)" in p
    assert "Episode 3 was slow, then it clicked." in p and "you replied \"Fair.\"" in p
    assert "never ask the same thing again" in p
    assert "EARLIER EXCHANGE" not in pm._compose_prompt({**trigger, "prior": None}, "")


def test_prior_exchange_finds_the_newest_thread_the_user_answered_in():
    d1, d2 = datetime(2026, 9, 10, 20, 0), datetime(2026, 9, 10, 20, 5)
    asked = {"tracks": set(), "titles": set(), "series": {}, "subjects": {},
             "ids": {"series:anime v": [77, 42]}}     # 77 newest, 42 older

    def fetch(user_id, ids):
        assert user_id == 1 and ids == [77, 42]
        return {"messages": {77: "Still on Anime V?", 42: "Nine episodes of Anime V?"},
                "turns": [(42, "user", "Episode 3 was slow, then it clicked.", d1), (42, "assistant", "Fair.", d2),
                          (77, "assistant", "Still on Anime V?", d2)]}   # 77: the user never answered

    trigger = {"type": "binge_episode", "series": "Anime V", "count": 4}
    prior = pm._prior_exchange(1, trigger, asked, fetch=fetch)
    assert prior["message_id"] == 42 and prior["answer"] == "Episode 3 was slow, then it clicked."
    assert prior["asked"] == "Nine episodes of Anime V?" and prior["reply"] == "Fair." and prior["when"] == "2026-09-10"
    assert pm._prior_exchange(1, {"type": "binge_episode", "series": "Other", "count": 3}, asked, fetch=fetch) is None
    assert pm._prior_exchange(1, trigger, None, fetch=fetch) is None


def test_all_subject_keys_join_pattern_and_title_keys():
    assert "series:anime v" in pm._all_subject_keys("binge_episode", {"series": "Anime V"})
    assert "title:film g" in pm._all_subject_keys("rewatch", {"title": "Film G", "is_series": False})
    assert "series:anime v" in pm._all_subject_keys("rewatch", {"title": "Anime V", "media_type": "anime"})
    keys = pm._all_subject_keys("track_obsession", {"track": "Track EK", "artist": "Artist A"})
    assert "track:track ek" in keys and "artist:artist a" in keys, "a music thread also keys on the artist"
    assert "artist:artist a" in pm._all_subject_keys("music_marathon", {"artist": "Artist A", "titles": 9})
    assert pm._all_subject_keys("new_genre", {"genre": "Latin"}) == ["new_genre:latin"]
    assert pm._all_subject_keys("last_night", {"date": "2026-09-22", "series": "Anime V"}) == ["last_night:2026-09-22", "series:anime v"]


def _songs(artist, n, end, *, step=4, first=1):
    """n different songs of one artist, the last one played at ``end``."""
    return [_row(f"{artist} song {first + i}", "music", end - timedelta(minutes=step * (n - 1 - i)), series=artist, dur=None)
            for i in range(n)]


def test_about_an_album_of_one_artist_in_a_row_is_worth_a_message():
    now = datetime(2026, 9, 22, 20, 0)
    end = now - timedelta(minutes=20)
    hit = pm.detect_music_marathon(_songs("Artist A", 8, end), now)
    assert hit == {"type": "music_marathon", "artist": "Artist A", "titles": 8}
    assert pm.detect_music_marathon(_songs("Artist A", 7, end), now) is None, "seven songs are not an album"
    assert pm.detect_music_marathon(_songs("Artist A", 12, now - timedelta(hours=5)), now) is None, "long over"
    one = [dict(r, title="Same song") for r in _songs("Artist A", 20, end)]
    assert pm.detect_music_marathon(one, now) is None, "one song on repeat is track_obsession's subject"


def test_two_other_songs_do_not_break_the_row_but_a_mix_or_a_long_pause_does():
    now = datetime(2026, 9, 22, 20, 0)
    end = now - timedelta(minutes=5)
    late = _songs("Artist A", 4, end, first=5)
    early = _songs("Artist A", 4, end - timedelta(minutes=24), first=1)
    between = _songs("Artist B", 2, end - timedelta(minutes=16))
    assert pm.detect_music_marathon(early + between + late, now)["titles"] == 8
    more = _songs("Artist B", 3, end - timedelta(minutes=15), step=3)
    assert pm.detect_music_marathon(early + more + late, now) is None, "three others: a mix"
    before = _songs("Artist A", 4, end - timedelta(hours=2), first=1)
    assert pm.detect_music_marathon(before + late, now) is None, "a pause ends the row"
    mix = [r for i in range(12) for r in _songs(f"Artist {i}", 1, end - timedelta(minutes=4 * i))]
    assert pm.detect_music_marathon(mix, now) is None


def test_the_same_artist_rests_a_week_and_the_next_one_gets_the_turn():
    now = datetime(2026, 9, 22, 20, 0)
    plays = _songs("Artist A", 9, now - timedelta(minutes=5)) + _songs("Artist B", 8, now - timedelta(minutes=60))
    assert pm.detect_music_marathon(plays, now)["artist"] == "Artist A", "the newest row first"
    asked = {"subjects": {"music_marathon:artist a": now - timedelta(days=3)}}
    assert pm.detect_music_marathon(plays, now, asked)["artist"] == "Artist B"


def _local_to_utc(local_dt):
    return to_utc(local_dt, BERLIN)


def test_the_morning_line_sums_up_last_night_and_only_in_the_morning():
    today = datetime(2026, 9, 22)
    ev = today - timedelta(days=1)
    entries = [
        _row("Anime V E5", "anime", _local_to_utc(datetime.combine(ev, time(20, 0))), series="Anime V", ep=5),
        _row("Anime V E6", "anime", _local_to_utc(datetime.combine(ev, time(20, 25))), series="Anime V", ep=6),
        _row("Film A", "movie", _local_to_utc(datetime.combine(ev, time(22, 0))), dur=10_000_000),
        _row("Some track", "music", _local_to_utc(datetime.combine(ev, time(15, 0))), series="Artist B", dur=200_000),   # afternoon: outside
        _row("Old", "anime", _local_to_utc(datetime.combine(ev - timedelta(days=3), time(21, 0))), series="Old", ep=1),      # days ago
    ]
    morning = _local_to_utc(datetime.combine(today, time(8, 30)))
    hit = pm.detect_last_night(entries, morning, zone=BERLIN)
    assert hit and hit["type"] == "last_night" and hit["date"] == "2026-09-22"
    assert "\"Anime V\": 2 episodes" in hit["summary"] and "the film \"Film A\"" in hit["summary"], hit["summary"]
    assert "Artist B" not in hit["summary"] and "Old" not in hit["summary"]
    assert hit["ended"] == "22:00" and hit["series"] == "Anime V"
    assert hit["parts"] == 2 and hit["titles"] == 2, "a series and a film: two titles"
    assert pm.detect_last_night(entries, _local_to_utc(datetime.combine(today, time(14, 0))), zone=BERLIN) is None, "afternoon: no morning line"
    asked = {"tracks": set(), "titles": set(), "series": {}, "subjects": {"last_night:2026-09-22": morning - timedelta(hours=1)}}
    assert pm.detect_last_night(entries, morning, asked, zone=BERLIN) is None, "one per day"
    assert pm.detect_last_night([], morning, zone=BERLIN) is None
    exp = pm._expiry_for(hit, morning, BERLIN)
    assert exp == _local_to_utc(datetime.combine(today, time(12, 0))), "gone by local noon"
    assert pm._expiry_for({"type": "rewatch"}, morning) == morning + timedelta(days=7)


def test_the_morning_line_is_the_members_morning_not_the_machines():
    # 07:30 UTC in November is 08:30 in Berlin (morning) - but 07:30 on a UTC
    # clock is morning too, so take 04:30 UTC: 05:30 in Berlin, night in UTC.
    ev = datetime(2026, 11, 8)
    entries = [_row("Ep 3", "anime", to_utc(datetime.combine(ev, time(21, 0)), BERLIN),
                    series="Anime AQ", ep=3)]
    early = datetime(2026, 11, 9, 4, 30)
    hit = pm.detect_last_night(entries, early, zone=BERLIN)
    assert hit and hit["date"] == "2026-11-09" and hit["weekday"] == "Monday", hit
    assert hit["ended"] == "21:00", "the play's time on the member's clock"
    assert hit["parts"] == 1 and hit["titles"] == 1, "one series, nothing else: one title"
    music = entries + [_row("Track", "music", to_utc(datetime.combine(ev, time(22, 0)), BERLIN),
                            series="Artist AE", dur=40 * 60_000)]
    hit = pm.detect_last_night(music, early, zone=BERLIN)
    assert hit["parts"] == 2 and hit["titles"] == 1, "music minutes are a part, not a title"
    assert pm.detect_last_night(entries, early, zone=ZoneInfo("UTC")) is None, "04:30 is no morning in UTC"
    # summer time: noon in Berlin is 10:00 UTC, not 11:00
    summer = datetime(2026, 7, 14, 6, 0)
    assert pm._expiry_for({"type": "last_night"}, summer, BERLIN) == datetime(2026, 7, 14, 10, 0)


def test_the_pick_puts_the_morning_line_right_after_a_watched_recommendation():
    now = datetime(2026, 9, 22, 6, 30)
    hits = [("rewatch", {"type": "rewatch"}), ("last_night", {"type": "last_night"})]
    assert pm._pick_trigger(hits, {}, now, random.Random(1))["type"] == "last_night"
    hits.append(("recommendation_followup", {"type": "recommendation_followup"}))
    assert pm._pick_trigger(hits, {}, now, random.Random(1))["type"] == "recommendation_followup"
    assert "last_night" in pm.TRIGGER_TYPE_NAMES, "the toggle exists in Settings → Notifications"


def test_load_asked_subjects_indexes_message_ids_per_subject():
    from unittest.mock import patch

    class Q:
        def __init__(self, rows): self.rows = rows
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return self.rows

    class S:
        def __init__(self, rows): self.rows = rows
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *a, **k): return Q(self.rows)

    rows = [("binge_episode", '{"series": "Anime V", "count": 4}', datetime(2026, 9, 20), 77),
            ("new_genre", '{"genre": "latin"}', datetime(2026, 9, 19), 76),
            ("binge_episode", '{"series": "Anime V", "count": 3}', datetime(2026, 9, 1), 42),
            ("track_obsession", '{"track": "good song"}')]                       # the old 2-tuple shape still parses
    with patch("src.services.proactive_messages.get_db_session", lambda: S(rows)):
        res = pm._load_asked_subjects(1)
    assert res["ids"]["series:anime v"] == [77, 42] and res["ids"]["new_genre:latin"] == [76]
    assert res["subjects"]["new_genre:latin"] == datetime(2026, 9, 19)
    assert "good song" in res["tracks"]


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    sys.exit(1 if fails else 0)
