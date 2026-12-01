"""The bell offers an install with a library the recommended search model
once; a new install starts on it (services/embedding_switch.py).

2026-12-01: embeddinggemma beat nomic on every embedding bench measure. An
update must not change what an install runs, and the switch re-embeds the
whole library, so: offer (with the time it takes for this library), Switch
or Keep, progress, "Search model changed" with OK and Undo, and a week
later the offer to remove the old index.

    python tests/test_embedding_switch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import inspect
import json
from datetime import datetime, timedelta

app_db()

import src.services.embed_service as es  # noqa: E402
import src.services.embedding_migration as em  # noqa: E402
import src.services.embedding_switch as sw  # noqa: E402
import src.services.notifications as nf  # noqa: E402
import src.vector_store.chromadb_wrapper as cw  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

NOMIC = dict(em.V2_PROFILE)
GEMMA = em.target_profile("embeddinggemma")


def use(profile):
    if profile is None:
        from src.database.connection import get_db_session
        from src.database.models import AppState
        with get_db_session() as db:
            db.query(AppState).filter(AppState.key == es.PROFILE_KEY).delete()
            db.commit()
    else:
        set_state(es.PROFILE_KEY, json.dumps(profile))
    es._profile_cache["value"] = None
    sw.forget()


def reset():
    sw.save_state({})
    sw._running["task"] = None
    sw.forget()


# The machine probe talks to Ollama: never here. No background probe; the
# test calls probe() itself with a timed fake.
sw._probe["on"] = True
timed: list = []


def fake_rate(url, model, texts, fmt, seconds=None):
    timed.append((model, fmt, len(texts)))
    return 20.0


_real_rate = sw._rate
sw._rate = fake_rate
installed = {"models": [{"name": "nomic-embed-text-v2-moe:latest"}]}


class _Tags:
    def json(self):
        return installed


import httpx  # noqa: E402
httpx.get = lambda url, timeout=None: _Tags()


# _rate itself: batches round and round for the time budget, at least
# three counted, the model-loading first call not among them.
posts: list = []


class _Client:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, json=None):
        posts.append(len(json["input"]))
        return type("R", (), {"raise_for_status": lambda s: None})()


_real_client = httpx.Client
httpx.Client = _Client
r = _real_rate("http://x", "m", [f"t{i}" for i in range(40)], "{}", seconds=0)
httpx.Client = _real_client
check("probe rate: the median of at least three timed batches after an uncounted warm-up",
      r > 0 and posts == [32, 32, 8, 32])


# ── a new install starts on the recommended model ────────────────────────────
use(None)
check("an install with no stored profile and no vectors starts on embeddinggemma",
      sw.start_profile_for_new_install("embeddinggemma") is True
      and es.get_profile()["model"] == "embeddinggemma")
check("...a second setup run leaves a stored profile alone",
      sw.start_profile_for_new_install("embeddinggemma") is False)
use(None)
db = cw.get_chroma_db()
db.use_collection(NOMIC["collection"], em.DEFAULT_PHRASES)
db.upsert_documents(documents=[f"a title about things number {i}" for i in range(5)],
                    embeddings=[[1.0, 0.0, float(i)] for i in range(5)],
                    metadatas=[{"title": f"T{i}"} for i in range(5)], ids=[f"m:{i}" for i in range(5)])
check("...an install that already has vectors keeps its model (the bell offers the switch)",
      sw.start_profile_for_new_install("embeddinggemma") is False
      and es.get_profile()["model"] == NOMIC["model"])
check("...a model without a calibrated profile is never set", sw.start_profile_for_new_install("mystery:1b") is False)

# ── the offer ────────────────────────────────────────────────────────────────
use(NOMIC)
reset()
c = sw.change()
check("nomic with a library: the switch to the catalog's first embedder is offered",
      c and c["current"] == NOMIC["model"] and c["desired"] == "embeddinggemma" and c["docs"] == 5)
items = sw.bell_items()
check("one offer with Switch and Keep current", len(items) == 1
      and items[0]["action"]["key"] == "embedding_switch" and items[0]["secondary"]["key"] == "embedding_keep")
check("...saying what it costs for this library and that it can be undone",
      "5 titles" in items[0]["text"] and "minutes" in items[0]["text"] and "undo" in items[0]["text"])
check("the time estimate grows with the library", sw.minutes(33238, 96653) > 60 > sw.minutes(500, 1000))
check("...the first offer uses the fallback rates and does not claim a measurement",
      "measured on this machine" not in items[0]["text"])
rates = sw.probe(c)
check("probe: the new model not downloaded yet - the current one is timed and scaled by the bench ratio",
      rates["timed"] == NOMIC["model"] and rates["docs_per_s"] == 24.0
      and timed and timed[0][0] == NOMIC["model"] and timed[0][1] == "search_document: {}")
sw.forget()
items = sw.bell_items()
check("...the offer then says the time was measured on this machine",
      "measured on this machine" in items[0]["text"])
installed["models"].append({"name": "embeddinggemma:latest"})
timed.clear()
rates = sw.probe(c)
check("probe: with the new model downloaded it is timed itself, on its own format, unscaled",
      rates["timed"] == "embeddinggemma" and rates["docs_per_s"] == 20.0
      and timed[0][1] == "title: none | text: {}")
sw.keep()
check("Keep is remembered: the bell is quiet", sw.bell_items() == [])
reset()
use(GEMMA)
check("on the recommended model: nothing to offer", sw.change() is None and sw.bell_items() == [])
use(NOMIC)

# ── start: refusals ──────────────────────────────────────────────────────────
reset()
busy = task_monitor.create(name="Deletion analysis", category="curation")
task_monitor.start(busy)
try:
    sw.start()
    check("a running deletion analysis holds the switch back", False)
except RuntimeError as e:
    check("a running deletion analysis holds the switch back", "Deletion analysis" in str(e)
          and sw._running["task"] is None)
task_monitor.done(busy, "done")

# ── switch: pull if missing, migrate, done notice ────────────────────────────
pulled, migrated = [], []


async def fake_exists(url, model):
    return False


async def fake_pull(url, model):
    pulled.append(model)
    return True


async def fake_migrate(task, model):
    migrated.append(model)
    return {"ok": True, "model": model}


import src.services.setup_wizard as wiz  # noqa: E402
wiz.model_exists, wiz.pull_ollama_model = fake_exists, fake_pull
em.run_embedding_migration = fake_migrate
c = sw.start()
check("start marks it running; the bell shows progress without a button",
      sw.bell_items()[0]["action"] is None and "Changing the search model" == sw.bell_items()[0]["title"])
t = sw._running["task"]
task_monitor.start(t)
task_monitor.update(t, total=1000, processed=250)
check("...counting documents and phrases together while it runs",
      "250 of 1,000 re-embedded" in sw.bell_items()[0]["text"])
try:
    sw.start()
    check("a second start while running is refused", False)
except RuntimeError:
    check("a second start while running is refused", True)
res = asyncio.run(sw.switch(c))
use(GEMMA)          # what the real migration's flip does
check("the switch downloads a missing model, then migrates onto it",
      res["ok"] and pulled == ["embeddinggemma"] and migrated == ["embeddinggemma"] and sw._running["task"] is None)
items = sw.bell_items()
check("the bell says it is done, with OK and Undo",
      len(items) == 1 and items[0]["title"] == "Search model changed"
      and items[0]["action"]["key"] == "embedding_ack" and items[0]["secondary"]["key"] == "embedding_undo")
sw.ack()
check("OK clears the notice; the clean-up waits for the undo week", sw.bell_items() == [])

# a week later
state = sw.load_state()
state["done"]["undo_until"] = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
sw.save_state(state)
items = sw.bell_items()
check("after the undo week: remove the old index?", len(items) == 1
      and items[0]["action"]["key"] == "embedding_cleanup" and "ollama rm nomic" in items[0]["text"])
sw.keep_old()
check("Keep it asks again in a week", sw.bell_items() == [])

# clean-up removes the previous profile's collections, never the live ones
client = cw.get_chroma_db().client
client.get_or_create_collection(GEMMA["collection"], metadata={"hnsw:space": "cosine"})
client.get_or_create_collection(GEMMA["phrases_collection"], metadata={"hnsw:space": "cosine"})
set_state(em.PREV_PROFILE_KEY, json.dumps(NOMIC))
use(GEMMA)
out = sw.cleanup()
names = em._collection_names(client)
check("clean-up removes the old index and keeps the live one",
      NOMIC["collection"] in out["removed"] and NOMIC["collection"] not in names
      and GEMMA["collection"] in names and sw.load_state()["done"].get("cleaned"))

# ── undo: the migration's rollback, then kept ────────────────────────────────
reset()
sw.save_state({"done": {"at": "x", "from": NOMIC["model"], "to": "embeddinggemma",
                        "undo_until": "2999-01-01T00:00:00"}})


async def fake_rollback():
    return {"ok": True}


em.rollback_embedding_migration = fake_rollback
asyncio.run(sw.undo())
st = sw.load_state()
check("Undo rolls back and is remembered as keep (the bell does not ask again at once)",
      "done" not in st and f"{NOMIC['model']}->embeddinggemma" in st["kept"])

# ── wiring ───────────────────────────────────────────────────────────────────
from pydantic import ValidationError  # noqa: E402

from src.routers.auth import require_admin  # noqa: E402
from src.routers.setup import EmbeddingSwitchRequest, SetupCompleteRequest, embedding_switch_endpoint, router  # noqa: E402
from src.services.model_catalog import EMBEDDING_MODELS  # noqa: E402

check("the provider is registered for admins, answered in the bell",
      (nf._embedding_switch_items, True) in nf.PROVIDERS and "embedding_switch" in nf._BELL_ONLY)
route = next((r for r in router.routes if getattr(r, "path", "") == "/embedding-switch"), None)
check("POST /api/setup/embedding-switch exists and is admin-only",
      route is not None and "POST" in route.methods
      and inspect.signature(embedding_switch_endpoint).parameters["_admin"].default.dependency is require_admin)
try:
    EmbeddingSwitchRequest(action="delete")
    check("...and takes only its six answers", False)
except ValidationError:
    check("...and takes only its six answers", EmbeddingSwitchRequest(action="keep_old").action == "keep_old")
check("new installs: the setup's embedding default is the catalog's first, which has a calibrated profile",
      SetupCompleteRequest.model_fields["embedding_model"].default == EMBEDDING_MODELS[0]["model"]
      and em.target_profile(EMBEDDING_MODELS[0]["model"]) is not None)
check("the code default stays nomic: installs without a stored profile run on it",
      es._default_profile()["model"] == "nomic-embed-text-v2-moe" and get_state is not None)

check.done()
