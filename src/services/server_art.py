"""
Curatarr — pictures for the home page, with whatever the install has.

The home page's Tonight card lies on the title's backdrop. Every install
lacks something - no fanart.tv key, no TMDB key, no Sonarr or Radarr - so
the picture comes from the first source that has one, and the card has its
own look without any:

  1. the arr's fanart (Sonarr / Radarr already list it; no key, nothing
     asked outside: services/wrapup_sound._arr_index),
  2. the media server's own background and poster (Plex or Jellyfin, which
     every install has), served through a signed link - an <img> cannot
     send a sign-in header, and the server's token never reaches the page,
  3. nothing: the card keeps its colours (the frontend's fallback).

A signed link names the user, the kind (art / thumb), the item and an
expiry; it serves only an image the server answers for an item key of the
server's own shape.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

KINDS = ("art", "thumb")
LINK_TTL_S = 6 * 3600
MAX_BYTES = 8 * 1024 * 1024


def _secret() -> bytes:
    from src.config import settings
    key = settings.effective_jwt_secret
    if not key:
        raise RuntimeError("no signing key yet (setup not finished)")
    return hashlib.sha256(b"server-art:" + key.encode()).digest()


def sign(user_id: int, kind: str, key: str, exp: int) -> str:
    mac = hmac.new(_secret(), f"{int(user_id)}:{kind}:{key}:{int(exp)}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:24]).decode().rstrip("=")


def verify(user_id: int, kind: str, key: str, exp: int, sig: str, now: Optional[float] = None) -> bool:
    if kind not in KINDS or not key or int(exp) < (now or time.time()):
        return False
    try:
        return hmac.compare_digest(sign(user_id, kind, key, exp), str(sig or ""))
    except RuntimeError:
        return False


def link(user_id: int, kind: str, key: str, now: Optional[float] = None) -> str:
    exp = int((now or time.time()) + LINK_TTL_S)
    return f"/api/home/art/{kind}/{key}?u={int(user_id)}&exp={exp}&sig={sign(user_id, kind, key, exp)}"


def pictures(user_id: int, items: list, index: Optional[dict] = None) -> None:
    """Give each item ``art``: {"bg"?, "logo"?, "poster"?}. The arr's fanart
    first, else the media server's background; the poster from the media
    server. Items need "title", "category" and the server's "key". Blocking
    (reads the arr library cache)."""
    if index is None:
        try:
            from src.services.wrapup_sound import _arr_index
            index = _arr_index()
        except Exception as e:  # noqa: BLE001 - no arr pictures: the server's own
            logger.debug("[home-art] arr index unreadable: %s", e)
            index = {}
    for it in items:
        svc = "radarr" if it.get("category") == "movie" else "sonarr"
        arr = index.get((svc, str(it.get("title") or "").lower())) or {}
        art: dict = {}
        if arr.get("bg"):
            art["bg"] = arr["bg"]
        if arr.get("logo"):
            art["logo"] = arr["logo"]
        key = str(it.get("key") or "")
        if key and it.get("category") != "music":
            if "bg" not in art:
                art["bg"] = link(user_id, "art", key)
            art["poster"] = link(user_id, "thumb", key)
        if art:
            it["art"] = art


async def fetch(kind: str, key: str, adapter=None) -> Optional[tuple]:
    """(content type, bytes) of the server's picture, or None (no such
    picture, not an image, too large, the server away)."""
    if adapter is None:
        from src.services.media_server import get_adapter
        adapter = get_adapter()
    build = getattr(adapter, "image_request", None)
    target = build(kind, key) if build else None
    if not target:
        return None
    url, headers = target
    client = adapter._client()
    try:
        r = await client.get(url, headers=headers, follow_redirects=False)
        ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
        if r.status_code != 200 or not ctype.startswith("image/") or ctype == "image/svg+xml":
            return None
        body = r.content
        if not body or len(body) > MAX_BYTES:
            return None
        return ctype, body
    except Exception as e:  # noqa: BLE001 - no picture: the card keeps its colours
        logger.debug("[home-art] %s %s not fetched: %s", kind, key, e)
        return None
    finally:
        await client.aclose()
