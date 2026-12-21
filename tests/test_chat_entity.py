"""Which library title a chat message names (services/chat_entity).

Pins the library index built from the three *arr caches, the exact scan with
its one-word-title guard, and the curator's entity extraction: when it asks,
what it sends, and that every failure answers "" so the regex fallback runs.

Every title and message here is invented.

    python tests/test_chat_entity.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import time
from contextlib import asynccontextmanager

import src.cache.metadata_cache as mcmod
import src.services.llm_priority as lp
from src.config import settings
from src.services import chat_entity as ce
from src.services.llm_utils import CURATOR_KEEP_ALIVE
from src.services.ollama_hosts import OllamaHost

# ── 1. the index over the three *arr caches ─────────────────────────────────
print("library index")
CACHES = {
    "arr_library:sonarr": {"response": {"items_raw": [
        {"title": "Iron Series BL", "rootFolderPath": "/tv"},
        {"title": "Placeholder Anime AF", "rootFolderPath": "/media/Anime"},
        {"title": "Abc"},                              # normalised under four letters
        {"title": ""}, "not a dict"]}},
    "arr_library:radarr": {"response": [{"title": "Marker Film AJ"}, {"title": "Film‐JN"}]},
    "arr_library:lidarr": {"response": {"items": [{"artistName": "Artist QX"},
                                                  {"title": "no artistName"}]}},
}
builds = []


class FakeCache:
    def __init__(self):
        builds.append(1)

    def get_cache(self, key):
        return CACHES.get(key)

    def close(self):
        pass


orig_mc = mcmod.MetadataCache
mcmod.MetadataCache = FakeCache
ce._LIB_TITLE_INDEX.update(ts=0.0, items=[])
try:
    idx = ce._library_title_index()
    check("the index reads all three caches, anime by root folder, artists by artistName", idx == [
        ("iron series bl", "Iron Series BL", "show"),
        ("placeholder anime af", "Placeholder Anime AF", "anime"),
        ("marker film aj", "Marker Film AJ", "movie"),
        ("film jn", "Film‐JN", "movie"),
        ("artist qx", "Artist QX", "music"),
    ])
    check("a fresh index is served from memory", ce._library_title_index() is idx and len(builds) == 1)
    ce._LIB_TITLE_INDEX["ts"] -= ce._LIB_TITLE_TTL_S + 1
    ce._library_title_index()
    check("...and rebuilt after its TTL", len(builds) == 2)

    class Broken(FakeCache):
        def get_cache(self, key):
            raise RuntimeError("cache unreadable")

    mcmod.MetadataCache = Broken
    ce._LIB_TITLE_INDEX["ts"] -= ce._LIB_TITLE_TTL_S + 1
    kept = ce._library_title_index()
    check("a failed rebuild keeps the last good index", kept == idx)
    check("...and stamps the attempt", time.time() - ce._LIB_TITLE_INDEX["ts"] < 5)
finally:
    mcmod.MetadataCache = orig_mc

check.table("normalising for the match", [
    ("case, dashes and punctuation", "Film‒JN: Part—Two!", "film jn part two"),
    ("None", None, ""),
], ce._norm_for_match)
check.table("a title's bare words", [
    ("a leading article goes", "The Film BF", ["film", "bf"]),
    ("a one-word title keeps it", "The", ["the"]),
], ce._bare_words)

# ── 2. the exact scan ───────────────────────────────────────────────────────
print("exact scan")
LIBRARY = [("Placeholder Film AE", "movie"), ("Placeholder Film AE Two", "movie"),
           ("Duskwood", "show"), ("Lanternfall", "anime"), ("Artist QX", "music")]
ce._LIB_TITLE_INDEX.update(ts=time.time() + 3600, items=[
    (ce._norm_for_match(t), t, c) for t, c in LIBRARY])
check.table("which title a message names", [
    ("the longest contained title wins", "is placeholder film ae two worth it", ("Placeholder Film AE Two", "movie")),
    ("a multi-word title in any case", "PLACEHOLDER FILM AE?", ("Placeholder Film AE", "movie")),
    ("a one-word title written exactly", "I loved Duskwood", ("Duskwood", "show")),
    ("...or quoted", "what about 'duskwood'", ("Duskwood", "show")),
    ("...or next to a media word", "the duskwood series was fun", ("Duskwood", "show")),
    ("...two tokens off a media word", "watched it duskwood yesterday", ("Duskwood", "show")),
    ("a lower-case one-word title alone is not a title", "you can't trust duskwood reputation", None),
    ("a media word three tokens away is too far", "movie i say duskwood is odd", None),
    ("nothing named", "what should I watch tonight", None),
    ("a too-short message", "hi", None),
    ("word-bounded: no match inside a longer word", "artist qxyz is new", None),
], ce._match_library_title)

# ── 3. the curator's entity extraction ──────────────────────────────────────
print("entity extraction")
HOST = OllamaHost(url="http://curator:11434", profile="large", num_ctx=16384)
sent, opened, held = [], [], []


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


answer = [Resp(200, {"message": {"content": '  {"title": "Duskwood"}  '}})]


class Client:
    async def post(self, url, json):
        sent.append((url, json))
        r = answer[0]
        if isinstance(r, Exception):
            raise r
        return r


@asynccontextmanager
async def fake_client(timeout):
    opened.append(timeout)
    yield Client()


@asynccontextmanager
async def fake_priority(owner, *, priority):
    held.append((owner, priority))
    yield


busy = [False]
saved = (ce.host_for, ce.ollama_client, lp.curator_busy, lp.curator_priority)
ce.host_for = lambda role: HOST if role == "chat" else None
ce.ollama_client = fake_client
lp.curator_busy = lambda: busy[0]
lp.curator_priority = fake_priority
try:
    out = asyncio.run(ce._extract_entity_llm("tell me about duskwood"))
    check("the curator's answer comes back stripped", out == '{"title": "Duskwood"}')
    url, body = sent[-1]
    check("it asks the chat host's /api/chat", url == "http://curator:11434/api/chat")
    check("with the neutral system prompt and the message",
          body["messages"] == [{"role": "system", "content": ce._ENTITY_SYSTEM},
                               {"role": "user", "content": "tell me about duskwood"}])
    check("JSON-schema output, deterministic and short",
          body["format"] == ce._ENTITY_SCHEMA and body["options"]["temperature"] == 0.0
          and body["options"]["num_predict"] == 80 and body["stream"] is False)
    check("it runs on the curator with the shared curator payload, never the summariser",
          body["model"] == (settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL)
          and body["model"] != settings.SUMMARIZER_MODEL
          and body["keep_alive"] == CURATOR_KEEP_ALIVE)
    check("the schema asks for one title", ce._ENTITY_SCHEMA == {
        "type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]})
    check("the client gets the entity timeout", opened == [ce._ENTITY_TIMEOUT_S] and ce._ENTITY_TIMEOUT_S == 45.0)
    check("the GPU slot is held as INTERACTIVE",
          held == [("chat: identifying the title", lp.INTERACTIVE)])

    answer[0] = Resp(500, {"error": "boom"})
    check("a non-200 answers nothing", asyncio.run(ce._extract_entity_llm("x")) == "")
    answer[0] = Resp(200, {})
    check("a 200 without a message answers nothing", asyncio.run(ce._extract_entity_llm("x")) == "")
    answer[0] = RuntimeError("connection refused")
    check("a transport error answers nothing", asyncio.run(ce._extract_entity_llm("x")) == "")

    answer[0] = Resp(200, {"message": {"content": '{"title": "Duskwood"}'}})
    HOST = OllamaHost(url="http://curator:11434", profile="small", num_ctx=8192)
    asyncio.run(ce._extract_entity_llm("did artist a win"))
    system = sent[-1][1]["messages"][0]["content"]
    check("a small host's model gets the worked examples",
          system.startswith(ce._ENTITY_SYSTEM) and "Examples:" in system)
    check("a large host's model gets none", "Examples:" not in ce.entity_system("large")
          and ce.entity_system(None) == ce._ENTITY_SYSTEM)

    busy[0] = True
    n = len(sent)
    check("a busy GPU slot answers nothing at once, without queueing for it",
          asyncio.run(ce._extract_entity_llm("x")) == "" and len(sent) == n)
finally:
    ce.host_for, ce.ollama_client, lp.curator_busy, lp.curator_priority = saved

check.done()
