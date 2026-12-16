"""Music ranks a candidate by its nearest artists among the listener's
heaviest ones (taste_engine.pack_neighbours, recommendations_engine).

- the taste blob keeps the NEIGHBOUR_ARTISTS heaviest artists as float16,
  none when there are fewer than NEIGHBOUR_K;
- a candidate close to a few strong artists outranks one close to the
  average of all of them (the centroid would put it the other way round);
- both sides are centred on the corpus mean;
- without neighbours (short history) the centroid ranks as before.

    python tests/test_music_neighbours.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

import numpy as np

import src.services.taste_engine as te

# ── packing ──────────────────────────────────────────────────────────────────
rng = np.random.default_rng(7)
pos = [(list(rng.normal(size=8)), float(w)) for w in range(1, 251)]
packed = te.pack_neighbours(pos)
m = te.unpack_neighbours(packed)
check("the heaviest NEIGHBOUR_ARTISTS are kept, as unit vectors",
      m is not None and m.shape == (te.NEIGHBOUR_ARTISTS, 8)
      and np.allclose(np.linalg.norm(m, axis=1), 1, atol=1e-2))
heaviest = np.asarray(pos[-1][0]) / np.linalg.norm(pos[-1][0])
check("...the heaviest first", np.allclose(m[0], heaviest, atol=1e-2))
check("...dropped artists (negative weight) never count",
      te.pack_neighbours([(v, -w) for v, w in pos]) is None)
check("fewer than NEIGHBOUR_K artists: none kept, the reader keeps the centroid",
      te.pack_neighbours(pos[:te.NEIGHBOUR_K - 1]) is None)
check("a malformed blob entry reads as none", te.unpack_neighbours({"f16": "!!", "n": 3, "dim": 2}) is None
      and te.unpack_neighbours(None) is None)
check("200 artists of 768 dims stay small in the blob",
      len(json.dumps(te.pack_neighbours([(list(rng.normal(size=768)), 1.0)] * 200))) < 450_000)

# ── ranking ──────────────────────────────────────────────────────────────────
conn = app_db()
from src.database.models import EncryptedTasteVector, User  # noqa: E402
import src.services.recommendations_engine as re_  # noqa: E402

DIM = 4
# The listener: ten heavy artists on axis 0, ten on axis 1. Their average
# points between the two, where nobody they play sits.
heavy = [([1.0, 0.0, 0.05 * i, 0.0], 5.0) for i in range(10)] + \
        [([0.0, 1.0, 0.0, 0.05 * i], 5.0) for i in range(10)]
centroid = list(np.mean([v for v, _ in heavy], axis=0))
with conn.get_db_session() as s:
    s.add(User(id=1, plex_user_id="p1", plex_username="u1"))
    s.add(User(id=2, plex_user_id="p2", plex_username="u2"))
    s.flush()
    s.add(EncryptedTasteVector(user_id=1, media_category="music", salt="unencrypted",
                               encrypted_blob=json.dumps({"version": 0, "embedding": centroid,
                                                          "neighbours": te.pack_neighbours(heavy),
                                                          "corpus_mean": [0.0] * DIM})))
    s.add(EncryptedTasteVector(user_id=2, media_category="music", salt="unencrypted",
                               encrypted_blob=json.dumps({"version": 0, "embedding": centroid})))
    s.commit()

stored = {"Artist A": [1.0, 0.0, 0.2, 0.0],      # sits among the axis-0 artists
          "Artist B": [0.7, 0.7, 0.0, 0.0]}      # sits on the average, near nobody
items = [{"title": "Artist B", "genres": ""}, {"title": "Artist A", "genres": ""}]
_saved = re_._chroma_get_by_ids
re_._chroma_get_by_ids = lambda ids: {i: {"embedding": stored[i]} for i in ids if i in stored}
try:
    knn_order = [r["title"] for r in asyncio.run(re_.score_arr_items(1, "music", items, top_n=10))]
    centroid_order = [r["title"] for r in asyncio.run(re_.score_arr_items(2, "music", items, top_n=10))]
finally:
    re_._chroma_get_by_ids = _saved
check("with neighbours: the artist among the ones they play ranks first", knn_order[0] == "Artist A", knn_order)
check("without (short history): the centroid ranks as before, the average first",
      centroid_order[0] == "Artist B", centroid_order)

# centring: a corpus mean along axis 0 makes 'more axis 0' no longer special
with conn.get_db_session() as s:
    s.add(User(id=3, plex_user_id="p3", plex_username="u3"))
    s.flush()
    s.add(EncryptedTasteVector(user_id=3, media_category="music", salt="unencrypted",
                               encrypted_blob=json.dumps({"version": 0, "embedding": centroid,
                                                          "neighbours": te.pack_neighbours(heavy),
                                                          "corpus_mean": [5.0, 0.0, 0.0, 0.0]})))
    s.commit()
re_._chroma_get_by_ids = lambda ids: {i: {"embedding": stored[i]} for i in ids if i in stored}
try:
    ranked = asyncio.run(re_.score_arr_items(3, "music", items, top_n=10))
finally:
    re_._chroma_get_by_ids = _saved
check("with a corpus mean in the blob the neighbours still rank both artists by the embedding",
      all(r["_rec_fit"]["basis"] == "embedding" for r in ranked) and len(ranked) == 2, ranked)

check.done()
