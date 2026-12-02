"""fanart.tv: an artist's wide background and logo, for the Wrap-Up's music
slides (since Lidarr went off, music has only small artist photos).

Sends: the artist's MusicBrainz id and the key from Settings -> Integrations
(FANART_API_KEY). Without a key nothing is asked. fanart.tv's API docs (v3.2,
read 2026-12-02): a personal key alone works, and apps should let their users
enter one; a project key works too. The one field is sent as a personal key
first and as a project key when refused; what worked is remembered. Always as
a header (``client-key`` / ``api-key``), never in the URL, so it reaches no
log. A 429 is waited out as its Retry-After says.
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
_param: dict = {"name": None}      # "client-key" or "api-key", once one worked
_backoff = {"until": 0.0}          # a 429's Retry-After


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


def _credit(rows, url) -> Optional[str]:
    """The copyright holder fanart.tv recorded for the image at ``url``, or
    None ("Unknown" is common). Plain text, short."""
    for r in rows or []:
        if str((r or {}).get("url") or "").replace("http://", "https://", 1) == url:
            holder = " ".join(str(r.get("copyright") or "").split())[:60]
            return holder if holder and holder.lower() != "unknown" else None
    return None


def pick(body: dict) -> dict:
    """{"bg", "bg_credit", "logo"} from fanart.tv's answer for one artist
    (any may be missing). Pure."""
    out = {}
    rows = (body or {}).get("artistbackground")
    bg, logo = _best(rows), _best((body or {}).get("hdmusiclogo"))
    if bg:
        out["bg"] = bg
        credit = _credit(rows, bg)
        if credit:
            out["bg_credit"] = credit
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
    if time.monotonic() < _backoff["until"]:
        return {}
    from src.services.http_client import tls_context
    own = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=15)
    try:
        order = [_param["name"]] if _param["name"] else ["client-key", "api-key"]
        for name in order:
            r = await client.get(API.format(mbid=mbid),
                                 headers={name: key_, "User-Agent": _UA, "Accept": "application/json"})
            if r.status_code == 429:
                try:
                    wait = min(3600.0, max(1.0, float(r.headers.get("retry-after") or 60)))
                except ValueError:
                    wait = 60.0
                _backoff["until"] = time.monotonic() + wait
                return {}
            if r.status_code == 401 and name != order[-1]:
                continue               # not a personal key: try it as a project one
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
