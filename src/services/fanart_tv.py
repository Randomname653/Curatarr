"""fanart.tv: pictures for the Wrap-Up's slides - an artist's wide background
and logo (music has only small artist photos), a
film's or series' logo, and a series' characters as drawn, cut out
("characterart": anime and cartoons, never a cast photo).

Sends: the artist's MusicBrainz id and the key from Settings -> Integrations
(FANART_API_KEY). Without a key nothing is asked. fanart.tv's API docs (v3.2): a personal key alone works, and apps should let their users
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

from src.services.http_client import USER_AGENT

logger = logging.getLogger(__name__)

API = "https://webservice.fanart.tv/v3.2/music/{mbid}"
API_TITLE = "https://webservice.fanart.tv/v3.2/{kind}/{id}"     # kind: tv (TheTVDB id) | movies (TMDB id)
MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The only images taken: these kinds, on fanart.tv's CDN.
IMAGE = re.compile(r"https://assets[.]fanart[.]tv/fanart/(?:music/[0-9a-f-]{36}|tv/[0-9]+|movies/[0-9]+)/"
                   r"(?:artistbackground|hdmusiclogo|hdtvlogo|clearlogo|hdmovielogo|characterart|"
                   r"showbackground|moviebackground|tvposter|movieposter)/[A-Za-z0-9_.()%-]+[.](?:jpg|jpeg|png)")
_LANGS = ("en", "00", "")          # a logo in English or without words first
_TTL_S, _MISS_TTL_S = 7 * 24 * 3600, 6 * 3600
_cache: dict = {}
_CACHE_MAX = 5000   # oldest answers dropped past this
_param: dict = {"name": None}      # "client-key" or "api-key", once one worked
_backoff = {"until": 0.0}          # a 429's Retry-After


def _ranked(rows) -> list:
    """The images of a list as https URLs on fanart.tv's CDN, a wordless or
    English one before another language, then the most liked first."""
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
            good.append((str(r.get("lang") or "") not in _LANGS, -likes, url))
    return [u for _l, _n, u in sorted(good)]


def _best(rows) -> Optional[str]:
    ranked = _ranked(rows)
    return ranked[0] if ranked else None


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


def pick_title(body: dict, kind: str) -> dict:
    """{"bg"?, "bg_credit"?, "logo"?, "cutouts"?, "poster"?} from fanart.tv's answer for
    a series (kind "tv") or a film ("movies"). Pure."""
    body = body or {}
    out: dict = {}
    bg_rows = body.get("showbackground" if kind == "tv" else "moviebackground")
    bg = _best(bg_rows)
    if bg:
        out["bg"] = bg
        credit = _credit(bg_rows, bg)
        if credit:
            out["bg_credit"] = credit
    logo = _best(body.get("hdtvlogo") or body.get("clearlogo")) if kind == "tv" else _best(body.get("hdmovielogo"))
    if logo:
        out["logo"] = logo
    if kind == "tv":
        cut = _ranked(body.get("characterart"))[:4]
        if cut:
            out["cutouts"] = cut
    # a poster without words ("00"), for Curatarr's shelf posters
    rows = [r for r in body.get("tvposter" if kind == "tv" else "movieposter") or []
            if str((r or {}).get("lang") or "") == "00"]
    poster = _best(rows)
    if poster:
        out["poster"] = poster
    return out


async def title(kind: str, id_, client: Optional[httpx.AsyncClient] = None) -> dict:
    """A series' (TheTVDB id) or film's (TMDB id) pictures, as pick_title; {}
    without a key or an id. Sends: the id and the key."""
    if kind not in ("tv", "movies") or not str(id_ or "").isdigit() or not int(id_):
        return {}
    return await _fetch(f"{kind}:{int(id_)}", API_TITLE.format(kind=kind, id=int(id_)),
                        lambda body: pick_title(body, kind), client)


async def artist(mbid: str, client: Optional[httpx.AsyncClient] = None) -> dict:
    """The artist's background and logo, {"bg"?, "logo"?}, or {} (no key,
    no id, nothing there, the service away). Kept a week, a miss 6 hours."""
    mbid = str(mbid or "").lower()
    if not MBID.fullmatch(mbid):
        return {}
    return await _fetch(mbid, API.format(mbid=mbid), pick, client)


def _remember(cache_key: str, got: dict) -> None:
    _cache[cache_key] = (time.monotonic(), got)
    if len(_cache) > _CACHE_MAX:
        _cache.pop(next(iter(_cache)), None)


async def _fetch(cache_key: str, url: str, parse, client: Optional[httpx.AsyncClient]) -> dict:
    from src.config import settings
    key_ = (settings.fanart_key or "").strip()   # empty when switched off
    if not key_:
        return {}
    hit = _cache.get(cache_key)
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
            r = await client.get(url, headers={name: key_, "User-Agent": USER_AGENT, "Accept": "application/json"})
            if r.status_code == 429:
                try:
                    wait = min(3600.0, max(1.0, float(r.headers.get("retry-after") or 60)))
                except ValueError:
                    wait = 60.0
                _backoff["until"] = time.monotonic() + wait
                return {}
            if r.status_code == 401 and name != order[-1]:
                continue               # not a personal key: try it as a project one
            if r.status_code == 404:   # fanart.tv has nothing for it
                _remember(cache_key, {})
                return {}
            if r.status_code == 401:   # refused as both kinds of key
                from src.services import key_health
                await key_health.refused("fanart", "HTTP 401")
                _backoff["until"] = time.monotonic() + 600     # not one refusal per slide
                return {}
            if r.status_code >= 500:   # away: every slide would ask in vain
                _backoff["until"] = time.monotonic() + 60
            r.raise_for_status()
            _param["name"] = name
            from src.services import key_health
            await key_health.accepted("fanart")
            got = parse(r.json())
            _remember(cache_key, got)
            return dict(got)
        return {}
    except Exception as e:   # noqa: BLE001 - no fanart: the slide keeps its colours
        # not kept: a wrong key or an outage must not outlast its fix
        logger.debug("[fanart] %s: %s", cache_key, e)
        return {}
    finally:
        if own:
            await client.aclose()
