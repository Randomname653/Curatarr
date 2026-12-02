"""
Curatarr — image proxy (Pass 97).

Why this exists
---------------
The frontend used to render external poster URLs directly into ``<img>``
tags — every recommendation/proposal/search view sent a request to
``image.tmdb.org``, ``e-cdns-images.dzcdn.net``, or one of the *arr
remoteUrl hosts with the user's IP + User-Agent + Referer. TMDB/Deezer
could see in real time *which* movie/show/artist you were looking at.

That broke the README's "nothing about your library leaves the machine"
promise — the *content* never left, but the access pattern did.

This proxy fixes it: the frontend calls ``/api/image/proxy?src=<url>``,
the server validates the host against a strict whitelist, fetches the
image once, caches it on disk under ``data/cache/images/``, and streams
it back. Upstream sees the server's IP one time per image (cached
forever after), not the user clicking around every few seconds.

Security
--------
- Host whitelist (exact match + suffix match for the dzcdn.net family).
  Rejects IP literals, file://, anything outside the list. THIS is the
  security boundary — not auth.
- Only ``http://`` and ``https://`` schemes accepted.
- Upstream Content-Type must be a raster image (jpeg/png/webp/gif/avif) —
  no HTML / JS / SVG smuggled through; responses carry ``CSP: sandbox``.
- 5 MB upper bound — posters are tens of KB; cap protects disk + memory.
- Redirects are NOT auto-followed (audit follow-up): a whitelisted host
  cannot 30x us into a non-whitelisted host. Manual loop with re-check.
- Cache key is SHA-256 of the canonical URL → 16-char hex prefix so cache
  files are stable across restarts and safe to enumerate on disk.

No auth gate
------------
The endpoint is intentionally open (Pass 97 follow-up). Browsers cannot
attach ``Authorization: Bearer …`` headers to ``<img src="…">`` requests
— that's a built-in restriction — so any auth gate on this endpoint
breaks every poster in the UI (which is what happened right after the
initial Pass 97 ship).

The whitelist + image-only content-type + 5 MB cap are the real boundary
here. The worst an attacker on the same LAN can do is request whitelisted
TMDB / Deezer / Last.fm / Fanart.tv images — content they could fetch
directly from those CDNs anyway. They gain no new capability through the
proxy. The disk cache can be made to grow, but each entry is bounded
and the LAN attacker could equally fill any other writable Curatarr path.

If the deployment is exposed to the public internet, the existing
non-private-endpoint warning (Pass 97 #5) flags that as a configuration
risk — same threat model applies here.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import threading
import time
from pathlib import Path
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Whitelist ────────────────────────────────────────────────────────────────
#
# Exact-host matches first, then suffix matches for CDN families that hand
# out unpredictable subdomains. Keep this list tight: every entry is a
# domain the user's IP is allowed to touch by clicking around the UI.

_ALLOWED_HOSTS_EXACT: frozenset[str] = frozenset({
    "image.tmdb.org",              # TMDB posters
    "api.deezer.com",              # Deezer ``/img/...`` paths
    "coverartarchive.org",         # MusicBrainz CAA
    "artworks.thetvdb.com",        # TVDB cover art (Sonarr remoteUrl)
    "assets.fanart.tv",            # Fanart.tv (Sonarr/Radarr remoteUrl)
    "s4.anilist.co",               # AniList character art (Wrap-Up story, services/wrapup_openings)
})

_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (
    ".dzcdn.net",                  # Deezer CDN (e-cdns-images.dzcdn.net, etc.)
)


async def _read_bounded(response, cap: int) -> Optional[bytes]:
    """Accumulate a streamed body up to ``cap`` bytes; None once exceeded
    (the header is not trusted — CDNs omit or misstate Content-Length)."""
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        buf += chunk
        if len(buf) > cap:
            return None
    return bytes(buf)


def _host_allowed(host: str) -> bool:
    if not host:
        return False
    host = host.lower()
    if host in _ALLOWED_HOSTS_EXACT:
        return True
    return any(host.endswith(suf) for suf in _ALLOWED_HOST_SUFFIXES)


# ── DNS rebinding guard ─────────────────────────────────────────────────────
# The whitelist checks the NAME. A name is only as trustworthy as the
# resolver that answers for it: a CDN host pointed at 192.168.x.x would make
# this proxy fetch from the LAN on a browser's behalf. So the address a name
# resolves to is checked before every upstream connection (initial and each
# redirect hop); verdicts are cached per host for a few minutes. What
# remains is the window between this lookup and httpx's own — theory on a
# home LAN, and nothing a cheaper check would close (2026-09-25).
_RESOLVE_TTL_S = 300.0
_resolved: dict[str, tuple[bool, float]] = {}


def _ip_is_public(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast
                or a.is_reserved or a.is_unspecified)


async def _host_resolves_public(host: str, resolver=None) -> bool:
    """True when every address ``host`` resolves to is public; False when it
    resolves to a private, loopback or link-local one, or not at all."""
    host = (host or "").lower()
    now = time.time()
    hit = _resolved.get(host)
    if hit and now - hit[1] < _RESOLVE_TTL_S:
        return hit[0]
    try:
        if resolver is not None:
            ips = set(resolver(host))
        else:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None)
            ips = {i[4][0] for i in infos}
    except Exception as e:  # noqa: BLE001 - NXDOMAIN, no resolver, timeout
        logger.debug("[image_proxy] resolve %s failed: %s", host, e)
        ips = set()
    ok = bool(ips) and all(_ip_is_public(ip) for ip in ips)
    if not ok:
        logger.info("[image_proxy] %s resolves to a non-public address — refused", host)
    _resolved[host] = (ok, now)
    return ok


# ── Disk cache ───────────────────────────────────────────────────────────────

from src.paths import DATA_DIR
from src.services.http_client import tls_context
_CACHE_DIR = DATA_DIR / "cache" / "images"
_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_MAX_BYTES = 5 * 1024 * 1024   # 5 MB per image — posters are 10-80 KB typically
_FETCH_TIMEOUT = 10             # seconds — upstream CDNs are fast
_writes_since_sweep = 0
_SWEEP_EVERY = 25               # writes between budget checks (a dir scan each)
# Cache writes run in worker threads, several at once when requests miss
# together: the counter is claimed under a lock (one sweep per _SWEEP_EVERY
# writes), and sweeps run one at a time so two never unlink the same files.
_sweep_count_lock = threading.Lock()
_sweep_running = threading.Lock()


def _enforce_cache_budget() -> None:
    """Keep the poster cache under IMAGE_CACHE_MAX_MB, oldest-modified first.

    The endpoint is unauthenticated by design, so without a budget any LAN
    client could grow the cache without bound by requesting whitelisted URLs
    with ever-new query strings. Checked every _SWEEP_EVERY writes.
    """
    global _writes_since_sweep
    with _sweep_count_lock:
        _writes_since_sweep += 1
        if _writes_since_sweep < _SWEEP_EVERY:
            return
        _writes_since_sweep = 0
    with _sweep_running:
        _sweep_cache()


def _sweep_cache() -> None:
    """One budget sweep (the oldest files go first)."""
    try:
        from src.config import settings
        budget = int(getattr(settings, "IMAGE_CACHE_MAX_MB", 1024)) * 1024 * 1024
        files = [(p.stat().st_mtime, p.stat().st_size, p)
                 for p in _CACHE_DIR.iterdir() if p.is_file()]
        total = sum(sz for _, sz, _ in files)
        if total <= budget:
            return
        target = int(budget * 0.75)
        for _, sz, p in sorted(files):
            p.unlink(missing_ok=True)
            total -= sz
            if total <= target:
                break
        logger.info("[image_proxy] cache over budget - evicted down to %d MB", total // (1024 * 1024))
    except Exception as e:  # noqa: BLE001 - reported; the next request sweeps again
        # The sweep is the disk-budget defence of an unauthenticated endpoint.
        logger.warning("[image_proxy] budget sweep failed: %s", e)


def _store_and_sweep(path: Path, body: bytes) -> None:
    """Write one cache file and run the budget check: a file write plus, every
    _SWEEP_EVERY writes, a stat of every file in a dir of up to 1 GB. Worker
    thread."""
    path.write_bytes(body)
    _enforce_cache_budget()


def _cache_path(url: str, content_type: Optional[str] = None) -> Path:
    """SHA-256(url)[:16] + extension. Stable across restarts."""
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    ext = _ext_for_ct(content_type) if content_type else ""
    return _CACHE_DIR / f"{h}{ext}"


# Raster types only. "image/*" also admitted image/svg+xml - a document, not
# a picture, rendered in THIS origin when opened directly; coverartarchive.org
# serves user uploads (2026-10-10 audit).
_RASTER_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg":  ".jpg",
    "image/png":  ".png",
    "image/webp": ".webp",
    "image/gif":  ".gif",
    "image/avif": ".avif",
}

# On every proxied body, on top of the app-wide CSP: should anything still be
# opened as a document, it runs in an opaque origin with no scripts.
_IMG_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable",
                "Content-Security-Policy": "sandbox"}

# Deezer's terms (27 October 2026) bar any local copy of its content, images
# included: its pictures pass through, never written to disk, and the browser
# is told not to keep them either (the owner's call, 2026-12-02). Every other
# host keeps the long life (a TMDB poster does not change).
_PASS_THROUGH_SUFFIXES = ("api.deezer.com", ".dzcdn.net")
_PASS_THROUGH_HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": "sandbox"}


def _headers_for(host) -> dict:
    return _PASS_THROUGH_HEADERS if _pass_through(host or "") else _IMG_HEADERS


def _pass_through(host: str) -> bool:
    host = (host or "").lower()
    return any(host == suf.lstrip(".") or host.endswith(suf) for suf in _PASS_THROUGH_SUFFIXES)


def _ext_for_ct(ct: str) -> str:
    ct = (ct or "").split(";", 1)[0].strip().lower()
    return _RASTER_EXT.get(ct, "")


def _find_existing(url: str) -> Optional[Path]:
    """Look for a cached file with any of the supported extensions. A
    pass-through host (Deezer) never has one: a file left from before is
    deleted and counts as a miss."""
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    try:
        through = _pass_through(httpx.URL(url).host or "")
    except Exception:  # noqa: BLE001 - an unparsable URL: no exception for it
        through = False
    for ext in (".jpg", ".png", ".webp", ".gif", ".avif", ""):
        p = _CACHE_DIR / f"{h}{ext}"
        if p.is_file():
            if through:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
                return None
            return p
    return None


_CT_FOR_EXT = {
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png":  "image/png",
    ".webp": "image/webp",
    ".gif":  "image/gif",
    ".avif": "image/avif",
}


# In-process lock so two simultaneous clicks on the same image don't both
# do the upstream fetch (one wins, the other waits and reads from cache).
_inflight: dict[str, asyncio.Lock] = {}


@router.get("/proxy")
async def proxy_image(
    src: str = Query(..., min_length=8, max_length=2048),
):
    """Proxy + cache an external image. ``src`` MUST be on the whitelist.

    No auth gate — see module docstring for the rationale (browsers can't
    attach Authorization headers to <img> tags, so auth would break every
    poster in the UI; the whitelist + content-type + size cap are the
    real security boundary here).
    """

    # 1. Parse + scheme + host check
    try:
        parsed = httpx.URL(src)
    except Exception:
        raise HTTPException(400, "Invalid URL")

    if parsed.scheme not in ("http", "https"):
        raise HTTPException(400, "Only http(s) schemes accepted")
    if not _host_allowed(parsed.host or ""):
        # Logging level kept low — this is the expected outcome for any
        # client that tries to feed us an arbitrary URL.
        logger.debug("[image_proxy] reject non-whitelisted host: %s", parsed.host)
        raise HTTPException(403, f"Host not on image-proxy whitelist: {parsed.host}")

    # The cache and in-flight keys come from the parsed URL too, so two
    # spellings of one URL share one cache file. Not a security fix: the
    # fetch below always used str(parsed), the object the host check read
    # (Jules "Sentinel" PRs #141-#145 took the raw-string key for an SSRF
    # parser differential, 2026-10-06..09).
    src = str(parsed)

    # 2. Disk cache hit?
    cached = _find_existing(src)
    if cached:
        ct = _CT_FOR_EXT.get(cached.suffix, "application/octet-stream")
        return FileResponse(cached, media_type=ct, headers=_headers_for(parsed.host))

    # 3. Single-flight: if another coroutine is already fetching this URL,
    #    wait on its lock and then serve from cache.
    lock = _inflight.setdefault(src, asyncio.Lock())
    async with lock:
        # Recheck after acquiring — the in-flight fetch may have completed
        # while we were waiting.
        cached = _find_existing(src)
        if cached:
            ct = _CT_FOR_EXT.get(cached.suffix, "application/octet-stream")
            return FileResponse(cached, media_type=ct, headers=_headers_for(parsed.host))

        # 4. Fetch upstream — disable auto-redirect so the whitelist is
        #    enforced on every hop. With ``follow_redirects=True`` a
        #    whitelisted host could 30x us at a non-whitelisted host and
        #    httpx would silently make the second connection (audit
        #    follow-up). Manual loop: max 3 hops, re-validate the host
        #    on each. ``image.tmdb.org`` serves direct 200s in practice;
        #    Deezer's CDN occasionally 301s within the dzcdn.net family
        #    which is fine because the suffix-whitelist still matches.
        if not await _host_resolves_public(parsed.host or ""):
            _inflight.pop(src, None)
            raise HTTPException(403, f"Host resolves to a non-public address: {parsed.host}")
        try:
            async with httpx.AsyncClient(verify=tls_context(), timeout=_FETCH_TIMEOUT, follow_redirects=False) as client:
                next_url = str(parsed)
                r = None
                for hop in range(4):   # initial + up to 3 redirects
                    # Streamed: the cap is enforced WHILE reading. Before, the
                    # whole body was buffered first and only then measured —
                    # backwards for an endpoint anyone on the LAN can call.
                    r = await client.send(client.build_request("GET", next_url), stream=True)
                    if not r.is_redirect:
                        break
                    loc = r.headers.get("location")
                    await r.aclose()
                    if not loc:
                        break
                    # Resolve relative redirects against the current URL.
                    target = httpx.URL(next_url).join(loc)
                    target_host = (target.host or "").lower()
                    if not _host_allowed(target_host):
                        logger.info(
                            "[image_proxy] reject redirect %s -> %s (not whitelisted)",
                            httpx.URL(next_url).host, target_host,
                        )
                        _inflight.pop(src, None)
                        raise HTTPException(
                            403, f"Redirect target not whitelisted: {target_host}",
                        )
                    if not await _host_resolves_public(target_host):
                        _inflight.pop(src, None)
                        raise HTTPException(
                            403, f"Redirect target resolves to a non-public address: {target_host}",
                        )
                    next_url = str(target)
                else:
                    # Hit the redirect ceiling without ever landing on a 200.
                    _inflight.pop(src, None)
                    raise HTTPException(502, "Too many redirects")

                try:
                    if r.status_code != 200:
                        _inflight.pop(src, None)
                        raise HTTPException(502, f"Upstream returned HTTP {r.status_code}")

                    ct = (r.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    if ct not in _RASTER_EXT:
                        _inflight.pop(src, None)
                        raise HTTPException(415, f"Upstream content-type is not a raster image: {ct!r}")

                    if int(r.headers.get("content-length") or 0) > _MAX_BYTES:
                        _inflight.pop(src, None)
                        raise HTTPException(413, "Upstream image too large")
                    body = await _read_bounded(r, _MAX_BYTES)
                    if body is None:
                        _inflight.pop(src, None)
                        raise HTTPException(413, "Upstream image too large")
                finally:
                    await r.aclose()
        except HTTPException:
            raise
        except Exception as e:
            logger.info("[image_proxy] upstream fetch failed for %s: %s", parsed.host, e)
            _inflight.pop(src, None)
            raise HTTPException(502, "Upstream image fetch failed")

        # 5. Write cache - except for a pass-through host, served from memory
        if _pass_through(parsed.host or ""):
            _inflight.pop(src, None)
            return Response(content=body, media_type=ct, headers=_PASS_THROUGH_HEADERS)
        path = _cache_path(src, ct)
        try:
            await asyncio.to_thread(_store_and_sweep, path, body)
        except Exception as e:
            # Cache write failed — still serve the body in-memory so the
            # user sees the image. Subsequent requests will retry the
            # upstream until the cache write succeeds.
            logger.warning("[image_proxy] cache write failed for %s: %s", path.name, e)
            _inflight.pop(src, None)
            return Response(content=body, media_type=ct,
                            headers={"Cache-Control": "no-store",
                                     "Content-Security-Policy": "sandbox"})

    _inflight.pop(src, None)
    return FileResponse(path, media_type=ct, headers=_headers_for(parsed.host))
