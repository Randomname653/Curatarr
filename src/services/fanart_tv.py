"""fanart.tv: an artist's wide background and logo, for the Wrap-Up's music
slides (since Lidarr went off, music has only small artist photos).

Sends: the artist's MusicBrainz id and the key from Settings -> Integrations
(FANART_API_KEY). Without a key nothing is asked. The API takes a project key
(``api_key``) or a personal key (``client_key``) - its own answer without
either, measured 2026-12-02 - so the one field holds either: it is tried as a
project key, and as a personal key when refused; what worked is remembered.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

API = "https://webservice.fanart.tv/v3.2/music/{mbid}"
MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The only images taken: an artist's background or HD logo on fanart.tv's CDN.
IMAGE = re.compile(r"https://assets[.]fanart[.]tv/fanart/music/[0-9a-f-]{36}/(?:artistbackground|hdmusiclogo)/"
                   r"[A-Za-z0-9_.()%-]+[.](?:jpg|jpeg|png)")
_UA = "Curatarr/1.0 (self-hosted media curation)"
_TTL_S, _MISS_TTL_S = 7 * 24 * 3600, 6 * 3600
_cache: dict = {}
_param: dict = {"name": None}      # "api_key" or "client_key", once one worked


def _best(rows) -> Optional[str]:
    """The most liked image of a list, as an https URL on fanart.tv's CDN."""
    good = []
    for r in rows or []:
        url = str((r or {}).get("url") or "")
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if IMAGE.fullmatch(url):
            try:
                likes = int(r.get("likes") or 0)
            except (TypeError, ValueError):
                likes = 0
            good.append((-likes, url))
    return min(good)[1] if good else None


def pick(body: dict) -> dict:
    """{"bg", "logo"} from fanart.tv's answer for one artist (either may be
    missing). Pure."""
    out = {}
    bg, logo = _best((body or {}).get("artistbackground")), _best((body or {}).get("hdmusiclogo"))
    if bg:
        out["bg"] = bg
    if logo:
        out["logo"] = logo
    return out


async def artist(mbid: str, client: Optional[httpx.AsyncClient] = None) -> dict:
    """The artist's background and logo, {"bg"?, "logo"?}, or {} (no key,
    no id, nothing there, the service away). Kept a week, a miss 6 hours."""
    from src.config import settings
    key_ = (settings.fanart_key or "").strip()   # empty when switched off
    mbid = str(mbid or "").lower()
    if not key_ or not MBID.fullmatch(mbid):
        return {}
    hit = _cache.get(mbid)
    if hit and time.monotonic() - hit[0] < (_TTL_S if hit[1] else _MISS_TTL_S):
        return dict(hit[1])
    from src.services.http_client import tls_context
    own = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=15)
    try:
        order = [_param["name"]] if _param["name"] else ["api_key", "client_key"]
        for name in order:
            r = await client.get(API.format(mbid=mbid), params={name: key_},
                                 headers={"User-Agent": _UA, "Accept": "application/json"})
            if r.status_code == 401 and name != order[-1]:
                continue               # not a project key: try it as a personal one
            if r.status_code == 404:   # fanart.tv has nothing for this artist
                _cache[mbid] = (time.monotonic(), {})
                return {}
            r.raise_for_status()
            _param["name"] = name
            got = pick(r.json())
            _cache[mbid] = (time.monotonic(), got)
            return dict(got)
        return {}
    except Exception as e:   # noqa: BLE001 - no fanart: the slide keeps its colours
        # not kept: a wrong key or an outage must not outlast its fix
        logger.debug("[fanart] %s: %s", mbid, e)
        return {}
    finally:
        if own:
            await client.aclose()
