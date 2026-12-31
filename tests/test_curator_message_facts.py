"""The curator's messages start from facts.

The reasoning in the messages could be flimsy and unclear. The causes, each
fixed here:
  * the detectors read only the newest few thousand plays - a couple of months
    of a heavy music listener, with a few videos among them - so "the 90 days
    before" was half empty and nearly every genre was new;
  * genres compared by leaf tag ("techno (peak time / driving)") and by
    plays (four plays of one album), not by family and by artists;
  * the model got a genre and a number, no titles, and filled the gap with
    an invented one, "[INSERT TITLE]" or a reason ("a mid-life crisis");
  * the trigger prompts themselves asked "Insomnia?", "Burned out?",
    "Going through something?" - a reason to guess at, never a fact.
The registers stay as each voice draws them (curator_voice.REGISTERS).
Every title and genre below is invented.

    python tests/test_curator_message_facts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores
from _checks import with_users

import asyncio
import random
from datetime import datetime, timedelta, timezone

connection = app_db()
with_users(connection.engine, 1)

from src.database.models import WatchHistoryEntry  # noqa: E402
from src.services import proactive_messages as pm  # noqa: E402
from src.services.genre_families import genre_keys  # noqa: E402

now = datetime(2026, 12, 3, 12, 0)


def row(kind, days_ago, title="T", artist=None, genres="", **kw):
    t = now - timedelta(days=days_ago, hours=kw.pop("hours", 0))
    return {"media_type": kind, "title": title, "series_title": artist, "genres": genres,
            "viewed_at": t, "last_viewed_at": t, "duration_ms": 1_000_000,
            "view_offset_ms": kw.pop("offset", 1_000_000), "completed": kw.pop("completed", True),
            "season": kw.pop("season", None), "episode": kw.pop("episode", None)}


# ── families ─────────────────────────────────────────────────────────────────
print("genre families")
check("a leaf tag counts under its family", genre_keys("techno (peak time / driving)") == {"electronic"})
check("a tag no family knows stands for itself", genre_keys("Drama, shoegaze") == {"drama", "shoegaze"})

# ── new genre ────────────────────────────────────────────────────────────────
print("new genre")
before = [row("music", 60 + i, "Song", f"Old DJ {i}", "Techno") for i in range(10)]
leaf = [row("music", i, "Song", f"New DJ {i % 3}", "techno (peak time / driving)") for i in range(1, 10)]
check("a new techno leaf in a techno library is not a new genre",
      pm.detect_new_genre(before + leaf, now) is None)
one_album = [row("music", i, f"Track {i}", "Only Band", "Bossa Nova") for i in range(1, 6)]
check("five plays of one artist are not a new genre", pm.detect_new_genre(before + one_album, now) is None)
three = [row("music", i, f"Track {i}", f"Band {i % 3}", "Bossa Nova") for i in range(1, 7)]
got = pm.detect_new_genre(before + three, now)
check("three artists of a family absent the 90 days before: a new genre, named by its artists",
      got and got["genre"] == "latin" and "3 different artists" in got["facts"][0]
      and "Band 1 (2)" in got["facts"][1], got)

# ── low completion ───────────────────────────────────────────────────────────
print("low completion")
long_run = ([row("anime", 20, "Ep", "Long Show", season=1, episode=e) for e in range(1, 12)]
            + [row("anime", 20, "Ep", "Long Show", season=1, episode=12, offset=100_000, completed=False)])
pilots = [row("show", 30, "Pilot", s, season=1, episode=1) for s in ("Show One", "Show Two")]
film = [row("movie", 25, "Some Film", offset=150_000, completed=False)]
got = pm.detect_low_completion(long_run + pilots + film, now)
check("one episode stopped early does not make an eleven-episode run 'dropped'",
      got and "Long Show" not in {d["title"] for d in got["dropped"]}, got)
check("...two pilots and a film stopped at 15% do, each with its facts",
      got["count"] == 3 and any("Some Film\" (film): stopped at 15%" in f for f in got["facts"])
      and any("Show One\" (show): 1 episode watched" in f for f in got["facts"]), got)
check("...each says what filled the gap: the long run and the film came after the pilots",
      any("Show One" in f and "since then 2 other shows or films watched" in f for f in got["facts"]), got)
alone = pm.detect_low_completion([row("show", 30, "P", "Quiet One", season=1, episode=1),
                                  row("show", 31, "P", "Quiet Two", season=1, episode=1)], now)
check("...and when nothing else was watched, it says so (the gap is no verdict on the show)",
      alone and any("Quiet One" in f and "nothing else watched since either" in f for f in alone["facts"]),
      alone)
check("a show left yesterday is not dropped yet",
      pm.detect_low_completion([row("show", 1, "P", "Fresh", season=1, episode=1),
                                row("show", 1, "P", "Fresh 2", season=1, episode=1)], now) is None)

# ── night owl ────────────────────────────────────────────────────────────────
print("night owl")
utc = timezone.utc
one_night = [row("music", 1, "Song", "Band", hours=9)]           # 03:00 UTC
check("one late play is no pattern", pm.detect_night_owl(one_night, now, zone=utc) is None)
two_nights = one_night + [row("music", 2, "Song", "Band", hours=9)]
got = pm.detect_night_owl(two_nights, now, zone=utc)
check("two nights: asked about the artist, with the nights, the hour and what played",
      got and got["media_title"] == "Band" and "on 2 of the last 7 nights" in got["facts"][0]
      and "03:00" in got["facts"][1] and "Band – Song (2)" in got["facts"][2], got)
check("an artist asked about stays out for 30 days, whichever track",
      pm.detect_night_owl(two_nights, now, {"subjects": {"night_owl:band": now - timedelta(days=3)}},
                          zone=utc) is None)

# ── genre rut ────────────────────────────────────────────────────────────────
print("genre rut")
one_show = [row("show", i, "Ep", "Long Drama", "Drama", season=1, episode=i) for i in range(1, 12)]
check("eleven episodes of one show are no genre rut", pm.detect_genre_rut(one_show, now) is None)
four = one_show + [row("movie", i, f"Drama Film {i}", None, "Drama") for i in range(1, 4)]
got = pm.detect_genre_rut(four, now)
check("four different titles, all one genre: a rut, with the titles",
      got and got["count"] == 4 and "Long Drama (11)" in got["facts"][1], got)
from zoneinfo import ZoneInfo  # noqa: E402
check("on the member's clock: 04:00 UTC is 05:00 in Berlin, morning, not night",
      pm.detect_night_owl([row("music", 1, "S", "B", hours=8), row("music", 2, "S", "B", hours=8)],
                          now, zone=ZoneInfo("Europe/Berlin")) is None)

# ── history deep dive ────────────────────────────────────────────────────────
print("history deep dive")
phase = [row("music", 80 + i, f"Song {i}", "Phase Band") for i in range(6)]
single = [row("music", 90, "One Song", "Once Band")]
still = [row("music", 70 + i, "S", "Still Band") for i in range(6)] + [row("music", 3, "S", "Still Band")]
got = pm.detect_history_deep_dive(phase + single + still, now, rng=random.Random(1))
check("a stretch they left: five plays or more then, none since",
      got and got["title"] == "Phase Band" and got["facts"][0].startswith("6 plays between")
      and "nothing of it since (80 days)" in got["facts"][1], got)
check("not one old play, not an artist still played",
      pm.detect_history_deep_dive(single + still, now, rng=random.Random(1)) is None)

# ── the prompt ───────────────────────────────────────────────────────────────
print("prompt")
trig = dict(pm.detect_new_genre(before + three, now), register="curious")
prompt = pm._compose_prompt(trig, "")
check("the facts go into the prompt, with 'only these'",
      "FACTS (all that is known):\n- 3 different artists" in prompt
      and "Use only these facts and the ones above; add no other titles, artists, numbers or reasons." in prompt)
for t, extra in (("genre_absence", {"genre": "jazz", "total_watched": 20, "days_absent": 40}),
                 ("low_completion", {"dropped": [{"title": "A"}], "count": 2}),
                 ("new_genre", {"genre": "jazz", "count": 9}),
                 ("night_owl", {"media_title": "A", "context": "x"}),
                 ("genre_rut", {"genre": "drama", "count": 10}),
                 ("attention_deficit", {"titles": ["A", "B"]})):
    p = pm._compose_prompt(dict({"type": t, "register": "curious"}, **extra), "")
    check(f"{t}: the prompt asks about the titles, not the person's mood, sleep or life",
          not any(w in p for w in ("Insomnia", "Burned out", "mood thing", "Going through something",
                                   "comfort zone", "Wrong mood", "the day?")), p)

quit4 = pm._compose_prompt({"type": "attention_deficit", "titles": ["A", "B"], "register": "curious"}, "")
check("four quit titles: the prompt says what was measured, a share and no minutes",
      "before 15 percent" in quit4 and "minute" not in quit4, quit4)

# ── what the detectors read ──────────────────────────────────────────────────
print("history window")
real_now = datetime.now(timezone.utc).replace(tzinfo=None)
with connection.get_db_session() as db:
    for i in range(5):
        db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=f"r{i}", title=f"Recent {i}", media_type="music",
                                 viewed_at=real_now - timedelta(days=i + 1)))
    db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="s", title="Old song", media_type="music",
                             viewed_at=real_now - timedelta(days=200)))
    db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="f", title="Old film", media_type="movie",
                             viewed_at=real_now - timedelta(days=300)))
    db.commit()
seen = {}
real_rr = pm.run_read


async def capture(fn, *a, **kw):
    if fn is pm._run_all_triggers:
        seen["entries"] = a[0]
        seen["digest"] = kw.get("digest")
        return None
    return await real_rr(fn, *a, **kw)
pm.run_read = capture
try:
    asyncio.run(pm._generate_messages(1))
finally:
    pm.run_read = real_rr
titles = [e["title"] for e in seen.get("entries", [])]
check("all of the last 120 days, then older films and shows, newest first",
      titles == [f"Recent {i}" for i in range(5)] + ["Old film"], titles)

# ── the long view (services/play_digest) ─────────────────────────────────────
print("play digest")
import json  # noqa: E402
import sqlite3  # noqa: E402

from src.services import play_digest as pd  # noqa: E402
from src.services.app_state import get_state  # noqa: E402

stored = json.loads(get_state(pd.STATE_KEY.format(1)) or "{}")
check("the run builds the digest from the whole history and keeps it for a day",
      seen.get("digest") is not None and stored.get("built") == seen["digest"]["built"], stored)

mem = sqlite3.connect(":memory:")
mem.execute("create table watch_history (user_id, media_type, title, series_title, season, episode, "
            "viewed_at, completed, genres)")


def play(kind, title, artist, when, genres="", season=None, episode=None, completed=1):
    mem.execute("insert into watch_history values (1,?,?,?,?,?,?,?,?)",
                (kind, title, artist, season, episode, str(when), completed, genres))


for i in range(30):                                     # 2024: a stretch, then nothing
    play("music", f"Song {i}", "Gone Band", datetime(2024, 3 + i % 4, 1 + i % 20), "Post-Punk")
for i in range(12):                                     # always there
    play("music", f"Hit {i}", "Steady Band", now - timedelta(days=5 * i + 1), "Indie Rock")
play("movie", "A Film", None, datetime(2025, 2, 1))
play("movie", "A Film", None, datetime(2025, 8, 1))
for e in range(1, 5):
    play("anime", f"Ep {e}", "Old Anime", datetime(2025, 1, e), "Action", season=1, episode=e)


def ex(sql, params):
    return mem.execute(sql, params).fetchall()


d = pd.build(ex, 1, now)
phases = {ph["subject"]: ph for ph in d["phases"]}
check("stretches: an artist with 20+ plays, a series with 3+ episodes, a finished film",
      set(phases) == {"Gone Band", "Old Anime", "A Film"}, sorted(phases))
g = phases["Gone Band"]
check("...with how much, from when to when and the peak month",
      g["plays"] == 30 and g["first"] == "2024-03" and g["until"] == "2024-06" and g["peak_plays"] >= 7, g)
check("families over the whole history, by family", d["families"]["rock"]["plays"] == 42
      and d["families"]["rock"]["subjects"] == 2, d["families"])
check("as of a moment: nothing after it counts",
      pd.build(ex, 1, datetime(2024, 4, 1))["families"]["rock"]["plays"] < 30)

line = pd.subject_line(ex, 1, "music", "Steady Band", now)
check("one subject's line: plays, since when, the last 90 days", line.startswith("12 plays since ")
      and line.endswith("12 in the last 90 days"), line)
check("...a film: how often and when", pd.subject_line(ex, 1, "movie", "A Film", now)
      == "watched 2 times, first 2025-02-01, last 2025-08-01")
check("...a series, show or anime alike", pd.subject_line(ex, 1, "show", "Old Anime", now)
      == "4 episodes watched between 2025-01 and 2025-01-04")

got = pm.detect_history_deep_dive([row("music", 2, "Hit", "Steady Band")], now, None, random.Random(3), d)
check("the history question takes an ended stretch from the digest, with its span",
      got and got["title"] in {"Gone Band", "Old Anime", "A Film"}
      and "nothing of it since" in got["facts"][1], got)
got = pm.detect_history_deep_dive([], now, None, random.Random(3),
                                  {"phases": [dict(g, last=str(now - timedelta(days=70)))]})
check("...not one paused for two months (half a year without a play ends it)", got is None, got)

recent_rock = [row("music", i, "Hit", "Steady Band", "Indie Rock") for i in range(1, 4)]
fam = {"families": {"german": {"plays": 4000, "subjects": 90, "top": [["Steady Band", 900]],
                               "last": "2026-05-01T00:00:00", "kinds": ["music"]},
                    "jazz": {"plays": 300, "subjects": 12, "top": [["Some Trio", 80]],
                             "last": "2026-06-01T00:00:00", "kinds": ["music"]}}}
got = pm.detect_genre_absence(recent_rock, now, None, fam)
check("a gap from the whole history, skipping a tag whose artists still play",
      got and got["genre"] == "jazz" and got["total_watched"] == 300
      and "300 plays of jazz from 12 artists" in got["facts"][0], got)

trig = {"type": "music_marathon", "artist": "Steady Band", "titles": 9}
check("every message about one subject gets its long view",
      pm.long_view_target(trig) == ("music", "Steady Band")
      and pm.long_view_target({"type": "binge_episode", "series": "S"}) == ("show", "S")
      and pm.long_view_target({"type": "low_completion"}) is None)


# ── a genre that was big, went quiet, and is back ───────────────────────────
print("genre return")
for i in range(110):                                    # 2023: a big trip-hop stretch
    play("music", f"Mist {i}", "Mist Band", datetime(2023, 1 + i % 12, 1 + i % 25), "Trip-Hop, Downtempo")
play("music", "Mist again", "Mist Band", now - timedelta(days=200), "Trip-Hop")
for i in range(110):                                    # techno: every month, never quiet
    play("music", f"Beat {i}", "Busy DJ", now - timedelta(days=3 * i + 40), "Techno")
d2 = pd.build(ex, 1, now)
check("a tag with 100+ plays and almost none in the last year is dormant, with who played it",
      "trip-hop" in d2["dormant"] and d2["dormant"]["trip-hop"]["year"] == 1
      and d2["dormant"]["trip-hop"]["top"] == ["Mist Band"], d2.get("dormant"))
check("a tag played all year is not", "techno" not in d2["dormant"])
back = [row("music", i, f"New mist {i}", "Mist Band", "Trip-Hop") for i in range(1, 5)]
got = pm.detect_new_genre(back + [row("music", 50, "x", "Busy DJ", "Electronic")], now, None, d2)
check("its return this month is the news, with the numbers then and now",
      got and got.get("comeback") and got["genre"] == "trip-hop"
      and got["facts"][0].startswith("trip-hop: 4 plays in the last 30 days")
      and "earlier: 110 plays, most by Mist Band" in got["facts"][2], got)
busy = {"dormant": {"trip-hop": dict(d2["dormant"]["trip-hop"], year=40)}}
check("...not when the months before were not quiet (40 plays is no pause)",
      pm.detect_new_genre(back, now, None, busy) is None)
check("...but not on two plays", pm.detect_new_genre(back[:2], now, None, d2) is None)
check("...and no return without the digest", pm.detect_new_genre(back, now, None, None) is None)
p_back = pm._compose_prompt(dict(got, register="curious"), "")
check("the prompt asks what brought them back, not what is new", "is back in the user's plays" in p_back)
p_hist = pm._compose_prompt({"type": "history_deep_dive", "register": "dry", "title": "Gone Band",
                             "media_type": "music", "genres": "", "viewed_at": "2024-06-01T00:00:00",
                             "facts": ["30 plays 2024-03 to 2024-06"]}, "")
check("the history question says when the stretch was", "saying when it was" in p_hist)

check.done()
