"""The embedding migration (services/embedding_migration.py): every vector
onto another model, one atomic flip, a full rollback - and never a deleted
live corpus.

Found in the 2026-10 vector/memory audit: the v1 -> v2 run created an EMPTY
v1, deleted the live corpus, found 0 docs to copy and aborted at the eval
gate with the corpus already gone. The generic run (2026-12-01) refuses
before it creates or deletes anything, writes nothing live before its flip,
and its rollback also brings back the memory and principle vectors.

    python tests/test_embedding_migration_guard.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import math

conn = app_db()

import src.services.embed_service as es  # noqa: E402
import src.services.embedding_migration as em  # noqa: E402
import src.vector_store.chromadb_wrapper as cw  # noqa: E402
from src.database.models import CuratorPrinciple, EpisodicMemory, User  # noqa: E402
from src.services.app_state import set_state  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

NOMIC = dict(em.V2_PROFILE)
GEMMA = em.target_profile("embeddinggemma")

# ── a deterministic embedder: letter counts, one fixed permutation per model ──
# Neighbourhoods survive the switch (the eval gate passes), vectors differ, and
# every input is recorded with its model and format.
seen: list = []


def _vec(text: str, model: str) -> list:
    body = text.split(": ", 1)[-1].split("| text: ", 1)[-1].lower()
    v = [float(body.count(c)) + 0.01 for c in "abcdefghijklmnopqrstuvwxyz"]
    if model.startswith("embeddinggemma"):
        v = v[::-1]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


gpu_calls: list = []


async def fake_post(model, inputs, num_ctx, gpu=False):
    seen.extend((model, t) for t in inputs)
    gpu_calls.append(gpu)
    return [_vec(t, model) for t in inputs]


es._post_embed = fake_post


def use(profile):
    set_state(es.PROFILE_KEY, json.dumps(profile))
    es._profile_cache["value"] = None


def run(model, gpu=False):
    task = task_monitor.create(name="migration test", category="test")
    return asyncio.run(em.run_embedding_migration(task, model, gpu=gpu)), task


# ── the live store: nomic, documents, phrases, a phrase map ──────────────────
use(NOMIC)
live = cw.get_chroma_db()
topics = ["zombies overrun a quiet mountain town while survivors barricade the church",
          "two rival chefs compete in a tiny kitchen to win back their old restaurant",
          "a lonely astronaut repairs a failing station far beyond the orbit of mars",
          "a detective in rainy streets hunts a killer who leaves riddles at each scene"]
docs, ids = [], []
for i in range(24):
    docs.append(f"{topics[i % 4]} - variant {i} with a little extra narrative padding here")
    ids.append(f"movie:{i}")
live.upsert_documents(documents=docs, embeddings=[_vec(d, NOMIC["model"]) for d in docs],
                      metadatas=[{"title": f"T{i}", "emb_model": NOMIC["model"]} for i in range(24)],
                      ids=ids)
phrases = ["zombie siege", "kitchen rivalry", "space repair", "rainy noir"]
live.facets_replace("movie:0", phrases, [_vec(p, NOMIC["model"]) for p in phrases],
                    [{"title": "T0", "emb_model": NOMIC["model"], "facet": "theme"}] * 4,
                    [f"movie:0::f{i}" for i in range(4)])

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="jane", is_admin=True, is_active=True))
    db.flush()
    for text in ("Jane Doe loves slow space dramas", "Jane Doe skips kitchen comedies"):
        db.add(EpisodicMemory(user_id=1, memory_type="explicit_statement", content=text,
                              embedding_json=json.dumps(_vec(text, NOMIC["model"]))))
    db.add(CuratorPrinciple(user_id=1, text="Keep quiet space films",
                            embedding_json=json.dumps(_vec("Keep quiet space films", NOMIC["model"]))))
    db.commit()


def memory_vectors() -> dict:
    with conn.get_db_session() as db:
        return {r.content: json.loads(r.embedding_json) for r in db.query(EpisodicMemory).all()}


before = memory_vectors()

# ── refusals: nothing created, nothing deleted ───────────────────────────────
names0 = em._collection_names(live.client)
res, _ = run("mystery-embedder:1b")
check("a model without calibrated thresholds is refused", res == {"ok": False, "reason": "no_calibrated_spec"})
res, _ = run("nomic-embed-text-v2-moe")
check("the live model is refused", res["reason"] == "already_on_model")
check("...and neither refusal created or deleted a collection", em._collection_names(live.client) == names0)
check("a target named like a kept collection is refused (it would be deleted)",
      em._preflight(NOMIC, dict(GEMMA, collection=NOMIC["collection"]), names0, {}) == "target_is_a_kept_collection"
      and em._preflight(NOMIC, GEMMA, names0, dict(GEMMA)) == "target_is_a_kept_collection")

# ── a cancelled run changes nothing live ─────────────────────────────────────
task = task_monitor.create(name="cancel test", category="test")
task_monitor.start(task)
from src.services.task_monitor import TaskStatus  # noqa: E402
task.status = TaskStatus.SKIPPED      # what the Activity view's cancel sets
res = asyncio.run(em.run_embedding_migration(task, "embeddinggemma"))
check("a cancelled run stops before the flip", res.get("cancelled") is True
      and es.get_profile()["collection"] == NOMIC["collection"] and memory_vectors() == before)

# ── the run ──────────────────────────────────────────────────────────────────
# The owner put it on the GPU: pages go there while the card is free and
# to the CPU while it is not (looked at every page here). Small pages, so
# the pipeline (read next / write previous while embedding) runs several.
card_free = iter([True, False, True, False, True, True, True, True, True, True, True, True])


async def fake_gpu_free(model):
    return next(card_free, True)


_real_gpu_free, _real_batch, _real_recheck = em._gpu_free, em._BATCH, em._Placement.RECHECK_S
em._gpu_free, em._BATCH, em._Placement.RECHECK_S = fake_gpu_free, 10, 0.0
etas: list = []
_real_set_eta = task_monitor.set_eta
task_monitor.set_eta = lambda t, s: (etas.append(s), _real_set_eta(t, s))[1]
seen.clear()
gpu_calls.clear()
res, mtask = run("embeddinggemma", gpu=True)
em._gpu_free, em._BATCH, em._Placement.RECHECK_S = _real_gpu_free, _real_batch, _real_recheck
task_monitor.set_eta = _real_set_eta
logs = " ".join(x.message for x in mtask.logs)
check("on the GPU while the card is free, on the CPU while it is not - page by page",
      True in gpu_calls and False in gpu_calls and "- GPU" in logs and "- CPU" in logs)
check("...the run states its own time left while copying, and drops it after",
      any(e and e > 0 for e in etas) and etas[-1] is None and mtask.eta_hint is None
      and "re-embedded 24/24" in logs)
check("the run flips onto the target", res.get("ok") and res["model"] == "embeddinggemma"
      and res["docs"] == 24 and res["phrases"] == 4 and res["failed"] == 0)
prof = es.get_profile()
check("...the live profile names the new model and both new collections",
      prof["model"] == "embeddinggemma" and prof["collection"] == GEMMA["collection"]
      and prof["phrases_collection"] == GEMMA["phrases_collection"])
gem = [t for m, t in seen if m == "embeddinggemma"]
check("...every document was embedded on the target's document format",
      gem and all(t.startswith("title: none | text: ") for t in gem))
client = live.client
check("...the new collections hold every point, stamped with the new model",
      client.get_collection(GEMMA["collection"]).count() == 24
      and client.get_collection(GEMMA["phrases_collection"]).count() == 4
      and all(m["emb_model"] == "embeddinggemma" for m in
              client.get_collection(GEMMA["collection"]).get(include=["metadatas"])["metadatas"]))
check("...the old collections are kept for a rollback",
      client.get_collection(NOMIC["collection"]).count() == 24
      and client.get_collection(em.DEFAULT_PHRASES).count() == 4)
check("...the live wrapper serves the new ones", cw.get_chroma_db().collection_name == GEMMA["collection"]
      and cw.get_chroma_db().phrases_name == GEMMA["phrases_collection"])
after = memory_vectors()
check("...memories now carry the new model's vectors",
      all(after[t] != before[t] and abs(sum(a * b for a, b in zip(after[t], _vec(t, "embeddinggemma"))) - 1) < 1e-6
          for t in before))
check("...the phrase map carries the new stamp (nanogenres rebuilds on it)",
      {r[8] for r in live._map_rows("SELECT * FROM facet_map")} == {"embeddinggemma"})
check("...the old DB vectors are on file for a rollback", em._vectors_file(NOMIC["model"]).is_file())

# ── rollback: profile, collections, DB vectors ───────────────────────────────
with conn.get_db_session() as db:
    db.add(EpisodicMemory(user_id=1, memory_type="explicit_statement", content="Jane Doe rewatches noir",
                          embedding_json=json.dumps(_vec("Jane Doe rewatches noir", "embeddinggemma"))))
    db.commit()
out = asyncio.run(em.rollback_embedding_migration())
check("rollback goes back to the previous profile", out["ok"] and es.get_profile()["model"] == NOMIC["model"]
      and es.get_profile()["collection"] == NOMIC["collection"])
back = memory_vectors()
check("...restores every memory vector from the file",
      all(back[t] == before[t] for t in before) and out["db_vectors_restored"] >= 3)
check("...and re-embeds a memory written after the flip on the old model",
      out["db_vectors_re_embedded"] == 1
      and abs(sum(a * b for a, b in zip(back["Jane Doe rewatches noir"],
                                       _vec("Jane Doe rewatches noir", NOMIC["model"]))) - 1) < 1e-6)
check("...and the phrase map stamp", {r[8] for r in live._map_rows("SELECT * FROM facet_map")} == {NOMIC["model"]})
check("a second rollback has nothing to do",
      asyncio.run(em.rollback_embedding_migration())["reason"] == "already_on_previous_profile")

# ── when is the card free? ───────────────────────────────────────────────────
import src.services.llm_lane as lane_mod  # noqa: E402
import src.services.llm_priority as prio  # noqa: E402

resident: list = []


async def fake_loaded(url=None):
    return resident


class _Gate:
    def __init__(self, held):
        self.held = held

    def locked(self):
        return self.held


class _Ln:
    def __init__(self, held):
        self.gate = _Gate(held)


saved = (prio.lanes, prio.loaded_models, lane_mod._game, lane_mod._pressed)
prio.loaded_models = fake_loaded
lane_mod._game = lane_mod._pressed = lambda: False
prio.lanes = lambda: [_Ln(False)]
free = lambda: asyncio.run(em._gpu_free("embeddinggemma"))  # noqa: E731
check("an empty card is free", free() is True)
resident[:] = [{"name": "embeddinggemma:latest", "size_vram": 6e8}]
check("...the embedder itself on it still counts as free", free() is True)
resident[:] = [{"name": "gemma4:26b-a4b-it-qat", "size_vram": 1.5e10}]
check("a curator model on the card: not free", free() is False)
resident[:] = [{"name": "gemma4:26b-a4b-it-qat", "size_vram": 0}]
check("...a model on the CPU only leaves the card free", free() is True)
resident[:] = []
prio.lanes = lambda: [_Ln(True)]
check("a curator slot taken (its model loads next): not free", free() is False)
prio.lanes = lambda: [_Ln(False)]
lane_mod._game = lambda: True
check("a game running: not free", free() is False)
lane_mod._game = lambda: False


async def unreadable(url=None):
    return None


prio.loaded_models = unreadable
check("/api/ps unreadable: counted as busy (the CPU is never wrong)", free() is False)
prio.lanes, prio.loaded_models, lane_mod._game, lane_mod._pressed = saved
check("a CPU run never asks", asyncio.run(em._Placement(False, "embeddinggemma").gpu()) is False)

# ── the run's own time left ──────────────────────────────────────────────────
t = task_monitor.create(name="eta test", category="test")
task_monitor.start(t)
task_monitor.update(t, total=1000, processed=10)
task_monitor.set_eta(t, 3600)
check("a run-supplied ETA wins over the linear guess", 3590 < t.eta_s <= 3600)
task_monitor.set_eta(t, None)
check("...and None hands back to the linear guess", t.eta_hint is None)
task_monitor.done(t, "done")

check.done()
