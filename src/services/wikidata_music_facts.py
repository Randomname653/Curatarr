"""Wikidata for music: the awards an artist or album won, its notable works,
labels and influences, by the Wikidata ids MusicBrainz links to.

The film side reads awards the same way (services/wikidata): named prizes
instead of a count, filtered to the ones that speak to stature. Only wins:
nominations are many and say little.

One SPARQL query per 150 ids, run one after another by a custodian task; an
id is asked again after 30 days. Sends Wikidata ids only. Wikidata is CC0.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

import httpx

from src.services.enrichment_state import log_topup_failure
from src.services.http_client import USER_AGENT, tls_context
from src.services.wikidata import SPARQL_URL, _pause, _paused

logger = logging.getLogger(__name__)

BATCH = 150
PER_RUN = 40                     # batches per custodian run: the first fill spreads over days
CACHE_DAYS = 30
QID = re.compile(r"Q\d{1,12}")
MAX_LIST = 6

# Prizes that speak to a musician's or a record's stature. Wikidata also
# lists local and genre prizes by the hundred; they count, unnamed.
MAJOR = (
    "grammy", "mercury prize", "brit award", "juno award", "polaris music prize",
    "rock and roll hall of fame", "songwriters hall of fame", "polar music prize",
    "ivor novello", "echo award", "echo music prize", "choice music prize",
    "kennedy center honor", "pulitzer prize for music", "academy award for best original song",
    "golden globe award for best original song", "american music award",
    "billboard music award", "mtv video music award", "mtv europe music award",
    "nordic music prize", "australian music prize", "aria music award",
    "japan record award", "gaon", "latin grammy", "country music association award",
    "academy of country music award", "blues music award", "ivors",
)

_QUERY = """SELECT ?item ?kind ?valLabel ?year WHERE {
  VALUES ?item { %s }
  { ?item p:P166 ?st . ?st ps:P166 ?val .
    OPTIONAL { ?st pq:P585 ?t . BIND(YEAR(?t) AS ?year) } BIND("award" AS ?kind) }
  UNION { ?item wdt:P800 ?val . BIND("work" AS ?kind) }
  UNION { ?item wdt:P737 ?val . BIND("influence" AS ?kind) }
  UNION { ?item wdt:P264 ?val . BIND("label" AS ?kind) }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}"""


def _key(qid: str) -> str:
    return f"wikidata:music_facts:{qid}"


def parse(rows: list, qids) -> dict:
    """{qid: {"awards": [{"name", "year"}], "works", "influences", "labels"}}
    for every asked id (an id without statements gets empty lists)."""
    out = {q: {"awards": [], "works": [], "influences": [], "labels": []} for q in qids}
    field = {"work": "works", "influence": "influences", "label": "labels"}
    for row in rows:
        qid = (row.get("item", {}).get("value") or "").rsplit("/", 1)[-1]
        name = (row.get("valLabel") or {}).get("value") or ""
        kind = (row.get("kind") or {}).get("value")
        if qid not in out or not name or QID.fullmatch(name):    # no English label
            continue
        f = out[qid]
        if kind == "award":
            year = (row.get("year") or {}).get("value") or ""
            entry = {"name": name, "year": year[:4]}
            if entry not in f["awards"]:
                f["awards"].append(entry)
        elif kind in field and name not in f[field[kind]]:
            f[field[kind]].append(name)
    return out


async def fetch(qids, *, timeout: float = 60.0) -> Optional[dict]:
    """One query for up to BATCH ids; None = busy or failed, ask again later."""
    qids = sorted({q for q in qids if QID.fullmatch(str(q or ""))})
    if not qids:
        return {}
    if _paused():
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=timeout) as client:
            r = await client.post(SPARQL_URL, data={"query": _QUERY % " ".join(f"wd:{q}" for q in qids),
                                                    "format": "json"},
                                  headers={"User-Agent": USER_AGENT,
                                           "Accept": "application/sparql-results+json"})
        if r.status_code in (429, 503):
            _pause(r, 60.0)
        if r.status_code != 200:
            logger.debug("[wikidata-music] HTTP %s for %d ids", r.status_code, len(qids))
            return None
        rows = r.json().get("results", {}).get("bindings", [])
    except Exception as e:  # noqa: BLE001 - the ids stay due
        log_topup_failure(logger, "[wikidata-music] facts", f"{len(qids)} ids", e)
        return None
    return parse(rows, qids)


def facts_for(qid: str, cache=None) -> Optional[dict]:
    """The stored facts for one id, None when not asked yet."""
    if not qid or not QID.fullmatch(qid):
        return None
    from src.cache.metadata_cache import MetadataCache
    if cache is not None:
        hit = cache.get_cache(_key(qid))
    else:
        with MetadataCache() as c:
            hit = c.get_cache(_key(qid))
    return (hit or {}).get("response")


def _is_major(name: str) -> bool:
    n = name.lower()
    return any(m in n for m in MAJOR)


def _won(awards: list) -> list:
    major = sorted((a for a in awards if _is_major(a["name"])), key=lambda a: a.get("year") or "9999")
    return [f"{a['name']} ({a['year']})" if a.get("year") else a["name"] for a in major]


def awards_line(artist: Optional[dict], albums: list) -> str:
    """The "On record" evidence: "won A (1999), B; album T won C (2001)".
    ``albums`` is [(title, facts)]. Only minor prizes: their count."""
    parts, minor = [], 0
    if artist:
        won = _won(artist.get("awards") or [])
        minor += len(artist.get("awards") or []) - len(won)
        if won:
            parts.append("won " + ", ".join(won[:MAX_LIST]))
    for title, facts in albums:
        won = _won((facts or {}).get("awards") or [])
        minor += len((facts or {}).get("awards") or []) - len(won)
        if won:
            parts.append(f"album {title} won " + ", ".join(won[:3]))
    if not parts and minor:
        return f"{minor} recorded awards (none major)"
    return "; ".join(parts[:MAX_LIST])


def artist_qid(raw: dict) -> str:
    """The artist's Wikidata id: the profile's, else its MusicBrainz links, else the dump's."""
    from src.services.music_metadata import link_id
    qid = raw.get("wd_qid") or link_id(raw.get("links") or {}, "wikidata")
    if not qid and raw.get("mbid"):
        try:
            from src.services.mb_offline import by_mbid
            qid = link_id((by_mbid(raw["mbid"]) or {}).get("urls") or {}, "wikidata")
        except Exception as e:  # noqa: BLE001 - no id, no line
            logger.debug("[wikidata-music] dump id lookup failed: %s", e)
    return qid if qid and QID.fullmatch(qid) else ""


def for_artist(raw: dict, cache=None) -> dict:
    """What the verified block shows for one artist: the "On record" line and
    the notable works, labels and influences."""
    qid = artist_qid(raw)
    facts = facts_for(qid, cache) if qid else None
    albums = []
    if raw.get("mbid"):
        try:
            from src.services.mb_offline import studio_albums
            albums = [(a.get("title"), facts_for(a["wikidata"], cache))
                      for a in studio_albums(raw["mbid"]) if a.get("wikidata")]
        except Exception as e:  # noqa: BLE001 - the artist's own line still shows
            logger.debug("[wikidata-music] album lookup failed: %s", e)
    return {"on_record": awards_line(facts, [a for a in albums if a[1]]),
            "works": (facts or {}).get("works", [])[:MAX_LIST],
            "labels": (facts or {}).get("labels", [])[:4],
            "influences": (facts or {}).get("influences", [])[:MAX_LIST]}


def library_qids(cache) -> list:
    """Every Wikidata id of the library's artists and their studio albums."""
    from src.services.mb_offline import studio_albums
    keys = sorted(cache.live_key_set("raw:music:"))
    qids: dict = {}
    for i in range(0, len(keys), 500):
        for entry in cache.get_cache_many(keys[i:i + 500]).values():
            raw = (entry or {}).get("response") or {}
            q = artist_qid(raw)
            if q:
                qids[q] = None
            if raw.get("mbid"):
                for a in studio_albums(raw["mbid"]):
                    if QID.fullmatch(a.get("wikidata") or ""):
                        qids[a["wikidata"]] = None
    return list(qids)


async def refresh(task=None) -> dict:
    """Custodian task: ask for the ids not stored or older than 30 days, at
    most PER_RUN batches. {"due", "stored", "left"}."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.runner import run_read, run_write

    def _due():
        with MetadataCache() as c:
            have = c.live_key_set("wikidata:music_facts:")
            return [q for q in library_qids(c) if _key(q) not in have]
    due = await run_read(_due)
    batches = [due[i:i + BATCH] for i in range(0, len(due), BATCH)][:PER_RUN]
    stored = 0
    for n, batch in enumerate(batches):
        if task is not None:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, processed=n, total=len(batches))
        got = await fetch(batch)
        if got is None:
            break

        def _store(got=got):
            with MetadataCache() as c:
                for q, facts in got.items():
                    c.set_cache(_key(q), facts, days=CACHE_DAYS)
        await run_write(_store)
        stored += len(got)
        await asyncio.sleep(1.0)
    logger.info("[wikidata-music] %d ids due, %d stored", len(due), stored)
    return {"due": len(due), "stored": stored, "left": max(0, len(due) - stored)}
