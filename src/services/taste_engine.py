"""
Curatarr - Taste Engine

Computes REAL taste vectors as weighted average embeddings in ChromaDB space.

Pipeline per user per category:
  1. Get all watch history entries for this category
  2. For each entry: look up enriched metadata (themes, mood, tags)
  3. Build a text representation: "Title | genres | themes | mood | tags"
  4. Generate embedding via nomic-embed-text
  5. Weighted average of all embeddings:
       weight = recency_factor * completion_factor * replay_bonus
  6. Store the averaged vector + stats in EncryptedTasteVector (AES-256)
  7. Store plain-text summary in TasteVectorEntry for chat context

The weighted average vector can then be used to query ChromaDB directly:
  "find items closest to this taste vector"
"""

import asyncio
import json
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import numpy as np


from src.config import settings
from src.database.connection import get_db_session
from src.services.i18n import category as cat_name
from src.services.i18n import joined, num, spec
from src.database.models import WatchHistoryEntry, TasteVectorEntry
from src.cache.metadata_cache import MetadataCache
from src.database.runner import run_read, run_write

logger = logging.getLogger(__name__)

from src.services.task_monitor import task_monitor
from src.services.app_state import aset_state, get_state, set_state
from src.services.taste_text import is_stats_line


# ── RECENCY WEIGHTING ─────────────────────────────────────────────────────────

def _naive_utc(value) -> Optional[datetime]:
    """``viewed_at`` as a naive-UTC datetime — the column's convention (every
    writer uses utcfromtimestamp, and ``now`` here is utcnow). Tolerates an
    ISO string or an aware value, so one stray format cannot crash a rebuild
    with a naive/aware subtraction."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def recency_weight(viewed_at: datetime, now: datetime, half_life_days: int = 60) -> float:
    """
    Exponential decay: items watched today = weight 1.0
    Items watched half_life_days ago = weight 0.5
    This means recent taste matters more than old taste.
    """
    viewed_at = _naive_utc(viewed_at)
    if not viewed_at:
        return 0.1
    age_days = max(0, (now - viewed_at).days)
    return math.exp(-age_days * math.log(2) / half_life_days)


# ── SOULSYNC SIGNALS (music) ──────────────────────────────────────────────────
# Following an artist in SoulSync is an explicit, current "more of this": it
# counts like a 5-star rating. A Spotify like still waiting on SoulSync's
# wishlist counts like 4 stars. Same scale as the Plex rating factor
# (rating / 6, 3 stars = 1.0); the higher of the two wins, they never stack.
FOLLOW_FACTOR = 10 / 6.0
LIKED_FACTOR = 8 / 6.0
_SIGNALS_KEY = "soulsync_taste_signals"
_SIGNALS_TTL = timedelta(hours=24)


async def soulsync_signals() -> dict:
    """{normalised artist name: factor} from the SoulSync watchlist and the
    Liked Songs on its wishlist; {} without SoulSync. Kept a day in app_state,
    so a rebuild does not page through the wishlist again, and a failed read
    keeps the last good copy."""
    from src.services import soulsync_client as ss
    if not ss._configured():
        return {}
    try:
        cached = json.loads(await run_read(get_state, _SIGNALS_KEY) or "{}")
        fresh = datetime.utcnow() - datetime.fromisoformat(cached["at"]) < _SIGNALS_TTL
    except (ValueError, TypeError, KeyError):
        cached, fresh = {}, False          # none stored yet, or unreadable: refetch
    except Exception as e:
        logger.warning("[taste] SoulSync signal cache unreadable, refetching: %s", e)
        cached, fresh = {}, False
    if not fresh:
        followed, liked = await ss.watchlist_artists(), await ss.liked_song_artists()
        if followed is not None or liked is not None:
            cached = {"at": datetime.utcnow().isoformat(),
                      "followed": followed if followed is not None else cached.get("followed") or [],
                      "liked": liked if liked is not None else cached.get("liked") or []}
            await run_write(set_state, _SIGNALS_KEY, json.dumps(cached))
    out = {ss.norm_name(n): LIKED_FACTOR for n in cached.get("liked") or []}
    out.update({ss.norm_name(n): FOLLOW_FACTOR for n in cached.get("followed") or []})
    out.pop("", None)
    return out


def artist_weight(last, plays: int, rating, now: datetime, signal: float = 0.0) -> float:
    """One artist's weight in the music vector: recency × log-plays × the
    higher of its best Plex rating (rating / 6) and its SoulSync signal. An
    artist the owner follows but has not played yet is current: recency 1."""
    recency = recency_weight(last, now) if plays else 1.0
    factor = (rating / 6.0) if rating is not None else 1.0
    if signal > factor:
        factor = signal
    return recency * (1.0 + math.log10(max(plays, 1))) * factor


# How hard a dropped item pushes the taste vector AWAY from its profile.
# The old code gave drops a small POSITIVE weight (0.05-0.39), so abandoned
# content still pulled the vector toward itself — the docstring's promised
# negative signal was never implemented.
DROP_PUSH_WEIGHT = 0.35

# plex_sync stores IN-PROGRESS items (viewOffset > 0) as completed=False rows
# and moves their viewed_at forward as playback advances. A partial view this
# recent may simply not be finished yet — it is not a drop.
DROP_GRACE_DAYS = 14

# Series-level drop: nothing finished, at most this many episodes started,
# and idle this long — abandoned early, not paused mid-season.
SERIES_DROP_MAX_EPISODES = 2
SERIES_DROP_IDLE_DAYS = 30
# Newest rows of a series tried as its embedding representative when the
# canonical enrichment key has no profile (aliases cover ≤1000 rows each).
_SERIES_REP_TRIES = 25


def _is_drop(entry: dict, now: Optional[datetime] = None) -> bool:
    """True when the user demonstrably abandoned this item early (<40%
    watched, not completed, and — when ``now`` is given — not touched in the
    last DROP_GRACE_DAYS, so an item still being watched is not a drop).

    Never fires for imported music: those rows carry ms_played but no
    duration_ms, so there is nothing to take a percentage of. (The older
    claim here — that music rows are always completed — is not true: a
    tenth of them are tracks that were skipped. They are down-weighted by
    completion_weight rather than pushed away as drops.)
    """
    if entry.get("completed"):
        return False
    d, v = entry.get("duration_ms"), entry.get("view_offset_ms")
    if not d or v is None:
        return False
    if (v / d) >= 0.4:
        return False
    if now is not None:
        va = _naive_utc(entry.get("viewed_at"))
        if va is not None and (now - va).days < DROP_GRACE_DAYS:
            return False
    return True


def _series_dropped(stats: dict, now: datetime) -> bool:
    """A series the user abandoned: nothing finished, at most
    SERIES_DROP_MAX_EPISODES started, every partial view under 40%, and no
    activity for SERIES_DROP_IDLE_DAYS. One dozed-off episode of a show with
    finished episodes is NOT a drop — it used to push that show's own vector
    into the drop centroid."""
    last = stats["last"]
    if stats["done"] or last is None or not stats["partial"]:
        return False
    return ((now - last).days > SERIES_DROP_IDLE_DAYS
            and len(stats["eps"]) <= SERIES_DROP_MAX_EPISODES
            and all(_is_drop(e, now) for e in stats["partial"]))


def _profile_keys(entries: list, canonical_keys: dict) -> list:
    """The enrichment-cache keys _series_entries may ask about: every played
    episode's (a Plex episode carries its series profile, aliased by the
    enrichment), and each series' own canonical key. A play without the
    alias - an import, a Netflix episode - is found by the canonical one;
    looking up only the episode keys left such a series out of the taste."""
    keys = {f"enriched:{e.get('media_type') or 'movie'}:{e.get('plex_item_id')}" for e in entries}
    for e in entries:
        k = canonical_keys.get(e.get("series_title") or e.get("title"))
        if k:
            keys.add(f"enriched:{e.get('media_type') or 'movie'}:{k}")
    return sorted(keys)


def _series_entries(entries: list, now: datetime, canonical_keys: dict,
                    has_profile, verdicts: Optional[dict] = None) -> list:
    """show/anime: ONE (weight, entry) per series, like the music path does
    per artist. Episode rows all resolve to the SAME series vector (the
    series profile is aliased onto every played episode key), so row-level
    weighting gave a 300-episode sitcom ~600x the pull of a film watched
    once and filled EMBED_CAP with the newest episodes.

    weight = recency(last activity) × (1 + log10(finished episodes)).
    Only ``completed`` rows count as finished (plex_sync sets it at ≥90%): an
    episode at 40-90% is in progress — neither a finished view nor a drop.
    A series with nothing finished is pushed away only when it meets
    ``_series_dropped``; otherwise it is undecided and contributes nothing.

    ``canonical_keys`` maps series title → its EnrichmentStatus key (tried
    first); ``has_profile(entry)`` says whether an entry has an enrichment
    profile. Series without any profile are left to the genre counters.

    ``verdicts`` maps a series title (lower-cased) to the member's post-watch
    verdict factor (services/post_watch). The member said how it landed, so
    the factor scales the series' weight and replaces the guesses: an
    unfinished series counts as one finished episode, a "drop" is not a push
    when they said they liked it, and "Not for me" pushes."""
    by_series: dict = {}
    for e in entries:   # newest first (see _load_watch_entries)
        key = e.get("series_title") or e.get("title")
        if not key:
            continue
        d = by_series.get(key)
        if d is None:
            d = by_series[key] = {"eps": set(), "done": 0, "partial": [],
                                  "last": None, "rows": []}
        d["eps"].add(e.get("plex_item_id"))
        if e.get("completed"):
            d["done"] += 1
        else:
            d["partial"].append(e)
        va = _naive_utc(e.get("viewed_at"))
        if va is not None and (d["last"] is None or va > d["last"]):
            d["last"] = va
        if len(d["rows"]) < _SERIES_REP_TRIES:
            d["rows"].append(e)

    out = []
    for key, d in by_series.items():
        r = recency_weight(d["last"], now)
        f = (verdicts or {}).get(key.lower())
        if f is not None:
            w = r * (1.0 + math.log10(d["done"])) * f if d["done"] else r * f
        elif d["done"]:
            w = r * (1.0 + math.log10(d["done"]))
        elif _series_dropped(d, now):
            w = -DROP_PUSH_WEIGHT * r
        else:
            continue
        mt = d["rows"][0].get("media_type")
        candidates = d["rows"]
        if canonical_keys.get(key):
            candidates = [{"plex_item_id": canonical_keys[key], "media_type": mt,
                           "title": key, "series_title": None}] + candidates
        rep = next((c for c in candidates if has_profile(c)), None)
        if rep is not None:
            out.append((w, rep))
    out.sort(key=lambda x: abs(x[0]), reverse=True)
    return out


def completion_weight(entry: WatchHistoryEntry) -> float:
    """
    Weight based on actual completion percentage.
    - Completed (100%): weight 1.0 — strong positive signal
    - 80-99%: weight 0.85 — very likely enjoyed, probably interrupted
    - 40-79%: weight 0.5 — ambiguous, might have dropped it
    - 1-39%: weight 0.1 — likely didn't enjoy it (negative signal territory)
    Returns negative-ish weight for very low completion to pull the taste
    vector away from this type of content.
    """
    if entry.get('duration_ms') and entry.get('duration_ms') > 0 and entry.get('view_offset_ms'):
        rate = min(1.0, entry.get('view_offset_ms') / entry.get('duration_ms'))
    elif entry.get('completed'):
        rate = 1.0
    else:
        rate = 0.3  # unknown completion, lean slightly negative

    if rate >= 0.9:
        return 1.0
    elif rate >= 0.8:
        return 0.85
    elif rate >= 0.4:
        return 0.5
    else:
        # Low completion — use as negative signal by returning small weight
        # The taste engine will interpret this differently
        return max(0.05, rate)


# ── EMBEDDING ─────────────────────────────────────────────────────────────────

async def embed_text(text: str) -> Optional[list]:
    """Embed one taste-input text via the central embed service.

    DOCUMENT side: the taste centroid is averaged from item texts, so it
    must live in the same space as the indexed item documents (the Nomic
    prefix schema's asymmetry belongs to QUERIES only)."""
    from src.services.embed_service import embed_documents
    vecs = await embed_documents([text])
    return vecs[0] if vecs else None


def _unit(vec) -> Optional[list]:
    """L2-normalize. Every vector entering the centroid average MUST be
    unit-length: the legacy corpus stored RAW vectors (norm ~13) — mixing
    one of those with unit vectors would weight it 13x in the mean."""
    if vec is None or len(vec) == 0:
        return None
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    # isfinite: a NaN norm already failed `> 0`, but an Inf one divided every
    # component to 0 or NaN and sailed into the centroid
    if not math.isfinite(norm) or norm <= 0:
        return None
    return [float(x) / norm for x in vec]


# Per-item lookup in the embed loop: warn on the first failure of each kind,
# DEBUG after, so a broken Chroma is visible without a line per item.
_ITEM_LOOKUP_WARNED: set = set()


def _chroma_item_vector(entry: dict, profile: Optional[dict]) -> Optional[list]:
    """The item's STORED index vector, if it is in ChromaDB (eval 1.3).

    The index and the taste side used to embed two DIFFERENT texts for the
    same item (prose embedding_text vs the pipe template) — every cosine in
    the system compared mismatched representations. Preferring the stored
    vector unifies the representation for free and makes the post-migration
    taste rebuild a lookup instead of a re-embed. Same id cascade as the
    index writer: plex key → tmdb → anilist → title.

    That cascade mixes id spaces in ONE doc-id namespace (TMDB movie 603,
    TMDB TV 603 and AniList 603 are three different titles), so a hit is
    only used after ``_doc_is_item`` confirms the stored doc describes THIS
    item — otherwise another title's vector silently joined the centroid."""
    try:
        from src.vector_store.chromadb_wrapper import get_chroma_db
        chroma = get_chroma_db()
        candidates = [entry.get("plex_item_id")]
        if profile:
            candidates += [profile.get("tmdb_id"), profile.get("anilist_id")]
        candidates += [entry.get("series_title"), entry.get("title")]
        for cid in candidates:
            if not cid:
                continue
            res = chroma.get_by_id(str(cid))
            emb = res.get("embedding") if res else None
            if emb is not None and len(emb):
                if not _doc_is_item(res.get("metadata"), entry, profile):
                    logger.debug("chroma doc %r belongs to another item (%r) — skipped",
                                 cid, (res.get("metadata") or {}).get("title"))
                    continue
                return _unit(list(emb))
        return _title_doc_vector(chroma, entry, profile)
    except Exception as e:
        kind = type(e).__name__
        if kind in _ITEM_LOOKUP_WARNED:
            logger.debug("chroma item lookup failed: %s", e)
        else:
            _ITEM_LOOKUP_WARNED.add(kind)
            logger.warning("chroma item lookup failed (%s; repeats at DEBUG) — "
                           "re-embedding instead: %s", kind, e, exc_info=True)
    return None


# Domains a watch-history media_type may legitimately be indexed under. Loose
# on purpose: an anime film can sit in 'anime' or 'movie', a series in the
# legacy 'tv' epoch or 'anime' — but a movie is never a series and music is
# never video, which is exactly the TMDB-movie-vs-TMDB-TV id collision.
_DOMAIN_COMPAT = {
    "movie": {"movie", "anime"},
    "show": {"show", "tv", "anime"},
    "anime": {"anime", "show", "tv", "movie"},
    "music": {"music"},
}


def _norm_title(t) -> str:
    t = re.sub(r"\s*\(\d{4}\)\s*$", "", str(t or ""))   # corpus_repair's "Title (1999)"
    return re.sub(r"[\W_]+", "", t.casefold())


def _title_doc_vector(chroma, entry: dict, profile: Optional[dict]) -> Optional[list]:
    """A series by its title. The index files it under the show's Plex key,
    a history row only has the episode's (most anime months
    found no vector by id). Library docs win over arr-only ones (``sonarr:…``);
    two works of one title (an original series and its remake) are told apart by the
    profile's year, else neither is used."""
    title = entry.get("series_title") or entry.get("title")
    mtype = entry.get("media_type")
    if not title or mtype not in ("show", "anime") or not hasattr(chroma, "get_by_title"):
        return None
    docs = [d for d in chroma.get_by_title(str(title), mtype)
            if d.get("embedding") is not None and len(d["embedding"])
            and _doc_is_item(d.get("metadata"), entry, profile)]
    year = (profile or {}).get("year")
    if year:
        docs = [d for d in docs if (d.get("metadata") or {}).get("year") in (None, year)] or docs
    if not docs or len({(d.get("metadata") or {}).get("year") for d in docs}) > 1:
        return None
    docs.sort(key=lambda d: ":" in str(d["id"]))
    return _unit(list(docs[0]["embedding"]))


def _doc_is_item(meta: Optional[dict], entry: dict, profile: Optional[dict]) -> bool:
    """Does a stored chroma doc describe this watch-history item? Domain must
    be compatible and, when the doc carries a title, it must be one of the
    item's titles. A doc without metadata cannot be checked — rejected, the
    caller re-embeds from the profile instead (slower, never wrong)."""
    if not meta:
        return False
    mt = (entry.get("media_type") or "").lower()
    dom = (meta.get("domain") or meta.get("media_type") or "").lower()
    if mt in _DOMAIN_COMPAT and dom and dom not in _DOMAIN_COMPAT[mt]:
        return False
    doc_title = _norm_title(meta.get("title"))
    if not doc_title:
        return True
    names = [entry.get("series_title"), entry.get("title")]
    if profile:
        names += [profile.get("title"), profile.get("original_title"),
                  profile.get("title_english"), profile.get("title_romaji")]
    return any(doc_title == _norm_title(n) for n in names if n)


def weighted_mean_embedding(embeddings_weights: list) -> tuple:
    """Weighted mean of unit embeddings → (unit centroid | None, pre_norm).

    Non-negative weights only: the old in-centroid drop subtraction was
    mathematically void (eval 1.8 — the |w| denominator cancelled under L2
    normalisation, so repulsion strength was just the neg/pos mass ratio,
    near zero for typical users). Drops now form their OWN centroid and
    act as a scoring-side penalty instead.

    pre_norm is the length of the mean BEFORE normalisation — the free
    multimodality diagnostic from the eval (PinnerSage rationale): a low
    pre-norm means the items point in conflicting directions and the
    single centroid represents this (user, category) poorly. Logged and
    stored; multi-centroid clustering only gets built if the numbers say
    so ("erst messen, dann bauen").
    """
    valid = [(emb, w) for emb, w in embeddings_weights if emb and w > 0]
    if not valid:
        return None, 0.0

    dim = len(valid[0][0])
    # One space only: a vector of another dimension (a stale cache entry from
    # another model) would index out of range or be silently truncated.
    valid = [(emb, w) for emb, w in valid if len(emb) == dim]
    total_weight = sum(w for _, w in valid)
    if total_weight <= 0:
        return None, 0.0

    avg = [0.0] * dim
    for emb, w in valid:
        factor = w / total_weight
        for i in range(dim):
            avg[i] += emb[i] * factor

    pre_norm = math.sqrt(sum(x * x for x in avg))
    if pre_norm <= 0:
        return None, 0.0
    return [x / pre_norm for x in avg], pre_norm


_MIN_CORPUS = 50


def _clean_unit_rows(embs, min_rows: int = _MIN_CORPUS):
    """The corpus as finite, non-zero, unit-length rows of one dimension, or
    None when fewer than ``min_rows`` survive. The old guard only replaced
    ZERO norms: one NaN row turned the corpus mean into NaN, which json
    stores as ``NaN`` and the deletion reader then turned into a NaN cosine
    for every candidate — each scored as maximally foreign."""
    import numpy as np
    # float32 and ONE copy: Chroma stores float32, so float64 bought no
    # precision and cost 3 full-size copies (a large peak over the four
    # domains). The memo's matrix is read-only, the
    # boolean pick below is the copy we then normalise in place.
    try:
        m = np.asarray(embs, dtype=np.float32)
    except (TypeError, ValueError):   # ragged → mixed dimensions
        return None
    if m.ndim != 2 or len(m) < min_rows:
        return None
    with np.errstate(over="ignore", invalid="ignore"):
        norms = np.linalg.norm(m, axis=1)
    keep = np.isfinite(norms) & (norms > 1e-9)
    if int(keep.sum()) < min_rows:
        return None
    out = m[keep]
    out /= norms[keep, None]
    return out


def _domain_corpus_mean(category: str):
    """Mean of the category's normalized item cloud — the anisotropy
    reference for the cluster-separation gate below. None on a tiny or
    unavailable corpus (callers then fall back to the raw-cosine gate)."""
    if not category:
        return None
    try:
        from src.vector_store.chromadb_wrapper import get_chroma_db
        m = _clean_unit_rows(get_chroma_db().embeddings_for_domain(category))
        return None if m is None else m.mean(axis=0)
    except Exception as e:
        logger.warning("corpus mean for %s failed — raw-cosine gate: %s", category, e)
        return None


THEME_CENTROID_MIN = 20   # titles with theme facets needed for a centre
# Music ranks a candidate by its nearest artists among the listener's
# strongest ones (by taste weight: recent and often played), not by one
# centre or a few clusters. The vectors ride in the taste blob as float16.
NEIGHBOUR_ARTISTS = 200
NEIGHBOUR_K = 10


def pack_neighbours(pos: list) -> Optional[dict]:
    """The NEIGHBOUR_ARTISTS heaviest (vector, weight) pairs as unit float16
    vectors, base64; None with fewer than NEIGHBOUR_K (the reader then keeps
    the centroid or the clusters)."""
    import base64

    import numpy as np
    top = sorted((p for p in pos if p[0] is not None and p[1] > 0), key=lambda p: -p[1])[:NEIGHBOUR_ARTISTS]
    if len(top) < NEIGHBOUR_K:
        return None
    m = np.asarray([p[0] for p in top], dtype=np.float32)
    n = np.linalg.norm(m, axis=1, keepdims=True)
    m = (m / np.where(n > 0, n, 1)).astype(np.float16)
    return {"n": int(m.shape[0]), "dim": int(m.shape[1]),
            "f16": base64.b64encode(m.tobytes()).decode("ascii")}


def unpack_neighbours(packed) -> Optional["np.ndarray"]:
    """pack_neighbours' matrix (n x dim, float32), or None when absent or
    malformed."""
    import base64

    import numpy as np
    try:
        m = np.frombuffer(base64.b64decode(packed["f16"]), dtype=np.float16)
        m = m.reshape(int(packed["n"]), int(packed["dim"])).astype(np.float32)
    except (KeyError, TypeError, ValueError):
        return None
    return m if np.isfinite(m).all() and m.shape[0] >= NEIGHBOUR_K else None


RECALL_MIN_SHARE = 0.15   # a taste cluster carries at least this share of the mass
RECALL_MIN_CLUSTERS = 3   # ...and there are this many, or the one centroid serves


def _theme_centroid(domain: str, weighted_titles: list) -> Optional[dict]:
    """Taste engine stage 3 (music): the user's centre over the THEME
    phrases of what they play, against the domain's phrase mean.

    The music ranking uses it only for artists without a stored vector;
    the profile embedding ranks the rest. Only music builds one. Blocking:
    Chroma thread.

    ``weighted_titles``: [(weight, title)] with weight > 0. Returns
    {"centroid", "mean", "titles"} or None when too few carry themes."""
    import numpy as np
    from src.vector_store.chromadb_wrapper import get_chroma_db
    db = get_chroma_db()
    vecs = db.theme_vectors_by_title(domain, [t for _w, t in weighted_titles])
    if len(vecs) < THEME_CENTROID_MIN:
        return None
    mean = db.theme_mean(domain)
    if mean is None:
        return None
    acc = np.zeros_like(mean)
    used = 0
    for w, t in weighted_titles:
        block = vecs.get(t)
        if block is None:
            continue
        tv = (block - mean).mean(0)
        n = float(np.linalg.norm(tv))
        if n > 0:
            acc += w * tv / n
            used += 1
    n = float(np.linalg.norm(acc))
    if not used or n == 0:
        return None
    return {"centroid": [float(x) for x in acc / n], "mean": [float(x) for x in mean], "titles": used}


def theme_score(blocks, theme: dict) -> Optional[float]:
    """Cosine of one title's centred theme vector (rows: its unit phrase
    vectors) to the user's centre."""
    import numpy as np
    mean = np.asarray(theme["mean"], dtype=np.float32)
    tv = (blocks - mean).mean(0)
    n = float(np.linalg.norm(tv))
    if n == 0:
        return None
    return float(np.dot(tv / n, np.asarray(theme["centroid"], dtype=np.float32)))


def _cluster_centroids(pos_titled: list, max_k: int = 5,
                       corpus_mean=None, min_share: float = 0.08,
                       min_clusters: int = 2, dup_cos: float = 0.9) -> Optional[list]:
    """Spherical k-means over the positive watch embeddings — the
    multi-centroid upgrade for MULTIMODAL (user, category) pairs only
    (eval 2.2 / PinnerSage: a single mean of conflicting interests lands
    in a region matching none of them).

    Deterministic on purpose (no random init): farthest-point seeding
    from the weight-strongest item, k ≤ 5 via a log2 ramp (MIND-style).
    Returns [{embedding, weight, share, top_titles}] sorted by weight,
    clusters under ``min_share`` of the mass dropped — or None when fewer
    than ``min_clusters`` remain or clustering degenerates.

    ``corpus_mean`` (external eval catch): the near-parallel gate used to
    compare RAW centroid cosines — but text embeddings share a common
    cone, so genuinely different clusters still read ~0.94 raw (music:
    near 0.94 raw vs near 0 centered — distinct listening clusters were
    rejected as 'one cloud' and the pair fell back to a single centroid). Centroids are centered against
    the CORPUS mean for the gate test only (stored raw — readers center
    downstream via the blob's corpus_mean). Deliberately NOT self-centered:
    at k=2, centroids centered by their own mean are always antiparallel
    and the gate would never fire, breaking unimodal detection."""
    try:
        import numpy as np
        n = len(pos_titled)
        k = min(max_k, max(2, int(math.log2(max(4, n)) / 2)))
        m = np.asarray([e for e, _, _ in pos_titled], dtype=float)
        w = np.asarray([wt for _, wt, _ in pos_titled], dtype=float)
        titles = [t for _, _, t in pos_titled]

        # farthest-point init, seeded at the strongest item
        seeds = [int(np.argmax(w))]
        while len(seeds) < k:
            sims = np.max(m @ m[seeds].T, axis=1)
            sims[seeds] = np.inf
            seeds.append(int(np.argmin(sims)))
        cents = m[seeds].copy()

        assign = None
        for _ in range(15):
            new_assign = np.argmax(m @ cents.T, axis=1)
            if assign is not None and np.array_equal(new_assign, assign):
                break
            assign = new_assign
            for c in range(k):
                mask = assign == c
                if not mask.any():
                    continue
                v = (m[mask] * w[mask, None]).sum(axis=0)
                norm = np.linalg.norm(v)
                if norm > 0:
                    cents[c] = v / norm

        total_w = float(w.sum())
        out = []
        for c in range(k):
            mask = assign == c
            cw = float(w[mask].sum())
            if cw < total_w * min_share or int(mask.sum()) < 3:
                continue   # noise cluster — not a real interest
            idx = np.argsort(-(w * mask))[:12]
            # dedupe: several rows of one series share a title
            uniq = list(dict.fromkeys(
                titles[int(i)] for i in idx if mask[int(i)] and titles[int(i)]))
            out.append({
                "embedding": [float(x) for x in cents[c]],
                "weight": round(cw, 3),
                "share": round(cw / total_w, 3),
                "top_titles": uniq[:3],
            })
        out.sort(key=lambda c: -c["weight"])
        if len(out) < max(2, min_clusters):
            return None
        # k-means happily splits ONE tight cloud into k halves — reject the
        # artificial split when any two centroids are near-parallel (that
        # was a unimodal taste after all; the single centroid serves it).
        # The parallelism test runs CENTERED when a corpus mean is at hand
        # (raw cosines sit in the anisotropy cone and reject real clusters);
        # a centroid sitting exactly at the corpus mean is directionless —
        # fall back to the raw-cone test then.
        cmat = np.asarray([c["embedding"] for c in out])
        if corpus_mean is not None:
            cen = cmat - np.asarray(corpus_mean, dtype=float)[None, :]
            n = np.linalg.norm(cen, axis=1, keepdims=True)
            if float(n.min()) > 1e-6:
                cmat = cen / n
        sims = cmat @ cmat.T
        np.fill_diagonal(sims, 0.0)
        if float(sims.max()) > dup_cos:   # 0.9 on nomic (embed_models taste_dup)
            return None
        return out
    except Exception as e:
        logger.warning("taste clustering failed: %s", e)
        return None


# ── BUILD TEXT REPRESENTATION ─────────────────────────────────────────────────

def build_item_text_dict(entry: dict, enriched: Optional[dict]) -> str:
    """The text a watch-history play is embedded from: its enriched metadata
    where there is some, the server's own fields otherwise. Takes plain
    dicts, so it runs outside any SQLAlchemy session."""
    media_type = entry.get("media_type", "")
    title = entry.get("title", "")
    series_title = entry.get("series_title")
    genres = entry.get("genres", "")

    parts = []
    if media_type == "music":
        title_part = f"{series_title} - {title}" if series_title else title
    elif series_title:
        title_part = f"{series_title}: {title}"
    else:
        title_part = title
    parts.append(title_part)

    if enriched:
        eg = enriched.get("genres", [])
        et = enriched.get("themes", [])
        em = enriched.get("mood", [])
        ek = enriched.get("tags", enriched.get("keywords", []))
        es = enriched.get("similar_to", enriched.get("similar_artists", []))
        eo = enriched.get("plot_summary") or enriched.get("overview", "")
        eb = enriched.get("bio", "")
        if eg: parts.append(f"Genres: {', '.join(eg[:6])}")
        if et: parts.append(f"Themes: {', '.join(et[:6])}")
        if em: parts.append(f"Mood: {', '.join(em[:4])}")
        if ek: parts.append(f"Tags: {', '.join(ek[:8])}")
        if es: parts.append(f"Similar to: {', '.join(es[:4])}")
        # Prefer dense LLM summary over raw TMDB overview slice
        llm_summary = enriched.get("embedding_text") or enriched.get("summary") or ""
        if llm_summary:
            parts.append(llm_summary[:300])
        elif eo:
            parts.append(eo[:200])
        if eb: parts.append(eb[:150])
    elif genres:
        parts.append(f"Genres: {genres}")

    return " | ".join(p for p in parts if p)


def _corpus_calibration(embedding, drop_embedding, category: str, single=None):
    """Eval 1.6 + 2.4: one pass over the category corpus produces
    everything the scoring side needs to compare cosines across runs:

      corpus_mean — the anisotropy fix: text embeddings share a common
        cone; subtracting the corpus mean before comparing widens the
        discriminative range and makes the drop repulsion real.
      cal (p10, p90) — the taste centroid's percentile anchors against
        the CENTERED corpus (global, so stored del_scores stay stationary
        across batches).
      drop_cal — same anchors for the drop centroid (scoring penalty).
      single_cal — when ``embedding`` is a cluster list: the anchors of the
        ONE centroid ``single`` too. Deletion scores against it (it separated
        kept from deleted titles better than four centroids did).

    Mean and anchors are written together in one rebuild: a reader that
    finds corpus_mean in the blob knows the anchors are centered ones.
    Returns dict or None (tiny corpus / no embedding)."""
    if not embedding:
        return None
    try:
        import numpy as np
        from src.vector_store.chromadb_wrapper import get_chroma_db
        m = _clean_unit_rows(get_chroma_db().embeddings_for_domain(category))
        if m is None:
            return None
        mean = m.mean(axis=0, dtype=np.float64).astype(np.float32)

        def _center(vec):
            # float32 like mc: a float64 vector would make `mc @ c` cast
            # the whole corpus matrix to a float64 temporary first
            v = np.asarray(vec, dtype=np.float32)
            # `if not n` let NaN through (NaN is truthy); a centroid from
            # another space (wrong dimension) must not broadcast either
            if v.shape != mean.shape or not np.isfinite(v).all():
                return None
            n = np.linalg.norm(v)
            if n < 1e-9:
                return None
            v = v / n - mean
            n = np.linalg.norm(v)
            return v / n if n > 1e-9 else None

        # in place: m is _clean_unit_rows' own copy and not read again
        mc = m
        mc -= mean
        mc_norms = np.linalg.norm(mc, axis=1, keepdims=True)
        mc_norms[mc_norms == 0] = 1.0
        mc /= mc_norms

        def _anchors(vec_or_list):
            """Anchors for a single centroid OR max-over-clusters (the
            reader scores multimodal pairs as MAX over cluster centroids,
            so the calibration distribution must be built the same way)."""
            if isinstance(vec_or_list, list) and vec_or_list \
                    and isinstance(vec_or_list[0], dict):
                centered = [_center(c["embedding"]) for c in vec_or_list]
                centered = [c for c in centered if c is not None]
                if not centered:
                    return None
                cos = np.max(np.stack([mc @ c for c in centered]), axis=0)
            else:
                c = _center(vec_or_list)
                if c is None:
                    return None
                cos = mc @ c
            return (round(float(np.percentile(cos, 10)), 4),
                    round(float(np.percentile(cos, 90)), 4))

        def _usable(anchors):
            return (anchors is not None and all(math.isfinite(x) for x in anchors)
                    and anchors[1] - anchors[0] > 1e-3)

        cal = _anchors(embedding)
        if not _usable(cal):
            return None
        drop_cal = _anchors(drop_embedding) if drop_embedding else None
        single_cal = (_anchors(single) if single is not None and isinstance(embedding, list)
                      and embedding and isinstance(embedding[0], dict) else None)
        return {
            "corpus_mean": [round(float(x), 6) for x in mean],
            "cal": cal,
            "drop_cal": drop_cal if _usable(drop_cal) else None,
            "single_cal": single_cal if _usable(single_cal) else None,
        }
    except Exception as e:
        logger.warning("corpus calibration failed for %s: %s", category, e)
        return None


# ── MAIN COMPUTATION ──────────────────────────────────────────────────────────

def _load_watch_entries(user_id: int, category: Optional[str]) -> list:
    """The user's watch history as plain dicts, newest first. Blocking — run
    it with ``asyncio.to_thread``. Selects the nine columns the rebuild reads
    rather than whole ORM rows (a music history can run to hundreds of
    thousands).

    Anime plays Shoko placed on no regular episode (a recap special, credits,
    a trailer) are left out: neither a finished episode nor a drop
    (services/shoko_meta.non_regular_play_ids)."""
    W = WatchHistoryEntry
    skip: set = set()
    if category in (None, "anime", "show"):
        try:
            from src.services.shoko_meta import non_regular_play_ids
            skip = non_regular_play_ids(user_id)
        except Exception as e:  # noqa: BLE001 - the history stands as it is
            logger.warning("[taste] Shoko episode types unreadable: %s", e)
    cols = (W.plex_item_id, W.title, W.series_title, W.media_type, W.genres,
            W.duration_ms, W.view_offset_ms, W.completed, W.viewed_at, W.id)
    names = ("plex_item_id", "title", "series_title", "media_type", "genres",
             "duration_ms", "view_offset_ms", "completed", "viewed_at")
    # Plays repeat a far smaller set of distinct tracks: sqlite hands back a
    # NEW str per cell, so the same title/genres text was held once per play.
    # Equal strings share one object (on a large music history: ~40% less).
    memo: dict = {}
    share = memo.setdefault
    text_cols = frozenset(("plex_item_id", "title", "series_title", "media_type", "genres"))
    out: list = []
    with get_db_session() as db:
        q = db.query(*cols).filter(W.user_id == user_id)
        if category:
            q = q.filter(W.media_type == category)
        q = q.order_by(W.viewed_at.desc()).execution_options(yield_per=5000)
        for row in q:
            if skip and row[-1] in skip:
                continue
            out.append({n: (share(v, v) if n in text_cols and isinstance(v, str) else v)
                        for n, v in zip(names, row)})
    return out


def _bulk_profile_tags(cache_keys: list) -> dict:
    """{cache_key: (genres, themes, moods)} for every key with a live
    enrichment profile — one batched cache read (blocking; run it in a
    thread). Keeps three short lists per title instead of whole profiles."""
    from src.cache.metadata_cache import MetadataCache
    # One key per play means hundreds of thousands of keys for tens of thousands of titles, and every profile
    # in one get_cache_many call was parsed and held at once (a 370 MB
    # peak). Distinct keys, a thousand at a time, each chunk cut down to its
    # three lists before the next is read.
    keys = list(dict.fromkeys(k for k in cache_keys if k))
    out = {}
    with MetadataCache() as cache:
        for i in range(0, len(keys), 1000):
            found = cache.get_cache_many(keys[i:i + 1000])
            for k, entry in found.items():
                prof = (entry or {}).get("response") or {}
                if not isinstance(prof, dict):
                    continue
                out[k] = (list(prof.get("genres") or []), list(prof.get("themes") or []),
                          list(prof.get("mood") or []))
    return out


def _cache_many(keys: list) -> dict:
    """``get_cache`` for many keys in one batched read: {key: entry} for the
    live ones. Blocking (the cache file has its own lock) — run it in a thread."""
    with MetadataCache() as cache:
        return cache.get_cache_many(keys)


def _cache_one(key: str):
    with MetadataCache() as cache:
        return cache.get_cache(key)


def _cache_set_many(items: list, days: int) -> None:
    with MetadataCache() as cache:
        for key, value in items:
            cache.set_cache(key, value, days=days)


async def compute_taste_vector_for_user(
    user_id: int,
    category: str = None,
    max_items: int = 0,  # 0 = no cap (safe since only enriched items get embedded)
) -> dict:
    """
    Compute taste vector for a user, optionally for a specific category.
    Returns dict with embedding, stats, and summary text.

    category: None = all, or "music"/"movie"/"show"/"anime"
    max_items: cap for embedding computation (most recent, highest weight)
    """
    now = datetime.utcnow()
    # No cache handle is held here: every enrichment-cache read and write
    # below runs on a worker thread (_cache_many / _cache_one / _cache_set_many).

    # A music history alone can be hundreds of thousands of plays: loaded as ORM entities
    # on the event loop, this froze every request and SSE stream for seconds.
    # Column tuples on a worker thread instead — same dicts out.
    entries = await asyncio.to_thread(_load_watch_entries, user_id, category)
    logger.info("Computing taste vector: user=%d category=%s entries=%d",
                user_id, category or "all", len(entries))
    _tv_task = task_monitor.create(
        name=spec("task.taste.vector", cat=cat_name(category) if category else spec("task.all_categories")),
        category="taste",
        tags=[category] if category else None,
        # No count yet: the stats pass below is quick and the card pulses
        # through it; the count is the embedding pass, set when it starts
        # (counting the plays first and then the titles again from 0 sent
        # the bar backwards).
        task_id=f"taste-{category or 'all'}-{int(__import__('time').time())}",
    )
    task_monitor.start(_tv_task)

    # A member who has only swiped here (a calibration deck: titles seen
    # elsewhere) has no plays yet but a taste to build all the same.
    from src.services.swipe import load_swipe_entries
    _swipes = await asyncio.to_thread(load_swipe_entries, user_id, category)
    if not entries and not _swipes:
        task_monitor.skip(_tv_task, spec("task.taste.no_entries"))
        return {}

    # ── STATS (use ALL entries) ───────────────────────────────────────────────
    genre_counter: Counter = Counter()
    theme_counter: Counter = Counter()
    mood_counter: Counter = Counter()
    title_counter: Counter = Counter()
    completions = []
    binge_series: dict = {}
    dropped_genres: Counter = Counter()   # genres of items abandoned early
    plex_genre_counter: Counter = Counter()  # SAME source as dropped_genres —
    # the denominator for drop RATES (raw drop counts just mirror the top
    # genres: you drop most of what you start most)
    dropped_titles: list = []  # series → list of viewed_at

    # Every entry's enrichment profile in one batched read off the loop (it
    # was one cache lookup per play, on the loop, for hundreds of thousands
    # of plays). Only the three tag lists the counters need are kept.
    _tags_by_key = await asyncio.to_thread(
        _bulk_profile_tags,
        (f"enriched:{e.get('media_type') or 'movie'}:{e.get('plex_item_id')}" for e in entries))

    _miss_logged = False
    for idx, e in enumerate(entries):
        # Yield to event loop every 500 items so SSE updates can go out
        if idx % 500 == 0:
            await asyncio.sleep(0)
        c = completion_weight(e)
        completions.append(c)

        # Genre base rate from the SAME Plex-genre source the drop tracker
        # uses — enables drop RATE (dropped/started) instead of raw counts.
        if e.get('genres'):
            for g in e.get('genres').split(","):
                g = g.strip()
                if g:
                    plex_genre_counter[g] += 1

        # Track dropped items (< 40% completion) as negative signals
        if _is_drop(e, now):
            if e.get('genres'):
                for g in e.get('genres').split(","):
                    g = g.strip()
                    if g:
                        dropped_genres[g] += 1
            dropped_titles.append(e.get('series_title') or e.get('title'))

        # Title tracking
        label = e.get('series_title') or e.get('title')
        if label:
            title_counter[label] += 1

        # Binge tracking
        if e.get('media_type') in ("show", "anime") and e.get('series_title') and e.get('viewed_at'):
            binge_series.setdefault(e.get('series_title'), []).append(e.get('viewed_at'))

        # Genres/themes from enrichment or Plex
        cache_key = f"enriched:{e.get('media_type') or 'movie'}:{e.get('plex_item_id')}"
        tags = _tags_by_key.get(cache_key)
        if tags is None and e.get('media_type') == 'movie':
            # Log first miss to help debug cache key mismatch
            if not _miss_logged:
                logger.debug("Cache miss example: key=%s", cache_key)
                _miss_logged = True

        if tags is not None:
            p_genres, p_themes, p_moods = tags
            for g in p_genres:
                genre_counter[g] += 1
            for t in p_themes:
                theme_counter[t] += 1
            for m in p_moods:
                mood_counter[m] += 1
        elif e.get('genres'):
            for g in e.get('genres').split(","):
                g = g.strip()
                if g:
                    genre_counter[g] += 1

    # ── EMBEDDING (capped, most recent + highest weight) ──────────────────────
    # Pass 82d: pre-load Plex user music ratings — only music entries pick
    # this up because Kometa overwrites userRating on movies/shows with
    # aggregated platform ratings (NOT personal opinion). The factor is
    # multiplied into ``total_w`` below so highly-rated tracks pull the
    # taste embedding toward their profile; low-rated tracks contribute
    # less. Rating factor anchored at 3 stars (Plex 6.0) = 1.0:
    #   1★ → 0.33   2★ → 0.67   3★ → 1.00   4★ → 1.33   5★ → 1.67
    # Half-stars interpolate. Unrated entries → 1.0 (no change vs old
    # behaviour). Non-music entries → 1.0 unconditionally.
    user_rating_by_item: dict[str, float] = {}
    try:
        from src.database.models import PlexRating as _PR

        def _load_ratings() -> list:
            with get_db_session() as _rdb:
                return (_rdb.query(_PR.plex_item_id, _PR.rating)
                        .filter(_PR.user_id == user_id)
                        .all())

        for plex_id, rating in await asyncio.to_thread(_load_ratings):
            if plex_id and rating is not None:
                user_rating_by_item[str(plex_id)] = float(rating)
        if user_rating_by_item:
            logger.info(
                "[taste-vector] loaded %d Plex user ratings as weight factors",
                len(user_rating_by_item),
            )
    except Exception as e:
        logger.warning("[taste-vector] user-rating preload failed: %s", e)

    # Post-watch verdicts (services/post_watch): the member's one-tap "how
    # did it land?" on a play. A factor on the play row that is already here,
    # never a row of its own: a film by its key, a series by its title.
    from src.services import post_watch
    try:
        _v_keys, _v_series = await asyncio.to_thread(post_watch.factors_for, user_id, category)
    except Exception as e:  # noqa: BLE001 - verdicts refine the weights; without them the rebuild is the old one
        logger.warning("[taste-vector] post-watch verdicts unreadable: %s", e)
        _v_keys, _v_series = {}, {}
    if _v_keys or _v_series:
        logger.info("[taste-vector] %d post-watch verdict(s) weigh their plays",
                    len(_v_keys) + len(_v_series))

    # Select top items by combined weight for embedding
    scored = []
    for e in entries:
        r_weight = recency_weight(e.get('viewed_at'), now)
        c_weight = completion_weight(e)
        replay = min(2.0, 1.0 + 0.1 * (title_counter.get(e.get('series_title') or e.get('title'), 1) - 1))

        # Pass 82d: rating factor — see preload comment above for rationale.
        rating_factor = 1.0
        if e.get('media_type') == 'music' and user_rating_by_item:
            ur = user_rating_by_item.get(str(e.get('plex_item_id') or ''))
            if ur is not None:
                rating_factor = ur / 6.0

        verdict = post_watch.factor_of(e, _v_keys, _v_series) if (_v_keys or _v_series) else None
        if verdict is not None:
            # The member said how it landed: that replaces the completion
            # and drop guesses for this play ("Not for me" pushes).
            total_w = r_weight * replay * verdict
        elif _is_drop(e, now):
            # The design's promised negative signal, finally real: a drop
            # contributes a NEGATIVE weight, pushing the taste vector away
            # from the abandoned item's profile (see weighted_average_embedding).
            total_w = -DROP_PUSH_WEIGHT * r_weight
        else:
            total_w = r_weight * c_weight * replay * rating_factor
        scored.append((total_w, e))

    # Sort by |weight| — a plain descending sort would push every negative
    # (drop) entry to the tail, where the EMBED_CAP slice silently discards
    # exactly the repulsion signals we just added.
    scored.sort(key=lambda x: abs(x[0]), reverse=True)
    # max_items=0 means no cap — use all entries
    # For embedding we still cap at 5000 to avoid memory issues with huge libraries
    EMBED_CAP = 5000
    top_entries = scored[:EMBED_CAP] if len(scored) > EMBED_CAP else scored

    # Load enrichment timestamps to know which items have new data
    from src.database.models import EnrichmentStatus

    def _load_enrichment_rows() -> list:
        # Column tuples, not full ORM objects: instantiating tens of
        # thousands of EnrichmentStatus rows just to read four fields is
        # ~17x slower and holds every object in memory (measured
        # at tens of thousands of rows). On a worker thread, not the loop.
        with get_db_session() as db:
            return db.query(
                EnrichmentStatus.plex_rating_key,
                EnrichmentStatus.title,
                EnrichmentStatus.media_category,
                EnrichmentStatus.enriched_at,
            ).filter(EnrichmentStatus.enriched == True).all()  # noqa: E712

    enrichment_ts = {}
    enrichment_ts_by_title = {}
    music_key_by_artist = {}   # artist title → enriched-doc cache key
    series_key_by_title = {}   # show/anime series title → enriched-doc cache key
    for plex_rating_key, title, media_category, enriched_at in await asyncio.to_thread(
            _load_enrichment_rows):
        ts_val = enriched_at.isoformat() if enriched_at else "enriched"
        enrichment_ts[plex_rating_key] = ts_val
        enrichment_ts_by_title[title] = ts_val
        if media_category == "music" and plex_rating_key:
            music_key_by_artist[title] = plex_rating_key
        elif media_category == category and category in ("show", "anime") \
                and plex_rating_key and title:
            series_key_by_title[title] = plex_rating_key

    # ── MUSIC: aggregate to ARTIST level before embedding ────────────────────
    # Row-level selection made the music vector a "last few weeks" vector:
    # very many play rows, top-5000 by weight (= the most recent), of which only
    # the warmed top tracks had enrichment docs — a tiny share of plays defined the
    # whole taste. One embedding per ARTIST (the artist doc carries bio,
    # genres, similar-to — a better taste representant than track titles),
    # weighted by recency × log-plays × best user rating, keeps every listened
    # artist in the average and makes the vector stable against binges.
    # SoulSync signals (followed / liked) raise the rating factor; an artist
    # the owner follows joins the average before the first play. SoulSync is
    # ONE household-wide profile (the owner's), so a member's vector
    # never takes it: their music taste is their own plays.
    if category == "music":
        from src.services.soulsync_client import norm_name
        from src.services.household import is_admin_user
        signals = (await soulsync_signals()
                   if await run_read(is_admin_user, user_id) else {})
        by_artist: dict = {}
        for e in entries:
            a = e.get("series_title") or e.get("title")
            if not a:
                continue
            d = by_artist.setdefault(a, {"plays": 0, "last": None, "ur": None})
            d["plays"] += 1
            va = e.get("viewed_at")
            if va and (d["last"] is None or va > d["last"]):
                d["last"] = va
            if user_rating_by_item:
                ur = user_rating_by_item.get(str(e.get("plex_item_id") or ""))
                if ur is not None and (d["ur"] is None or ur > d["ur"]):
                    d["ur"] = ur
        # "A feat. B" nobody knows as an act: its plays count for A and B
        # (services/music_credits).
        from src.services.music_credits import fold_credits
        credits = fold_credits(by_artist, {t.casefold(): t for t in music_key_by_artist})
        followed_new = 0
        if signals:
            heard = {norm_name(a) for a in by_artist}
            for title in music_key_by_artist:
                n = norm_name(title)
                if signals.get(n) == FOLLOW_FACTOR and n not in heard:
                    by_artist[title] = {"plays": 0, "last": None, "ur": None}
                    heard.add(n)
                    followed_new += 1
        artist_entries = []
        signalled = 0
        for a, d in by_artist.items():
            key = music_key_by_artist.get(a)
            if not key:
                continue   # not enriched — genre counters already cover it
            sig = signals.get(norm_name(a), 0.0) if signals else 0.0
            signalled += sig > 0
            w = artist_weight(d["last"], d["plays"], d["ur"], now, sig)
            artist_entries.append((w, {
                "plex_item_id": key, "media_type": "music",
                "title": a, "series_title": None,
            }))
        artist_entries.sort(key=lambda x: abs(x[0]), reverse=True)
        logger.info("Music: %d listened artists → %d with enrichment docs "
                    "(was %d play rows; %d collaboration credits counted for their "
                    "artists); %d carry a SoulSync follow/like, %d "
                    "followed without a play yet", len(by_artist) - followed_new,
                    len(artist_entries), len(entries), credits, signalled, followed_new)
        top_entries = artist_entries[:EMBED_CAP]

    # ── SHOW / ANIME: aggregate to SERIES level (see _series_entries) ────────
    def _enriched_key(e: dict) -> str:
        return f"enriched:{e.get('media_type') or 'movie'}:{e.get('plex_item_id')}"

    if category in ("show", "anime"):
        _live_rows = await asyncio.to_thread(_cache_many, _profile_keys(entries, series_key_by_title))

        def _has_profile(e: dict) -> bool:
            return _live_rows.get(_enriched_key(e)) is not None
        series_entries = _series_entries(entries, now, series_key_by_title, _has_profile,
                                         {t: f for (c, t), f in _v_series.items() if c == category})
        logger.info("%s: %d episode rows → %d series entries (%d drops)",
                    category, len(entries), len(series_entries),
                    sum(1 for w, _ in series_entries if w < 0))
        top_entries = series_entries[:EMBED_CAP]

    # Swipe answers (services/swipe.py): a title seen outside Plex, with its
    # stars, joins the average like a watch - 10 stars pull, 1 star pushes.
    # A title already weighed from the user's own plays is left to them.
    _added: list = []
    if _swipes:
        _have = {e.get("plex_item_id") for _, e in top_entries}
        _added = [s for s in _swipes if s[1]["plex_item_id"] not in _have]
        top_entries = list(top_entries) + _added
        logger.info("%s: %d swipe answer(s) join the taste average", category, len(_added))

    # The enrichment time an embedding-cache entry was made from. Only items
    # WITH enrichment data get embedded — unenriched items use genre counters.
    def get_emb_ts(entry):
        pid = entry.get("plex_item_id")
        if pid in enrichment_ts:
            return enrichment_ts[pid]
        mt = entry.get("media_type", "")
        t = (entry.get("series_title") if mt in ("show", "anime", "music") else None) or entry.get("title")
        return enrichment_ts_by_title.get(t)

    _top_profiles = await asyncio.to_thread(_cache_many, [_enriched_key(e) for _, e in top_entries])
    enriched_entries = [(w, e) for w, e in top_entries
                        if _top_profiles.get(_enriched_key(e))]

    # Where each vector comes from is counted during the pass (index /
    # cache / embedded now): a count up front from the embedding cache alone
    # called every title served by the index "fresh", run after run.
    logger.info("Items: %d total, %d enriched", len(top_entries), len(enriched_entries))

    # The embedding pass: the card's one count starts here.
    embed_total = len(enriched_entries)
    task_monitor.update(
        _tv_task,
        processed=0,
        total=max(embed_total, 1),
        message=spec("task.taste.stats_done", count=num(embed_total)),
    )
    task_monitor.rename(_tv_task, spec("task.taste.vector_embedding",
                                       cat=cat_name(category) if category else spec("task.all_categories")))
    task_monitor._broadcast()

    embeddings_weights = []
    sem = asyncio.Semaphore(10)
    _embed_done = 0
    from src.services.embed_service import get_profile as _emb_profile
    _emb_model = (await run_read(_emb_profile)).get("model") or "?"

    async def embed_entry(weight: float, entry: dict):
        _t = entry.get("series_title") or entry.get("title") or ""
        if _tv_task.status.value == "skipped":
            return None, weight, _t, None

        pid = entry.get("plex_item_id", "")
        enriched_data = await asyncio.to_thread(
            _cache_one, f"enriched:{entry.get('media_type') or 'movie'}:{pid}")
        profile = enriched_data["response"] if enriched_data else None

        # Skip embedding entirely if no enrichment data — genre counters handle these
        if not profile:
            return None, weight, _t, None

        # Preferred source: the item's STORED index vector (eval 1.3 —
        # one representation for index and taste; also makes the
        # post-migration rebuild a cheap lookup instead of a re-embed).
        # On the Chroma thread: up to four get_by_id lookups per entry.
        from src.vector_store.chromadb_wrapper import run_chroma
        doc_vec = await run_chroma(_chroma_item_vector, entry, profile)
        if doc_vec is not None:
            return doc_vec, weight, _t, "index"

        emb_ts = get_emb_ts(entry)
        # Model-scoped cache key: a model flip must never serve vectors
        # from the previous embedding space.
        _hits = await asyncio.to_thread(
            _cache_many, [f"emb:{_emb_model}:{pid}", f"emb_ts:{_emb_model}:{pid}"])
        cached_emb = _hits.get(f"emb:{_emb_model}:{pid}")
        cached_ts = (_hits.get(f"emb_ts:{_emb_model}:{pid}") or {}).get("response")

        # Use cached embedding if enrichment hasn't changed since last embed
        if cached_emb and cached_ts == emb_ts:
            return _unit(cached_emb["response"]), weight, _t, "cache"

        text = build_item_text_dict(entry, profile)
        if not text:
            return None, weight, _t, None

        async with sem:
            if _tv_task.status.value == "skipped":
                return None, weight, _t, None
            emb = await embed_text(text)

        if emb:
            await asyncio.to_thread(_cache_set_many, [
                (f"emb:{_emb_model}:{pid}", emb),
                (f"emb_ts:{_emb_model}:{pid}", emb_ts if emb_ts else "none")], 90)

        return (_unit(emb), weight, _t, "embedded") if emb else (None, weight, _t, None)

    tasks = [embed_entry(w, e) for w, e in enriched_entries]

    # Process in chunks so we can check for cancellation and send progress updates
    CHUNK = 10
    embed_failed = 0
    sources = {"index": 0, "cache": 0, "embedded": 0}
    for i in range(0, len(tasks), CHUNK):
        if _tv_task.status.value == "skipped":
            logger.info("Taste vector computation cancelled at %d/%d", i, len(tasks))
            task_monitor.skip(_tv_task, spec("task.cancelled"))
            return {}

        chunk_results = await asyncio.gather(*tasks[i:i+CHUNK], return_exceptions=True)
        chunk_hits = 0
        for result in chunk_results:
            if isinstance(result, Exception):
                # Dropped without a word, a bug in embed_entry left the taste
                # vector frozen at its old value behind "Got 0/N" at INFO.
                embed_failed += 1
                if embed_failed <= 3:
                    logger.warning("[taste] %s/%s: embedding an entry failed",
                                   user_id, category or "all",
                                   exc_info=(type(result), result, result.__traceback__))
                continue
            emb, w, t, src = result
            if emb:
                embeddings_weights.append((emb, w, t))
                chunk_hits += 1
                sources[src] += 1

        _embed_done = min(i + CHUNK, embed_total)
        task_monitor.update(
            _tv_task,
            processed=_embed_done,
            total=embed_total,
            message=spec("task.taste.chunk", k=i // CHUNK + 1, n=num(chunk_hits)),
        )

    # Collect canonical titles that had enrichment data — needed for vector_ready tracking.
    # EnrichmentStatus has one row per title, so
    # matching by plex_rating_key (episode/track level) only hits the one canonical key;
    # matching by title covers the whole series/artist correctly.
    enriched_titles_for_vr: set = set()
    _vr_profiles = await asyncio.to_thread(_cache_many, [_enriched_key(e) for _, e in top_entries])
    for _, e in top_entries:
        enriched_data = _vr_profiles.get(_enriched_key(e))
        if enriched_data:
            mt = e.get("media_type", "")
            t = (e.get("series_title") if mt in ("show", "anime", "music") else None) or e.get("title")
            if t:
                enriched_titles_for_vr.add(t)

    logger.info("Got %d/%d embeddings: %d from the index, %d from the cache, %d embedded now",
                len(embeddings_weights), len(top_entries),
                sources["index"], sources["cache"], sources["embedded"])
    task_monitor.log(_tv_task, spec("task.taste.sources", index=num(sources["index"]),
                                    cache=num(sources["cache"]), fresh=num(sources["embedded"])))
    if tasks and embed_failed * 5 > len(tasks):
        # More than a fifth broke: a vector from the rest is a skewed sample,
        # and writing it would replace a good one. Keep the stored vector.
        msg = (f"{embed_failed} of {len(tasks)} embeddings failed - "
               "taste vector left as it was")
        logger.warning("[taste] %s/%s: %s", user_id, category or "all", msg)
        task_monitor.error(_tv_task, msg)
        return {}

    # Mark enriched titles as vector_ready — match by (title, media_category) so the
    # single EnrichmentStatus row per series/artist is found regardless of which
    # episode's plex_rating_key was stored there.
    if embeddings_weights and enriched_titles_for_vr:
        def _mark_vector_ready():
            with get_db_session() as db:
                from src.database.models import EnrichmentStatus
                db.query(EnrichmentStatus).filter(
                    EnrichmentStatus.title.in_(enriched_titles_for_vr),
                    EnrichmentStatus.media_category == category,
                    EnrichmentStatus.enriched == True,
                ).update({"vector_ready": True}, synchronize_session=False)
                db.commit()
                logger.debug("Marked %d titles as vector_ready for %s",
                             len(enriched_titles_for_vr), category)

        try:
            await run_write(_mark_vector_ready)
        except Exception as e:
            logger.warning("vector_ready update failed: %s", e)
    task_monitor.update(_tv_task, processed=embed_total,
        message=spec("task.taste.embedded", done=num(len(embeddings_weights)), total=num(embed_total)))

    # ── WEIGHTED AVERAGE ──────────────────────────────────────────────────────
    # Two centroids (eval 2.3): positives form the taste centroid, drops
    # form their own — kept OUT of the positive representation and applied
    # as a scoring-side penalty by the readers.
    _pos = [(emb, w) for emb, w, _t in embeddings_weights if w > 0]
    _pos_titled = [(emb, w, _t) for emb, w, _t in embeddings_weights if w > 0]
    _neg = [(emb, -w) for emb, w, _t in embeddings_weights if w < 0]
    taste_embedding, pre_norm = weighted_mean_embedding(_pos)
    drop_embedding, _ = weighted_mean_embedding(_neg)
    multimodal = bool(_pos) and pre_norm < 0.75
    logger.info("[taste] %s/%s: pre-norm %.3f (%d pos / %d drop vectors)%s",
                user_id, category or "all", pre_norm, len(_pos), len(_neg),
                " — MULTIMODAL (single centroid represents this pair poorly)"
                if multimodal else "")

    # Multi-centroid upgrade (eval 2.2, built only where the measurement
    # says so): for multimodal pairs, cluster the watch embeddings and let
    # the readers score as MAX over cluster centroids (ComiRec serving).
    # The corpus pull (up to 30k vectors) and the k-means are seconds of
    # disk and NumPy: on the Chroma thread, never on the loop.
    from src.vector_store.chromadb_wrapper import run_chroma
    # Only three or more interests of at least 15 % each (recall research):
    # two clusters, or a small one,
    # split a taste the single centroid serves better.
    from src.services import embed_models
    _dup = await embed_models.athreshold("taste_dup")
    cluster_centroids = (
        await run_chroma(lambda: _cluster_centroids(
            _pos_titled, corpus_mean=_domain_corpus_mean(category),
            min_share=RECALL_MIN_SHARE, min_clusters=RECALL_MIN_CLUSTERS, dup_cos=_dup))
        if multimodal and len(_pos) >= 40 else None)
    neighbours = pack_neighbours(_pos) if category == "music" else None
    theme_centroid = None
    if category == "music" and _pos_titled:
        try:
            theme_centroid = await run_chroma(
                _theme_centroid, "music", [(w, t) for _e, w, t in _pos_titled if t])
        except Exception as e:  # noqa: BLE001 - the music ranking keeps its fallback
            logger.warning("[taste] %s/music: theme centre not built: %s", user_id, e)
        if theme_centroid:
            logger.info("[taste] %s/music: theme centre over %d artists",
                        user_id, theme_centroid["titles"])
    if cluster_centroids:
        logger.info("[taste] %s/%s: %d taste clusters: %s",
                    user_id, category or "all", len(cluster_centroids),
                    " | ".join(f"{int(c['share'] * 100)}% {', '.join(c['top_titles'][:2])}"
                               for c in cluster_centroids))

    # ── NORMALIZE STATS ───────────────────────────────────────────────────────
    def normalize(counter: Counter, top_n: int) -> dict:
        if not counter:
            return {}
        top = counter.most_common(top_n)
        max_v = top[0][1]
        return {k: round(v / max_v, 3) for k, v in top}

    avg_completion = round(sum(completions) / len(completions), 3) if completions else 0.0

    # Binge detection
    binges = []
    for series, times in binge_series.items():
        times.sort()
        i = 0
        while i < len(times):
            window = [times[i]]
            j = i + 1
            while j < len(times):
                if (times[j] - times[i]).total_seconds() / 3600 <= settings.BINGE_SESSION_HOURS:
                    window.append(times[j])
                    j += 1
                else:
                    break
            if len(window) >= settings.BINGE_EPISODE_THRESHOLD:
                binges.append({
                    "series": series,
                    "episodes": len(window),
                    "hours": round((window[-1] - window[0]).total_seconds() / 3600, 1),
                    "date": window[0].isoformat(),
                })
                i = j
            else:
                i += 1

    # Genre aversion as drop RATE (dropped/started), not raw counts — raw
    # counts just mirrored the affinity list ("you abandon the most of what
    # you start the most": Drama was top-affinity AND top-aversion). Noise
    # guards: >=2 drops and >=4 starts per genre, rate >= 0.2.
    genre_aversion = {}
    for g, n_drop in dropped_genres.items():
        base = plex_genre_counter.get(g, 0)
        if n_drop >= 2 and base >= 4:
            rate = n_drop / base
            if rate >= 0.2:
                genre_aversion[g] = round(rate, 3)
    genre_aversion = dict(sorted(genre_aversion.items(), key=lambda x: -x[1])[:10])

    task_monitor.done(_tv_task, spec("task.taste.vector_done", vectors=num(len(embeddings_weights)), plays=num(len(entries))))
    from src.services.taste_vectors import compute_temporal_patterns
    return {
        "embedding": taste_embedding,
        "drop_embedding": drop_embedding,   # eval 2.3: scoring-side repulsion
        "cluster_centroids": cluster_centroids,   # multimodal pairs only
        "theme_centroid": theme_centroid,   # music only (stage 3)
        "neighbours": neighbours,           # music only: the ranking's nearest artists
        "pre_norm": round(pre_norm, 4),     # multimodality diagnostic
        "embedding_items": len(embeddings_weights),
        "total_entries": len(entries),
        "genre_affinity": normalize(genre_counter, 20),
        "theme_affinity": normalize(theme_counter, 15),
        "mood_affinity": normalize(mood_counter, 10),
        "genre_aversion": genre_aversion,   # drop-rate per genre
        # one entry per title: several dropped episodes of one series
        # used to fill the list with the same name
        "dropped_titles": list(dict.fromkeys(t for t in dropped_titles if t))[:20],
        "top_titles": [k for k, _ in title_counter.most_common(30)],
        "watch_count": len(entries),
        # Seen-it Swipe answers that joined the average (titles seen elsewhere).
        "swipe_count": len(_added),
        "avg_completion": avg_completion,
        "binges": binges[-10:],
        # time-of-day / day-of-week distributions — read by the rec prompts
        # as a one-line "viewing rhythm" ingredient
        "temporal": compute_temporal_patterns(entries),
    }


def _update_plain_taste_stats(user_id: int, all_results: dict, summary_parts: list) -> str:
    type_summaries = {}
    top_titles_by_type = {}
    themes_by_type = {}
    moods_by_type = {}
    for cat, res in all_results.items():
        type_summaries[cat] = {
            "genre_affinity": res["genre_affinity"],
            "themes": res["theme_affinity"],
            "moods": res["mood_affinity"],
            "top_titles": res["top_titles"][:20],
            "watch_count": res["watch_count"],
            "avg_completion": res["avg_completion"],
            "embedding_items": res.get("embedding_items", 0),
            "temporal": res.get("temporal", {}),
        }
        top_titles_by_type[cat] = res["top_titles"][:20]
        themes_by_type[cat] = list(res["theme_affinity"].keys())[:10]
        moods_by_type[cat] = list(res["mood_affinity"].keys())[:6]

    with get_db_session() as db:
        existing = db.query(TasteVectorEntry).filter(
            TasteVectorEntry.user_id == user_id
        ).first()

        # MERGE with the stored per-category data instead of replacing it —
        # a partial recompute (categories=["anime"]) used to wipe the other
        # categories' summaries, titles and stats from TasteVectorEntry.
        summary_by_cat = {}
        if existing:
            def _merged(old_json: str, new: dict) -> dict:
                try:
                    old = json.loads(old_json or "{}")
                except (TypeError, ValueError):
                    old = {}
                if not isinstance(old, dict):
                    old = {}
                old.update(new)
                return old
            type_summaries = _merged(existing.genre_affinity, type_summaries)
            top_titles_by_type = _merged(existing.top_titles, top_titles_by_type)
            themes_by_type = _merged(existing.actor_affinity, themes_by_type)
            moods_by_type = _merged(existing.director_affinity, moods_by_type)
            for p in (existing.summary_text or "").split("\n\n"):
                if p.startswith("[") and "]" in p:
                    summary_by_cat[p[1:p.index("]")].lower()] = p
        for p in summary_parts:
            summary_by_cat[p[1:p.index("]")].lower()] = p
        summary_text = "\n\n".join(
            summary_by_cat[c] for c in ("music", "movie", "show", "anime", "other")
            if c in summary_by_cat)

        # totals over the MERGED per-category stats, not just this run's slice
        total_count = sum((ts.get("watch_count") or 0)
                          for ts in type_summaries.values() if isinstance(ts, dict))
        overall_completion = round(
            sum((ts.get("avg_completion") or 0) * (ts.get("watch_count") or 0)
                for ts in type_summaries.values() if isinstance(ts, dict))
            / max(total_count, 1), 3)

        data = dict(
            genre_affinity=json.dumps(type_summaries),
            actor_affinity=json.dumps(themes_by_type),
            director_affinity=json.dumps(moods_by_type),
            top_titles=json.dumps(top_titles_by_type),
            watch_count=total_count,
            avg_completion=overall_completion,
            computed_at=datetime.utcnow(),
            summary_text=summary_text,
        )
        if existing:
            for k, v in data.items():
                setattr(existing, k, v)
        else:
            db.add(TasteVectorEntry(user_id=user_id, **data))
        db.commit()
    return summary_text


def _store_taste_blobs(user_id: int, all_results: dict, summary_parts: list, summary_text: str,
                       calibrations: Optional[dict] = None):
    # Store plain-text embeddings in EncryptedTasteVector
    # (the model is called EncryptedTasteVector but it currently stores plain JSON)
    try:
        from src.database.models import EncryptedTasteVector
        with get_db_session() as db:
            for cat, res in all_results.items():
                if not res.get("embedding"):
                    continue
                existing_etv = db.query(EncryptedTasteVector).filter(
                    EncryptedTasteVector.user_id == user_id,
                    EncryptedTasteVector.media_category == cat,
                ).first()

                # --- MEMORY CARRY-OVER ---
                # Chat-sourced fields (feedback, dislikes, theme aversion)
                # carry over across recomputes. genre_aversion does NOT any
                # more: it is the freshly computed drop-rate — the old max()
                # merge kept stale chat strings alive in it forever.
                # theme_aversion now DECAYS on carry-over (60d half-life,
                # same as the watch signal): before this, a casual complaint
                # was the only immortal signal in the system while actual
                # viewing behaviour faded — the reliability order was
                # upside down. mood_aversion (never written, never read)
                # is dropped from the blob entirely.
                old_feedback = {}
                old_rev = 0
                if existing_etv and existing_etv.encrypted_blob:
                    try:
                        old_data = json.loads(existing_etv.encrypted_blob)
                        if old_data.get("version", 0) == 0:  # Phase A: unencrypted
                            old_rev = int(old_data.get("rev") or 0)
                            old_feedback["explicit_feedback"] = old_data.get("explicit_feedback", [])
                            old_feedback["disliked_titles"] = old_data.get("disliked_titles", [])
                            aversion = old_data.get("theme_aversion", {}) or {}
                            if aversion and existing_etv.computed_at:
                                days = max(0.0, (datetime.utcnow()
                                                 - existing_etv.computed_at
                                                 ).total_seconds() / 86400)
                                factor = 0.5 ** (days / 60.0)
                                aversion = {k: round(v * factor, 4)
                                            for k, v in aversion.items()
                                            if v * factor >= 0.05}
                            old_feedback["theme_aversion"] = dict(
                                sorted(aversion.items(), key=lambda x: -x[1])[:20])
                    except Exception as e:
                        logger.warning("Could not read old taste vector for carry-over: %s", e)

                # Corpus calibration: mean-centering + global anchors for
                # BOTH centroids, one corpus pass (eval 1.6 + 2.3 + 2.4).
                # Multimodal pairs calibrate against max-over-clusters —
                # the same statistic the reader scores with.
                # Precomputed off the loop by compute_all_taste_vectors;
                # computed here only for a direct caller that passed none.
                if calibrations is not None and cat in calibrations:
                    calib = calibrations[cat]
                else:
                    calib = _corpus_calibration(
                        res.get("cluster_centroids") or res.get("embedding"),
                        res.get("drop_embedding"), cat, single=res.get("embedding"))

                # Embedding and vector stats go into one plain-JSON blob
                # (version 0). Nothing is encrypted: the PIN that was to key
                # it is gone, the column name is historical.
                blob_dict = {
                    "embedding": res["embedding"] if res.get("embedding") else None,
                    "drop_embedding": res.get("drop_embedding"),
                    "cluster_centroids": res.get("cluster_centroids"),
                    "theme_centroid": res.get("theme_centroid"),
                    "neighbours": res.get("neighbours"),
                    "pre_norm": res.get("pre_norm"),
                    "embedding_items": res.get("embedding_items", 0),
                    "binges": res.get("binges", []),
                    "genre_aversion": res.get("genre_aversion", {}),
                    "explicit_feedback": old_feedback.get("explicit_feedback", []),
                    "disliked_titles": old_feedback.get("disliked_titles", []),
                    "theme_aversion": old_feedback.get("theme_aversion", {}),
                    "corpus_mean": (calib or {}).get("corpus_mean"),
                    "cal_p10": (calib or {}).get("cal", (None, None))[0],
                    "cal_p90": (calib or {}).get("cal", (None, None))[1],
                    "drop_cal_p10": ((calib or {}).get("drop_cal") or (None, None))[0],
                    "drop_cal_p90": ((calib or {}).get("drop_cal") or (None, None))[1],
                    # the one centroid's anchors where clusters carry cal_*
                    "single_cal_p10": ((calib or {}).get("single_cal") or (None, None))[0],
                    "single_cal_p90": ((calib or {}).get("single_cal") or (None, None))[1],
                    "version": 0,  # 0 = unencrypted, 1 = AES-256
                }
                # --- ENDE NEU ---

                if existing_etv:
                    # Optimistic write (eval 1.4): a chat-feedback merge that
                    # landed between our carry-over read and this commit must
                    # not be clobbered — on a rev miss, take the merger's
                    # fresh feedback fields and try once more.
                    from src.services.taste_vectors import cas_update_blob
                    if not cas_update_blob(db, existing_etv.id, old_rev, blob_dict):
                        db.rollback()
                        db.expire_all()
                        fresh = db.query(EncryptedTasteVector).filter(
                            EncryptedTasteVector.id == existing_etv.id).first()
                        try:
                            fd = json.loads(fresh.encrypted_blob) if fresh else None
                        except (TypeError, ValueError):
                            fd = None
                        if not isinstance(fd, dict):
                            # {} here meant rev 0 and a force-write of our
                            # stale carry-over over whatever the merger wrote.
                            logger.warning("[taste] %s blob unreadable after a CAS "
                                           "miss - recompute result not written, "
                                           "stored blob kept", cat)
                            continue
                        for k in ("explicit_feedback", "disliked_titles",
                                  "theme_aversion"):
                            if fd.get(k) is not None:
                                blob_dict[k] = fd[k]
                        new_rev = int(fd.get("rev") or 0)
                        if not cas_update_blob(db, existing_etv.id, new_rev, blob_dict):
                            logger.warning("[taste] %s blob CAS lost twice — "
                                           "forcing recompute result", cat)
                            blob_dict["rev"] = new_rev + 1
                            fresh.encrypted_blob = json.dumps(blob_dict)
                        existing_etv = fresh or existing_etv
                    existing_etv.computed_at = datetime.utcnow()
                    existing_etv.watch_count = res["watch_count"]
                    # skip_summaries rebuilds produce no parts — keep the
                    # existing curator-written summary in that case.
                    existing_etv.summary_text = next(
                        (p for p in summary_parts if f"[{cat.upper()}]" in p),
                        existing_etv.summary_text or "",
                    )
                else:
                    blob_dict["rev"] = 1
                    db.add(EncryptedTasteVector(
                        user_id=user_id,
                        media_category=cat,
                        salt="unencrypted",
                        encrypted_blob=json.dumps(blob_dict),
                        computed_at=datetime.utcnow(),
                        watch_count=res["watch_count"],
                        summary_text=next(
                            (p for p in summary_parts if f"[{cat.upper()}]" in p), ""
                        ),
                    ))
                # Commit PER category: the CAS-miss path rolls back, which
                # must never discard the categories already written in this
                # loop.
                db.commit()
        logger.info("Taste vectors computed and stored for user %d", user_id)
        logger.info("Taste summary: %d chars", len(summary_text or ""))
    except Exception as e:
        logger.warning("Could not store EncryptedTasteVector: %s", e)


async def _generate_summaries(user_id: int, all_results: dict, skip_summaries: bool) -> list:
    # Generate LLM summaries per category. skip_summaries=True (the
    # embedding-migration rebuild) recomputes only vectors/stats — the
    # persist block below merges per-category summaries from the EXISTING
    # row, so the curator-written texts survive untouched and no GPU/LLM
    # call happens.
    from src.services.plex_sync import _generate_taste_summary
    summary_parts = []
    for cat, res in ({} if skip_summaries else all_results).items():
        summary = await _generate_taste_summary(
            user_id=user_id,
            media_type=cat,
            genre_affinity=res["genre_affinity"],
            themes=list(res["theme_affinity"].keys())[:8],
            moods=list(res["mood_affinity"].keys())[:5],
            top_titles=res["top_titles"][:15],
            watch_count=res["watch_count"],
            avg_completion=res["avg_completion"],
            genre_aversion=res.get("genre_aversion", {}),
            dropped_titles=res.get("dropped_titles", [])[:5],
            binges=res.get("binges", [])[-3:],
        )
        if is_stats_line(summary) and await run_read(_has_written_summary, user_id, cat):
            logger.info("[taste] %d/%s: no new text from the model, the stored one stays", user_id, cat)
            continue
        summary_parts.append(f"[{cat.upper()}] {summary}")
    return summary_parts


def _has_written_summary(user_id: int, cat: str) -> bool:
    """True when a model-written taste text is stored for this category."""
    tag = f"[{cat.upper()}] "
    with get_db_session() as db:
        stored = db.query(TasteVectorEntry.summary_text).filter(TasteVectorEntry.user_id == user_id).scalar()
    text = next((p[len(tag):] for p in (stored or "").split("\n\n") if p.startswith(tag)), "")
    return bool(text.strip()) and not is_stats_line(text)


async def compute_all_taste_vectors(user_id: int, categories: list = None,
                                    skip_summaries: bool = False):
    """
    Compute taste vectors for the given categories (default: all).
    Stores in TasteVectorEntry (plain text for chat context)
    and EncryptedTasteVector (JSON plain text embeddings).
    """
    if not categories:
        categories = ["music", "movie", "show", "anime"]
    # One run, one Activity row: the per-category vectors are its sub-steps.
    # They used to land as four separate rows ("Taste vector: anime / show /
    # movie / music") for every recompute.
    import time as _time
    parent = task_monitor.create(
        name=spec("job.custodian_taste"), category="taste", total=len(categories),
        tags=categories, task_id=f"taste-run-{user_id}-{int(_time.time() * 1000)}")
    task_monitor.start(parent)
    try:
        with task_monitor.group(parent):
            updated = await _compute_all_taste_vectors(user_id, categories,
                                                       skip_summaries, parent)
    except asyncio.CancelledError:
        task_monitor.skip(parent, spec("task.taste.cancelled"))
        raise
    except Exception as e:
        task_monitor.error(parent, f"{type(e).__name__}: {str(e)[:160]}")
        await _reclaim_after_rebuild()
        raise
    if parent.live:
        if updated:
            task_monitor.done(parent, spec("task.taste.done", n=len(categories), updated=len(updated),
                                           cats=joined(cat_name(c) for c in updated)))
        else:
            task_monitor.done(parent, spec("task.taste.no_data"), noop=True)
    await _reclaim_after_rebuild()


async def _reclaim_after_rebuild() -> None:
    """A full rebuild holds every play (very many rows on a
    large history), the corpus and the clusters at once. Hand the freed
    pages back here, whoever started it: the enrichment run, a login and a
    swipe call this directly, outside the custodian's own reclaim hook."""
    from src.services.memory_reclaim import reclaim_after_job
    await reclaim_after_job()


async def _compute_all_taste_vectors(user_id: int, categories: list,
                                     skip_summaries: bool, parent) -> list:
    all_results = {}

    for i, cat in enumerate(categories):
        logger.info("Computing taste vector for %s...", cat)
        task_monitor.update(parent, message=spec("task.taste.vector", cat=cat_name(cat)))
        result = await compute_taste_vector_for_user(user_id, category=cat)
        # Five plays, or five seen-it Swipe answers (a calibration deck: a
        # member's first profile before their first play here).
        if result.get("watch_count", 0) + result.get("swipe_count", 0) >= 5:
            all_results[cat] = result
        task_monitor.update(parent, processed=i + 1)

    if not all_results:
        logger.warning("No taste data for user %d", user_id)
        return []
    task_monitor.update(parent, message=spec("task.taste.summaries"))

    summary_parts = await _generate_summaries(user_id, all_results, skip_summaries)
    # Corpus calibration pulls up to 30k vectors per category and runs the
    # percentile math — on the Chroma thread. The two DB writers then run on
    # the single DB writer thread; none of it on the event loop.
    from src.vector_store.chromadb_wrapper import run_chroma
    calibrations = {}
    for cat, res in all_results.items():
        if res.get("embedding"):
            calibrations[cat] = await run_chroma(
                _corpus_calibration,
                res.get("cluster_centroids") or res.get("embedding"),
                res.get("drop_embedding"), cat, single=res.get("embedding"))
    from src.database.runner import run_write
    summary_text = await run_write(_update_plain_taste_stats, user_id, all_results, summary_parts)
    await run_write(_store_taste_blobs, user_id, all_results, summary_parts, summary_text,
                    calibrations=calibrations)
    if summary_parts:
        await aset_state("job_last_run:text_translations", "")     # new texts to translate
    return list(all_results)