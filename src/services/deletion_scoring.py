"""
Curatarr - Deletion scoring helpers

The pure scoring side of the deletion run (recommendations_engine.
generate_deletion_proposals): the owner's own rating floor, the proposal
pool plan and its caps, household taste, the "Why?" breakdown of a score,
play protection and the cached / Arr ratings a candidate is scored on.
No model call lives here.
"""

import json
import logging
import math
from datetime import datetime

import numpy as np

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import EncryptedTasteVector, User

logger = logging.getLogger(__name__)


# An artist the owner rated down (owner_low_artists; Plex 0-10 scale): the
# owner's own verdict. It outranks three signals that only guess at the
# owner's opinion (such artists could be held out by recent plays, never
# reach the judge on a few points, or be kept for significance despite a
# one-star rating):
# - the 90-day recent-play veto (hearing an artist is how a track gets rated),
# - a judge protection (source "judge"; the owner's manual protection stays),
# - the pre-rank: they are judged first, ahead of the score order;
# and a judge keep on anything but the household pillar becomes the
# owner's call (guard "owner_rating") instead of a protection.
OWNER_LOW_RATING = 2.0
# A star on a song is about that song: only this many different ones, on an
# artist played less than OWNER_LOW_MAX_PLAYS times, speak for the artist.
OWNER_LOW_MIN_SONGS = 2
OWNER_LOW_MAX_PLAYS = 10


def _judge_order(c: dict) -> tuple:
    """Sort key (reverse): owner-rated one-star artists first, then score."""
    return (bool(c.get("owner_low")), c["score"])


def owner_rating_floor(verdict: dict, cand: dict, household_claim=None) -> dict | None:
    """The verdict as the owner's call ("Your call", guard "owner_rating")
    when the judge KEEPS an artist the owner rated one star or less, else
    None. A keep on significance, resonance or taste must not overrule the
    owner's own rating, nor become a protection (a STAGNANT is a proposal,
    never persisted). The household pillar still keeps: another member's
    engagement is not the owner's taste."""
    v = (verdict or {}).get("verdict")
    if (v not in ("HARD_KEEP", "KEEP_WITH_FLAG") or not cand.get("owner_low")
            or household_claim
            or (verdict.get("protecting_pillar") or "").upper() == "HOUSEHOLD"):
        return None
    stars = (cand.get("user_rating") or 0) / 2.0
    return {**verdict, "verdict": "STAGNANT", "protecting_pillar": "NONE",
            "_guard": "owner_rating", "_guard_detail": f"{stars:g}/5 stars"}


def owner_low_artists(ratings: list[tuple], plays: dict) -> set[str]:
    """The artists (lowercase) the owner rated down.

    ``ratings`` holds (artist, level, song, rating) per rated item, ``plays``
    the real listens per artist. Nothing of the artist may be rated above
    one star. Then a star on the artist itself is enough; without one it
    takes OWNER_LOW_MIN_SONGS different songs or albums and fewer than
    OWNER_LOW_MAX_PLAYS plays."""
    by_artist: dict[str, list[tuple]] = {}
    for artist, level, song, rating in ratings:
        if artist and rating and rating > 0:
            by_artist.setdefault(str(artist).lower(), []).append((level, song, rating))
    out: set[str] = set()
    for artist, rows in by_artist.items():
        if max(r for _, _, r in rows) > OWNER_LOW_RATING:
            continue
        songs = {(level, str(song).strip().lower()) for level, song, _ in rows}
        if (any(level == "artist" for level, _ in songs)
                or (len(songs) >= OWNER_LOW_MIN_SONGS
                    and plays.get(artist, 0) < OWNER_LOW_MAX_PLAYS)):
            out.add(artist)
    return out


def owner_low_rated(category: str, title, low_artists: set[str]) -> bool:
    """True for a music artist the owner rated down (owner_low_artists)."""
    return category == "music" and bool(title) and str(title).lower() in low_artists


def _load_owner_low_artists(user_id: int, ratings_by_artist: dict, real_listen_ms: int) -> set[str]:
    """owner_low_artists from the database. Only artists whose best rating
    (``ratings_by_artist``) is low are read further. Raises when unreadable."""
    from sqlalchemy import func, or_
    from src.database.models import PlexRating, WatchHistoryEntry as W
    from src.services.watch_status import _artist_variants
    low = {a for a, r in ratings_by_artist.items() if 0 < r <= OWNER_LOW_RATING}
    if not low:
        return set()
    names = {v: a for a in low for v in _artist_variants(a)}
    with get_db_session() as db:
        rated = [r for r in db.query(PlexRating.artist_name, PlexRating.media_type,
                                     PlexRating.plex_item_id, PlexRating.rating)
                 .filter(PlexRating.user_id == user_id, PlexRating.artist_name.isnot(None)).all()
                 if r.artist_name.lower() in low]
        plays: dict[str, int] = {}
        titles: dict[str, str] = {}
        keys = {str(r.plex_item_id) for r in rated}
        variants = sorted(names)
        for i in range(0, len(variants), 500):
            for name, key, title, n in (
                    db.query(func.lower(W.series_title), W.plex_item_id, W.title, func.count(W.id))
                    .filter(W.user_id == user_id, W.media_type == "music",
                            func.lower(W.series_title).in_(variants[i:i + 500]),
                            or_(W.completed == True,  # noqa: E712
                                W.view_offset_ms >= real_listen_ms))  # type: ignore[arg-type]
                    .group_by(func.lower(W.series_title), W.plex_item_id, W.title).all()):
                plays[names[name]] = plays.get(names[name], 0) + n
                if key in keys and title:
                    titles[key] = title
    # The same song on two releases is one song; without a play its id stands in.
    return owner_low_artists([(r.artist_name, r.media_type,
                               titles.get(str(r.plex_item_id), r.plex_item_id), r.rating)
                              for r in rated], plays)


# The pillar judge stops after enough proposals or a cap of judged titles:
# JUDGE_CAP per TARGET_CUTS proposals (a clean library flags few). Learned
# keep-considerations are scored for the whole slice the judge can reach,
# so no judged rank goes without them. Stored
# verdicts (services/verdict_cache) cost no model call and do not count
# against the cap, up to REUSE_FACTOR x the cap per run.
TARGET_CUTS, JUDGE_CAP = 10, 60
JUDGE_PER_CUT = JUDGE_CAP // TARGET_CUTS
REUSE_FACTOR = 2

# The proposal POOL. Each category keeps up to
# DELETION_POOL_SIZE open proposals (50 by default) and the Deletions view
# pages through them ten at a time, so there is work to show while no model
# can judge (the PC away). A run keeps every stored proposal that is still a
# candidate and judges only as many new titles as the pool lacks: a full
# pool costs no model call, three resolved cards cost three. A proposal
# older than POOL_MAX_AGE_DAYS is judged afresh (the verdict cache keeps a
# verdict as long). One run judges at most RUN_JUDGE_MAX titles, so an
# empty pool fills over a few runs instead of holding the card for hours.
POOL_MAX_AGE_DAYS = 30
RUN_JUDGE_MAX = 180


def pool_size() -> int:
    """Open proposals a category keeps (DELETION_POOL_SIZE, 10-200)."""
    try:
        n = int(getattr(settings, "DELETION_POOL_SIZE", 50))
    except (TypeError, ValueError):
        n = 50
    return max(TARGET_CUTS, min(200, n))


def _run_caps(open_slots: int) -> tuple:
    """(target cuts, judge cap) for a run with ``open_slots`` to fill."""
    return open_slots, min(open_slots * JUDGE_PER_CUT, RUN_JUDGE_MAX)


def _pooled(user_id: int, category: str) -> dict:
    """{media_id: the profile that judged it} for the category's open
    proposals young enough to stand. A card without a stored ruling
    (title_rank) is from before the shared rule: it is judged once more."""
    from datetime import timedelta
    from src.database.models import DeletionProposal
    cutoff = datetime.utcnow() - timedelta(days=POOL_MAX_AGE_DAYS)
    with get_db_session() as db:
        return dict(db.query(DeletionProposal.media_id, DeletionProposal.judged_on).filter(
            DeletionProposal.user_id == user_id,
            DeletionProposal.status == "pending",
            DeletionProposal.category == category,
            DeletionProposal.score_factors.like('%"ruling"%'),
            DeletionProposal.created_at >= cutoff).all())


# A verdict from a weaker profile than the run's host does not stand: the
# PC, once it is back, re-judges what the server judged without it. Unknown
# profiles (NULL on older rows) rank as the current one, so they stand.
_PROFILE_RANK = {"small": 0, "large": 1}


def _outranked(judged_on, profile) -> bool:
    if not judged_on or not profile:
        return False
    return _PROFILE_RANK.get(judged_on, 1) < _PROFILE_RANK.get(profile, 1)


def _pool_plan(scored: list, pooled: dict, profile: str | None = None) -> tuple:
    """(kept, the candidates left to judge, target cuts, judge cap): a stored
    proposal still among the scored candidates stands unjudged, unless a
    weaker profile than ``profile`` (this run's host) judged it; the run
    judges for the slots the pool lacks."""
    standing = {m for m, on in pooled.items() if not _outranked(on, profile)}
    kept = {str(c["item"].get("arr_id")) for c in scored} & standing
    rest = [c for c in scored if str(c["item"].get("arr_id")) not in kept]
    return (kept, rest, *_run_caps(max(0, pool_size() - len(kept))))


# ── Household taste ─────────────────────────────────────────────
# The taste term measures distance from the OWNER's history: on its own, a
# series another household member would enjoy, but has not watched yet,
# reads as 80 points of "far from your watch history". So a title close to a
# member's taste loses part of those points - how much grows with the size of that
# member's profile, so a thin profile barely moves anything - and a strong fit
# reaches the judge as a household argument. Never a floor: only an actual
# watch protects a title outright (pillars._household_claim).
HOUSEHOLD_TASTE_MAX_DAMPING = 0.5
HOUSEHOLD_TASTE_FULL_ITEMS = 20
HOUSEHOLD_TASTE_STRONG_FIT = 0.9


def _deletion_taste_basis(blob: dict, cal_anchors):
    """(cluster centroids or None, anchors) the deletion score reads.

    The ONE centroid, also where recall uses clusters: on a deletion log
    it separated kept from deleted better than the clusters did. A cluster blob's
    cal_* anchors are max-over-clusters ones, so it takes single_cal_*; a
    blob from before those (until the next hourly rebuild) still scores the
    way it was calibrated: max over its clusters."""
    clusters = blob.get("cluster_centroids")
    if clusters:
        lo, hi = blob.get("single_cal_p10"), blob.get("single_cal_p90")
        if lo is not None and hi is not None and (hi - lo) > 1e-3:
            return None, (float(lo), float(hi))
    return clusters, cal_anchors


def _taste_comparators(blob: dict):
    """(unit taste vectors, item -> comparable unit vector) in ONE user's own
    space: centered by that blob's corpus mean, like the owner's cosine."""
    from src.services.recommendations_engine import _normalize_vec
    mean = None
    if blob.get("corpus_mean") and _normalize_vec(blob["corpus_mean"]) is not None:
        mean = np.asarray(blob["corpus_mean"], dtype=float)

    def cmp(vec):
        vn = _normalize_vec(vec)
        if vn is None or mean is None:
            return vn
        if vn.shape != mean.shape:
            return None
        c = vn - mean
        n = np.linalg.norm(c)
        return c / n if n > 1e-12 else None

    sources = [c.get("embedding") for c in (blob.get("cluster_centroids") or [])
               if isinstance(c, dict)] or [blob.get("embedding")]
    return [v for v in (cmp(s) for s in sources if s) if v is not None], cmp


def _load_household_tastes(owner_id: int, category: str) -> list[dict]:
    """Every OTHER active user's taste profile for this category that can be
    scored against: calibrated anchors, at least one embedded title."""
    out: list[dict] = []
    with get_db_session() as db:
        rows = (db.query(User.plex_username, EncryptedTasteVector.encrypted_blob)
                .join(User, User.id == EncryptedTasteVector.user_id)
                .filter(EncryptedTasteVector.media_category == category,
                        EncryptedTasteVector.user_id != owner_id,
                        User.is_active == True)  # noqa: E712
                .all())
    for name, raw in rows:
        try:
            blob = json.loads(raw or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(blob, dict) or blob.get("version") == 1:
            continue
        items = blob.get("embedding_items") or 0
        items = items if isinstance(items, int) else len(items)
        try:
            lo, hi = float(blob["cal_p10"]), float(blob["cal_p90"])
        except (KeyError, TypeError, ValueError):
            continue
        if items <= 0 or not (math.isfinite(lo) and math.isfinite(hi)) or hi - lo <= 1e-3:
            continue
        tastes, cmp = _taste_comparators(blob)
        if tastes:
            out.append({"name": name or "another user", "tastes": tastes, "cmp": cmp,
                        "anchors": (lo, hi), "items": items})
    return out


def _household_fits(item_vec, household: list[dict]) -> list[tuple]:
    """[(name, fit 0-1, damping weight)] of each member for one item."""
    from src.services.recommendations_engine import _cosine_to_mismatch
    out = []
    for h in household:
        iv = h["cmp"](item_vec)
        if iv is None:
            continue
        cos = max(float(np.dot(t, iv)) for t in h["tastes"])
        if not math.isfinite(cos):
            continue
        fit = 1.0 - _cosine_to_mismatch(cos, *h["anchors"])
        weight = HOUSEHOLD_TASTE_MAX_DAMPING * min(1.0, h["items"] / HOUSEHOLD_TASTE_FULL_ITEMS)
        out.append((h["name"], fit, weight))
    return out


def deletion_score_factors(*, mismatch: float, taste_src: str, size_pts: float,
                           size_gb: float, size_ratio: float | None,
                           rating: float | None, rating_swing: float,
                           user_rating: float | None, user_rating_swing: float,
                           feedback_swing: float, drop_penalty: float,
                           play_prot: float, plays: int = 0,
                           household_taste_pts: float = 0.0,
                           household_name: str | None = None,
                           keep_value_pts: float = 0.0,
                           considerations: list | None = None,
                           aspect_factors: list | None = None) -> list[dict]:
    """The deletion score taken apart into the terms that built it, each with
    a plain-language label — what the Deletions card's "Why?" shows.

    ``points`` carry the sign they have in the score: positive pushes toward
    deletion, negative toward keeping. Terms under half a point are dropped
    (a 5.0/10 rating, an unrated title). The sum of every term is the score
    the shortlist cut (> SHORTLIST_SCORE) was made on; the curator's verdict
    comes after.
    Labels describe the evidence, never a verdict. A label is a spec
    (del.factor.*), read in the reader's language."""
    from src.services.i18n import dec, spec
    out: list[dict] = []

    def add(key: str, pts: float, label) -> None:
        if abs(pts) >= 0.5:
            out.append({"key": key, "points": round(pts, 1), "label": label})

    taste_pts = mismatch * 80
    if taste_src == "none":
        add("taste", taste_pts, spec("del.factor.taste_none"))
    else:
        basis = "history" if taste_src == "embedding" else "genres"
        near = "far" if mismatch >= 0.6 else ("off" if mismatch >= 0.35 else "close")
        add("taste", taste_pts, spec(f"del.factor.taste_{near}_{basis}"))
    if size_ratio:
        add("size", size_pts, spec("del.factor.size_ratio", gb=dec(size_gb), ratio=dec(size_ratio, 1)))
    else:
        add("size", size_pts, spec("del.factor.size", gb=dec(size_gb)))
    if rating is not None:
        add("rating", -rating_swing, spec("del.factor.rating", rating=dec(rating, 1)))
    if user_rating is not None:
        add("your_rating", -user_rating_swing, spec("del.factor.your_rating", rating=dec(user_rating)))
    add("feedback", feedback_swing,
        spec("del.factor.disliked") if feedback_swing > 0 else spec("del.factor.liked"))
    add("dropped", drop_penalty, spec("del.factor.dropped"))
    add("plays", -play_prot, spec("del.factor.plays", n=plays))
    add("household_taste", -household_taste_pts,
        spec("del.factor.household_taste", who=household_name or spec("del.factor.someone")))
    if keep_value_pts:
        label = spec("del.factor.keep_rules")
        for c in considerations or []:
            text = (c.get("text") or c.get("content") or "").strip() if isinstance(c, dict) else ""
            if text:
                label = spec("del.factor.keep_rules_quote", text=text[:80] + ("…" if len(text) > 80 else ""))
                break
        add("keep_rules", -keep_value_pts, label)
    # The owner's own reasons, typed (services/keep_aspects): already signed
    # and labelled with where they were said.
    for f in aspect_factors or []:
        add(f.get("key") or "keep_reason", float(f.get("points") or 0), f.get("label") or "")
    return out


def _score_factors(cand: dict) -> dict | None:
    """{"total": score, "factors": [...]} for one shortlisted candidate, or
    None when the terms were not recorded (never raises: an explanation
    must not cost a proposal)."""
    terms = cand.get("score_terms")
    if not terms:
        return None
    try:
        return {"total": round(cand["score"], 1),
                "factors": deletion_score_factors(
                    **terms, keep_value_pts=cand.get("keep_value_pts") or 0.0,
                    considerations=cand.get("considerations"),
                    aspect_factors=cand.get("aspect_factors"))}
    except Exception as e:
        # The terms are our own numbers: a failure here is a bug, not data.
        logger.warning("[deletions] score factors failed for %r: %s",
                       (cand.get("item") or {}).get("title"), e, exc_info=True)
        return None


def _with_guard(sf: dict | None, cand: dict, verdict: dict | None, ruling: dict | None = None) -> dict | None:
    """Carry a Python-side override of the model's verdict (``_guard``, e.g.
    "household_floor": a CUT turned into "Your call" because another member
    engaged with the title) inside the stored score_factors JSON, so the card
    can say WHY it is the owner's call. Without it the guard would die with
    the verdict dict and the card would show the generic "merely fine"
    tooltip — the opposite of the real reason. Rides in the existing column: no schema
    change, and older rows simply have no "guard"."""
    guard = (verdict or {}).get("_guard")
    if not guard and not ruling:
        return sf
    out = {**(sf or {"total": round(cand.get("score") or 0, 1), "factors": []})}
    if guard and (verdict or {}).get("verdict") != "CUT":
        out["guard"] = guard
        if (verdict or {}).get("_guard_detail"):
            out["guard_detail"] = (verdict or {})["_guard_detail"]
    if ruling:                      # what Reconsider starts from (title_rank.ruling)
        out["ruling"] = ruling
    return out


def _play_protection(plays: int) -> float:
    """Score-side Resonance: sustained REPEATED listening protects an artist
    in the deletion PRE-RANK. The judge sees the listening line, but without
    this term an artist with well over a hundred plays would rank into the
    pitch batch on pure taste-vector mismatch and the persona would dismiss
    the plays rhetorically ('a habit, not value'). Log-scaled and capped at
    30 so a true mismatch (80) still surfaces; <=2 plays stays 0 — a single
    ancient play remains the strongest CUT signal there is."""
    import math
    if not plays or plays <= 2:
        return 0.0
    return min(30.0, math.log1p(float(plays)) * 6.0)


def _rating_cache_key(item: dict, category: str) -> str:
    """The enrichment cache key a candidate's profile lives under — mirrors
    the key logic in media_enricher.py."""
    id_key = item.get("tmdb_id") or item.get("tvdb_id") or (item.get("title") or "")[:40]
    return f"enriched:{category}:{id_key}"


def _rating_from_cached(cached: dict | None) -> tuple:
    """(rating_context_str, rating_float | None, cached_genres_list) from one
    cache entry (or None). Pure — no I/O."""
    if not cached:
        return None, None, []
    from src.services.rating_value import count_number, rating_number
    profile    = cached.get("response", {})
    # Cached profiles hold text here too ("N/A/10 (N/A votes)", a content
    # rating); a bare float() on one would stop the whole deletion scan.
    rating     = rating_number(profile.get("rating"))
    vote_count = count_number(profile.get("vote_count"))
    genres_raw = profile.get("genres") or []

    # A rating of exactly 0 is NOT a 0/10 verdict — it's the
    # "no rating data" sentinel. TMDB returns 0 for titles with no
    # votes, AniList's averageScore is null (→ 0 here) for fresh /
    # niche titles. Treating it as a real score would punish obscure
    # small titles hard (rating_swing of -20 in the deletion score)
    # and feed the curator a literal "zero rating" pitch argument.
    # Require a positive rating to count; 0 falls through to the
    # caller's neutral-5.5 default. ``genres_raw`` is still returned
    # so cached genres survive the rating gate.
    if rating is not None and rating > 0:
        reliability = "limited votes — treat as indicative" if vote_count < 200 else f"{vote_count:,} votes"
        ctx = f"External rating: {rating:.1f}/10 ({reliability})"
        return ctx, rating, genres_raw
    # Rating absent or zero — still hand back the cached genres.
    return None, None, genres_raw


def _get_cached_rating(item: dict, category: str, strict: bool = False) -> tuple:
    """
    Look up TMDB/AniList rating from the enrichment SQLite cache.

    Returns (rating_context_str, rating_float | None, cached_genres_list)
    rating_context_str is injected into the deletion prompt.

    ``strict`` re-raises a failed cache read instead of answering "nothing
    cached": the judge's form guards must tell the two apart.

    One title. A loop over candidates uses ``_bulk_cached_ratings`` — one
    query for the whole batch.
    """
    try:
        from src.cache.metadata_cache import MetadataCache
        with MetadataCache() as cache:
            cached = cache.get_cache(_rating_cache_key(item, category))
    except Exception as exc:
        if strict:
            raise
        logger.warning("Enrichment cache lookup failed for '%s': %s", item.get("title", ""), exc)
        return None, None, []
    try:
        return _rating_from_cached(cached)
    except (TypeError, ValueError, AttributeError) as exc:
        # An odd-shaped record is read as "nothing cached", as before; it
        # is not an outage, so strict callers are not stopped by it.
        logger.warning("Cached rating unreadable for '%s': %s", item.get("title", ""), exc)
    return None, None, []


def _bulk_cached_ratings(items: list, category: str) -> dict:
    """{cache_key: (ctx, rating, genres)} for every item, in one batched
    cache read (``MetadataCache.get_cache_many``). Blocking — call it with
    ``asyncio.to_thread``. A failed read yields an empty map: the scorer then
    treats every title as unrated (neutral), exactly as a per-item miss did."""
    keys = [_rating_cache_key(it, category) for it in items]
    try:
        from src.cache.metadata_cache import MetadataCache
        with MetadataCache() as cache:
            found = cache.get_cache_many(keys)
    except Exception as exc:
        logger.warning("[deletions] bulk rating lookup failed: %s", exc)
        found = {}
    return {k: _rating_from_cached(found.get(k)) for k in keys}


def _aggregate_arr_rating(item: dict) -> tuple[float, dict]:
    """Aggregate ratings across every source the ARR item exposes.

    Radarr v3 nests ratings by source:
      ``{"tmdb":{"value":7.5,"votes":1000}, "imdb":{"value":7.2,"votes":5000},
         "rottenTomatoes":{"value":85,"votes":0}, "metacritic":{"value":78,"votes":0}}``

    Strategy:
      * Pull the value from each known source.
      * Normalise 0-100 scales (RT %, Metacritic) → 0-10.
      * Weight TMDB / IMDb by their vote counts, audience scores
        (RT / Metacritic) by a fixed editorial weight (200) so they have
        meaningful pull but don't dominate when a film has 50k IMDb votes.
      * If only one source has data, return that source — no averaging
        side-effects.

    Returns ``(weighted_avg_0_10, breakdown)`` where ``breakdown`` lists the
    contributing sources for logging / display, e.g.
    ``{"tmdb": 7.5, "imdb": 7.2, "rt": 8.5, "metacritic": 7.8}``.
    """
    ratings = item.get("ratings") or {}
    if not isinstance(ratings, dict):
        # Pre-Radarr-v3 flat format — fall back to vote_average.
        legacy = item.get("vote_average", 0) or 0
        return (float(legacy), {"legacy": float(legacy)} if legacy else {})

    breakdown: dict[str, float] = {}
    weighted_sum = 0.0
    weight_total = 0.0

    # Editorial weight for RT / Metacritic — lets them show up even when their
    # 'votes' field is empty in Radarr's payload. Tuned so a single critic
    # score sits roughly at-par with a few hundred IMDb votes.
    EDITORIAL_WEIGHT = 200.0

    for source_key, normalised_key, is_percent in (
        ("tmdb",            "tmdb",       False),
        ("imdb",            "imdb",       False),
        ("rottenTomatoes",  "rt",         True),
        ("metacritic",      "metacritic", True),
    ):
        src = ratings.get(source_key) or {}
        if not isinstance(src, dict):
            continue
        val = src.get("value") or 0
        votes = src.get("votes") or 0
        if not val:
            continue
        if is_percent and val > 10:
            val = val / 10  # 85% RT → 8.5
        # Audience scores → use vote count as weight; critic scores → editorial.
        weight = max(votes, 0) if not is_percent else EDITORIAL_WEIGHT
        if weight <= 0:
            weight = EDITORIAL_WEIGHT  # zero-vote sources still count, just less.
        weighted_sum += float(val) * weight
        weight_total += weight
        breakdown[normalised_key] = round(float(val), 2)

    # Flat / legacy format on top of nested (some Sonarr versions).
    if not breakdown:
        flat = ratings.get("value", 0) or 0
        if flat:
            breakdown["flat"] = float(flat)
            return (float(flat), breakdown)

    if weight_total <= 0:
        return (float(item.get("vote_average", 0) or 0), breakdown)

    return (weighted_sum / weight_total, breakdown)
