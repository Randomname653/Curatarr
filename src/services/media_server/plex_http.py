"""The one place that knows how Curatarr talks to Plex over HTTP.

Two things lived in a dozen copies before: the X-Plex-* identification
headers (product, version and client id, each file with its own subset and a
frozen "1.0") and the paging loops over big listings (some read totalSize,
some stopped on a short page, some did not page at all and asked a server
with a 300k-item section for everything in one answer).

Plex's API documents paging as: send BOTH X-Plex-Container-Start and
X-Plex-Container-Size; the answer's MediaContainer carries offset, size and
an optional totalSize (the header X-Plex-Container-Total-Size repeats it); a
server may ignore the request and return everything, so a client must not
assume it was honoured (https://developer.plex.tv/pms/).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

PRODUCT = "Curatarr"
DEVICE_NAME = "Curatarr"
PAGE_SIZE = 500
# Hard stop so a server that keeps answering full pages (or an unreliable
# totalSize) can never loop forever. Far above any real library or history.
MAX_ITEMS = 2_000_000


def plex_headers(token: Optional[str] = None, *, client_id: Optional[str] = None,
                 accept: Optional[str] = "application/json",
                 extra: Optional[dict] = None) -> dict:
    """The identification set every Plex call sends: product, running version,
    client identifier and device name (plus the token and Accept when given).
    Read from the LIVE settings on each call, so a settings reload is seen."""
    from src.config import settings
    h = {
        "X-Plex-Product": PRODUCT,
        "X-Plex-Version": str(settings.VERSION),
        "X-Plex-Client-Identifier": client_id or settings.PLEX_CLIENT_ID,
        "X-Plex-Device-Name": DEVICE_NAME,
    }
    if accept:
        h["Accept"] = accept
    if token:
        h["X-Plex-Token"] = token
    if extra:
        h.update(extra)
    return h


def total_of(mc: dict, headers=None) -> Optional[int]:
    raw = (mc or {}).get("totalSize")
    if raw is None and headers is not None:
        raw = headers.get("X-Plex-Container-Total-Size")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


async def walk_pages(fetch: Callable[[int, int], Awaitable[tuple[list, Optional[int]]]],
                     *, page_size: int = PAGE_SIZE, max_items: int = MAX_ITEMS):
    """Async generator over the pages of one listing.

    ``fetch(start, size)`` returns ``(items, total_size_or_None)`` for one
    page. Stops when: a page is empty; the total is known and reached; with
    no total, a page comes back short; the server answered more than asked
    (it ignored paging and sent everything); or ``max_items`` is hit.
    Yields each page's item list."""
    start = 0
    while start < max_items:
        items, total = await fetch(start, page_size)
        if not items:
            return
        yield items
        start += len(items)
        if len(items) > page_size:
            return                      # paging ignored: that was the whole listing
        if total is not None:
            if start >= total:
                return
        elif len(items) < page_size:
            return


@dataclass
class Listing:
    status_code: int = 200
    items: list = field(default_factory=list)
    total: Optional[int] = None


async def page_listing(client: Any, url: str, *, headers: dict, params: Optional[dict] = None,
                       key: str = "Metadata", page_size: int = PAGE_SIZE,
                       max_items: int = MAX_ITEMS) -> Listing:
    """Fetch every item of a Plex listing (``MediaContainer[key]``), paged.

    Returns a ``Listing``. A non-200 answer ends the walk and is reported in
    ``status_code`` (with the items read so far) - callers treat anything but 200
    as a failed fetch exactly as they did with the single request."""
    out = Listing()

    async def fetch(start: int, size: int):
        r = await client.get(url, params=params, headers={
            **headers, "X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(size)})
        if r.status_code != 200:
            out.status_code = r.status_code
            return [], None
        mc = r.json().get("MediaContainer") or {}
        out.total = total_of(mc, r.headers)
        return mc.get(key) or [], out.total

    async for page in walk_pages(fetch, page_size=page_size, max_items=max_items):
        out.items.extend(page)
    return out


async def items_by_key(client: Any, plex_url: str, headers: dict, keys: list,
                       batch: int = 50) -> dict:
    """{ratingKey: metadata} of what Plex holds under each key today, asked
    ``batch`` keys per request (``/library/metadata/1,2,3``). A key Plex no
    longer has is absent; an answer other than 200 or 404 raises."""
    out: dict = {}
    for i in range(0, len(keys), batch):
        r = await client.get(f"{plex_url}/library/metadata/{','.join(keys[i:i + batch])}",
                             headers={**headers, "Accept": "application/json"})
        if r.status_code == 404:
            continue
        if r.status_code != 200:
            raise RuntimeError(f"Plex answered {r.status_code}")
        for m in (r.json().get("MediaContainer") or {}).get("Metadata") or []:
            if m.get("ratingKey"):
                out[str(m["ratingKey"])] = m
    return out
