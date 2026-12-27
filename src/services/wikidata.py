"""Wikidata facts for the archive pillar — structured, no model involved.

Wikipedia and Wikidata are not alternatives. Wikipedia is prose, so reading
it means distilling it, and a distillation is only ever as good as the model
and the prompt behind it. Wikidata is a graph of statements: "based on" points
at a work, that work has an "author", the series has "award received". There
is nothing to summarise and nothing to get wrong.

That matters for two facts this app kept getting wrong:

* the SOURCE of an adaptation. TMDB carries it as a crew credit, which is now
  read, but coverage is uneven; Wikidata is a second, independent answer.
  In practice a war film, a crime saga and a spy series each resolved to
  their source novelist; an original series resolved to nothing, correctly.
* NAMED awards. OMDb says "27 wins & 52 nominations"; Wikidata says "Palme
  d'Or", "Academy Award for Best Cinematography". For a pillar that has to
  weigh objective stature, the difference is the whole point.

Coverage is uneven and that is fine — this is an additive source. Films are
better covered than series (a spy series returned an author and no awards),
so it supplements OMDb rather than replacing it.

No API key, no account, one HTTP call. The endpoint asks for a descriptive
User-Agent and we send one.
"""
import asyncio
import hashlib
import logging
import re
import urllib.parse
from typing import Optional

import httpx

from src.cache.metadata_cache import MetadataCache, write_fields

logger = logging.getLogger(__name__)
from src.services.enrichment_state import log_topup_failure  # noqa: E402
from src.services.http_client import tls_context, USER_AGENT

# The query service moved to a new backend in 2026; the old host answered
# 502 and took 3-9 s where the new one answered in under a second with the
# same rows (API audit).
SPARQL_URL = "https://query-next.wikidata.org/sparql"

# Properties: P345 IMDb id, P144 based on, P50 author, P166 award received,
# P1476 title. Fetched in ONE query per title; the OPTIONAL blocks mean a
# title with no adaptation and no awards still returns its label.
_QUERY = """
SELECT ?itemLabel ?basedOnLabel ?authorLabel ?awardLabel WHERE {
  ?item wdt:P345 "%s" .
  OPTIONAL { ?item wdt:P144 ?basedOn . OPTIONAL { ?basedOn wdt:P50 ?author . } }
  OPTIONAL { ?item wdt:P166 ?award . }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en" . }
} LIMIT 60
"""

# Same contract as the significance distillation: the stored answer records
# which version of THIS logic produced it, so changing what we ask for retires
# the old answers instead of freezing them (see media_enricher's
# _SIG_PROMPT_VERSION for why that lesson was learned the hard way).
_LOGIC_VERSION = hashlib.sha1(_QUERY.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]

# Awards worth naming to a judge weighing objective stature. Wikidata lists
# everything from the Palme d'Or to local festival prizes; an unfiltered dump
# would drown the signal it exists to provide.
MAJOR_AWARDS = (
    "academy award", "palme d'or", "golden globe", "bafta", "primetime emmy",
    "emmy award", "cannes", "golden bear", "golden lion", "grammy",
    "peabody", "hugo award", "nebula award", "césar", "goya",
    "critics' choice", "screen actors guild", "directors guild",
    "writers guild", "national board of review", "sundance",
    "silver bear", "silver lion", "golden leopard", "european film award", "annie award",
    "annecy", "japan academy film prize", "tokyo anime award", "japan media arts festival",
    "mainichi film", "seiun award", "crunchyroll anime award",
)
# Raise with the list: an answer that named no big prize is asked for again.
_AWARDS_V = 2


def _is_major(award: str) -> bool:
    a = (award or "").lower()
    return any(marker in a for marker in MAJOR_AWARDS)


_ONLY_COUNTED = re.compile(r"(Awards: \d+ (?:wins?|nominations?)\b[^|]*?)(?=\s*(?:\||$))")


def mark_counted_prizes(text: str) -> str:
    """OMDb's bare "2 wins & 5 nominations total", marked as naming no big prize."""
    return _ONLY_COUNTED.sub(r"\1 (a count only, no big prize named)", text)


def is_current(raw: dict) -> bool:
    """The entry's Wikidata answer came from this query and this prize list."""
    if not raw.get("wikidata_checked") or raw.get("wikidata_v") != _LOGIC_VERSION:
        return False
    unnamed = (raw.get("wikidata") or {}).get("award_count")
    return not unnamed or raw.get("wikidata_awards_v") == _AWARDS_V


WD_API = "https://www.wikidata.org/w/api.php"


async def resolve_enwiki_article(imdb_id: str, *,
                                 timeout: float = 15.0) -> Optional[str]:
    """The English Wikipedia article title for an IMDb id, via the sitelink.

    This is an identity JOIN, not a search: the id names the entity and the
    entity names its article. Of the titles the name-based search had
    stamped "no significance", most had an English article all along — filed
    under a disambiguator ("Film B (2024 film)", "Show C (TV series)")
    the name path cannot guess.

    Tri-state, same contract as everything else in this module:
      str   — the article title,
      ""    — DEFINITIVE nothing (entity unknown, or it has no enwiki page),
      None  — transient failure; the caller falls back / retries.

    Two plain API calls, no SPARQL — the query service asks for gentleness
    and this path runs once per title in a backfill.
    """
    if not imdb_id:
        return ""
    # tt0000000 exists ON WIKIDATA as someone's placeholder, attached to a
    # real film — a join on a corrupt local id would confidently fetch a
    # stranger's article. All-zero ids are the placeholder idiom.
    digits = str(imdb_id).replace("tt", "")
    if not digits.strip("0"):
        return ""
    if _paused():
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(),
                timeout=timeout, headers={"User-Agent": USER_AGENT}) as client:
            r = await client.get(WD_API, params={
                "action": "query", "list": "search",
                "srsearch": f"haswbstatement:P345={imdb_id}",
                "srnamespace": 0, "srlimit": 1, "format": "json", "maxlag": 5,
            })
            body = _api_json(r)
            if body is None:
                return None
            hits = body.get("query", {}).get("search", [])
            if not hits:
                return ""          # no entity carries this id
            entity = hits[0].get("title") or ""
            if not entity.startswith("Q"):
                return ""
            r = await client.get(WD_API, params={
                "action": "wbgetentities", "ids": entity,
                "props": "sitelinks|claims", "sitefilter": "enwiki",
                "format": "json", "maxlag": 5,
            })
            body = _api_json(r)
            if body is None:
                return None
            ent = body.get("entities", {}).get(entity, {})
            # The search found the entity BECAUSE of the claim, but verify it
            # anyway: full-text search is allowed to be fuzzy, an identity
            # join is not.
            claimed = {c.get("mainsnak", {}).get("datavalue", {}).get("value")
                       for c in ent.get("claims", {}).get("P345", [])}
            if imdb_id not in claimed:
                return ""
            links = ent.get("sitelinks", {})
            return (links.get("enwiki") or {}).get("title") or ""
    except Exception as e:
        log_topup_failure(logger, "[wikidata] sitelink", imdb_id, e)
        return None


_ARTICLES = """
SELECT ?imdb ?title WHERE {
  VALUES ?imdb { %s }
  ?item wdt:P345 ?imdb .
  ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> ; schema:name ?title .
}
"""


async def enwiki_articles(imdb_ids, *, timeout: float = 60.0) -> Optional[dict]:
    """{IMDb id: English article title} for a batch of ids in one query: the
    walker's form of resolve_enwiki_article (one query per 150 ids instead of
    two calls per id). An id without an entity or an English article is
    absent; None = transient, the caller retries."""
    ids = sorted({str(i) for i in imdb_ids
                  if re.fullmatch(r"tt\d{5,10}", str(i or "")) and str(i)[2:].strip("0")})
    if not ids:
        return {}
    if _paused():
        return None
    query = _ARTICLES % " ".join(f'"{i}"' for i in ids)
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=timeout) as client:
            r = await client.post(SPARQL_URL, data={"query": query, "format": "json"},
                                  headers={"User-Agent": USER_AGENT,
                                           "Accept": "application/sparql-results+json"})
        if r.status_code in (429, 503):
            _pause(r, 60.0)
        if r.status_code != 200:
            logger.debug("[wikidata] HTTP %s for a batch of %d ids", r.status_code, len(ids))
            return None
        rows = r.json().get("results", {}).get("bindings", [])
    except Exception as e:
        log_topup_failure(logger, "[wikidata] articles", f"{len(ids)} ids", e)
        return None
    return {row["imdb"]["value"]: row["title"]["value"] for row in rows
            if row.get("imdb", {}).get("value") and row.get("title", {}).get("value")}


# Wikidata asks for a pause when it is busy: the action API as a 200 with
# error "maxlag"/"ratelimited" plus Retry-After, the query service as a 429
# with Retry-After. Both read as "no hits" or a bare retry before; now the
# title stays due and nothing asks again until the pause is over (API
# audit).
_pause_until = 0.0


def _paused() -> bool:
    import time
    return time.monotonic() < _pause_until


def _pause(r, default_s: float = 30.0) -> None:
    import time
    global _pause_until
    try:
        wait = float(r.headers.get("Retry-After") or default_s)
    except (TypeError, ValueError):
        wait = default_s
    _pause_until = max(_pause_until, time.monotonic() + min(max(wait, 1.0), 300.0))
    logger.info("[wikidata] asked to pause %.0fs", min(max(wait, 1.0), 300.0))


def _api_json(r) -> Optional[dict]:
    """An action-API answer, or None when it is no answer (not 200, not
    JSON, or an ``error`` in a 200)."""
    if r.status_code in (429, 503):
        _pause(r)
        return None
    if r.status_code != 200:
        return None
    try:
        body = r.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if body.get("error"):
        code = (body["error"] or {}).get("code") if isinstance(body["error"], dict) else ""
        if code in ("maxlag", "ratelimited"):
            _pause(r, 5.0)
        logger.debug("[wikidata] error %s in a 200", code)
        return None
    return body


async def fetch_wikidata_facts(imdb_id: str, *, timeout: float = 25.0) -> Optional[dict]:
    """Structured facts for one IMDb id, or None on a transient failure.

    Returns ``{}`` when the query succeeds but Wikidata knows nothing — a
    definitive answer, distinct from "the endpoint was unreachable", so the
    caller can stamp one and retry the other.
    """
    # Canonical shape only. The id is substituted into a quoted SPARQL string,
    # and ids arrive from the arrs — which can carry arbitrary garbage. A quote in a malformed id would not
    # execute anything, but it WOULD rewrite the query and confidently fetch a
    # stranger's facts, which is exactly the failure class this module exists
    # to prevent.
    if not re.fullmatch(r"tt\d{5,10}", str(imdb_id or "")):
        return {}
    if _paused():
        return None
    url = f"{SPARQL_URL}?format=json&query={urllib.parse.quote(_QUERY % imdb_id)}"
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=timeout) as client:
            r = await client.get(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
        if r.status_code in (429, 503):
            _pause(r, 60.0)
        if r.status_code != 200:
            logger.debug("[wikidata] HTTP %s for %s", r.status_code, imdb_id)
            return None
        rows = r.json().get("results", {}).get("bindings", [])
    except Exception as e:
        log_topup_failure(logger, "[wikidata] query", imdb_id, e)
        return None

    if not rows:
        return {}

    def vals(key):
        return sorted({row[key]["value"].strip() for row in rows
                       if key in row and row[key].get("value")})

    awards = vals("awardLabel")
    facts = {}
    authors = vals("authorLabel")
    if authors:
        facts["source_author"] = authors[0]
        based = vals("basedOnLabel")
        if based:
            facts["source_work"] = based[0]
    major = [a for a in awards if _is_major(a)]
    if major:
        facts["awards"] = major[:8]
    elif awards:
        # Nothing major, but the count is still a weak signal worth keeping.
        facts["award_count"] = len(awards)
    return facts


async def topup_wikidata(
    title: str,
    media_type: str,
    *,
    imdb_id=None, tmdb_id=None, tvdb_id=None, anilist_id=None, anidb_id=None,
    cache_id=None, plex_rating_key=None, cache=None,
) -> bool:
    """Attach Wikidata facts to a title's raw:* cache entries, idempotent.

    Returns True when facts were actually added. A transient failure is NOT
    stamped — the same trap that once left titles permanently significance-less
    (see topup_significance): one bad moment must not become forever.
    """
    if media_type not in ("anime", "movie", "show"):
        return False
    shared = cache

    def _on_cache(fn):
        # The cache reads and writes run on a worker, never the loop. A
        # handle passed in serves any thread; without one, each call opens
        # its own on its worker (connections are per thread).
        if shared is not None:
            return fn(shared)
        with MetadataCache() as c:
            return fn(c)

    try:
        from src.services.media_enricher import _RAW_CACHE_DAYS
        id_keys = [v for v in (cache_id, anilist_id, anidb_id, tmdb_id, tvdb_id,
                               plex_rating_key) if v]
        t40 = (title or "")[:40]
        if t40:
            id_keys.append(t40)

        def _targets(cache):
            # Every row of this title still unstamped. A stamped one is
            # skipped, not a reason to stop: a title filed under two keys
            # with one of them stamped returned here before ever writing the
            # other - and coverage, which reads that other row, counted the
            # title outstanding for good.
            # A stamped sibling's answer is reused instead of asking again.
            targets, imdb, known = [], imdb_id, None
            for k in id_keys:
                hit = cache.get_cache(f"raw:{media_type}:{k}")
                if not hit or not isinstance(hit.get("response"), dict):
                    continue
                raw = hit["response"]
                imdb = imdb or raw.get("imdb_id")
                if is_current(raw):
                    if known is None:
                        known = raw.get("wikidata") or {}
                    continue
                targets.append((f"raw:{media_type}:{k}", raw))
            if not targets:
                return None, None, None
            return targets, imdb, known

        targets, imdb, known = await asyncio.to_thread(_on_cache, _targets)
        if not targets:
            return False
        if known is not None:
            facts = known         # a sibling row already holds the answer
        else:
            if not imdb:
                return False
            facts = await fetch_wikidata_facts(imdb)
            if facts is None:
                return False      # transient — do not stamp, the walker retries

        def _write(cache):
            added = False
            for key, raw in targets:
                fields = {"wikidata_checked": True, "wikidata_v": _LOGIC_VERSION,
                          "wikidata_awards_v": _AWARDS_V}
                drop = ()
                if facts:
                    fields["wikidata"] = facts
                    added = True
                else:
                    drop = ("wikidata",)
                write_fields(cache, key, raw, fields, drop=drop, days=_RAW_CACHE_DAYS)
            return added

        return await asyncio.to_thread(_on_cache, _write)
    except Exception as e:
        log_topup_failure(logger, "[wikidata]", title, e)
        return False


def format_wikidata_line(facts: dict) -> str:
    """One evidence line, or "" — the shape the judge reads facts in."""
    if not facts:
        return ""
    parts = []
    if facts.get("source_author"):
        work = facts.get("source_work")
        parts.append(f"adapted from {work or 'a work'} by {facts['source_author']}"
                     if work else f"adapted from a work by {facts['source_author']}")
    if facts.get("awards"):
        parts.append("won " + ", ".join(facts["awards"]))
    elif facts.get("award_count"):
        parts.append(f"{facts['award_count']} recorded awards (none major)")
    return "; ".join(parts)
