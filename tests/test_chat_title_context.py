"""What a free-chat turn is about and what the curator reads about it
(services/chat_context.title_context), by what goes in and what comes out:
the thread's remembered record, a lookup, or the note not to invent anything.
And the top-up that waits for a quiet moment (_verified_for_chat).

The metadata sources are tables here; the blocks are built for real.

    python tests/test_chat_title_context.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging
from contextlib import contextmanager

import src.services.bg_tasks as bg_tasks
import src.services.chat_context as cx
import src.services.llm_priority as llm_priority
import src.services.media_enricher as media_enricher
from src.services.chat_title_choice import TitleChoice

FILM = {"title": "Film A", "year": 2001, "tmdb_id": 11, "tvdb_id": 12, "anilist_id": 13}


@contextmanager
def patched(*table):
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
    for obj, name, value in table:
        setattr(obj, name, value)
    try:
        yield
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.seen = []

    def emit(self, record):
        self.seen.append(f"{record.levelname} {record.getMessage()}")


def say(key, **values):
    return " ".join([key.rsplit(".", 1)[1], *(f"{k}={v}" for k, v in values.items())])


def about(choice, cached=None, *, text="TEXT", found=(None, None), verified=None, full="",
          members=None, tags=None):
    """(the result, the status lines, what was asked, the log)."""
    status, asked, grab = [], [], Lines()

    async def cascade(title, year, domains):
        asked.append(("cascade", title, year, domains, list(status)))
        return found

    async def verify(title, media_type, **ids):
        asked.append(("verified", title, media_type, ids))
        if isinstance(verified, Exception):
            raise verified
        return verified

    def block(payload):
        if isinstance(full, Exception):
            raise full
        return full

    async def with_members(record, artist):
        asked.append(("members", artist))
        return {**record, "members": members or []}

    async def with_tags(record, title):
        asked.append(("tags", title))
        return {**record, "shoko_tags": tags}
    log, level = cx.logger, cx.logger.level
    log.addHandler(grab)
    log.setLevel(logging.DEBUG)
    try:
        with patched((cx, "_enrich_with_cascade", cascade), (cx, "_verified_for_chat", verify),
                     (cx, "_with_members", with_members), (cx, "_with_shoko_tags", with_tags),
                     (media_enricher, "build_verified_data", lambda *a, **k: None),
                     (media_enricher, "format_verified_block", block)):
            got = asyncio.run(cx.title_context(
                text, "t1", choice and TitleChoice(*choice), cached, say=say, status=status))
    finally:
        log.removeHandler(grab)
        log.setLevel(level)
    return got, status, asked, grab.seen


# ── nothing named, or the thread's own title ────────────────────────────────

NOTHING = ("", "", None, False)
got, status, asked, log = about(None)
check("no title named, none remembered: nothing", (got, status, asked) == (NOTHING, [], []), got)
check("...logged", log == ["DEBUG [chat] No title hint + no cache — proceeding without metadata anchor"], log)

record_block = cx._build_hidden_context("Film A", FILM, domain="movie")
CACHED = ("Film A", FILM, "movie")
got, status, asked, log = about(None, CACHED)
check("no title named: the remembered one, without a lookup or a word",
      (got, status, asked) == (("Film A", record_block, None, False), [], []), got)
check("...logged with the thread", log == ["DEBUG [chat] Reusing cached context for thread t1: Film A"], log)

got, status, asked, log = about(("fILM a", 1999, "music"), CACHED)
check("the same title in any case: the remembered one, and it says so",
      (got, status, asked) == (("Film A", record_block, None, False), ["reusing title=Film A"], []), (got, status))
check("...logged with the thread", log == ["DEBUG [chat] Reusing cached title for thread t1: Film A"], log)

anchor = cx._build_no_metadata_anchor("Film A")
check("remembered without a record: the note not to invent, however it comes back",
      [about(c, ("Film A", None, None))[0] for c in (None, ("Film A", None, None))]
      == [("Film A", anchor, None, False)] * 2)

got, status, asked, log = about((None, None, None))
check("a hint and no title found: nothing", (got, status, asked) == (NOTHING, [], []), got)
check("...logged", log == ["INFO ℹ️ [CHAT] Title hint detected but no entity extracted."], log)

for text in ("who directed that film?", "Wer hat bei dem Film Regie geführt?"):
    got, status, asked, log = about((None, None, None), CACHED, text=text)
    check(f"no title found, {text!r}: the remembered one, without a lookup, and it says so",
          (got, status, asked) == (("Film A", record_block, None, False), ["reusing title=Film A"], []), (got, status))
check("no title found, pointing back at one without a record: the note not to invent",
      about((None, None, None), ("Film A", None, None), text="more about that movie")[0]
      == ("Film A", anchor, None, False))
check("no title found, pointing back with none remembered: nothing",
      about((None, None, None), text="who directed that film?")[:3] == (NOTHING, [], []))
check("no title found and no pointer back: the thread's title stays out of it",
      about((None, None, None), CACHED, text="Recommend me a good movie")[:3] == (NOTHING, [], []))

# A guess can be another title in lower case or the rest of the sentence.
note = cx._other_title_note("Film A")
for text, want in (("Is the film copper tide any good?", record_block + note),
                   ("Is the film any good?", record_block + note),
                   ("Is film a any good?", record_block)):
    got, status, asked, log = about((None, None, None, "GUESS"), CACHED, text=text)
    check(f"a guess, {text!r}: the remembered one, {'marked' if want != record_block else 'not marked'}",
          (got, asked) == (("Film A", want, None, False), []), got)

# ── a lookup that finds the title ───────────────────────────────────────────

got, status, asked, log = about(("film a", 1999, None), found=(FILM, "movie"),
                                verified={"title": "Film A"}, full="FULL")
noted = cx._build_hidden_context("Film A", FILM, domain="movie", year_hint=1999)
check("found: the record's title, its block with the year note and the dossier, remembered",
      got == ("Film A", noted + "\nFULL\n", ("Film A", FILM, "movie"), False) and "YEAR NOTE" in noted, got)
check("found: said in order, the lookup before it starts",
      status == ["looking_up title=film a year= (1999)", "found where=movie title=Film A"]
      and asked[0] == ("cascade", "film a", 1999, ["movie", "show", "anime"], status[:1]), (status, asked))
check("found: the dossier is asked with the record's ids and year",
      asked[1:] == [("verified", "Film A", "movie",
                     {"tmdb_id": 11, "tvdb_id": 12, "anilist_id": 13, "year": 2001})], asked)
check("found: logged", log == ["INFO 🔍 [LIVE SEARCH] Attempting fetch for: 'film a' (year=1999)",
                               "INFO 💉 [INJECTED CONTEXT (Live)]: Film A (domain=movie)"], log)

for name, kw, line in (
        ("no dossier", {}, None),
        ("a dossier without a title", {"verified": {"title": ""}, "full": "UNWANTED"}, None),
        ("an empty dossier", {"verified": {"title": "Film A"}}, None),
        ("the dossier crashes", {"verified": ValueError("fake")}, "significance pre-warm top-up crashed for 'Film A'"),
        ("its text crashes", {"verified": {"title": "Film A"}, "full": ValueError("fake")},
         "verified block append failed: fake")):
    got, status, asked, log = about(("Film A", None, None), found=(FILM, "movie"), **kw)
    check(f"found, {name}: the record alone", got == ("Film A", record_block, ("Film A", FILM, "movie"), False), got)
    warned = [x for x in log if x.startswith("WARNING")]
    check(f"found, {name}: {'a warning' if line else 'no warning'}",
          len(warned) == bool(line) and (not line or line in warned[0]), warned)

got, status, asked, log = about(("Film B", None, None), found=({"year": 2001}, None))
check("a record without title or domain: the asked title, as a film, from the catalog",
      got.remember == ("Film B", {"year": 2001}, "movie") and asked[1][1:3] == ("Film B", "movie")
      and status == ["looking_up title=Film B year=", "found where=catalog title=Film B"], (got, status))

for record, artist in (({"title": "Song S", "artist": "Artist A", "name": "Name N"}, "Artist A"),
                       ({"title": "Song S", "name": "Name N"}, "Name N"), ({"title": "Song S"}, "Song S")):
    got, _, asked, _ = about(("Song S", None, None), found=(record, "music"), members=[{"name": "Member M", "current": True}])
    full = {**record, "members": [{"name": "Member M", "current": True}]}
    check(f"music: the members of {artist} are in the block and the remembered record",
          asked[2:] == [("members", artist)] and got.remember == ("Song S", full, "music")
          and got.block == cx._build_hidden_context("Song S", full, domain="music") and "Member M" in got.block, got)
got, _, asked, _ = about(("Anime A", None, None), found=({"title": "Anime A"}, "anime"), tags=["TAG"])
check("anime: Shoko's tags are in the block and the remembered record",
      asked[2:] == [("tags", "Anime A")] and "TAG" in got.block
      and got.remember == ("Anime A", {"title": "Anime A", "shoko_tags": ["TAG"]}, "anime"), got)

# ── where it is looked up ───────────────────────────────────────────────────

for name, text, choice, want in (
        ("no category known: by the message", "that anime", ("Film A", None, None),
         ["anime", "movie", "show", "music"]),
        ("a known category first, the rest in their order", "that anime", ("Film A", None, "show"),
         ["show", "anime", "movie", "music"]),
        ("a category the year rules out stays out", "TEXT", ("Film A", 2001, "music"),
         ["movie", "show", "anime"])):
    _, _, asked, log = about(choice, text=text)
    check(f"domains, {name}", asked[0][3] == want, asked)
    check(f"domains, {name}: {'logged' if want[0] == choice[2] else 'nothing about it logged'}",
          ("INFO [chat] cascade order overridden by DB category: 'Film A' → starts with 'show'" in log)
          is (want[0] == choice[2]), log)

# ── not found, and another title than the thread's ──────────────────────────

got, status, asked, log = about(("Film A", None, None))
check("not found: the note not to invent, remembered without a record",
      got == ("Film A", anchor, ("Film A", None, None), False), got)
check("not found: said and logged, no dossier asked",
      status == ["looking_up title=Film A year=", "no_data title=Film A"] and len(asked) == 1
      and log[-1] == "WARNING ⚠️ [NO METADATA] Anchor for: 'Film A' (cascade=['movie', 'show', 'anime', 'music'])",
      (status, log))

for name, found, remember in (("found", (FILM, "movie"), CACHED), ("not found", (None, None), ("Film A", None, None))):
    got, status, _, _ = about(("Film A", None, None), ("Film B", None, None), found=found)
    check(f"another title, {name}: the switch comes with the new title",
          got.switched and got.remember == remember, got)
    check(f"another title, {name}: said before the lookup",
          status[:2] == ["switched old=Film B new=Film A", "looking_up title=Film A year="], status)


# ── the top-up that waits for a quiet moment ────────────────────────────────

def top_up(*titles, crash=False, run=True):
    """The calls, in order; the waiting tasks run after the reply's own."""
    calls, waiting, answers, grab = [], [], [], Lines()

    async def ensure(title, media_type, **kw):
        calls.append((title, media_type, kw))
        if crash and "allow_summarizer" not in kw:
            raise ValueError("fake")
        return {"title": title}

    async def make_room():
        calls.append("room")

    async def turn():
        for title in titles:
            answers.append(await cx._verified_for_chat(title, "movie", tmdb_id=11))
        calls.append("replied")
        for name, task in waiting:
            calls.append(name)
            if run:
                await task
            else:
                task.close()
    log = logging.getLogger(cx._verified_for_chat.__module__)
    log.addHandler(grab)
    cx._deferred_topups.clear()
    try:
        with patched((media_enricher, "ensure_verified_data", ensure),
                     (llm_priority, "make_room_for_summarizer", make_room),
                     (bg_tasks, "track_task", lambda coro, name=None: waiting.append((name, coro)))):
            asyncio.run(turn())
        return calls, answers, set(cx._deferred_topups), grab.seen
    finally:
        cx._deferred_topups.clear()
        log.removeHandler(grab)


now = ("Film A", "movie", {"allow_summarizer": False, "tmdb_id": 11})
later = ("Film A", "movie", {"tmdb_id": 11})
calls, answers, left, log = top_up("Film A")
check("top-up: without the summariser now, with it after the reply once there is room",
      calls == [now, "replied", "chat_verified_topup", "room", later], calls)
check("top-up: the reply gets the first answer", answers == [{"title": "Film A"}], answers)
check("top-up: done, so a later turn may queue it again", left == set(), left)
calls, _, left, _ = top_up("Film A", " FILM a ", run=False)
check("top-up: the same title waits once", calls.count("chat_verified_topup") == 1
      and left == {("film a", "movie")}, (calls, left))
check("top-up: another title waits too",
      top_up("Film A", "Film B")[0].count("chat_verified_topup") == 2)
check("top-up: nothing waits for an empty title", top_up(" ", None)[0][-1] == "replied")
calls, _, left, log = top_up("Film A", crash=True)
check("top-up: a crash is logged and lets the title queue again",
      left == set() and any("deferred verified top-up top-up crashed for 'Film A'" in x for x in log), (left, log))

check.done()
