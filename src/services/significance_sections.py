"""Significance answers distilled from a whole collection article.

A work without an article of its own is often a redirect onto one section of
a collection article: one series of an anthology, an OVA inside its parent
show. Formerly the significance read took the whole article, so the
awards and reception of the other entries could be stored as this title's
significance. The read cuts to the section now (media_enricher._page_extract);
this walker finds the answers stored before that and hands them back to the
significance walker, which reads them again.

Like the orphan check it only finds and reports; the re-read is the
significance walker's ordinary work. Batched: one Wikidata query per 150 ids
for the articles, one Wikipedia query per 50 names for the redirects, no
model. Every row it has looked at carries ``sig_sections``, and so does every
answer stamped from now on, so the walk ends by itself.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

import httpx

from src.services.i18n import num, spec
from src.cache.metadata_cache import write_fields
from src.services.http_client import USER_AGENT, tls_context

logger = logging.getLogger(__name__)

MARK = "sig_sections"
_ID_BATCH = 150
_NAME_BATCH = 50          # the most titles MediaWiki takes per query without a bot flag


def _candidates(cache, version: str, limit: int) -> tuple[list, int]:
    """Rows whose significance was read under today's rules but before the
    section cut: (key, raw, title, imdb_id, names) for up to ``limit``, and
    how many there are in all. Row by row - the raw cache is tens of MB of
    JSON, a candidate is a few fields of it."""
    cur = cache.conn.cursor()
    cur.execute(
        "SELECT cache_key, response FROM api_cache "
        "WHERE (cache_key LIKE 'v2:raw:%' OR cache_key LIKE 'raw:%') AND expires_at > ? "
        "AND response LIKE ? AND response NOT LIKE ?",
        (datetime.utcnow().isoformat(), f"%{version}%", f'%"{MARK}"%'),
    )
    out, total = [], 0
    for key, resp in cur:
        try:
            raw = json.loads(resp)
        except (ValueError, TypeError):
            continue
        if not isinstance(raw, dict) or raw.get("significance_v") != version:
            continue
        total += 1
        if len(out) >= limit:
            continue
        key = key.split(":", 1)[1] if key.startswith("v2:") else key
        _, _, id_key = key.split(":", 2)
        title = raw.get("title") or id_key
        # the names the significance read looks up when no IMDb id resolves:
        # the title, and the library's own name when the key is one
        names = [title] + ([id_key] if not id_key.isdigit() and id_key != title else [])
        out.append((key, raw, title, raw.get("imdb_id"), names))
    cur.close()
    return out, total


async def _fragments(client, names: list) -> dict | None:
    """{name: section} for the names that are redirects onto a section of
    another article. None = Wikipedia did not answer; the rows stay due."""
    from src.services.media_enricher import _wiki_get
    found = {}
    names = [n for n in dict.fromkeys(names) if n and "|" not in n]
    for i in range(0, len(names), _NAME_BATCH):
        part = names[i:i + _NAME_BATCH]
        r = await _wiki_get(client, {"action": "query", "titles": "|".join(part),
                                     "redirects": 1, "format": "json"})
        if r is None or r.status_code != 200:
            return None
        query = r.json().get("query", {})
        norm = {n["from"]: n["to"] for n in query.get("normalized") or []}
        hops = {h["from"]: h for h in query.get("redirects") or []}
        for name in part:
            page, frag, seen = norm.get(name, name), "", set()
            while page in hops and page not in seen:     # a redirect onto a redirect
                seen.add(page)
                frag = hops[page].get("tofragment") or frag
                page = hops[page]["to"]
            if frag:
                found[name] = frag
    return found


async def run_section_recheck(limit: int = 3000, task=None) -> dict:
    """Hand the significance answers read from a whole collection article
    back for a new read. Returns {"checked", "affected", "remaining"};
    remaining > 0 keeps the custodian task due."""
    from src.services.media_enricher import _RAW_CACHE_DAYS, _SIG_PROMPT_VERSION, _with_handle
    from src.services.wikidata import enwiki_articles

    rows, total = await asyncio.to_thread(
        _with_handle, None, lambda c: _candidates(c, _SIG_PROMPT_VERSION, limit))
    checked = affected = 0
    async with httpx.AsyncClient(verify=tls_context(), timeout=20,
                                 headers={"User-Agent": USER_AGENT}) as client:
        for i in range(0, len(rows), _ID_BATCH):
            part = rows[i:i + _ID_BATCH]
            articles = await enwiki_articles([r[3] for r in part if r[3]])
            if articles is None:
                break
            # the article the significance read took: by id first, by name without one
            looked = {r[0]: [articles[r[3]]] if articles.get(r[3]) else r[4] for r in part}
            frags = await _fragments(client, [n for names in looked.values() for n in names])
            if frags is None:
                break
            hit = {r[0] for r in part if any(n in frags for n in looked[r[0]])}

            def _mark(cache, part=part, hit=hit):
                for key, raw, *_ in part:
                    if key in hit:
                        # the walker re-reads a row without today's stamp; the
                        # old text goes now, it was about the other entries
                        write_fields(cache, key, raw, {}, drop=("significance", "significance_v"),
                                     days=_RAW_CACHE_DAYS)
                    else:
                        write_fields(cache, key, raw, {MARK: 1}, days=_RAW_CACHE_DAYS)

            await asyncio.to_thread(_with_handle, None, _mark)
            for key, _raw, title, *_ in part:
                if key in hit:
                    logger.info("[significance-sections] %s: read from a whole collection "
                                "article, handed back for a new read", title)
            checked += len(part)
            affected += len(hit)
            if task is not None:
                try:
                    from src.services.task_monitor import task_monitor
                    task_monitor.update(task, processed=checked, total=min(limit, total),
                                        message=spec("task.sections.progress", checked=num(checked),
                                                     affected=num(affected)))
                except Exception:  # noqa: BLE001 - progress card only
                    pass
    return {"checked": checked, "affected": affected, "remaining": max(0, total - checked)}
