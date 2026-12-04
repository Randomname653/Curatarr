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

# ── the playlist: the period's most played songs ────────────────────────────
with conn.get_db_session() as db:
    # skipped fifty times: no top song
    for k in range(50):
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="music", source="spotify",
                                 plex_item_id="spotify:track:skp", title="Skipped", series_title="Zephyr Lane",
                                 view_offset_ms=4000, completed=False, viewed_at=at + timedelta(days=9, minutes=k)))
    db.commit()
songs = ws.playlist_tracks(UID, "music", "year:2026", now=datetime(2026, 12, 1))
check("the playlist holds the most played songs, most played first, by the server's id where there is one",
      [(s["track"], s["key"], s["plays"]) for s in songs]
      == [("Elsewhere", "901", 11), ("Glass Harbour", "902", 6), ("Low Lanterns", "903", 4), ("Nowhere", None, 3)],
      songs)
check("...a song only ever skipped is none of them", "Skipped" not in [s["track"] for s in songs])
with conn.get_db_session() as db:
    # the library was rebuilt: the old plays keep an id the server no longer has
    for k, (key, day) in enumerate([("950", 1), ("950", 2), ("120", 20), ("120", 21)]):
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="music", plex_item_id=key,
                                 title="Rebuilt", series_title="Aster Bay", duration_ms=H // 20,
                                 view_offset_ms=H // 20, completed=True, viewed_at=datetime(2026, 10, day, 9, k)))
    db.commit()
check("a song played under two ids of the server goes by the newest play's (the old one is gone)",
      [s["key"] for s in ws.playlist_tracks(UID, "music", "year:2026", now=datetime(2026, 12, 1))
       if s["track"] == "Rebuilt"] == ["120"])
check("...as many as asked for, and none outside music",
      len(ws.playlist_tracks(UID, "music", "year:2026", n=2, now=datetime(2026, 12, 1))) == 2
      and ws.playlist_tracks(UID, "movie", "year:2026", now=datetime(2026, 12, 1)) == [])

# ids of a library since rebuilt: asked in one request, the dead ones left out
import httpx  # noqa: E402
from src.services import plex_playlists as pp  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402

asked = []


def _plex(request):
    ids = request.url.path.rsplit("/", 1)[1].split(",")
    asked.append(ids)
    have = [i for i in ids if i in ("901", "903")]
    if not have:
        return httpx.Response(404)
    return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": i} for i in have]}})


async def _ask(keys):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_plex)) as client:
        return await PlexAdapter("http://plex.test", "tok").items_alive(client, keys)
alive = asyncio.run(_ask(["901", "902", "903"]))
check("the server is asked once for all ids and names the ones it still has",
      alive == {"901", "903"} and asked == [["901", "902", "903"]], (alive, asked))
check("...only dead ids: none (the server answers 404, not an empty list)", asyncio.run(_ask(["902"])) == set())
check("a server that cannot be asked holds nothing up: the ids count as alive, an import's id is no id",
      asyncio.run(pp.keys_alive(["901", "902", "spotify:track:x"])) == {"901", "902"})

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
_attach = wr.attach_posters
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

# each medium's five carry their place among everything; a cover is kept by medium and title
from src.services.wrapup_facts import top_by_type  # noqa: E402
with conn.get_db_session() as db:
    for k in range(3):
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="movie", plex_item_id="7001",
                                 title="Mira Vale", duration_ms=2 * H, view_offset_ms=2 * H, completed=True,
                                 viewed_at=datetime(2026, 8, 1 + k, 20, 0)))      # a film named like an artist
    db.commit()
tops = top_by_type(UID, "all", "year:2026", now=datetime(2026, 12, 4))
check("a medium's titles carry their place among everything played, by hours",
      [(x["title"], x["overall"]) for x in tops["movie"]] == [("Mira Vale", 1)]
      and all(x["overall"] > 1 for x in tops["music"]), tops)
check("...one medium alone has no such place",
      all("overall" not in x for x in top_by_type(UID, "music", "year:2026", now=datetime(2026, 12, 4))["music"]))
facts_p = {"top": [{"title": "Mira Vale", "media_type": "movie", "hours": 6.0, "tmdb_id": 5},
                   {"title": "Mira Vale", "media_type": "music", "hours": 0.3},
                   {"title": "Harbour Lights", "media_type": "show", "hours": 2.0}],
           "posters": {"Harbour Lights": "https://img.example/own.jpg"}}
check("a film and an artist of one name are two pictures to fetch",
      list(wr.poster_wants(facts_p)) == [("Mira Vale", "movie"), ("Mira Vale", "music"), ("Harbour Lights", "show")])
import src.routers.recommendations as _recs  # noqa: E402


async def _fake_fetch(title, media_type, tmdb_id=None, mbid=None):
    return f"https://img.example/{media_type}.jpg", None
_real_fetch, _recs._fetch_tmdb = _recs._fetch_tmdb, _fake_fetch
asyncio.run(_attach(facts_p))
_recs._fetch_tmdb = _real_fetch
check("...each kept under its medium, the page's by-name map as before, a row's own picture not fetched again",
      facts_p["posters_mt"] == {"movie:Mira Vale": "https://img.example/movie.jpg",
                                "music:Mira Vale": "https://img.example/music.jpg",
                                "show:Harbour Lights": "https://img.example/own.jpg"}
      and facts_p["posters"]["Mira Vale"] == "https://img.example/movie.jpg", facts_p)
check("the pictures are no numbers of the story",
      facts_hash({"a": 1, "posters_mt": {"x": "y"}}) == facts_hash({"a": 1}))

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

# ── a period's own calendar days ────────────────────────────────────────────
from zoneinfo import ZoneInfo  # noqa: E402
from src.services.wrapup_facts import period_days, resolve_period  # noqa: E402
berlin = ZoneInfo("Europe/Berlin")
check("a closed year is 1 January to 31 December, whatever the member's clock",
      period_days(resolve_period("year:2025", datetime(2026, 12, 4), berlin), berlin) == ("2025-01-01", "2025-12-31"))
check("a member's month is their own days, though its window begins the evening before in UTC",
      period_days(resolve_period("month:2026-11", datetime(2026, 12, 4), berlin), berlin) == ("2026-11-01", "2026-11-30"))
check("a year still running ends on the member's own today: half past midnight in Berlin is already the 4th",
      period_days(resolve_period("year:2026", datetime(2026, 12, 3, 23, 30), berlin), berlin) == ("2026-01-01", "2026-12-04"))
check("the calendar days are no numbers of the hash (the last one moves every day)",
      facts_hash({"period": {"key": "30d", "first_day": "a", "last_day": "b"}})
      == facts_hash({"period": {"key": "30d", "first_day": "c", "last_day": "d"}}))
check("the sound of a closed period is asked again after a night, after a week once nothing was added",
      wr._sound_due("music", {"music": {"x": 1}, "extras": {"sound_at": (datetime.utcnow() - timedelta(days=2)).isoformat()}})
      and not wr._sound_due("music", {"music": {"x": 1}, "extras": {
          "sound_idle": True, "sound_at": (datetime.utcnow() - timedelta(days=2)).isoformat()}})
      and wr._sound_due("music", {"music": {"x": 1}, "extras": {
          "sound_idle": True, "sound_at": (datetime.utcnow() - timedelta(days=8)).isoformat()}})
      and not wr._sound_due("movie", {"extras": {}}))

# ── the remaining audit findings ────────────────────────────────────────────
from collections import namedtuple  # noqa: E402
from src.services import wrapup_narrative as wn  # noqa: E402
from src.services.wrapup_facts import build_wrapup_facts  # noqa: E402

with conn.get_db_session() as db:
    def song(n, title, artist, album, at, done=True, key="spotify:track:q"):
        for k in range(n):
            db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", media_type="music", source="spotify",
                                     plex_item_id=key, title=title, series_title=artist, album=album,
                                     view_offset_ms=H // 20 if done else 3000, completed=done,
                                     viewed_at=at + timedelta(minutes=4 * k)))
    # one name, two albums: the bigger one is not the two together
    song(8, "Hit A", "Aster Bay", "Greatest Hits", datetime(2026, 7, 1, 10))
    song(6, "Hit B", "Nobody Here", "Greatest Hits", datetime(2026, 7, 2, 10))
    song(9, "Own Song", "Mira Vale", "Low Tide", datetime(2026, 7, 3, 10))
    # after midnight on the member's clock (Berlin, summer): 23:30 UTC is the next day there
    song(7, "Late One", "Mira Vale", "Low Tide", datetime(2026, 7, 9, 22, 30))
    song(6, "Night Loop", "Mira Vale", "Low Tide", datetime(2026, 8, 14, 22, 30))
    db.commit()
fm = build_wrapup_facts(UID, "music", "month:2026-07", now=datetime(2026, 8, 2))
check("the top album is one artist's album: a name two artists share is two albums",
      fm["extras"]["top_album"]["album"] == "Low Tide" and fm["extras"]["top_album"]["artist"] == "Mira Vale",
      fm["extras"].get("top_album"))
fy = build_wrapup_facts(UID, "music", "year:2026", now=datetime(2026, 12, 4))
tt = [(t["track"], t["plays"]) for t in fy["music"]["top_tracks"]]
check("a top song is one that was listened to: the song with fifty skipped rows is none, the rest by listens",
      tt[:3] == [("Elsewhere", 11), ("Own Song", 9), ("Hit A", 8)] and "Skipped" not in dict(tt), tt)
check("...and the song that opens the story is the page's number one",
      ws.pick(UID, "music", "year:2026", now=datetime(2026, 12, 4))["hero"]["title"] == tt[0][0])
rep = build_wrapup_facts(UID, "music", "month:2026-08", now=datetime(2026, 9, 2))["music"].get("on_repeat") or {}
check("\"on repeat\" names the member's own day: half past midnight in Berlin is the 15th, not UTC's 14th",
      rep == {"track": "Night Loop", "artist": "Mira Vale", "date": "2026-08-15", "plays": 6}, rep)

Row = namedtuple("Row", "wd hour week month key mt genres ms day")
night = [Row(1, 23, "2026-W40", "2026-10", "Harbour Lights", "show", "Drama", H, f"2026-10-0{d}") for d in range(1, 5)]
night += [Row(2, 20, "2026-W40", "2026-10", "Tide Diaries", "show", "Drama", H, "2026-10-06")]
music = [Row(1, 23, "2026-W40", "2026-10", "Mira Vale", "music", "Rock", H, "2026-10-01") for _ in range(60)]
check("a night of music does not hide the series of the night",
      wn.night_shift(night + music).get("title") == "Harbour Lights", wn.night_shift(night + music))
# a whole year: the late plays are spread over many series, none holds two fifths of them
spread = [Row(1, 23, "w", "m", "Starfall Archive", "anime", "", H, "d")] * 9 + [Row(1, 20, "w", "m", "Starfall Archive", "anime", "", H, "d")] * 3
spread += [Row(1, 23, "w", "m", f"Series {i}", "anime", "", H, "d") for i in range(25) for _ in range(3)]
spread += [Row(1, 20, "w", "m", f"Series {i}", "anime", "", H, "d") for i in range(25) for _ in range(9)]
check("over a year the night series is the one mostly watched at night, though it holds a tenth of the nights",
      wn.night_shift(spread) == {"title": "Starfall Archive", "media_type": "anime", "night_plays": 9, "plays": 12,
                                 "share": 0.75}, wn.night_shift(spread))
check("...no late play of any series: none, and no error", wn.night_shift(music) == {})
stories = [r for r in night + music if r.mt != "music"]
check("the genre you came back to is asked of what was watched: sixty hours of one artist no longer bury it",
      wn.comfort_genre(stories).get("genre") == "Drama" and wn.comfort_genre(music + night).get("genre") != "Drama",
      (wn.comfort_genre(stories), wn.comfort_genre(music + night)))

block = st.wrapup_discussion_block({"period": {"label": "x"}}, {"version": 2, "sliced_from": "all", "slides": [
    {"headline": "A ritual", "text": "Sunday evenings were Starfall Archive."}]})
check("\"Ask\" on a medium's tab knows the borrowed slides it shows",
      'Chapter "A ritual": Sunday evenings were Starfall Archive.' in block and "archetype" not in block, block[-300:])

# ── the loose ends ──────────────────────────────────────────────────────────
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

# a year and a season on the member's clock
y26 = resolve_period("year:2026", datetime(2027, 3, 1), berlin)
check("a member's year begins at their own midnight: an hour before UTC's in Berlin",
      (y26.start, y26.end, y26.closed) == (datetime(2025, 12, 31, 23), datetime(2026, 12, 31, 23), True), y26)
check("...and is compared with the same span a year earlier, on the same clock",
      y26.previous == (datetime(2024, 12, 31, 23), datetime(2025, 12, 31, 23)), y26.previous)
run26 = resolve_period("year:2026", datetime(2026, 7, 1, 12), berlin)
check("...a running year with the span up to the same day last year",
      run26.previous == (datetime(2024, 12, 31, 23), datetime(2025, 7, 1, 12)), run26.previous)
check("the new year opens at the member's midnight, not an hour later",
      resolve_period("year:2027", datetime(2026, 12, 31, 23, 30), berlin).start == datetime(2026, 12, 31, 23))
check("without a zone a year is UTC's, as it always was",
      resolve_period("year:2026", datetime(2027, 3, 1)).start == datetime(2026, 1, 1))
fall = resolve_period("season:2026-fall", datetime(2027, 3, 1), berlin)
check("a season likewise (summer time at its start, winter time at its end)",
      (fall.start, fall.end) == (datetime(2026, 9, 30, 22), datetime(2026, 12, 31, 23)), fall)

# the playlist's name in the member's language
p30 = resolve_period("30d", datetime(2026, 12, 4), berlin)
check("a period's name as the page says it, in English and German",
      (wr.period_label(y26, "en"), wr.period_label(y26, "de"), wr.period_label(p30, "de"))
      == ("2026 in review", "2026 im Rückblick", "Letzte 30 Tage"),
      (wr.period_label(y26, "de"), wr.period_label(p30, "de")))

# lifetime milestones: no marked rows, hours as the Wrap-Up counts them
from src.services import milestones as mls  # noqa: E402
with conn.get_db_session() as db:
    m = User(plex_user_id="ms-1", plex_username="Marker", timezone="UTC")
    db.add(m)
    db.commit()
    MID = m.id
    for k in range(120):        # a whole series marked as played in one evening
        db.add(WatchHistoryEntry(user_id=MID, plex_user_id="ms-1", plex_item_id=str(8000 + k), title=f"E{k}",
                                 series_title="Harbour Lights", media_type="show", season=1, episode=k + 1,
                                 duration_ms=H, completed=True, source="marked", viewed_at=datetime(2026, 5, 1, 20, 0, k % 60)))
    for k in range(101):        # really watched, written without a length (a history import)
        db.add(WatchHistoryEntry(user_id=MID, plex_user_id="ms-1", plex_item_id=str(9000 + k), title=f"X{k}",
                                 series_title="Tide Diaries", media_type="show", season=1, episode=k + 1,
                                 completed=True, viewed_at=datetime(2026, 6, 1) + timedelta(hours=k)))
    db.commit()
got = mls.compute(MID, now=datetime(2026, 12, 4))
eps = [x for x in got if x["kind"] == "episodes"]
check("an evening of \"mark as played\" crosses no milestone: the 100th episode is the 100th one watched",
      [x["value"] for x in eps] == [100] and eps[0]["title"] == "Tide Diaries"
      and eps[0]["reached_at"] > datetime(2026, 6, 1), eps)
with conn.get_db_session() as db:
    for k in range(45):         # 146 episodes at the estimate of 42 minutes: past a hundred hours
        db.add(WatchHistoryEntry(user_id=MID, plex_user_id="ms-1", plex_item_id=str(9500 + k), title=f"Y{k}",
                                 series_title="Tide Diaries", media_type="show", season=2, episode=k + 1,
                                 completed=True, viewed_at=datetime(2026, 7, 1) + timedelta(hours=k)))
    db.commit()
check("hours are the Wrap-Up's: a finished play without a length counts its estimate (it counted nothing), "
      "a marked one nothing",
      [x["value"] for x in mls.compute(MID, now=datetime(2026, 12, 4)) if x["kind"] == "hours"] == [100])

# the opening of the season that was watched
from src.services import wrapup_openings as wop  # noqa: E402
CHAIN = {100: [("SEQUEL", 200, "ANIME", "TV"), ("SIDE_STORY", 150, "ANIME", "OVA")],
         200: [("PREQUEL", 100, "ANIME", "TV"), ("SEQUEL", 250, "ANIME", "MOVIE"), ("SEQUEL", 300, "ANIME", "TV")],
         300: []}
seen_ids = []


def _anilist(request):
    import json as _json
    aid = _json.loads(request.content)["variables"]["id"]
    seen_ids.append(aid)
    edges = [{"relationType": r, "node": {"id": i, "type": t, "format": f}} for r, i, t, f in CHAIN.get(aid, [])]
    return httpx.Response(200, json={"data": {"Media": {"relations": {"edges": edges}}}})


async def _season(aid, season):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_anilist)) as client:
        return await wop.season_entry(aid, season, client=client)
import src.services.media_enricher as _me  # noqa: E402


async def _no_wait():
    return None
_me._anilist_wait = _no_wait
check("the second season is the first one's sequel, the third the second's - a film in between is no season",
      [asyncio.run(_season(100, n)) for n in (1, 2, 3)] == [100, 200, 300])
check("...asked once and kept; a chain that ends early gives the first season's",
      seen_ids == [100, 200] and asyncio.run(_season(100, 5)) == 100, seen_ids)
with conn.get_db_session() as db:
    for s_, e_ in [(1, 1), (2, 3), (2, 4), (2, 5), (0, 1)]:
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="aud-1", plex_item_id="6001", title="E",
                                 series_title="Glass Garden", media_type="anime", season=s_, episode=e_,
                                 duration_ms=H // 3, view_offset_ms=H // 3, completed=True,
                                 viewed_at=datetime(2026, 9, 1, 20, s_ * 10 + e_)))
    db.commit()
    from src.database.models import WatchHistoryEntry as W2  # noqa: E402
    eps2 = ws._anime_episodes(db, W2, (W2.user_id == UID,), ["Glass Garden"])
check("the season watched most, and its middle episode; specials are no season",
      eps2 == {"Glass Garden": (2, 4)}, eps2)

# an artist and a series of one name: two entries of the plan
from contextlib import asynccontextmanager  # noqa: E402


class _Srv:
    kind = "plex"

    @asynccontextmanager
    async def _client(self):
        yield None

    async def audio_track(self, client, key):
        return {"path": "/library/parts/1/file.flac", "duration_s": 200.0, "levels": []}

    async def audio_theme(self, client, key):
        return {"path": "/library/metadata/5/theme/1"}

    async def video_trailer(self, client, key):
        return None
plan = asyncio.run(ws.resolve({"hero": None, "artists": {"Ghost Light": {"key": "71", "title": "Song", "artist": "Ghost Light"},
                                                         "Mira Vale": {"key": "72", "title": "Other", "artist": "Mira Vale"}},
                               "shows": {"Ghost Light": "81"}, "films": {}, "ids": {}, "mbids": {}, "fanart": {}},
                              adapter=_Srv()))
check("a series and an artist of one name: the series keeps its theme, the artist their song",
      plan["titles"]["Ghost Light"]["kind"] == "theme" and plan["music_titles"]["Ghost Light"]["kind"] == "track"
      and plan["titles"]["Mira Vale"]["kind"] == "track", {k: v["kind"] for k, v in plan["titles"].items()})
node = shutil.which("node")
if node:
    js = (Path(__file__).resolve().parents[1] / "frontend/js/wrapup_sound.js").read_text(encoding="utf-8")
    body = re.sub(r"^import .*$", "", js, flags=re.M).replace("export function", "function")
    script = "const localStorage = {getItem: () => null};\n" + body + """
const plan = {hero: {url: 'H'}, titles: {'Ghost Light': {url: 'THEME', kind: 'theme'}},
              music_titles: {'Ghost Light': {url: 'SONG', kind: 'track'}}};
console.log(JSON.stringify([musicFor({cls: 'medium', title: 'Ghost Light', mt: 'music'}, 3, plan).url,
                            musicFor({cls: 'medium', title: 'Ghost Light', mt: 'show'}, 3, plan).url,
                            musicFor({cls: 'beat', title: 'Ghost Light'}, 3, plan).url,
                            bedOf(plan).map(e => e.url)]));
"""
    r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    check("...and the story plays each on its own slide; the theme is no song of the bed",
          r.returncode == 0 and r.stdout.strip().splitlines()[-1] == '["SONG","THEME","THEME",["H","SONG"]]',
          (r.stdout[-200:], r.stderr[-300:]))

check.done()
