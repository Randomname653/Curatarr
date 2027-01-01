"""A whole chat turn, pinned from outside: which title it anchors on, what
the client is told on the way, and which context reaches the model.

The turn runs through the real pipeline on the rig of test_chat_runtime
(MockTransport as Ollama, a throwaway database). Only what would leave the
process is faked: the title model, the metadata cascade, the arrs, Shoko.
Every expectation is read off the request to the model, the frames to the
client or the thread's cached anchor, so the steps can move between modules
underneath.

    python tests/test_chat_turn_characterisation.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import inspect
import json
import logging
import types
from contextlib import contextmanager
from datetime import datetime, timedelta

import httpx

import src.database.connection as conn
import src.routers.chat as chat
import src.services.album_dossier as album_dossier
import src.services.app_help as app_help
import src.services.bg_tasks as bg_tasks
import src.services.chat_after_turn as chat_after_turn
import src.services.chat_background as chat_background
import src.services.chat_context as chat_context
import src.services.chat_messages as chat_messages
import src.services.chat_prompt as chat_prompt
import src.services.chat_reply as chat_reply
import src.services.chat_request as chat_request
import src.services.chat_title_choice as chat_title_choice
import src.services.chat_title_detect as chat_title_detect
import src.services.chat_title_knowledge as chat_title_knowledge
import src.services.curator_principles as curator_principles
import src.services.curator_voice as curator_voice
import src.services.episode_context as episode_context
import src.services.episodic_memory as episodic_memory
import src.services.llm_priority as llm_priority
import src.services.media_enricher as media_enricher
import src.services.media_server as media_server
import src.services.music_metadata as music_metadata
import src.services.plex_playlists as plex_playlists
import src.services.server_links as server_links
import src.services.shoko_meta as shoko_meta
import src.services.title_actions as title_actions
import src.services.token_count as token_count
import src.services.tonight as tonight
import src.services.turn_progress as turn_progress
import src.services.user_language as user_language
import src.services.watch_status as watch_status
from src.database.models import (
    ConversationMessage, DeletionProposal, LibraryItem, ProtectedMedia, WatchHistoryEntry)
from src.schemas.chat import DiscussContext
from src.services.i18n import spec, word
from src.services.llm_utils import CURATOR_KEEP_ALIVE
from src.services.pc_guard import PcLost
from src.services.prompt_budget import est_tokens
from test_chat_runtime import _OK, _UID, _drain, _live_frames, _stream_rig, _two_hosts

FOLLOW_UP = chat_after_turn._schedule_post_turn     # the rig of test_chat_runtime takes it out
FOR_REPLY = title_actions.for_reply                 # `talk` takes it out
TASTE = "Loading taste profile + memories…"
THINKING = ("Curatarr is thinking…", "Curatarr is reading the conversation…")
IDENTIFYING = "Identifying media reference…"


def down(*a, **k):
    raise ValueError("fake outage")


async def adown(*a, **k):
    raise ValueError("fake outage")


def later(value):
    async def fake(*a, **k):
        return value
    return fake


class Lines(logging.Handler):
    """The chat's own log lines."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.seen = []
        self.warned = []

    def emit(self, record):
        self.seen.append(record.getMessage())
        if record.levelno >= logging.WARNING:
            self.warned.append(record.getMessage())


@contextmanager
def talk(patches=(), *, detect=None, cascade=None, library=None, lines=_OK, **rig_options):
    """One conversation. ``detect`` maps a text to (title, year), ``cascade``
    a title to (data, domain), ``library`` a text to (title, category)."""
    detect, cascade, library = detect or {}, cascade or {}, library or {}
    seen = types.SimpleNamespace(detected=[], cascades=[], blocks=[], verified=[], memories=[],
                                 taste=[], rag=[], order=[])

    async def fake_detect(text):
        seen.detected.append(text)
        return (*detect.get(text, (None, None)), False)

    async def fake_cascade(title, year, domains):
        seen.cascades.append((title, year, list(domains)))
        return cascade.get(title, (None, None))

    async def fake_verified(title, media_type, **kw):
        seen.verified.append((title, media_type, kw))
        return None

    async def fake_memories(user_id, query, **kw):
        seen.memories.append((user_id, query, kw))
        return []

    async def fake_taste(user_id, **kw):
        seen.taste.append((user_id, kw))
        return "TASTE-T"

    async def fake_rag(query, **kw):
        seen.rag.append((query, kw))
        return "RAG-R"

    def no_task(coro, name=None):
        coro.close()

    real_parts = chat_prompt.build_prompt_parts

    def parts(**kw):
        seen.blocks.append(kw)
        return real_parts(**kw)

    with _stream_rig(lines, **rig_options) as rig:
        table = [
            (chat_title_choice, "_detect_media_in_query", fake_detect),
            (chat_context, "_enrich_with_cascade", fake_cascade),
            (chat_title_choice, "_match_library_title", library.get),
            (chat_title_choice, "music_artist_in", lambda text: None),
            (chat_background, "get_user_taste_context", fake_taste),
            (chat_background, "_get_rag_context", fake_rag),
            (chat_prompt, "build_prompt_parts", parts),
            (media_enricher, "ensure_verified_data", fake_verified),
            (media_enricher, "build_verified_data", lambda *a, **k: None),
            (bg_tasks, "track_task", no_task),
            (episodic_memory, "retrieve_memories", fake_memories),
            (watch_status, "viewing_pattern", lambda *a: None),
            (watch_status, "viewing_stop_point", lambda *a: None),
            (episode_context, "series_availability", later(None)),
            (shoko_meta, "season_note", lambda *a: None),
            (curator_principles, "retrieve_principles", later([])),
            (title_actions, "for_reply", lambda *a: []),
            *patches,
        ]
        saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
        for obj, name, value in table:
            setattr(obj, name, value)
        logs = [(log, log.level) for log in (chat.logger, album_dossier.logger, chat_after_turn.logger,
                                             chat_background.logger, chat_context.logger, chat_messages.logger, chat_reply.logger,
                                             chat_request.logger, chat_title_knowledge.logger, title_actions.logger)]
        grab = Lines()
        for log, _ in logs:
            log.addHandler(grab)
            log.setLevel(logging.INFO)
        chat._clear_thread_active_titles(_UID)
        chat_context._deferred_topups.clear()

        def say(text, **kw):
            start = len(rig.events)
            frames = asyncio.run(_drain(rig.start(text, **kw)))
            data = [json.loads(f[6:]) for f in frames if f.startswith("data: ")]
            sent = [e[1] for e in rig.events[start:] if isinstance(e, tuple) and e[0] == "messages"]
            return types.SimpleNamespace(
                status=[f["status"] for f in data if "status" in f], data=data, frames=frames,
                messages=sent[0] if sent else [], blocks=seen.blocks[-1])
        try:
            yield types.SimpleNamespace(
                say=say, seen=seen, rig=rig, log=grab.seen, warned=grab.warned, seed=seed, detect=detect,
                anchor=lambda: chat._get_thread_active_title(_UID, "general"))
        finally:
            for log, level in logs:
                log.removeHandler(grab)
                log.setLevel(level)
            for obj, name, value in reversed(saved):
                setattr(obj, name, value)
            chat._clear_thread_active_titles(_UID)
            chat_context._deferred_topups.clear()


def seed(*rows):
    with conn.get_db_session() as db:
        db.add_all(rows)


def proposal(title, category=None, status="pending"):
    return DeletionProposal(user_id=_UID, media_id=title, title=title, service="radarr",
                            reason="REASON-D", confidence=0.8, storage_mb=2048,
                            category=category, status=status)


FILM_A = {"title": "Film A", "year": 2001, "tmdb_id": 11, "tvdb_id": 12, "anilist_id": 13,
          "director": "Director A"}


# ── the plain turn ──────────────────────────────────────────────────────────

def plain():
    looked = []

    async def available(title):
        looked.append(title)
    with talk([(episode_context, "series_availability", available)]) as t:
        t.say("hi", admin=True)
        check("plain turn: without a title nothing is asked about one", looked == [], looked)
    with talk() as t:
        turn = t.say("hi")
        check("plain turn: the client reads three status lines", turn.status == [TASTE, *THINKING], turn.status)
        check("plain turn: no detector, no lookup, no anchor",
              (t.seen.detected, t.seen.cascades, t.anchor()) == ([], [], None))
        b = turn.blocks
        check("plain turn: no title, no law, no title context",
              (b["active_title"], b["pillar_framework"][:9], b["hidden_metadata_context"],
               b["discuss_block"], b["tonight_context"]) == ("", "DELETING:", "", "", ""), b)
        check("plain turn: taste and library background reach the builder",
              (b["taste_context"], b["rag_context"]) == ("TASTE-T", "RAG-R"))
        check("plain turn: everything is asked with the bare message",
              (t.seen.taste, t.seen.rag, t.seen.memories) == (
                  [(_UID, {"query": "hi", "category": None})],
                  [("hi", {"domain": None, "user_id": _UID})],
                  [(_UID, "hi", {"top_k": 6, "media_category": None})]),
              (t.seen.taste, t.seen.rag, t.seen.memories))
        check("plain turn: system first, then the message",
              [m["role"] for m in turn.messages] == ["system", "user"]
              and turn.messages[-1]["content"] == "hi")

        t.say("is that movie good?")
        check("a media word in the message scopes library and memories, not taste",
              (t.seen.taste[-1][1]["category"], t.seen.rag[-1][1]["domain"],
               t.seen.memories[-1][2]["media_category"]) == (None, "movie", "movie"),
              (t.seen.taste[-1], t.seen.rag[-1], t.seen.memories[-1]))


# ── a new title, found ──────────────────────────────────────────────────────

ASK_A = 'What about "Film A"?'
ASK_B = 'And what about "Film B"?'


def found():
    payload = {"title": "Film A"}

    async def verified(title, media_type, **kw):
        asked.append((title, media_type, kw))
        return payload
    asked = []
    with talk([(media_enricher, "ensure_verified_data", verified),
               (media_enricher, "format_verified_block", lambda p: "VERIFIED-BLOCK" if p is payload else "?")],
              detect={ASK_A: ("film a", 1999)}, cascade={"film a": (FILM_A, "movie")}) as t:
        turn = t.say(ASK_A)
        check("found: the steps are said in order",
              turn.status == [IDENTIFYING, "Looking up 'film a' (1999)…", "Found in movie: 'Film A'",
                              TASTE, *THINKING], turn.status)
        check("found: a year keeps music out of the cascade",
              t.seen.cascades == [("film a", 1999, ["movie", "show", "anime"])], t.seen.cascades)
        check("found: the verified data is asked with every id, without the summariser",
              asked == [("Film A", "movie", {"allow_summarizer": False, "tmdb_id": 11, "tvdb_id": 12,
                                             "anilist_id": 13, "year": 2001})], asked)
        b = turn.blocks
        expect = (chat_context._build_hidden_context("Film A", FILM_A, domain="movie", year_hint=1999)
                  + "\nVERIFIED-BLOCK\n")
        check("found: the context is the record, the year note and the verified block",
              b["hidden_metadata_context"] == expect and "YEAR NOTE" in expect, b["hidden_metadata_context"])
        check("found: the record's own title is the anchor, with the pillars",
              b["active_title"] == "Film A" and b["pillar_framework"] != "")
        check("found: the thread remembers title, record and domain",
              t.anchor() == ("Film A", FILM_A, "movie"), t.anchor())
        check("found: library and memories are asked about the title",
              (t.seen.rag[0][0], t.seen.memories[0][1]) == (f"Film A: {ASK_A}",) * 2)


def found_edges():
    """A payload without a title, a top-up that fails, a block that fails."""
    base = chat_context._build_hidden_context("Film A", FILM_A, domain="movie")
    for name, patches, line in (
            ("no title in the payload",
             [(media_enricher, "ensure_verified_data", later({"title": ""})),
              (media_enricher, "format_verified_block", lambda p: "UNWANTED")], None),
            ("an empty block",
             [(media_enricher, "ensure_verified_data", later({"title": "Film A"})),
              (media_enricher, "format_verified_block", lambda p: "")], None),
            ("the top-up fails", [(media_enricher, "ensure_verified_data", adown)],
             "[chat] significance pre-warm top-up crashed"),
            ("the block fails",
             [(media_enricher, "ensure_verified_data", later({"title": "Film A"})),
              (media_enricher, "format_verified_block", down)],
             "[chat] verified block append failed: fake outage")):
        with talk(patches, detect={ASK_A: ("Film A", None)}, cascade={"Film A": (FILM_A, "movie")}) as t:
            turn = t.say(ASK_A)
            check(f"found, {name}: the record alone", turn.blocks["hidden_metadata_context"] == base,
                  turn.blocks["hidden_metadata_context"])
            check(f"found, {name}: the reply still comes", turn.data[-1] == {"done": True})
            check(f"found, {name}: logged" if line else f"found, {name}: nothing logged",
                  any(x.startswith(line) for x in t.log) if line
                  else not any("crashed" in x or "failed" in x for x in t.log), t.log)

    with talk(detect={ASK_A: ("Film A", None)}, cascade={"Film A": ({"year": 2001}, None)}) as t:
        turn = t.say(ASK_A)
        check("a record without title or domain: the asked title, as a film, from the catalog",
              t.anchor() == ("Film A", {"year": 2001}, "movie")
              and "Found in catalog: 'Film A'" in turn.status, (t.anchor(), turn.status))
        check("a lookup without a year says none", "Looking up 'Film A'…" in turn.status, turn.status)


def found_by_domain():
    members = [{"name": "Member M", "current": True}]
    asked = []

    async def band(name):
        asked.append(name)
        return members
    for record, who in (({"title": "Song S", "artist": "Artist A", "name": "Name N"}, "Artist A"),
                        ({"title": "Song S", "name": "Name N"}, "Name N"),
                        ({"title": "Song S"}, "Song S")):
        with talk([(music_metadata, "fetch_band_members", band)],
                  detect={ASK_A: ("Song S", None)}, cascade={"Song S": (record, "music")}) as t:
            t.say(ASK_A)
            check(f"music: the members of {who} join the record",
                  asked[-1] == who and t.anchor() == ("Song S", {**record, "members": members}, "music"),
                  (asked, t.anchor()))
    with talk([(shoko_meta, "series_tags_for", lambda anidb_id, title: ["TAG-T", title])],
              detect={ASK_A: ("Anime A", None)}, cascade={"Anime A": ({"title": "Anime A"}, "anime")}) as t:
        turn = t.say(ASK_A)
        check("anime: Shoko's tags join the record",
              t.anchor()[1]["shoko_tags"] == ["TAG-T", "Anime A"]
              and "TAG-T" in turn.blocks["hidden_metadata_context"], t.anchor())


# ── a new title, not found; a title hint without a title ────────────────────

def not_found():
    with talk(detect={ASK_A: ("Film A", None)}) as t:
        turn = t.say(ASK_A)
        anchor = chat_context._build_no_metadata_anchor("Film A")
        check("not found: the client reads that there is no data",
              turn.status[2].endswith("No verified data for 'Film A' — anchor mode"), turn.status)
        check("not found: the model is told not to invent",
              turn.blocks["hidden_metadata_context"] == anchor)
        check("not found: remembered without a record", t.anchor() == ("Film A", None, None))
        again = t.say("and more")
        check("not found, follow-up without a title: the same anchor, no second lookup",
              again.blocks["hidden_metadata_context"] == anchor and len(t.seen.cascades) == 1)
        check("not found, follow-up: said nothing about it", again.status == [TASTE, *THINKING], again.status)
        named = t.say(ASK_A)
        check("not found, named again: no second lookup, still told not to invent",
              len(t.seen.cascades) == 1 and named.blocks["hidden_metadata_context"] == anchor
              and named.blocks["active_title"] == "Film A", named.blocks["hidden_metadata_context"])

    ask = 'Is the anime "Title T" any good?'   # "film" in the name would count too
    with talk(detect={ask: ("Title T", None)}) as t:
        t.say(ask)
        check("the message's own words say where to look first",
              t.seen.cascades == [("Title T", None, ["anime", "movie", "show", "music"])], t.seen.cascades)

    with talk() as t:
        turn = t.say(ASK_A)
        check("a hint without a title: looked, found none, went on without an anchor",
              turn.status == [IDENTIFYING, TASTE, *THINKING] and not t.seen.cascades
              and turn.blocks["active_title"] == "", turn.status)


# ── the thread's cached title ───────────────────────────────────────────────

def cached():
    full = {"text": ""}
    asked = []

    def build(title, domain, **ids):
        asked.append((title, domain, ids))
        return {"title": title} if full["text"] else None
    with talk([(media_enricher, "build_verified_data", build),
               (music_metadata, "fetch_band_members", later(None)),
               (media_enricher, "format_verified_block", lambda vd: full["text"])],
              detect={ASK_A: ("FILM A", None), ASK_B: ("Film B", None)},
              cascade={"FILM A": (FILM_A, "music"), "Film B": ({"title": "Film B"}, "movie")}) as t:
        t.say(ASK_A)
        asked.clear()
        for how, text, status in (
                ("named again", ASK_A, [IDENTIFYING, "Reusing cached metadata for 'Film A'"]),
                ("not named", "and more", [])):
            for block in ("", "FULL-F"):
                full["text"] = block
                turn = t.say(text)
                expect = chat_context._build_hidden_context(
                    "Film A", FILM_A, domain="music", full_follows=bool(block))
                expect += f"\n{block}\n" if block else ""
                check(f"cached, {how}, {'with' if block else 'without'} a dossier: the stored record",
                      turn.blocks["hidden_metadata_context"] == expect
                      and turn.blocks["active_title"] == "Film A", turn.blocks["hidden_metadata_context"])
                check(f"cached, {how}: status", turn.status == [*status, TASTE, *THINKING], turn.status)
        check("cached: the dossier is looked up by the stored domain and ids",
              asked[0] == ("Film A", "music", {"tmdb_id": 11, "tvdb_id": 12, "anilist_id": 13}), asked[0])
        check("cached: one lookup for the whole thread", len(t.seen.cascades) == 1)

        with conn.get_db_session() as db:
            stored = db.query(ConversationMessage).count()
        turn = t.say(ASK_B)
        check("another title: the switch is said before the lookup",
              turn.status[:3] == [IDENTIFYING, "Topic switched: Film A → Film B", "Looking up 'Film B'…"],
              turn.status)
        check("another title: only the last four messages go along",
              stored == 10 and len(turn.messages) == 1 + 4 + 1, (stored, len(turn.messages)))
        check("another title: it is the anchor now", t.anchor()[0] == "Film B")

    with talk() as t:
        for value, domain in ((("Song S", {"artist": "Artist A"}, "music"), "music"),
                              (("Film A", FILM_A), "movie")):
            t.detect[ASK_A] = (value[0], None)
            for text in (ASK_A, "and more"):
                chat._set_thread_active_title(_UID, "general", value)
                turn = t.say(text)
                check(f"cached, a {len(value)}-part anchor, {text!r}: read as {domain}",
                      turn.blocks["hidden_metadata_context"]
                      == chat_context._build_hidden_context(value[0], value[1], domain=domain),
                      turn.blocks["hidden_metadata_context"])
        chat._set_thread_active_title(_UID, "general", ("Film A",))
        turn = t.say("and more")
        check("cached, a title alone: the no-data anchor",
              turn.blocks["hidden_metadata_context"] == chat_context._build_no_metadata_anchor("Film A"))


# ── "tell me more about that": the anchor from the last reply ───────────────

def message(role, content, minutes, thread="general", user=_UID):
    return ConversationMessage(user_id=user, role=role, content=content, thread_id=thread,
                               created_at=datetime(2026, 1, 1) + timedelta(minutes=minutes))


def a_follow_up_that_names_no_title():
    async def no_title(query):
        return '{"title": ""}'
    real_detect = chat_title_detect._detect_media_in_query

    async def detect(text):
        return ("Film A", None, False) if text == ASK_A else await real_detect(text)
    with talk([(chat_title_choice, "_detect_media_in_query", detect),
               (chat_title_detect, "_extract_entity_llm", no_title),
               (chat_title_detect, "_match_library_title", lambda text: None)],
              cascade={"Film A": (FILM_A, "movie")}) as t:
        t.say(ASK_A)
        for text in ("Tell me about the director of it", "Tell me more about that movie",
                     "who directed that film?", "What is the movie about?", "Is the film any good?",
                     "The movie had great music"):
            b = t.say(text).blocks
            check(f"follow-up {text!r}: the model still reads the thread's title and record",
                  b["active_title"] == "Film A" and "Director A" in b["hidden_metadata_context"],
                  (b["active_title"], b["hidden_metadata_context"]))
        check("follow-up: one lookup for the whole thread", len(t.seen.cascades) == 1, t.seen.cascades)
        turn = t.say("Is the film copper tide any good?")
        b = turn.blocks["hidden_metadata_context"]
        check("another title in lower case: Film A's record is not given as that film's",
              "about 'Film A' only" in b and "nothing here is about that one" in b
              and "WHICH TITLE IS MEANT" in str(turn.messages), b)
        b = t.say("Recommend me a good movie").blocks
        check("a new request is not tied to the thread's title",
              (b["active_title"], b["hidden_metadata_context"]) == ("", ""), b["active_title"])
        check("...and the thread still remembers it", t.anchor() == ("Film A", FILM_A, "movie"), t.anchor())


def from_the_last_reply():
    ask = "Tell me more about that"
    long_reply = "x" * 1000 + "y" * 1500

    def history():
        return (message("assistant", "OLDER", 1), message("assistant", long_reply, 2, thread=None),
                message("user", "USER-WORDS", 3), message("assistant", "OTHER-THREAD", 4, thread="deletion:9"),
                message("assistant", "OTHER-USER", 5, user=1))
    with talk([(chat_title_choice, "_looks_like_title_introduction", lambda text: True)],
              detect={"y" * 1500: ("Film A", 2001)}, cascade={"Film A": (FILM_A, "movie")}) as t:
        t.seed(*history())
        turn = t.say(ask)
        check("last reply: the message first, then the end of our own newest reply in this thread",
              t.seen.detected == [ask, "y" * 1500], [d[:20] for d in t.seen.detected])
        check("last reply: said, then looked up with its year",
              turn.status[:3] == [IDENTIFYING, "Anchoring to 'Film A' from the previous reply",
                                  "Looking up 'Film A' (2001)…"], turn.status)
        t.seen.detected.clear()
        t.say(ask)
        check("last reply: not read when the thread has an anchor", t.seen.detected == [ask])

    with talk([(chat_title_choice, "_looks_like_title_introduction", lambda text: True)]) as t:
        t.seed(*history())
        turn = t.say(ask)
        check("last reply without a title: no anchor and nothing said",
              turn.status == [IDENTIFYING, TASTE, *THINKING] and len(t.seen.detected) == 2, turn.status)
        t.seen.detected.clear()
        t.say("Go on then")
        check("last reply: only for a message that points back", t.seen.detected == ["Go on then"])

    with talk([(chat_title_choice, "_looks_like_title_introduction", lambda text: True)]) as t:
        t.say(ask)
        check("last reply: none yet, one look only", t.seen.detected == [ask])

    with talk([(chat_title_choice, "_looks_like_title_introduction", lambda text: True),
               (chat, "_build_discuss_context_block", later(("", "", None)))]) as t:
        # A discussion block that comes back empty still counts as a discussion.
        t.seed(*history())
        t.say(ask, ctx=DiscussContext(kind="deletion_proposal", proposal_id=9))
        check("last reply: never read inside a discussion", t.seen.detected == [])


# ── a title with a decision on it beats the one the model picked ────────────

def redirect():
    ask = 'Anime E is no "Film A", keep Anime E'
    for name, rows, order, said in (
            ("a pending proposal with a category", [proposal("Anime E", "anime")],
             ["anime", "movie", "show", "music"], True),
            ("a protected title without one", [ProtectedMedia(user_id=_UID, identifier="Anime E")],
             ["movie", "show", "anime", "music"], True),
            ("a rejected proposal", [proposal("Anime E", "anime", "rejected")],
             ["movie", "show", "anime"], False),
            ("the picked title has one itself", [proposal("Anime E", "anime"), proposal("Film A", "movie")],
             ["movie", "show", "anime"], False)):
        with talk(detect={ask: ("Film A", 2001)}) as t:
            t.seed(*rows)
            turn = t.say(ask)
            line = "Redirecting anchor: 'Film A' → 'Anime E' (has prior stance)"
            check(f"redirect, {name}: {'said' if said else 'not said'}", (line in turn.status) is said, turn.status)
            # The keyword "anime" in the message ranks that domain up on its own.
            got = t.seen.cascades[0]
            check(f"redirect, {name}: looked up", got[:2] == (("Anime E", None) if said else ("Film A", 2001)), got)
            check(f"redirect, {name}: domains", sorted(got[2]) == sorted(order), got)

    ask = 'Show E is no "Film A"'
    with talk(detect={ask: ("Film A", None)}) as t:
        t.seed(proposal("Show E", "music"))
        t.say(ask)
        check("redirect: the proposal's category goes first, the rest keep their order",
              t.seen.cascades == [("Show E", None, ["music", "movie", "show", "anime"])], t.seen.cascades)
        check("redirect: the changed order is logged",
              any(x.startswith("[chat] cascade order overridden by DB category: 'Show E'") for x in t.log), t.log)

    with talk(detect={ask: ("show e", None)}) as t:
        t.seed(proposal("Show E", "music"))
        turn = t.say(ask)
        check("redirect: never to the picked title itself in another case",
              t.seen.cascades[0][0] == "show e" and "Redirecting" not in "".join(turn.status), turn.status)

    with talk(detect={"so, a quiet one": ("Film A", None)}, library={"so, a quiet one": ("Film A", "anime")}) as t:
        t.say("so, a quiet one")
        check("a library title: found without a hint in the message, its category first",
              t.seen.cascades == [("Film A", None, ["anime", "movie", "show", "music"])], t.seen.cascades)
    with talk(detect={"so, a quiet one": ("Film A", 2001)}, library={"so, a quiet one": ("Film A", "music")}) as t:
        t.say("so, a quiet one")
        check("a category the cascade left out is not forced in",
              t.seen.cascades == [("Film A", 2001, ["movie", "show", "anime"])], t.seen.cascades)


# ── what the household knows about the title ────────────────────────────────

def anchored(patches=(), rows=(), admin=False, title="Show A", domain="show", text=ASK_A, **options):
    """The context after the record itself, for a turn about ``title``."""
    record = {"title": title}
    with talk(patches, detect={text: (title, None)}, cascade={title: (record, domain)}, **options) as t:
        t.seed(*rows)
        turn = t.say(text, admin=admin)
        base = chat_context._build_hidden_context(title, record, domain=domain)
        got = turn.blocks["hidden_metadata_context"]
        assert got.startswith(base), got
        return got[len(base):], turn, t


def title_knowledge():
    pattern = (watch_status, "viewing_pattern", lambda uid, title: f"PATTERN {uid == _UID} {title}")
    stop = (watch_status, "viewing_stop_point", lambda uid, title: (2, 3))
    seen = []

    async def stop_context(title, season, episode):
        seen.append((title, season, episode))
        return "STOP-S"
    context = (episode_context, "stop_point_context", stop_context)
    available = (episode_context, "series_availability", later("AVAILABLE-A"))
    shape = (shoko_meta, "season_note", lambda uid, title: "SHAPE-S")
    P = "\nUSER VIEWING PATTERN for 'Show A': PATTERN True Show A\n"
    S = "STOP-POINT CONTEXT: STOP-S\n"
    A = "SERIES AVAILABILITY: AVAILABLE-A\n"
    N = "SEASON SHAPE (AniDB episode ratings via Shoko): SHAPE-S\n"
    for name, patches, expect, line in (
            ("nothing known", [], "", None),
            ("all of it, in order", [pattern, stop, context, available, shape], P + S + A + N, None),
            ("a pattern without a stop point", [pattern, context, available], P + A, None),
            ("a stop point nobody can describe",
             [pattern, stop, (episode_context, "stop_point_context", later(None))], P, None),
            ("a stop point without a pattern", [stop, context], "", None),
            ("availability alone", [available], A, None),
            ("the pattern fails: the rest of it goes too, the season shape stays",
             [(watch_status, "viewing_pattern", down), available, shape], N, "[chat] viewing pattern"),
            ("the stop point fails", [pattern, stop, (episode_context, "stop_point_context", adown), available],
             P, "[chat] viewing pattern"),
            ("availability fails", [pattern, (episode_context, "series_availability", adown), shape],
             P + N, "[chat] availability")):
        extra, turn, t = anchored(patches)
        check(f"knowledge, {name}", extra == expect, extra)
        check(f"knowledge, {name}: {'logged' if line else 'quiet'}",
              any(x.startswith(line + " top-up crashed") for x in t.log) if line
              else not any("crashed" in x for x in t.log), t.log)
    check("knowledge: the stop point's own episode is described", set(seen) == {("Show A", 2, 3)}, seen)

    extra = anchored(rows=[proposal("Show A", "show")])[0]
    check("knowledge: a member is not sent to the page", "REASON-D" in extra and "'Deletions' page" not in extra, extra)
    extra, _, t = anchored(rows=[proposal("Show A", "show")], admin=True)
    check("knowledge: the pending proposal is told as the prior stance",
          "[YOUR PRIOR STANCE — PENDING DELETION PROPOSAL]" in extra and "REASON-D" in extra
          and "'Deletions' page" in extra, extra)
    check("knowledge: the stance is logged",
          any(x.startswith("[chat] stance injected for 'Show A'") for x in t.log))

    def watched():
        return [WatchHistoryEntry(user_id=2, plex_user_id=2, plex_item_id="e1", title="Episode", series_title="Show A", media_type="show",
                                  season=1, episode=1, viewed_at=datetime(2026, 1, 2), completed=True)]
    extra, _, _ = anchored(rows=watched(), admin=True)
    check("knowledge: the owner's turn names who else watches it",
          extra.startswith("\nHOUSEHOLD USE of 'Show A'") and "1 distinct episodes (1 plays, last 2026-01-02)"
          in extra, extra)
    extra, _, _ = anchored(rows=watched())
    check("knowledge: a member's turn does not", extra == "", extra)
    extra, _, _ = anchored(admin=True)
    check("knowledge: the owner alone on a title: no household line", extra == "", extra)
    extra, turn, t = anchored([(chat_title_knowledge, "household_use_block", down), shape], admin=True)
    check("knowledge: a failing household read costs its line only",
          extra == N and turn.data[-1] == {"done": True}
          and any(x.startswith("[chat] household use top-up crashed") for x in t.log), (extra, t.log))


def album():
    albums = [{"title": "Opus One"}, {"title": "Opus Two"}]
    asked = []

    async def of_artist(name):
        asked.append(name)
        return {"id": 1}, albums

    async def dossier(user_id, artist, title, *, owner):
        asked.append((user_id, artist, title, owner))
        return "DOSSIER-D"
    ask = 'Is Opus Two of "Artist A" worth keeping, the album I mean?'
    lidarr = (album_dossier, "_lidarr_artist_albums", of_artist)
    build = (album_dossier, "build_album_dossier", dossier)
    kw = dict(title="Artist A", domain="music", text=ask)
    no_band = (music_metadata, "fetch_band_members", later(None))

    extra, _, t = anchored([no_band, lidarr, build], **kw)
    check("album: the named album's dossier is attached", extra == "\nDOSSIER-D\n", extra)
    check("album: asked for this user, this artist and this album",
          asked == ["Artist A", (_UID, "Artist A", "Opus Two", False)], asked)
    asked.clear()
    anchored([no_band, lidarr, build], admin=True, **kw)
    check("album: the owner's turn asks as the owner", asked[1:] == [(_UID, "Artist A", "Opus Two", True)], asked)
    for name, patches, text, line in (
            ("no album named", [lidarr, build], 'Is "Artist A" good music?', None),
            ("the artist has none", [(album_dossier, "_lidarr_artist_albums", later((None, []))), build], ask, None),
            ("no dossier", [lidarr, (album_dossier, "build_album_dossier", later(None))], ask, None),
            ("Lidarr fails", [(album_dossier, "_lidarr_artist_albums", adown), build], ask, "[chat] album dossier")):
        extra, _, t = anchored([no_band, *patches], **{**kw, "text": text})
        check(f"album, {name}: nothing attached", extra == "", extra)
        check(f"album, {name}: {'logged' if line else 'quiet'}",
              any("album dossier top-up crashed" in x for x in t.log) is bool(line), t.log)
    asked.clear()
    anchored([lidarr, build], title="Artist A", domain="movie", text='Opus Two of "Artist A", that movie?')
    check("album: only when the talk is about music", asked == [], asked)
    with talk([lidarr, build]) as t:
        t.say("which music album should I hear next?")
        check("album: without an artist nothing is asked", asked == [], asked)


# ── a discussion ────────────────────────────────────────────────────────────

def discussion():
    asked = []

    async def block(ctx, user_id):
        asked.append((ctx.proposal_id, user_id))
        return answer
    ctx = DiscussContext(kind="deletion_proposal", proposal_id=9)
    for answer, status in (
            (("DISCUSS-D", "Film A", "show"),
             ["Loading discussion context…", "Loaded discussion context: Film A"]),
            (("DISCUSS-D", "", None),
             ["Loading discussion context…", "Loaded discussion context: (proactive message)"]),
            (("", "", None), ["Loading discussion context…"])):
        with talk([(chat, "_build_discuss_context_block", block)]) as t:
            turn = t.say(ASK_A, ctx=ctx)
            check(f"discussion {answer}: status", turn.status == [*status, TASTE, *THINKING], turn.status)
            check(f"discussion {answer}: block and title reach the model, no lookup of our own",
                  (turn.blocks["discuss_block"], turn.blocks["active_title"],
                   turn.blocks["hidden_metadata_context"], t.seen.detected) == (answer[0], answer[1], "", []))
            check(f"discussion {answer}: its category scopes taste and memories, memories else by the words",
                  (t.seen.taste[0][1]["category"], t.seen.memories[0][2]["media_category"])
                  == (answer[2], answer[2] or "movie"),
                  (t.seen.taste, t.seen.memories))
    check("discussion: built for this user and this proposal", asked == [(9, _UID)] * 3, asked)


# ── memories, principles, tonight, the window, the layout ───────────────────

def background():
    memories = [{"content": "MEMORY-GENERAL", "metadata": {}},
                {"content": "MEMORY-OTHER", "metadata": {"title": "Film Z"}}]
    with talk([(episodic_memory, "retrieve_memories", later(memories)),
               (episodic_memory, "format_memories_for_context",
                lambda ms: "|".join(m["content"] for m in ms))],
              detect={ASK_A: ("Film A", None)}, cascade={"Film A": (FILM_A, "movie")}) as t:
        turn = t.say("hi")
        check("memories: all of them in free talk, counted for the client",
              turn.blocks["memory_context"] == "MEMORY-GENERAL|MEMORY-OTHER"
              and "2" in turn.status[1], turn.status)
        turn = t.say(ASK_A)
        check("memories: one about another title stays out of a talk about this one",
              turn.blocks["memory_context"] == "MEMORY-GENERAL", turn.blocks["memory_context"])
        check("memories: the count is the one after that", "1" in turn.status[-3], turn.status)

    asked = []

    async def principles(user_id, **kw):
        asked.append((user_id, kw))
        return found_rules
    from src.prompts.deletion import PILLAR_FRAMEWORK
    detect, cascade = {ASK_A: ("Film A", None)}, {"Film A": (FILM_A, "movie")}
    for name, on, fake, found_rules, expect in (
            ("on", True, principles, ["RULE-R"],
             PILLAR_FRAMEWORK + "\n\n" + curator_principles.format_principles_block(["RULE-R"])),
            ("none learned", True, principles, [], PILLAR_FRAMEWORK),
            ("off", False, principles, ["RULE-R"], PILLAR_FRAMEWORK),
            ("failing", True, adown, [], PILLAR_FRAMEWORK)):
        asked.clear()
        with talk([(chat.settings, "PRINCIPLES_ENABLED", on), (curator_principles, "retrieve_principles", fake)],
                  detect=detect, cascade=cascade) as t:
            turn = t.say(ASK_A)
            check(f"principles, {name}: a normal talk has neither the law nor the rules",
                  "CURATION FRAMEWORK" not in turn.blocks["pillar_framework"] and not asked, asked)
            turn = t.say(ASK_A, thread="deletion_proposal:4")
            check(f"principles, {name}", turn.blocks["pillar_framework"] == expect, turn.blocks["pillar_framework"][-80:])
            check(f"principles, {name}: asked", asked == (
                [(_UID, {"category": None, "item_profile": "Film A", "top_k": 6})]
                if on and fake is principles else []), asked)
            check(f"principles, {name}: {'logged' if fake is adown else 'quiet'}",
                  ("[chat] learned-principles injection failed: fake outage" in t.log) is (fake is adown))

    asked.clear()

    def voice(user_id, is_admin=None):
        asked.append((user_id, is_admin))
        return "elite"
    with talk([(curator_voice, "voice_for", voice)]) as t:
        t.seed(message("user", "Kannst du mir bitte erklären, was daran schön ist?", 1, thread="starter:4"),
               message("user", "ELSEWHERE", 2))
        for admin in (True, False):
            turn = t.say("Und warum?", admin=admin, thread="starter:4")
        check("the reply is written in the member's voice and the language of the thread",
              (turn.blocks["voice"], turn.blocks["user_lang"], turn.blocks["ui_lang"]) == ("elite", "de", "en"),
              turn.blocks)
        check("the voice is asked for this user and their role", asked == [(_UID, True), (_UID, False)], asked)
        check("the model reads this thread's messages only",
              turn.messages[1]["content"].startswith("Kannst du")
              and all("ELSEWHERE" not in m["content"] for m in turn.messages), turn.messages[1:])

    with talk([(tonight, "tonight_block", down)]) as t:
        turn = t.say("What should I watch tonight?", ctx=DiscussContext(kind="tonight"))
        check("tonight: free talk, not a discussion", turn.status == [TASTE, *THINKING], turn.status)
        check("tonight: a failing list costs the list only",
              turn.blocks["tonight_context"] == "" and turn.data[-1] == {"done": True}
              and "[chat] tonight candidates unreadable: fake outage" in t.log, t.log)


def window_and_layout():
    with talk([(chat.settings, "CHAT_PROMPT_LAYOUT", "cache")]) as t:
        turn = t.say("hi")
        system, user = turn.messages[0]["content"], turn.messages[-1]["content"]
        check("cache layout: the background rides in the user turn, the words stay last",
              "TASTE-T" not in system and "RAG-R" not in system and "TASTE-T" in user
              and user.endswith(f"{chat_prompt.CONTEXT_CLOSE}\n\nhi"), user[-200:])
        check("cache layout: the saved turn is the user's words only", t.rig.rows()[0] == ("user", "hi"))
    with talk([(chat.settings, "CHAT_PROMPT_LAYOUT", "no such layout")]) as t:
        turn = t.say("hi")
        check("an unknown layout is the classic one",
              turn.blocks["layout"] == "classic" and "TASTE-T" in turn.messages[0]["content"]
              and turn.messages[-1]["content"] == "hi")

    asked = []

    def heavy(text):                     # ten tokens a character: nothing fits
        return 10 * len(text)

    async def counter(url, model):
        asked.append((url, model))
        return heavy
    with talk([(app_help, "help_for", later("HELP-H")), (user_language, "ui_language", lambda uid: "de"),
               (token_count, "counter", counter), (chat.settings, "CURATOR_MODEL", "model-c")]) as t:
        turn = t.say("hi")
        check("the builder gets the page help and the language of the pages",
              (turn.blocks["app_help"], turn.blocks["ui_lang"]) == ("HELP-H", "de"), turn.blocks)
        size = sum(heavy(m["content"]) + 4 for m in turn.messages)
        check("the model's own counter counts the prompt in the log, no estimate",
              any(x.startswith("[chat] prompt size") and f" chars ({size} tokens; " in x for x in t.log), t.log)
        check("...and decides what fits", "RAG-R" not in turn.messages[0]["content"], t.log)
        check("the counter is the curator's on the chat's host",
              asked == [(chat.host_for("chat").url, "model-c")], asked)

    async def huge(*a, **k):
        return "RAG-R " * 12000
    for layout in ("classic", "cache"):
        with talk([(chat_background, "_get_rag_context", huge), (chat.settings, "CHAT_PROMPT_LAYOUT", layout)]) as t:
            turn = t.say("hi")
            sent = "".join(m["content"] for m in turn.messages)
            check(f"window, {layout}: library items that do not fit are left out, taste stays",
                  "RAG-R" not in sent and "TASTE-T" in sent, len(sent))
            check(f"window, {layout}: logged",
                  any(x.startswith("[chat] left out rag_context to keep the last answer") for x in t.log), t.log)
    with talk([(token_count, "counter", later(None))]) as t:
        t.seed(*(message(role, f"{role}-{i} " + "w" * 700, i)
                 for i, role in enumerate(["user", "assistant"] * 5)))
        real = chat.host_for
        chat.host_for = lambda role: types.SimpleNamespace(
            url="http://main:11434", profile="small", num_ctx=sized if role == "chat" else 1 << 17,
            gpu={}, num_gpu=None)
        try:
            sized = 1 << 17
            whole = len(t.say("hi").messages)
            with conn.get_db_session() as db:
                db.query(ConversationMessage).filter(ConversationMessage.content.in_(["hi", "Hello there"])).delete()
            sent = sum(len(m["content"]) for m in t.say("hi").messages)
            with conn.get_db_session() as db:
                db.query(ConversationMessage).filter(ConversationMessage.content.in_(["hi", "Hello there"])).delete()
            t.log.clear()
            sized = int((sent / 3.2) * 4 / 3)        # a quarter of the window is the answer's
            turn = t.say("hi")
            window, predict = [(e[1]["options"]["num_ctx"], e[1]["options"]["num_predict"])
                               for e in t.rig.events if e[0] == "sent"][-1]
        finally:
            chat.host_for = real
        check("window: the request asks for the window the messages were fitted to", window == sized, (window, sized))
        check("window: the oldest messages go first, the newest stay",
              2 < len(turn.messages) < whole and turn.messages[-2]["content"].startswith("assistant-9"),
              (whole, len(turn.messages)))
        check("window: the dropped ones are counted in the log",
              any(x.startswith(f"[chat] dropped the {whole - len(turn.messages)} oldest history message(s)")
                  for x in t.log), t.log)
        near = [x for x in t.warned if x.startswith("[chat] prompt size")]
        check("window: a prompt close to it is warned about, with the window it was fitted to",
              near == [f"{size_line(turn.messages, colon='')} — near the {sized}-token window minus "
                       f"{predict} predict; expect squeezed generation"], near)


def size_line(messages, count=None, colon=":"):
    """The log line on what ``messages`` weigh; without ``count`` an estimate."""
    chars = [(m["role"], len(m["content"])) for m in messages]
    system = sum(n for role, n in chars if role == "system")
    tokens = sum((count or est_tokens)(m["content"]) + 4 for m in messages)
    return (f"[chat] prompt size{colon} {sum(n for _, n in chars)} chars "
            f"({tokens} tokens{'' if count else ' estimated'}; system={system}, "
            f"history+user={sum(n for _, n in chars) - system})")


def the_turns_numbers():
    """What the prompt weighs and what Ollama says at the end: one set of
    numbers in the log and on the dev switch's frames."""
    done = {"done": True, "prompt_eval_count": 1200, "prompt_eval_duration": 6e8}

    def half(text):
        return len(text) // 2

    for name, count in (("estimated", None), ("counted", half)):
        with talk([(token_count, "counter", later(count))], lines=[*_OK[:-1], done]) as t:
            t.seed(message("user", "Earlier words", 2), message("assistant", "Earlier reply", 1))
            frames, _ = _live_frames(t.rig, resident=None, dev=True)
            messages = [e[1] for e in t.rig.events if e[0] == "messages"][-1]
            tokens = sum((count or est_tokens)(m["content"]) + 4 for m in messages)
            size = [x for x in t.log if x.startswith("[chat] prompt size")]
            check(f"numbers, {name}: the prompt's size is logged once, without a warning",
                  size == [size_line(messages, count)] and not t.warned, (size, t.warned))
            read = next(f for f in frames if f.get("step") == "read")
            check(f"numbers, {name}: the dev switch reads model and tokens", read.get("dev") == {
                "model": chat.settings.CURATOR_MODEL or chat.settings.BASE_CURATOR_MODEL,
                "prompt_tokens": tokens, "counted": count is not None}, read)
            check(f"numbers, {name}: both closing lines set Ollama's count against ours",
                  any(x.startswith(f"[chat] Ollama read 1200 prompt tokens (counted {tokens}, window ") for x in t.log)
                  and any(x.startswith("[chat] timing:") and f"1200 new tokens of ~{tokens} " in x for x in t.log),
                  t.log)
            check(f"numbers, {name}: what Ollama leaves out is null or no time",
                  [f["dev"] for f in frames if (f.get("step"), f.get("state")) == ("write", "done")] == [
                      {"ollama_read_tokens": 1200, "load_s": 0.0, "read_s": 0.6, "write_s": 0.0,
                       "tokens_out": None}], frames)

    with talk(lines=[done], header_delay=0.3) as t:
        t.say("hi")
        line = next(x for x in t.log if x.startswith("[chat] Ollama read"))
        waited = float(line.split("first word after ")[1].split(" s")[0])
        check("numbers: without a word the wait runs to the closing line", 0.3 <= waited < 5, line)
    with talk() as t:
        t.say("hi")
        check("numbers: a closing line without numbers is logged as it is",
              any(x.startswith("[chat] Ollama read None prompt tokens") and "(load 0.0 s, prompt 0.0 s)" in x
                  for x in t.log), t.log)


# ── the stream itself ───────────────────────────────────────────────────────

def stream():
    warning = spec("chat.warn.cpu_some", pct=40)
    lines = [{"message": {"content": w}} for w in "abcde"] + [{"done": True}]

    async def cpu(model, url=None):
        return {"message": warning, "cpu_pct": 40, "severity": "severe"}
    with talk([(llm_priority, "check_curator_vram_health", cpu)], lines=lines, delay=0.8) as t:
        turn = t.say("hi")
        kinds = [next(iter(f)) for f in turn.data if "token" in f or "warning" in f]
        check("a model on the CPU: one warning, before the first word after the probe",
              kinds.count("warning") == 1 and kinds == ["token"] * 3 + ["warning"] + ["token"] * 2, kinds)
        frame = next(f for f in turn.data if "warning" in f)
        check("a model on the CPU: the words and the severity",
              frame["warning"].startswith("40% of the Curator model runs on the CPU")
              and frame["severity"] == "severe", frame)

    with talk(fail_mid=httpx.ReadTimeout("silent")) as t:
        turn = t.say("hi", admin=True)
        check("silent mid-reply: the owner reads how long",
              "The model sent no answer for" in turn.data[-2]["token"] and t.rig.rows() == [], turn.data[-2])
        check("silent mid-reply: the log has how much came",
              any(x.endswith("(5 chars received)") for x in t.log), t.log)
    with talk(fail_mid=RuntimeError("SECRET-PATH")) as t:
        turn = t.say("hi")
        check("an unexpected failure: a fixed line for the client, nothing saved",
              turn.data[-2]["token"].startswith("Error: the curator could not finish")
              and "SECRET-PATH" not in "".join(turn.frames) and t.rig.rows() == [], turn.data[-2])
        check("an unexpected failure: the log has it",
              "[chat] stream failed: RuntimeError: SECRET-PATH" in t.log, t.log)
        check("an unexpected failure: slot and guard are free",
              "curator_done" in t.rig.events and not t.rig.busy())
    with talk([(title_actions, "for_reply", down)]) as t:
        turn = t.say("hi")
        check("failing title actions cost the row only",
              turn.data[-1] == {"done": True} and not any("titles" in f for f in turn.data)
              and t.rig.rows() == [("user", "hi"), ("assistant", "Hello there")]
              and "[chat] title actions unavailable: fake outage" in t.log, t.log)

    done = {"done": True, "prompt_eval_count": 1200, "load_duration": 15e8,
            "prompt_eval_duration": 6e8, "eval_duration": 21e8, "eval_count": 7}
    with _stream_rig([*_OK[:-1], done]) as rig:
        frames, _ = _live_frames(rig, resident=None, dev=True)
    with _stream_rig([*_OK[:-1], done]) as rig:
        quiet, _ = _live_frames(rig, resident=None)
    check("without the dev switch: no closing numbers",
          [f["state"] for f in quiet if f.get("step") == "write"] == ["run"], quiet)
    write = [f for f in frames if f.get("step") == "write"]
    check("the dev switch: the model's own numbers close the reply",
          [f["state"] for f in write] == ["run", "done"] and write[-1]["dev"] == {
              "ollama_read_tokens": 1200, "load_s": 1.5, "read_s": 0.6, "write_s": 2.1, "tokens_out": 7}, write)

    with talk(lines=[{"message": {"content": "ok"}}, {"message": {"content": " <"}}, {"done": True}]) as t:
        turn = t.say("hi")
        check("text the filters hold back still arrives by the end",
              "".join(f.get("token", "") for f in turn.data) == "ok <", turn.data)


def words(*parts):
    return [{"message": {"content": p}} for p in parts]


def reading():
    """The reply read off Ollama's lines: what is shown, saved and logged."""
    cut = "Error: the curator could not finish"
    marker = "<<<UNTRUSTED_SOURCE:plot>>>"
    for name, lines, shown, saved, line in (
            ("words in the closing line count", [*words("ok"), {"done": True, "message": {"content": " end"}}],
             "ok end", "ok end", None),
            ("nothing after the closing line is read", [*words("ok"), {"done": True}, *words("LATE")],
             "ok", "ok", None),
            ("our own markers are neither shown nor saved",
             [*words("a ", marker[:9], marker[9:], "b"), {"done": True}], "a b", "a b", None),
            ("the saved text has no blank ends", [*words("\n ok", " \n"), {"done": True}], "\n ok \n", "ok", None),
            ("a line without a message is no word", [{}, {"message": {}}, *words("", "ok"), {"done": True}],
             "ok", "ok", None),
            ("no word at all: nothing to save", [{"done": True}], "", None, None),
            ("an error line: its words and the held ones stay out",
             [*words("ok", " <"), {"error": "E" * 400, "message": {"content": "UNWANTED"}}, *words("LATE\n")],
             "ok " + cut, None, f"[chat] Ollama stopped mid-reply: {'E' * 300!r}"),
            ("cut at the length limit: the held words still come",
             [*words("ok", " <"), {"done": True, "done_reason": "length"}],
             "ok <" + cut, None, "[chat] reply cut at the length limit (4 chars)"),
            ("no closing line: the held words stay out", words("ok", " <"),
             "ok " + cut, None, "[chat] Ollama's stream ended without done (4 chars)")):
        with talk(lines=lines) as t:
            turn = t.say("hi")
            got = "".join(f.get("token", "") for f in turn.data)
            check(f"reading, {name}: shown",
                  got.startswith(shown) if shown.endswith(cut) else got == shown, got)
            check(f"reading, {name}: saved", t.rig.rows() == (
                [("user", "hi"), ("assistant", saved)] if saved else []), t.rig.rows())
            fuss = [x for x in t.log if x.startswith(("[chat] Ollama stopped", "[chat] reply cut",
                                                      "[chat] Ollama's stream"))]
            check(f"reading, {name}: logged", fuss == ([line] if line else []), fuss)
            check(f"reading, {name}: the turn ends", turn.data[-1] == {"done": True}, turn.data[-1])

    with talk(lines=[*words("<think>", "hm", "</think>", "ok"), {"done": True}], think_tags=True) as t:
        turn = t.say("hi")
        check("reading: thoughts are neither shown nor saved",
              [f["token"] for f in turn.data if "token" in f] == ["ok"]
              and t.rig.rows()[-1] == ("assistant", "ok"), (turn.data, t.rig.rows()))

    done = {"done": True, "prompt_eval_count": 1200, "load_duration": 15e8,
            "prompt_eval_duration": 6e8, "eval_duration": 21e8, "eval_count": 7}
    with _stream_rig([*words("ok", " <"), done]) as rig:
        frames, _ = _live_frames(rig, resident=None, dev=True)
    tail = [f.get("token") or (f["step"], f["state"]) for f in frames
            if "token" in f or f.get("step") == "write"]
    check("reading: writing is said before the first word, the numbers before the last held one",
          tail == [("write", "run"), "ok", " ", ("write", "done"), "<"], tail)
    with _stream_rig([*words("<"), done]) as rig:
        frames, _ = _live_frames(rig, resident=None, dev=True)
    tail = [f.get("token") or (f["step"], f["state"]) for f in frames
            if "token" in f or f.get("step") == "write"]
    check("reading: a first word that is held back is a first word",
          tail == [("write", "run"), ("write", "done"), "<"], tail)
    with talk(lines=[*words(*"abcdefgh"), {"done": True}], delay=0.05, heartbeat=0.25) as t:
        frames = t.say("hi").frames
        first = next(i for i, f in enumerate(frames) if '"token"' in f)
        check("reading: words that keep coming need no keepalive between them",
              ": keepalive\n\n" not in frames[first:], frames[first:])
    with talk(lines=[*words("ok"), done]) as t:
        t.say("hi")
        line = next((x for x in t.log if x.startswith("[chat] Ollama read")), "")
        check("reading: the log has Ollama's own count and times",
              line.startswith("[chat] Ollama read 1200 prompt tokens (counted ")
              and "; first word after 0." in line and "(load 1.5 s, prompt 0.6 s) on " in line, line)
        check("reading: ...and the turn's timing with the first word", any(
            x.startswith("[chat] timing:") and "first word 0." in x and "1200 new tokens" in x
            for x in t.log), t.log)
    with talk(lines=[done]) as t:
        t.say("hi")
        check("reading: without a word there is no time of the first one",
              not any("first word 0." in x for x in t.log if x.startswith("[chat] timing:")), t.log)


def the_node_leaves():
    """The host goes away: before the first word the turn moves once, after it never."""
    pc, nas, current, restore = _two_hosts()
    third = types.SimpleNamespace(**{**vars(pc), "url": "http://third:11434"})

    class Leaving:
        """The lines of a stream cut off after ``said``; the routing moves on."""

        def __init__(self, said, then):
            self.said, self.then = said, list(then)

        def __iter__(self):
            yield from self.said
            current[0] = self.then.pop(0)
            raise PcLost("gone")

    def asked(t):
        return [e[1] for e in t.rig.events if e[0] == "request"]
    try:
        with talk(lines=Leaving(words("Half"), [nas])) as t:
            turn = t.say("hi")
            check("the node leaves after a word: no other host is asked, nothing is saved",
                  asked(t) == [pc.url + "/api/chat"] and t.rig.rows() == [], (asked(t), t.rig.rows()))
            check("...and the client reads why",
                  "went away in the middle of this reply" in turn.data[-2]["token"], turn.data[-2])
            check("...and the log how far it was",
                  any(x.endswith("went away mid-reply (4 chars)") for x in t.log), t.log)
        current[0] = pc
        with talk(lines=Leaving([], [nas, third])) as t:
            t.say("hi")
            check("the second host leaves too: that is the end, a third is not asked",
                  asked(t) == [pc.url + "/api/chat", nas.url + "/api/chat"] and t.rig.rows() == [], asked(t))
        current[0] = pc
        with talk(lines=Leaving([], [pc])) as t:
            t.say("hi")
            check("no other host to go to: asked once", asked(t) == [pc.url + "/api/chat"], asked(t))

        def leave(request):
            current[0] = types.SimpleNamespace(**{**vars(nas), "num_ctx": 4096})
            raise PcLost("gone", request=request)
        current[0] = pc
        with talk(fail_first=leave) as t:
            t.seed(*(message(role, f"{role}-{i} " + "w" * 1400, i)
                     for i, role in enumerate(["user", "assistant"] * 8)))
            t.say("hi")
            first, second = [e[1] for e in t.rig.events if e[0] == "messages"]
            check("the turn moves to a smaller window: its messages are fitted again, the newest stay",
                  len(second) < len(first) and second[-1] == first[-1] and second[0]["role"] == "system",
                  (len(first), len(second)))
            bodies = [e[1] for e in t.rig.events if e[0] == "sent"]
            check("each host gets the same request with its own window and room for the answer", [
                (b["model"], b["stream"], b["keep_alive"], b["options"]["temperature"], b["options"]["num_ctx"],
                 b["options"]["num_predict"], b["options"].get("num_gpu")) for b in bodies] == [
                (chat.settings.CURATOR_MODEL or chat.settings.BASE_CURATOR_MODEL, True, CURATOR_KEEP_ALIVE, 0.7,
                 *room) for room in ((16384, 4096, 99), (4096, 1024, None))], [b["options"] for b in bodies])
            check("...and the log names the host that answers instead", any(
                x.endswith(f" went away before the reply started - answering on {nas.url}") for x in t.log), t.log)
            check("...and its answer gets the room of that window",
                  any("window 4096 minus 1024 predict" in x and x.endswith(f" on {nas.url}") for x in t.log), t.log)

        class GoneThenSilent:
            """The first host goes away, the second takes the request and says nothing."""
            errors = [PcLost("gone"), httpx.ReadTimeout("silent")]

            def __iter__(self):
                current[0] = nas
                raise self.errors.pop(0)
        current[0] = pc
        with talk(lines=GoneThenSilent()) as t:
            turn = t.say("hi", admin=True)
            check("the second host says nothing: the log names that one, the owner reads how long",
                  f"[chat] Ollama at {nas.url} sent nothing for 600 s (0 chars received)" in t.log
                  and "sent no answer for 10 minutes" in turn.data[-2]["token"], (t.log, turn.data[-2]))
    finally:
        restore()


def before_the_headers():
    """Ollama sends its headers with the first token: what goes on until then."""
    with talk([(chat, "_STILL_WAITING_S", 0.1)], header_delay=0.35, heartbeat=0.05) as t:
        waits = [s for s in t.say("hi").status if s.startswith("Still waiting")]
        check("waiting: a minute that has not passed is said as one",
              waits and all("(1 min)" in s for s in waits), waits)
    with talk(header_delay=0.5, heartbeat=0.2) as t:
        frames = t.say("hi").frames
        first = next(i for i, f in enumerate(frames) if '"token"' in f)
        check("waiting: a beat just before the first word needs no second one",
              1 <= frames[:first].count(": keepalive\n\n") <= 2, frames[:first])

    async def leave(t):
        resp = await t.rig.start("hi")
        async for f in resp.body_iterator:
            if f == ": keepalive\n\n":
                break
        await resp.body_iterator.aclose()
        return [task for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.cancelling()]
    with talk(header_delay=5.0, heartbeat=0.05) as t:
        left = asyncio.run(leave(t))
        check("the client leaves while waiting: the request is taken back at once",
              left == [] and any(e[0] == "request" for e in t.rig.events) and not t.rig.busy(), left)


def loading():
    """A model that is not loaded loads first, as a step of its own."""
    model = chat.settings.CURATOR_MODEL or chat.settings.BASE_CURATOR_MODEL
    host = chat.host_for("chat")
    asked = []

    def residents(answer):
        async def loaded_models(url=None):
            asked.append(url)
            return answer
        return [(llm_priority, "loaded_models", loaded_models)]

    async def live(t, leave=False):
        """The frames of a turn with its progress shown; ``leave`` at the first beat."""
        token = turn_progress.current.set(turn_progress.TurnProgress(say=lambda k, **v: k, dev=True))
        try:
            resp = await t.rig.start("hi")
        finally:
            turn_progress.current.reset(token)
        frames = []
        async for f in resp.body_iterator:
            frames.append(f)
            if leave and f == ": keepalive\n\n":
                break
        await resp.body_iterator.aclose()
        left = [task for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.cancelling()]
        return frames, left

    def steps(frames):
        data = [json.loads(f[6:]) for f in frames if f.startswith("data: ")]
        return [f for f in data if "step" in f and f["step"] != "context"]

    def sent(t):
        return [e[1] for e in t.rig.events if e[0] == "sent"]

    with talk(residents([]), header_delay=0.3, heartbeat=0.07) as t:
        frames, _ = asyncio.run(live(t))
        seen = steps(frames)
        check("loading: its own step, before the read",
              [(f["step"], f["state"]) for f in seen][:3] == [("load", "run"), ("load", "done"), ("read", "run")]
              and seen[0]["status"] == word(spec("chat.status.loading_model"), "en"), seen)
        check("loading: the step says how long it took", 0.3 <= seen[1]["dev"]["load_s"] <= 1.5, seen[1])
        run_at, done_at = (next(i for i, f in enumerate(frames) if '"load"' in f and f'"{state}"' in f)
                           for state in ("run", "done"))
        between = frames[run_at + 1:done_at]
        check("loading: a beat each interval, nothing else",
              2 <= len(between) <= 4 and set(between) == {": keepalive\n\n"}, between)
        load, reply = sent(t)
        check("loading: the card of the chat's host is asked", asked == [host.url], asked)
        check("loading: the reply's request without messages and without a stream",
              (load["messages"], load["stream"]) == ([], False) and reply["messages"] and reply["stream"] is True
              and {**load, "messages": 0, "stream": 0} == {**reply, "messages": 0, "stream": 0}, load)
        check("loading: ...to the same address",
              [e[1] for e in t.rig.events if e[0] == "request"] == [host.url + "/api/chat"] * 2, t.rig.events)
        check("loading: only the reply is saved", t.rig.rows() == [("user", "hi"), ("assistant", "Hello there")])

    tagged = model if ":" in model else model + ":latest"
    for name, answer, loads in (
            ("loaded, by its name", [{"name": "other:1b"}, {"name": tagged}], 0),
            ("loaded, in the other field", [{"model": tagged}], 0),
            ("another one is loaded", [{"name": "other:1b"}, {}], 1),
            ("Ollama does not say", None, 0)):
        with talk(residents(answer)) as t:
            frames, _ = asyncio.run(live(t))
            check(f"loading, {name}: " + ("a step" if loads else "no step"),
                  (len(sent(t)) - 1, [f["step"] for f in steps(frames)].count("load")) == (loads, 2 * loads), steps(frames))

    asked.clear()
    with talk(residents([])) as t:
        t.say("hi")
        check("without live progress: nothing is asked, the reply loads it", (asked, len(sent(t))) == ([], 1), asked)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)
    with talk(residents([]), fail_first=refuse) as t:
        frames, _ = asyncio.run(live(t))
        check("a load that fails: the step ends, the reply comes",
              [(f["step"], f["state"]) for f in steps(frames)][:2] == [("load", "run"), ("load", "done")]
              and t.rig.rows() == [("user", "hi"), ("assistant", "Hello there")], frames)
        check("...and the log says so",
              f"[chat] preload of {model} failed (refused); the reply loads it" in t.log, t.log)

    with talk(residents([]), header_delay=5.0, heartbeat=0.05) as t:
        frames, left = asyncio.run(live(t, leave=True))
        check("the client leaves while the model loads: the load is taken back at once, nothing follows",
              (left, [m["messages"] for m in sent(t)], steps(frames)[-1]["state"]) == ([], [[]], "run"), (left, frames))
        check("...slot and guard are free, nothing is saved",
              "curator_done" in t.rig.events and not t.rig.busy() and t.rig.rows() == [], t.rig.events)


def gpu_slot():
    """The slot a turn holds: which one it hands back, and when."""
    held = types.SimpleNamespace(url="http://held:11434")
    probed, freed, asked, ready = [], [], [], []

    async def start(owner, **kw):
        asked.append((owner, kw))
        while not ready:
            await asyncio.sleep(0.01)
        return held

    async def refused(owner, **kw):
        raise RuntimeError("no slot")

    async def probe(model, url=None):
        probed.append((model, url))
        raise ValueError("fake outage")
    rig = [(llm_priority, "curator_start", start), (llm_priority, "curator_busy", lambda *a: True),
           (llm_priority, "curator_done", lambda **kw: freed.append(kw)),
           (llm_priority, "check_curator_vram_health", probe), (chat, "_HEARTBEAT_S", 0.03)]

    async def leave_at(t, frame, then=None):
        """The client goes away while ``frame`` is the last one it got."""
        resp = await t.rig.start("hi")
        async for f in resp.body_iterator:
            if f == frame:
                if then:
                    then()
                    await asyncio.sleep(0.06)
                break
        else:
            raise AssertionError(f"no frame {frame!r}")
        await resp.body_iterator.aclose()
        return list(freed)      # by now, not whenever the loop cleans up

    with talk(rig) as t:
        at_once = asyncio.run(leave_at(t, ": keepalive\n\n", lambda: ready.append(1)))
        check("the slot arrives as the client leaves the queue: handed back at once, once",
              at_once == freed == [{"lane": held}] and not t.rig.busy(), freed)
        freed.clear()
        asyncio.run(leave_at(t, ""))
        check("the client leaves with the slot in hand, before the reply: handed back, once",
              freed == [{"lane": held}] and not t.rig.busy(), freed)
        check("neither got as far as a request", not any(e[0] == "request" for e in t.rig.events), t.rig.events)
        check("a chat queues as a user who waits",
              asked == [("chat", {"priority": llm_priority.INTERACTIVE})] * 2, asked)
        freed.clear()
        t.say("hi")
        check("a turn that waited: its slot is handed back, once", freed == [{"lane": held}], freed)
        check("a reply shorter than the probe's wait: the card is never asked", probed == [], probed)

    freed.clear()
    lines = [{"message": {"content": w}} for w in "abcde"] + [{"done": True}]
    with talk(rig, lines=lines, delay=0.6) as t:
        turn = t.say("hi")
        check("the probe asks the card the turn holds about the curator, once",
              probed == [(chat.settings.CURATOR_MODEL or chat.settings.BASE_CURATOR_MODEL, held.url)], probed)
        check("a probe that fails costs nothing: no warning, the whole reply",
              not any("warning" in f for f in turn.data)
              and "".join(f.get("token", "") for f in turn.data) == "abcde", turn.data)

    async def slow(owner, **kw):
        await asyncio.sleep(0.1)
        return held
    for url, preloaded in ((held.url, 0), (chat.host_for("chat").url, 1)):
        held.url = url
        with _stream_rig(heartbeat=0.03) as live:
            saved, llm_priority.curator_start = llm_priority.curator_start, slow
            try:
                frames, preloads = _live_frames(live, resident=[])
            finally:
                llm_priority.curator_start = saved
            asked_at = [e[1] for e in live.events if e[0] == "resident"]
            where = "the chat's own host" if preloaded else "another host"
            check(f"the slot is on {where}: " + ("its card is asked, the model loads first" if preloaded
                                                 else "no look, no loading step"),
                  (asked_at, len(preloads)) == ([url] * preloaded, preloaded), (asked_at, preloads))
            check(f"the slot is on {where}: a wait nobody queued for is no queue step",
                  not any(f.get("step") == "queue" for f in frames), frames)

    freed.clear()
    with talk([*rig, (llm_priority, "curator_start", refused)]) as t:
        try:
            t.say("hi")
            raised = None
        except RuntimeError as e:
            raised = str(e)
        check("no slot to be had: the turn ends there, nothing is handed back, the guard is free",
              (raised, freed, t.rig.busy()) == ("no slot", [], False), (raised, freed))


def the_turns_end():
    """What a whole reply leaves behind, seen from the background work."""
    started, extracted, gated = [], [], []

    def track(coro, name=None):
        started.append((name, dict(inspect.getcoroutinelocals(coro))))
        coro.close()

    def gate(text, anchor):
        gated.append((text, anchor))
        return True
    rig = [(chat_after_turn, "_schedule_post_turn", FOLLOW_UP), (bg_tasks, "track_task", track),
           (episodic_memory, "schedule_thread_extraction", lambda *a, **k: extracted.append((a, k))),
           (episodic_memory, "protection_gate", gate)]

    with talk(rig, detect={ASK_A: ("Film A", None)}, cascade={"Film A": (FILM_A, "movie")}) as t:
        t.say(ASK_A)
        keeps = dict(started).get("check_protection_intent_bg")
        check("a whole reply: the keep check gets the turn and the title it was about",
              keeps == {"user_id": _UID, "user_msg": ASK_A, "assistant_msg": "Hello there",
                        "anchor_title": "Film A", "anchor_category": "movie", "thread_id": "general"}, keeps)
        check("a whole reply: the check for an answer to a question gets it too",
              dict(started).get("check_verification_response") == {
                  "user_id": _UID, "user_message": ASK_A, "thread_id": "general"}, started)
        check("a whole reply: the memories are read later, in the turn's domain",
              extracted == [((_UID, "general"), {"media_category": "movie"})], extracted)
        check("a whole reply: the member's own words are gated", gated == [(ASK_A, "Film A")], gated)

        # The title is read when the turn is saved: corrected meanwhile, the new one counts.
        gated.clear()
        real = chat_after_turn._persist_turn

        def corrected(*a):
            real(*a)
            chat._set_thread_active_title(_UID, "general", ("Show B", {}, "show"))
        chat_after_turn._persist_turn = corrected       # restored by the rig
        t.say(ASK_A)
        check("a title corrected while the turn is saved: the new one counts", gated == [(ASK_A, "Show B")], gated)

    for name, options in (("a reply that breaks off", {"lines": [{"message": {"content": "Half"}}]}),
                          ("an empty reply", {"lines": [{"done": True}]}),
                          ("a refused request", {"status": 500})):
        started.clear()
        extracted.clear()
        with talk(rig, **options) as t:
            t.say("hi")
            check(f"{name}: nothing is saved, nothing follows",
                  (t.rig.rows(), started, extracted) == ([], [], []), (t.rig.rows(), started))

    started.clear()
    extracted.clear()
    with talk([*rig, (chat_after_turn, "_persist_turn", down)]) as t:
        turn = t.say("hi")
        check("a turn that could not be saved: a warning after the reply, nothing follows",
              [f for f in turn.data if "warning" in f or "done" in f] == [
                  {"warning": word(spec("chat.warn.not_saved"), "en"), "severity": "moderate"}, {"done": True}]
              and not started and not extracted, turn.data)
        check("...and the log names the thread", "[chat] turn not persisted (thread=general)" in t.log, t.log)


def the_title_row():
    """The one-tap actions under a reply, after its last word."""
    index = [("film a", "Film A", "movie"), ("show b", "Show B", "show")]
    said = "**Show B** or **Film A**, not **Film Z**."
    rig = [(title_actions, "for_reply", FOR_REPLY), (chat, "_library_title_index", lambda: index),
           (media_server, "active_kind", lambda *a: "plex"),
           (plex_playlists, "get_machine_identifier", later("MACHINE")),
           (server_links, "_miss", {"until": 0.0})]
    row = {"titles": [
        {"title": "Show B", "category": "show", "protected": True},
        {"title": "Film A", "category": "movie", "protected": False,
         "link": server_links.PLEX_WEB.format(mid="MACHINE", key="1234")}]}
    lines = [*words(said), {"done": True}]

    def held():
        seed(LibraryItem(plex_rating_key="1234", media_type="movie", title="Film A"),
             ProtectedMedia(user_id=_UID, identifier="Show B", title="Show B", category="show", source="manual"),
             ProtectedMedia(user_id=1, identifier="Film A", title="Film A", category="movie", source="manual"))

    with talk(rig, lines=lines) as t:
        held()
        turn = t.say("hi")
        check("the title row: one frame between the reply and the end, the member's own keeps, no server key",
              turn.data[-2:] == [row, {"done": True}] and sum("titles" in f for f in turn.data) == 1,
              turn.data[-3:])
    with talk([*rig, (chat_after_turn, "_persist_turn", down)], lines=lines) as t:
        held()
        turn = t.say("hi")
        check("a turn that could not be saved: the row still comes, after the warning",
              "warning" in turn.data[-3] and turn.data[-2:] == [row, {"done": True}], turn.data[-3:])

    async def half(items, *a, **k):
        items[0]["link"] = "LINK"
        raise ValueError("fake outage")
    with talk([*rig, (server_links, "attach_links", half)], lines=lines) as t:
        turn = t.say("hi")
        check("links that break off cost the whole row, not the turn",
              turn.data[-1] == {"done": True} and not any("titles" in f for f in turn.data)
              and len(t.rig.rows()) == 2 and "[chat] title actions unavailable: fake outage" in t.warned,
              (turn.data[-2:], t.warned))

    linked, asked = [], []

    async def attach(items, *a, **k):
        linked.append(items)

    def look(user_id, reply, library):
        asked.append((user_id, reply, library()))
        return []
    spy = [*rig, (title_actions, "for_reply", look), (server_links, "attach_links", attach)]
    with talk(spy, lines=lines) as t:
        turn = t.say("hi")
        check("no title of the library: no links asked, no frame, no warning",
              asked == [(_UID, said, index)] and not linked and not any("titles" in f for f in turn.data)
              and not any("title actions" in x for x in t.log), (asked, linked, t.log))
    for name, options in (("a reply that breaks off", {"lines": words(said)}),
                          ("an empty reply", {"lines": [{"done": True}]}),
                          ("a refused request", {"status": 500})):
        asked.clear()
        with talk(spy, **options) as t:
            t.say("hi")
            check(f"{name}: no titles are looked for", asked == [], asked)


for part in (plain, found, found_edges, found_by_domain, not_found, cached, from_the_last_reply,
             a_follow_up_that_names_no_title, redirect,
             title_knowledge, album, discussion, background, window_and_layout, the_turns_numbers, stream, reading, the_node_leaves,
             before_the_headers, loading, gpu_slot, the_turns_end, the_title_row):
    part()
check.done()
