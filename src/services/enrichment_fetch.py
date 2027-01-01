"""
Curatarr - Enrichment fetch

One title asked of the metadata sources. Its data still has to go to the
summariser; a title that is already enriched, or that no source has data
for, is finished here.
"""

from dataclasses import dataclass
from typing import Optional

from src.cache import metadata_cache
from src.services import media_enricher
from src.services.enrichment_write import _build_not_found_sentinel, _write_enrichment_db
from src.services.music_credits import looks_like_credit


@dataclass(frozen=True)
class Miss:
    """No source has usable data for a title. ``counted``: the miss cost it
    an attempt. ``expected``: it says nothing about an outage."""
    counted: bool
    expected: bool


def _source_answered(raw: Optional[dict]) -> bool:
    """Whether a miss came with a source that answered "ok": it found the
    entity, just nothing usable. That is no evidence of an outage."""
    state = (raw or {}).get("_sources_state") or {}
    return any(isinstance(st, dict) and st.get("status") == "ok"
               for k, st in state.items() if not str(k).startswith("_"))


async def _store_missing_vector(profile: dict, cache_key: str, item: dict, cat: str) -> None:
    """Embed a cached profile whose vector never landed (the embedder or
    Chroma was down): one embedding call, no summariser call."""
    if await media_enricher.store_profile_vector(
            profile,
            media_type=profile.get("media_type") or cat,
            fallback_title=item.get("title") or ""):
        profile.pop("vector_pending", None)
        await metadata_cache.acache_set(cache_key, profile, days=30)


async def fetch_title(item: dict, cat: str, *, fast_only: bool) -> dict | Miss | None:
    """The title's data for the summariser, a ``Miss`` when no source has
    any, or None when its profile is still live. The last two are written
    down here; a source that is down raises ``TMDBTransientError``."""
    title = item.get("series_title") or item["title"]
    raw = await media_enricher.fetch_and_prepare_raw(
        title=title,
        media_type=cat,
        tmdb_id=item.get("tmdb_id"),
        anilist_id=item.get("anilist_id"),
        anidb_id=item.get("anidb_id"),
        tvdb_id=item.get("tvdb_id"),
        imdb_id=item.get("imdb_id"),
        plex_rating_key=item["plex_rating_key"],
        sonarr_series_type=item.get("sonarr_series_type"),
        year=item.get("year"),     # disambiguate same-name title search
        mbid=item.get("mbid"),     # MusicBrainz id for name-colliding artists
        fast_only=fast_only,
    )
    if raw is not None and raw.get("_already_enriched"):
        profile = raw["_cached_profile"]
        if profile.get("vector_pending"):
            await _store_missing_vector(profile, raw["_cache_key"], item, cat)
        await _write_enrichment_db(item, profile, cat, fresh_attempt=False)
        return None
    # A ``_not_found`` dict carries evidence, not data: it must never reach
    # the summariser, which would turn it into a confident fake profile.
    if raw is not None and not raw.get("_not_found"):
        # The fields the later merge needs stay on it: ``polish_title`` takes
        # them off and starts the merge once the title is saved.
        return raw
    counted = await _write_enrichment_db(
        item, _build_not_found_sentinel(title, cat, raw), cat, fresh_attempt=True)
    # Nobody knows a collaboration credit or a stray tag, and a source that
    # knows the title without anything usable is not down. Neither may weigh
    # towards an outage: nearly all due music misses can be such answers, and
    # every run would stop music, refund them and try the same titles again.
    expected = (cat == "music" and looks_like_credit(title)) or _source_answered(raw)
    return Miss(counted=counted, expected=expected)
