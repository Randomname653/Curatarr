"""Wikidata for music artists: genres and the Wikipedia intro, by MBID.

Last.fm used to give an artist its genres and its bio. Without a Last.fm
key (its free tier now answers "Pro Required") an artist that
MusicBrainz knows by id but holds no tags for came out "not found". The
artist's MusicBrainz id is a Wikidata statement (P434), so the join is an
identity, not a name search: the entity's genres (P136) and its English
Wikipedia article's intro.

Used twice: as a source of the enrichment run (media_enricher), and as a
top-up for each member's most played artists of the last four weeks
(``topup_top_artists``, a custodian task), whose profiles were written
before this source existed.

Sends: a MusicBrainz artist id to Wikidata, an article title to Wikipedia.
No key. Wikidata is CC0; Wikipedia text is CC BY-SA 4.0 (the registry in
services/external_services credits it).
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

import httpx

from src.services.enrichment_state import log_topup_failure
from src.services.http_client import USER_AGENT, tls_context
from src.services.wikidata import WD_API, _api_json, _paused

logger = logging.getLogger(__name__)

WIKI_API = "https://en.wikipedia.org/w/api.php"
MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MAX_GENRES = 8
INTRO_MAX = 1500
CACHE_DAYS, MISS_DAYS = 30, 7
TOP_ARTISTS = 50                 # per member
TOP_DAYS = 28


def _cache_key(mbid: str) -> str:
    return f"wikidata:artist:{mbid}"


def _cached(mbid: str):
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as c:
        hit = c.get_cache(_cache_key(mbid))
    return (True, hit.get("response")) if hit else (False, None)


def _store(mbid: str, facts: dict) -> None:
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as c:
        c.set_cache(_cache_key(mbid), facts, days=CACHE_DAYS if facts else MISS_DAYS)


async def artist_facts(mbid: str, *, qid: str = "", timeout: float = 20.0) -> Optional[dict]:
    """{"genres", "intro", "wikipedia", "qid"} for one MusicBrainz artist id.
    ``{}`` when Wikidata knows no entity with that id (definitive), None
    when an answer did not come (transient: nothing is stored)."""
    mbid = str(mbid or "").strip().lower()
    if not MBID.fullmatch(mbid):
        return {}
    try:
        known, value = await asyncio.to_thread(_cached, mbid)
    except Exception as e:  # noqa: BLE001 - the cache is a shortcut
        logger.debug("[wikidata-music] cache unreadable: %s", e)
        known, value = False, None
    if known:
        return value or {}
    if _paused():
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=timeout,
                                     headers={"User-Agent": USER_AGENT}) as client:
            facts = await _fetch(client, mbid, qid)
    except Exception as e:  # noqa: BLE001 - an outage, not an answer
        log_topup_failure(logger, "[wikidata-music]", mbid, e)
        return None
    if facts is None:
        return None
    await asyncio.to_thread(_store, mbid, facts)
    return facts


async def _fetch(client, mbid: str, qid: str = "") -> Optional[dict]:
    # MusicBrainz's own Wikidata link saves the search; P434 below still checks it.
    if not re.fullmatch(r"Q\d+", qid or ""):
        body = _api_json(await client.get(WD_API, params={
            "action": "query", "list": "search", "srsearch": f"haswbstatement:P434={mbid}",
            "srnamespace": 0, "srlimit": 1, "format": "json", "maxlag": 5}))
        if body is None:
            return None
        hits = body.get("query", {}).get("search", [])
        qid = (hits[0].get("title") or "") if hits else ""
        if not qid.startswith("Q"):
            return {}
    body = _api_json(await client.get(WD_API, params={
        "action": "wbgetentities", "ids": qid, "props": "claims|sitelinks",
        "sitefilter": "enwiki", "format": "json", "maxlag": 5}))
    if body is None:
        return None
    ent = body.get("entities", {}).get(qid, {})
    claims = ent.get("claims", {})

    def ids(prop):
        return [((c.get("mainsnak", {}).get("datavalue") or {}).get("value")) for c in claims.get(prop, [])]
    # The search found it by the statement; an identity join verifies anyway.
    if mbid not in {str(v).lower() for v in ids("P434") if v}:
        return {}
    genre_ids = [v["id"] for v in ids("P136") if isinstance(v, dict) and v.get("id")][:MAX_GENRES]
    genres: list = []
    if genre_ids:
        body = _api_json(await client.get(WD_API, params={
            "action": "wbgetentities", "ids": "|".join(genre_ids), "props": "labels",
            "languages": "en", "format": "json", "maxlag": 5}))
        if body is None:
            return None
        ents = body.get("entities", {})
        genres = [((ents.get(g) or {}).get("labels", {}).get("en") or {}).get("value") for g in genre_ids]
        genres = [g for g in genres if g]
    article = ((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title") or ""
    intro = ""
    if article:
        r = await client.get(WIKI_API, params={
            "action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
            "redirects": 1, "titles": article, "format": "json", "maxlag": 5})
        if r.status_code != 200:
            return None
        try:
            pages = (r.json().get("query") or {}).get("pages") or {}
        except ValueError:
            return None
        intro = next((p.get("extract") or "" for p in pages.values()), "").strip()
        intro = re.sub(r"\s+", " ", intro)[:INTRO_MAX]
    return {"qid": qid, "genres": genres, "wikipedia": article, "intro": intro}


def as_source(facts: dict) -> Optional[dict]:
    """The enrichment run's shape (media_enricher._merge_source_into_raw):
    genres and the intro as the bio. None when there is nothing to add."""
    if not facts or not (facts.get("genres") or facts.get("intro")):
        return None
    return {"genres": list(facts.get("genres") or []), "bio": facts.get("intro") or "",
            "wd_genres": list(facts.get("genres") or []), "wiki_intro": facts.get("intro") or "",
            "wd_qid": facts.get("qid"), "wikipedia": facts.get("wikipedia") or ""}


# ── the top-up: each member's most played artists ─────────────────────────────

def top_artists(db, now: datetime, per_member: int = TOP_ARTISTS, days: int = TOP_DAYS) -> list:
    """Each member's ``per_member`` most played artists of the last ``days``
    days, together (a name once). Blocking."""
    from sqlalchemy import func
    from src.database.models import WatchHistoryEntry as W
    out: dict = {}
    since = now - timedelta(days=days)
    users = [u for (u,) in db.query(W.user_id).filter(W.media_type == "music", W.viewed_at >= since)
             .distinct()]
    for uid in users:
        rows = (db.query(W.series_title, func.count())
                .filter(W.user_id == uid, W.media_type == "music", W.viewed_at >= since,
                        W.series_title.isnot(None), W.series_title != "")
                .group_by(W.series_title).order_by(func.count().desc()).limit(per_member).all())
        for name, n in rows:
            name = name.split(";")[0].strip()
            if name and name.lower() not in out:
                out[name.lower()] = name
    return list(out.values())


def _artist_rows(db, names: list) -> list:
    """(title, plex_rating_key) of the music enrichment rows of these names."""
    from sqlalchemy import func
    from src.database.models import EnrichmentStatus as ES
    low = [n.lower() for n in names]
    out = []
    for i in range(0, len(low), 400):
        out += [(t, k) for t, k in db.query(ES.title, ES.plex_rating_key)
                .filter(ES.media_category == "music", func.lower(ES.title).in_(low[i:i + 400]))]
    return out


async def topup_artist(title: str, plex_rating_key: Optional[str], cache=None) -> Optional[bool]:
    """Wikidata's genres and the Wikipedia intro onto an artist's raw cache
    entries (``wd_genres``, ``wiki_intro``), stamped ``wd_artist_checked``.
    True = added, False = nothing to add or already done, None = transient
    or no MusicBrainz id yet (nothing stamped)."""
    from src.cache.metadata_cache import MetadataCache, write_fields
    from src.services.media_enricher import _RAW_CACHE_DAYS

    keys = [f"raw:music:{k}" for k in (plex_rating_key, (title or "")[:40]) if k]

    def _targets(c):
        out = []
        for k in keys:
            hit = c.get_cache(k)
            if hit and isinstance(hit.get("response"), dict) and not hit["response"].get("wd_artist_checked"):
                out.append((k, hit["response"]))
        return out

    def _on(fn):
        if cache is not None:
            return fn(cache)
        with MetadataCache() as c:
            return fn(c)

    targets = await asyncio.to_thread(_on, _targets)
    if not targets:
        return False
    mbid = next((r.get("mbid") for _k, r in targets if r.get("mbid")), None)
    if not mbid:
        return None                       # the upgrade pass may still bring one
    qid = next((r.get("wd_qid") for _k, r in targets if r.get("wd_qid")), "")
    facts = await artist_facts(mbid, qid=qid)
    if facts is None:
        return None

    def _write(c):
        for k, raw in targets:
            fields = {"wd_artist_checked": True}
            if facts.get("genres"):
                fields["wd_genres"] = facts["genres"]
            if facts.get("intro"):
                fields["wiki_intro"] = facts["intro"]
                fields["wikipedia"] = facts.get("wikipedia") or ""
            write_fields(c, k, raw, fields, days=_RAW_CACHE_DAYS)
    await asyncio.to_thread(_on, _write)
    return bool(facts.get("genres") or facts.get("intro"))


async def topup_top_artists(task=None, now: Optional[datetime] = None) -> dict:
    """Custodian task: Wikidata for each member's 50 most played artists of
    the last four weeks. Returns {"artists", "added", "waiting"}."""
    from src.database.connection import get_db_session
    from src.database.runner import run_read

    now = now or datetime.utcnow()

    def _rows():
        with get_db_session() as db:
            return _artist_rows(db, top_artists(db, now))
    rows = await run_read(_rows)
    added = waiting = 0
    for i, (title, key) in enumerate(rows):
        if task is not None:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, processed=i, total=len(rows))
        got = await topup_artist(title, key)
        added += bool(got)
        waiting += got is None
    logger.info("[wikidata-music] top artists: %d checked, %d with genres or an intro added, "
                "%d waiting for an id or an answer", len(rows), added, waiting)
    return {"artists": len(rows), "added": added, "waiting": waiting}
