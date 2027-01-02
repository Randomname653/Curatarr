"""Crunchyroll's anime of the year and film of the year.

Wikidata files these winners under the ceremony ("5th Crunchyroll Anime
Awards") without the category, so a main prize looks like any other. Wikipedia
lists both categories in a table each; the winners' rows are marked. They are
fetched once a month and kept as one row of the metadata cache.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from typing import Any, Iterable, Mapping, Optional

import httpx

from src.cache.metadata_cache import MetadataCache
from src.config import settings
from src.services.clock import utc_now
from src.services.http_client import USER_AGENT, tls_context
from src.services.name_script import name_key

logger = logging.getLogger(__name__)

PAGES = {"series": "Crunchyroll Anime Award for Anime of the Year",
         "film": "Crunchyroll Anime Award for Film of the Year"}
API = "https://en.wikipedia.org/w/api.php"
KEY = "anime_awards:crunchyroll"
REFRESH_DAYS = 30
_KEEP_DAYS = 365             # a page that moved does not take the prizes away
_WINNER = "#faeb86"          # the winner's row colour in both tables
_CEREMONY = re.compile(r"\[\[(\d+)(?:st|nd|rd|th) Crunchyroll Anime Awards")
_FIRST_YEAR = 2016           # the year the 1st ceremony honoured
_TITLE = re.compile(r"''(?:\[\[([^\]|]+)(?:\|([^\]]+))?\]\]|([^'\[\]|]+))''")


def _norm(name: str) -> str:
    return name_key(re.sub(r"\s*\([^)]*\)\s*$", "", name or ""))


def winners(wikitext: str) -> list[dict]:
    """[{names, year}] of the marked rows; a season's note is no name."""
    out, year, won = [], None, False
    for line in (wikitext or "").splitlines():
        m = _CEREMONY.search(line)
        if m:
            year = _FIRST_YEAR - 1 + int(m.group(1))
        if line.startswith("|-"):
            won = _WINNER in line.lower()
        elif won and line.startswith("|"):
            won = False
            t = _TITLE.search(line.replace("'''", ""))
            names = sorted({_norm(n) for n in t.groups() if n} - {""}) if t else []
            if names and year:
                out.append({"names": names, "year": year})
    return out


def prizes_of(table: Mapping, titles: Iterable[Any], year: Any, *, film: bool) -> list[str]:
    """The prizes a work of these titles won. A film fits within a year of its
    award, a series when it had begun by then (a later season may win)."""
    if not str(year or "").isdigit():
        return []
    names, y = {_norm(str(t)) for t in titles if t}, int(year)
    kind = "film" if film else "series"
    hit = any(names & set(w["names"]) and (abs(w["year"] - y) <= 1 if film else y <= w["year"])
              for w in table.get(kind) or [])
    return [PAGES[kind]] if hit else []


def stored(cache) -> dict:
    """The kept winners, {} before the first fetch."""
    hit = cache.get_cache(KEY)
    found = (hit or {}).get("response")
    return {k: found.get(k) or [] for k in PAGES} if isinstance(found, dict) else {}


async def _page(name: str) -> Optional[str]:
    """The wikitext of one article, None when Wikipedia did not answer."""
    async with httpx.AsyncClient(verify=tls_context(), timeout=20,
                                 headers={"User-Agent": USER_AGENT}) as client:
        r = await client.get(API, params={"action": "parse", "page": name, "prop": "wikitext", "redirects": 1,
                                          "format": "json", "formatversion": 2})
    if r.status_code != 200:
        return None
    return ((r.json() or {}).get("parse") or {}).get("wikitext")


async def refresh(*, force: bool = False) -> bool:
    """Fetch both tables once a month; True when new ones were kept. Anything
    unreadable leaves the kept winners as they are."""
    if not settings.service_on("wikipedia"):
        return False

    def _due() -> bool:
        with MetadataCache() as c:
            at = ((c.get_cache(KEY) or {}).get("response") or {}).get("at") or ""
        return at < (utc_now() - timedelta(days=REFRESH_DAYS)).isoformat()

    def _keep(found: dict) -> None:
        with MetadataCache() as c:
            c.set_cache(KEY, {**found, "at": utc_now().isoformat()}, days=_KEEP_DAYS)
    try:
        if not force and not await asyncio.to_thread(_due):
            return False
        found = {kind: winners(await _page(name) or "") for kind, name in PAGES.items()}
        if not all(found.values()):
            logger.warning("[anime-awards] no winners readable for %s, the kept ones stay",
                           ", ".join(k for k, v in found.items() if not v))
            return False
        await asyncio.to_thread(_keep, found)
        return True
    except Exception as e:  # noqa: BLE001 - the kept winners still count
        logger.warning("[anime-awards] refresh failed: %s", e)
        return False
