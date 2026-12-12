"""The taste summary and the chat's taste context, driven end to end.

``_generate_taste_summary`` writes the per-category profile every pitch, judge
verdict and chat opener reads; ``get_user_taste_context`` turns the stored
vectors into the chat's taste block. Only the Ollama boundary and the memory
lookup are faked: the database, the language detection, the pitch blacklist
rule and the model tiers are the app's own.

    python tests/test_taste_context.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime

import httpx

conn = app_db()
from src.config import settings  # noqa: E402
from src.database.models import TasteVectorEntry, User  # noqa: E402
from src.services import embed_service, llm_priority  # noqa: E402
import src.services.taste_context as tc  # noqa: E402

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="owner", is_admin=True),
                User(id=2, plex_user_id="2", plex_username="member")])

# ── the Ollama boundary ──────────────────────────────────────────────────────
posts, gate, made_room, evicted, roles, memory_asks = [], [], [], [], [], []
script = []      # per post: (status, body) or an exception to raise


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        posts.append((url, json))
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return _Resp(*step)


def _ollama_client(timeout=None):
    posts.append(("timeout", timeout))
    return _Client()


async def _gate(label, fn):
    gate.append(label)
    return await fn()


async def _make_room():
    made_room.append(1)


async def _evict():
    evicted.append(1)


async def _memories(user_id, query, top_k=5, media_category=None):
    memory_asks.append((user_id, query, top_k, media_category))
    return []


tc.ollama_client = _ollama_client
tc.ollama_for = lambda role: roles.append(role) or "http://ollama"
tc.retrieve_memories = _memories
tc.format_memories_for_context = lambda mems: "Prefers subtitles over dubs"
llm_priority.background_curator_call = _gate
llm_priority.make_room_for_summarizer = _make_room
embed_service.evict_embedder = _evict

ORDER = [m for m in (settings.CURATOR_MODEL, settings.BASE_CURATOR_MODEL,
                     settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL) if m]


def summary(steps, **kw):
    for lst in (posts, gate, made_room, evicted, roles, memory_asks):
        lst.clear()
    script[:] = steps
    args = dict(user_id=1, genre_affinity={"Heist": 0.9, "Noir": 0.7, "Comedy": 0.2},
                top_titles=["Film B", "Film C"], watch_count=42, avg_completion=0.8)
    args.update(kw)
    return asyncio.run(tc._generate_taste_summary(**args))


def bodies():
    return [b for u, b in posts if u != "timeout"]


# ── the prompt ───────────────────────────────────────────────────────────────
out = summary([(200, {"message": {"content": "  You favour heists.\n"},
                      "eval_count": 5, "eval_duration": 1e9})],
              themes=["betrayal"], moods=["tense"], media_type="movie",
              genre_aversion={"Horror": 1, "Musical": 1}, dropped_titles=["Film D"],
              binges=[{"series": "Show A", "episodes": 6, "hours": 5}, {"episodes": 2}])
check("the curator's answer comes back trimmed", out == "You favour heists.")
check("one post, on the curator host, through the background gate",
      roles == ["curator"] and gate == ["taste summary"] and made_room == []
      and [b["model"] for b in bodies()] == ORDER[:1])
check("the embedder is evicted before the curator call", evicted == [1])
check("the client gets 420 s", ("timeout", 420) in posts)
check("memories are read for this category only",
      memory_asks == [(1, "general taste rules exceptions for movie", 5, "movie")])
body = bodies()[0]
check("the request goes to /api/chat, not streamed",
      posts[1][0] == "http://ollama/api/chat" and body["stream"] is False
      and body["options"]["temperature"] == 0.8 and body["options"]["num_predict"] == 700)
prompt = body["messages"][0]["content"]
check.table("the prompt carries the data lines", [
    ("mode", "[MODE: USER TASTE PROFILE GENERATION]", True),
    ("category", "taste in the 'movies' category", True),
    ("volume", "- Volume: 42 plays, 80% avg completion", True),
    ("titles", "- Top Watched / Favorite Titles: Film B, Film C", True),
    ("genres", "- Top Genres: Heist, Noir, Comedy", True),
    ("moods", "- Top Moods/Themes: tense | betrayal", True),
    ("aversion", "- Abandoned / Dropped Genres: Horror, Musical", True),
    ("dropped", "- Dropped Titles (abandoned early): Film D", True),
    ("binges", "- Recent Binges: Show A (6 eps in 5h)\n- User Memories: Prefers subtitles over dubs", True),
    ("domain lock", "This profile covers movies ONLY", True),
], lambda needle: needle in prompt)
from src.services.recommendations_engine import _blacklist_rule  # noqa: E402
check("rule 2 is the shared pitch blacklist", _blacklist_rule(2) in prompt)

summary([(200, {"message": {"content": "x"}})], media_type="music")
mp = bodies()[0]["messages"][0]["content"]
check("music counts plays only, with no binge line or dropped data",
      "- Volume: 42 plays\n" in mp and "taste in the 'music (artists, albums, tracks)' category" in mp
      and "Recent Binges" not in mp and "Dropped Genres: None detected" in mp
      and "(abandoned early): None detected" in mp)

# ── the model chain ──────────────────────────────────────────────────────────
out = summary([(404, {}), httpx.TimeoutException("slow"), (200, {"message": {"content": "  Fine.  "}})])
check("404 and a timeout each fall through to the next model",
      out == "Fine." and [b["model"] for b in bodies()] == ORDER[:3])
check("curator-tier models take the gate, the summariser makes room first",
      len(gate) == 2 and made_room == [1])

FALLBACK = ("You've watched 42 items (80% avg completion). Top genres: Heist, Noir, Comedy. "
            "Frequently watched: Film B, Film C.")
check("a 500 stops the chain and falls back to the stats line",
      summary([(500, {})]) == FALLBACK and len(bodies()) == 1)
check("every model timing out falls back too",
      summary([httpx.TimeoutException("t")] * len(ORDER)) == FALLBACK and len(bodies()) == len(ORDER))
check("a broken client falls back, themes included",
      summary([RuntimeError("down")], themes=["loyalty"])
      == FALLBACK.replace("Frequently", "Recurring themes: loyalty. Frequently"))

# ── the chat's taste block ───────────────────────────────────────────────────


def prof(genres, n=12, themes=None):
    return {"watch_count": n, "avg_completion": 0.75,
            "genre_affinity": {g: 1.0 - i / 10 for i, g in enumerate(genres)},
            "themes": themes or {}}


with conn.get_db_session() as db:
    db.add(TasteVectorEntry(
        user_id=1, watch_count=40, computed_at=datetime(2026, 10, 1),
        genre_affinity=json.dumps({"movie": prof(["Heist", "Noir"], themes={"betrayal": 1}),
                                   "music": prof(["Ambient"]), "anime": prof(["Mecha"], n=3)}),
        top_titles=json.dumps({"movie": ["Film B"], "music": ["Artist E"]}),
        summary_text="[MOVIE] Loves heist films. [MUSIC] Listens to ambient."))


def ctx(uid=1, **kw):
    return asyncio.run(tc.get_user_taste_context(uid, **kw))


check("no profile, no block", ctx(2) == "")
check("a film question gets the film block and its summary", ctx(query="any film tonight?") == (
    "USER TASTE PROFILE — 40 items total, updated 2026-10-01\n\n"
    "🎬 Movies (12 items, 75% avg completion):\n  Genres/styles: Heist, Noir\n"
    "  Themes: betrayal\n  Top titles: Film B\n\n"
    "TASTE SUMMARIES:\n[MOVIE] Loves heist films."))
full = ctx()
check("no query: every category with five plays or more",
      "🎬 Movies" in full and "🎵 Music (12 items" in full and "Anime" not in full
      and full.endswith("TASTE SUMMARIES:\n[MOVIE] Loves heist films.\n[MUSIC] Listens to ambient."))
check("a known category pins the scope", "Music" not in ctx(query="the ending", category="movie"))
check("an unknown category falls back to the keyword guess", "Music" in ctx(category="podcast"))

TD = {"movie": {"watch_count": 9}, "music": {"watch_count": 9}, "show": {"watch_count": 2},
      "anime": {}}
check.table("category detection", [
    ("empty query: all", "", ["anime", "movie", "music", "show"]),
    ("no keyword: all", "the ending though", ["anime", "movie", "music", "show"]),
    ("one keyword", "that album", ["music"]),
    ("general ask widens to populated", "recommend a film", ["movie", "music"]),
    ("two keywords stay", "anime series", ["anime", "show"]),
], lambda q: sorted(tc._detect_relevant_categories(q, TD)))

check.done()
