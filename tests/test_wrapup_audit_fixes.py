"""The Wrap-Up audit of 2026-12-03, first batch: what was timed, attributed
and checked wrongly, each as the behaviour that replaced it.

* the facts' hash is of the numbers, not of the window's clock readings;
* the weekly story is weekly, and one whose numbers did not move stays;
* a year's "same span before" exists on 29 February;
* the hero is the most played song the server can play, with a next one;
* fanart.tv is asked for the most heard artists, not the alphabet's first;
* a slide carries its card's medium, and its titles are titles of the story;
* the writer's checks: a title as it is written, the period's year, a German
  date, German number words and bounds, a rendering that says what is true.

Every title and name invented.

    python tests/test_wrapup_audit_fixes.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src.routers import wrapup as wr  # noqa: E402
from src.services import wrapup_insights as wi  # noqa: E402
from src.services import wrapup_openings as wo  # noqa: E402
from src.services import wrapup_store as store  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402
from src.services import wrapup_story as st  # noqa: E402
from src.services import wrapup_writer as ww  # noqa: E402
from src.services.wrapup_facts import Period, facts_hash  # noqa: E402

# ── the hash ────────────────────────────────────────────────────────────────
base = {"scope": "all", "tempo": {"hours": 12.5},
        "period": {"key": "30d", "label": "Last 30 days", "closed": False,
                   "start": "2026-11-03T10:00:00", "end": "2026-12-03T10:00:00"}}
later = {**base, "period": {**base["period"], "start": "2026-11-03T10:20:00", "end": "2026-12-03T10:20:00"}}
check("the same numbers twenty minutes later are the same numbers", facts_hash(base) == facts_hash(later))
check("...another number is another hash", facts_hash({**base, "tempo": {"hours": 13.0}}) != facts_hash(base))
check("...and a period that closed is another one",
      facts_hash({**base, "period": {**base["period"], "closed": True}}) != facts_hash(base))
check("the hash leaves the facts as they were", "start" in base["period"])

# ── the weekly story ────────────────────────────────────────────────────────
row = {"story": {"fmt": ww.STORY_FMT}, "story_at": "2026-10-10T00:00:00", "story_source": "llm",
       "story_hash": "a", "facts_hash": "b"}
check("three days old with newer numbers: not due - a rolling window's numbers move every day",
      st.due_wrapups(lambda s, p: row, datetime(2026, 10, 13)) == [])
check("...eight days old: due", ("all", "30d") in st.due_wrapups(lambda s, p: row, datetime(2026, 10, 18)))
check("written ahead, a story for exactly these numbers stays", st._unmoved(row, {"facts_hash": "a"}))
check("...not one for other numbers, a stand-in, an old format, or none",
      not st._unmoved(row, {"facts_hash": "b"})
      and not st._unmoved({**row, "story_source": "fallback"}, {"facts_hash": "a"})
      and not st._unmoved({**row, "story": {"fmt": 1}}, {"facts_hash": "a"})
      and not st._unmoved(None, {"facts_hash": "a"}))
check("only the periods refreshed week by week may keep an unmoved story",
      st._weekly("30d") and st._weekly("year:2026") and not st._weekly("month:2026-11"))

# ── 29 February ─────────────────────────────────────────────────────────────
leap = Period("year:2028", datetime(2028, 1, 1), datetime(2028, 2, 29, 12), "2028 in review", False)
check("on 29 February the year before ends on its 28th",
      leap.previous == (datetime(2027, 1, 1), datetime(2027, 2, 28, 12)), leap.previous)

# ── renderings that say what is true ────────────────────────────────────────
check("340 days are months, not over a year", "over a year" not in wi.say_days(340) and "eleven months" in wi.say_days(340))
check("412 days are over a year; 800 over two years",
      "over a year" in wi.say_days(412) and "over two years" in wi.say_days(800), wi.say_days(800))

# ── where the clip starts ───────────────────────────────────────────────────
curve = [-40.0] * 128
for i in range(118, 128):                     # the loudest part is the very end
    curve[i] = -5.0
start = ws.loudest_start(curve, 200.0)
check("a song whose loudest part is its end still has most of a minute left",
      200.0 - start >= ws.MIN_TAIL_S, start)

# ── the hero and the artists' pictures ──────────────────────────────────────
H = 3_600_000
MB = "0a1b2c3d-0000-4000-8000-00000000000{}"
with conn.get_db_session() as db:
    u = User(plex_user_id="aud-1", plex_username="Listener", timezone="Europe/Berlin")
    db.add(u)
    db.commit()
    UID = u.id
    at = datetime(2026, 11, 3, 20, 0)

    def play(n, **kw):
        for k in range(n):
            db.add(WatchHistoryEntry(**{"user_id": UID, "plex_user_id": "aud-1", "media_type": "music",
                                        "duration_ms": H // 20, "view_offset_ms": H // 20, "completed": True,
                                        "viewed_at": at + timedelta(minutes=5 * k + len(db.new)), **kw}))
    # the most played song: mostly from the import, a few times from the server
    play(9, plex_item_id="spotify:track:abc", title="Elsewhere", series_title="Zephyr Lane", source="spotify",
         artist_mbid=MB.format(1))
    play(2, plex_item_id="901", title="Elsewhere", series_title="Zephyr Lane", artist_mbid=MB.format(1))
    play(6, plex_item_id="902", title="Glass Harbour", series_title="Mira Vale", artist_mbid=MB.format(2))
    play(4, plex_item_id="903", title="Low Lanterns", series_title="Aster Bay", artist_mbid=MB.format(3))
    play(3, plex_item_id="spotify:track:xyz", title="Nowhere", series_title="Nobody Here", source="spotify")
    db.commit()

picks = ws.pick(UID, "music", "year:2026", now=datetime(2026, 12, 1))
check("the hero is the most played song, by the id the server knows it by",
      picks["hero"] == {"key": "901", "title": "Elsewhere", "artist": "Zephyr Lane"}, picks["hero"])
check("...the next most played stand by, a song the server never had is none of them",
      [t["key"] for t in picks["hero_alts"]] == ["902", "903"], picks["hero_alts"])
check("the artists' ids come most heard first, not by the alphabet",
      list(picks["mbids"]) == ["Zephyr Lane", "Mira Vale", "Aster Bay"], list(picks["mbids"]))

# ── a slide's medium, a card's titles ───────────────────────────────────────
cards = {"I01": {"id": "I01", "slide": "rhythm", "kind": "rhythm", "score": 0.7, "why": "w",
                 "refs": ["Starfall Archive"], "media_type": "anime"},
         "I02": {"id": "I02", "slide": "music", "kind": "identity", "score": 0.6, "why": "w",
                 "refs": [], "media_type": "music"},
         "I03": {"id": "I03", "slide": "open", "kind": "contrast", "score": 0.5, "why": "w", "refs": []}}
idx = {"items": {"T1": {"title": "Harbour Lights", "media_type": "show", "poster": None}}, "clusters": {}}
edit = {"arc": ["I01", "I02", "I03"], "archetype_title": "A", "archetype_subhead": "s", "share_line": "l",
        "next_pick": ""}
written = {k: ("h", "text.") for k in ("I01", "I02", "I03", "ROAST", "TOAST")}
story = ww.assemble(edit, written, {k: "llm" for k in written}, cards, idx)
slides = {s["id"]: s for s in story["slides"]}
ref = slides["I01"]["item_refs"][0]
check("a title only a card names becomes a title of the story, with the card's medium",
      idx["items"][ref] == {"title": "Starfall Archive", "media_type": "anime", "poster": None}, idx["items"])
check("every slide carries its card's medium",
      [slides[k].get("media_type") for k in ("I01", "I02", "I03")] == ["anime", "music", None])
whole = st.finish_story(story, {**idx, "picks": {}})
check("the music tab gets the mood slide, which names no title",
      [s["id"] for s in st.slice_story(whole, "music")["slides"]] == ["I02"])
check("...the anime tab the ritual, and a slide about everything is in no medium's tab",
      [s["id"] for s in st.slice_story(whole, "anime")["slides"]] == ["I01"]
      and st.slice_story(whole, "movie") is None)

# ── the writer's checks ─────────────────────────────────────────────────────
C = [{"id": "I01", "claim": "You rated Night Ferry 9; the community gives it 6.4 (2,100 votes).",
      "values": {"you": 9, "community": 6.4}, "say": {"votes": ["2,100 votes"]}, "refs": ["Night Ferry"],
      "slots": {}},
     {"id": "I02", "claim": "8 Folgen Starfall Archive am Stück, am 14.10.2026.", "values": {"episodes": 8},
      "say": {"episodes": ["8 Folgen"]}, "refs": ["Starfall Archive"], "slots": {"date": "2026-10-14"}},
     {"id": "I03", "claim": "Sunday evenings were Harbour Lights: 26 of 26 weeks.",
      "values": {"weeks": 26, "of_weeks": 26, "hours": 20.5}, "say": {"hours": ["20.5 hours over 26 weeks"]},
      "refs": ["Harbour Lights"], "slots": {}}]
ev = ww.evidence(C, {})
LIB = ["Community", "Night Ferry", "Starfall Archive", "Harbour Lights"]


def faults(text, own, free=()):
    return ww.check_section(text, "", [own], ev, LIB, free=free)


check("\"the community gives it 6.4\" does not name the series Community",
      faults("The community gives Night Ferry 6.4 [I01].", "I01") == [])
check("...the series by its name, uncited, still does",
      any("Community" in f for f in faults("You would rather watch Community [I01].", "I01")))
check("the period's own year may be said; another year may not",
      faults("Your 2026 had Night Ferry at 9 [I01].", "I01", free={"2026"}) == []
      and faults("Your 2019 had Night Ferry at 9 [I01].", "I01", free={"2026"}) != [])
check("a German date said in words is the card's date",
      faults("Am 14. Oktober liefen 8 Folgen Starfall Archive [I02].", "I02") == [])
check("...another day is not", faults("Am 17. Oktober liefen 8 Folgen Starfall Archive [I02].", "I02") != [])
check("a German number word is read as a number",
      ww.numerals("neunzig Stunden, dreihundertzwanzig Folgen, einundzwanzig Tage") == {"90", "320", "21"}
      and any("90" in f for f in faults("Neunzig Folgen Starfall Archive [I02].", "I02")))
check("...a century and an article are no numbers", ww.numerals("ein Jahrhundert, eine Folge") == set())
check("a German bound is a bound: \"über 100\" needs more than a hundred, \"Hunderte\" two hundred",
      any("über 100" in f.lower() for f in faults("Über 100 Folgen Starfall Archive [I02].", "I02"))
      and any("Hunderte" in f for f in faults("Hunderte Folgen Starfall Archive [I02].", "I02")))
check("a bound whose number is the card's own is the card's wording",
      faults("Harbour Lights held 20.5 hours over 26 weeks [I03].", "I03") == [])

# ── batch 2 ─────────────────────────────────────────────────────────────────
# a closed period thaws when a play inside it arrives later
who = SimpleNamespace(id=UID, is_admin=False)
asyncio.run(wr.attach_posters({}))             # nothing to fetch: no network in what follows
wr.attach_posters = lambda facts: asyncio.sleep(0)
nov, _ = asyncio.run(wr.current_facts(who, "music", "month:2026-11"))
plays0 = nov["tempo"]["plays"]
again, _ = asyncio.run(wr.current_facts(who, "music", "month:2026-11"))
check("a closed month's facts are kept as they are", again["generated_at"] == nov["generated_at"])
with conn.get_db_session() as db:
    db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="music", plex_item_id="904",
                             title="Late Train", series_title="Mira Vale", duration_ms=H // 20,
                             view_offset_ms=H // 20, completed=True, viewed_at=datetime(2026, 11, 20, 9, 0)))
    db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="music", plex_item_id="905",
                             title="This Month", series_title="Mira Vale", duration_ms=H // 20,
                             view_offset_ms=H // 20, completed=True, viewed_at=datetime(2026, 12, 2, 9, 0)))
    db.commit()
thawed, _ = asyncio.run(wr.current_facts(who, "music", "month:2026-11"))
check("...until a play inside it arrives later (an import): then they are built again",
      thawed["tempo"]["plays"] == plays0 + 1, (plays0, thawed["tempo"]["plays"]))
check("a play after the month does not thaw it",
      asyncio.run(wr.current_facts(who, "music", "month:2026-11"))[0]["generated_at"] == thawed["generated_at"])
check("the watermark is no number of the story",
      facts_hash({**thawed, "watermark": 0}) == thawed["facts_hash"])


# stored numbers at once, new ones behind the answer
def _age(scope, period, hours):
    with conn.get_db_session() as db:
        from src.database.models import Wrapup
        r = db.query(Wrapup).filter(Wrapup.user_id == UID, Wrapup.scope == scope, Wrapup.period_key == period).one()
        r.facts_at = datetime.utcnow() - timedelta(hours=hours)
        db.commit()


async def _page_open():
    first, _ = await wr.current_facts(who, "music", "year:2026")          # computed: nothing stored
    await asyncio.get_running_loop().run_in_executor(None, _age, "music", "year:2026", 2)
    served, _ = await wr.current_facts(who, "music", "year:2026", stale_ok=True)
    busy = wr.refreshing(UID, "music", "year:2026")
    for _ in range(200):
        if not wr.refreshing(UID, "music", "year:2026"):
            break
        await asyncio.sleep(0.05)
    after = store.load(UID, "music", "year:2026")
    await asyncio.get_running_loop().run_in_executor(None, _age, "music", "year:2026", 48)
    old, _ = await wr.current_facts(who, "music", "year:2026", stale_ok=True)
    return first, served, busy, after, old
first, served, busy, after, old = asyncio.run(_page_open())
check("two hours old: the page gets the stored numbers at once",
      served["generated_at"] == first["generated_at"] and busy)
check("...and they are made new behind the answer",
      after["facts"]["generated_at"] != first["generated_at"] and not wr.refreshing(UID, "music", "year:2026"))
check("two days old: computed first, nothing that old is shown",
      old["generated_at"] not in (first["generated_at"], after["facts"]["generated_at"]))

# the opening: where the member watched, never a spoiler
THEMES = [
    {"type": "OP", "sequence": 1, "entries": [
        {"version": 2, "episodes": "8-13", "spoiler": True, "nsfw": False,
         "videos": {"nodes": [{"link": "https://v.animethemes.moe/Starfall-OP1v2.webm", "resolution": 720, "nc": True}]}},
        {"version": 1, "episodes": "1-13", "spoiler": False, "nsfw": False,
         "videos": {"nodes": [{"link": "https://v.animethemes.moe/Starfall-OP1.webm", "resolution": 1080, "nc": False}]}}]},
    {"type": "OP", "sequence": 2, "entries": [
        {"version": 1, "episodes": "14-25, 27", "spoiler": False, "nsfw": False,
         "videos": {"nodes": [{"link": "https://v.animethemes.moe/Starfall-OP2.webm", "resolution": 720, "nc": True}]}}]},
    {"type": "OP", "sequence": 3, "entries": [
        {"version": 1, "episodes": "28-", "spoiler": False, "nsfw": True,
         "videos": {"nodes": [{"link": "https://v.animethemes.moe/Starfall-OP3.webm", "resolution": 720, "nc": True}]}}]},
]
check("the first opening's first version, though a later one marked as a spoiler looks better",
      wo.pick_video(THEMES)["link"].endswith("Starfall-OP1.webm"))
check("watched in the second cour: its opening",
      wo.pick_video(THEMES, 20)["link"].endswith("Starfall-OP2.webm")
      and wo.pick_video(THEMES, 27)["sequence"] == 2 and wo.pick_video(THEMES, 5)["sequence"] == 1)
check("an episode no opening lists, or one whose opening is not safe for work: the first that is",
      wo.pick_video(THEMES, 26)["sequence"] == 1 and wo.pick_video([THEMES[2], THEMES[1]], 30)["sequence"] == 2)
check("only spoilers: no opening", wo.pick_video([{**THEMES[0], "entries": THEMES[0]["entries"][:1]}]) is None)
check("a signed opening link names the id and the episode, and nothing else passes",
      wo.opening_key(16498, 20) == "16498e20" and wo.opening_key(16498) == "16498"
      and wo.OPENING_KEY.fullmatch("16498e20") and not wo.OPENING_KEY.fullmatch("16498e")
      and not wo.OPENING_KEY.fullmatch("../x"))
exp = 4102444800
check("...and is signed as such",
      ws.verify(UID, "opening", "16498e20", exp, ws.sign(UID, "opening", "16498e20", exp))
      and not ws.verify(UID, "opening", "16498e21", exp, ws.sign(UID, "opening", "16498e20", exp))
      and not ws.verify(UID, "track", "16498e20", exp, ws.sign(UID, "track", "16498e20", exp)))

# a film and an artist of one name are two titles of the story
sheet, idx2 = st.render_fact_sheet({"period": {"label": "x"}, "top": [
    {"title": "Ghost Light", "media_type": "movie", "hours": 2.0, "plays": 1},
    {"title": "Ghost Light", "media_type": "music", "hours": 5.0, "plays": 90}]})
check("the same name in two media: two refs, each with its medium",
      sorted(v["media_type"] for v in idx2["items"].values() if v["title"] == "Ghost Light") == ["movie", "music"])

# a remake and its original share a title: the one that was played
from src.database.models import MediaIdentity  # noqa: E402
from src.services.wrapup_facts import _identities  # noqa: E402
with conn.get_db_session() as db:
    db.add(MediaIdentity(plex_rating_key="5001", media_type="movie", title="The Long Tide", year=1974, tmdb_id=11))
    db.add(MediaIdentity(plex_rating_key="5002", media_type="movie", title="The Long Tide", year=2021, tmdb_id=22))
    db.commit()
    by_tmdb = _identities(db, [{"title": "The Long Tide", "media_type": "movie", "tmdb_id": 22}])[("the long tide", "movie")].year
    by_item = _identities(db, [{"title": "The Long Tide", "media_type": "movie", "plex_item_id": "5002"}])[("the long tide", "movie")].year
    plain = _identities(db, [{"title": "The Long Tide", "media_type": "movie"}])[("the long tide", "movie")].year
check("two films of one title: the one the plays name, by its TMDB id or by its item",
      (by_tmdb, by_item, plain) == (2021, 2021, 1974), (by_tmdb, by_item, plain))

check.done()
