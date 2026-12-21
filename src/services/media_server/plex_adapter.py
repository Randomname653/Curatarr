"""Plex behind the media-server seam (docs/JELLYFIN_DESIGN.md §6.3).

Phase 1 is the READ path: server identity, libraries, items with every
identity a rebind needs (external ids, file path + size, parent keys and
numbers), users. Today's Plex modules (plex_sync, plex_playlists,
plex_collections) keep running unchanged; callers move onto this adapter
step by step, and the history and write methods arrive with phases 3 and 4.

Every read raises on a transport or HTTP failure. ``plex_sync`` swallows a
failed page and returns what it had; an adapter must not, because callers
of ``items()`` will prune on what is missing (design §6.2).
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime
from typing import AsyncIterator, Optional, Sequence

import httpx
from src.services.clock import utc_from_timestamp
from src.services.media_server.plex_http import plex_headers, walk_pages
from src.services.media_server.plex_http import total_of

from src.services.http_client import tls_context
from src.services.media_server.base import (
    Capabilities, ExternalIds, FileRef, ItemKind, Library, MediaItem, ServerInfo,
    ServerUser, is_plex_key,
)

logger = logging.getLogger(__name__)

_TIMEOUT = 30.0
# Collection listings and creates: over 20 s on a server that holds
# hundreds of collections, and a show collection's create starts metadata work.
_SLOW = 90.0
_PAGE = 400

# Plex's own type numbers and names → ours. "show" is a series.
_TYPE_NUM = {"movie": 1, "series": 2, "season": 3, "episode": 4,
             "artist": 8, "album": 9, "track": 10}
_KIND_OF_TYPE = {"movie": "movie", "show": "series", "season": "season",
                 "episode": "episode", "artist": "artist", "album": "album",
                 "track": "track"}
_LIBRARY_KIND = {"movie": "movie", "show": "show", "artist": "music"}
# What items() walks per library kind when the caller names no kinds.
_DEFAULT_KINDS = {"movie": ("movie",), "show": ("series", "season", "episode"),
                  "music": ("artist", "album", "track")}

_CAPABILITIES = Capabilities(
    per_play_history=True, now_playing=False, star_ratings=True,
    native_watchlist=True, music_moods=True, per_user_tokens=True,
)


class PlexError(RuntimeError):
    """Plex did not answer, or answered with an error."""


async def account_thumb(user_token: str, *, transport=None) -> Optional[str]:
    """The picture URL plex.tv names for the account behind a user's OWN
    sign-in token (services/user_avatar fetches it), or None when plex.tv
    refuses the token. Not the server token: plex.tv answers that one 401
    while the server itself accepts it."""
    async with httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT, transport=transport) as c:
        try:
            r = await c.get("https://plex.tv/api/v2/user", headers=plex_headers(user_token))
        except httpx.HTTPError as e:
            raise PlexError(f"plex.tv /api/v2/user: {type(e).__name__}") from e
    if r.status_code != 200:
        logger.info("[plex] plex.tv /api/v2/user: HTTP %s", r.status_code)
        return None
    return str(r.json().get("thumb") or "") or None


def _ts(value) -> Optional[datetime]:
    try:
        return utc_from_timestamp(int(value)) if value else None
    except (TypeError, ValueError, OverflowError):
        return None


def _int(value) -> Optional[int]:
    try:
        return int(value) if value is not None and str(value).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _external_ids(kind: str, item: dict) -> ExternalIds:
    """Every id in a Plex item's Guid[] (``includeGuids=1``). On an episode
    the tvdb guid is the EPISODE's id; on music items mbid:// is filed per
    level as Plex's music agent writes it (artist, release group, recording)."""
    ids: dict = {}
    for g in item.get("Guid") or []:
        scheme, _, value = str(g.get("id") or "").partition("://")
        value = value.split("?")[0].strip()
        if not value:
            continue
        if scheme == "tmdb" and value.isdigit():
            ids["tmdb_id"] = int(value)
        elif scheme == "tvdb" and value.isdigit():
            ids["tvdb_episode_id" if kind == "episode" else "tvdb_id"] = int(value)
        elif scheme == "imdb":
            ids["imdb_id"] = value
        elif scheme == "mbid":
            field = {"artist": "mb_artist_id", "album": "mb_release_group_id",
                     "track": "mb_recording_id"}.get(kind)
            if field:
                ids[field] = value
    return ExternalIds(**ids)


def to_media_item(item: dict, library_key: Optional[str] = None) -> Optional[MediaItem]:
    """One Plex metadata dict as a MediaItem; None for types we do not model
    (clips, photos, collections)."""
    kind = _KIND_OF_TYPE.get(item.get("type") or "")
    key = str(item.get("ratingKey") or "")
    if not kind or not key:
        return None
    files = tuple(
        FileRef(path=str(p["file"]), size_bytes=_int(p.get("size")))
        for m in item.get("Media") or [] for p in m.get("Part") or [] if p.get("file"))
    season = episode = disc = track = None
    if kind == "season":
        season = _int(item.get("index"))
    elif kind == "episode":
        season, episode = _int(item.get("parentIndex")), _int(item.get("index"))
    elif kind == "track":
        disc, track = _int(item.get("parentIndex")), _int(item.get("index"))
    lib = item.get("librarySectionID") or library_key
    return MediaItem(
        key=key, kind=kind, title=str(item.get("title") or ""),
        library_key=str(lib) if lib is not None else None,
        year=_int(item.get("year")),
        parent_key=str(item["parentRatingKey"]) if item.get("parentRatingKey") else None,
        grandparent_key=str(item["grandparentRatingKey"]) if item.get("grandparentRatingKey") else None,
        parent_title=item.get("parentTitle"), grandparent_title=item.get("grandparentTitle"),
        season_number=season, episode_number=episode, disc_number=disc, track_number=track,
        external_ids=_external_ids(kind, item), files=files,
        genres=tuple(str(g.get("tag")) for g in item.get("Genre") or [] if g.get("tag")),
        added_at=_ts(item.get("addedAt")), duration_ms=_int(item.get("duration")),
    )


class PlexAdapter:
    kind = "plex"

    def __init__(self, base_url: str, token: str, *,
                 transport: Optional[httpx.AsyncBaseTransport] = None):
        self._base = str(base_url).rstrip("/")
        self._token = token
        self._transport = transport          # tests pass an httpx.MockTransport
        self._server_id: Optional[str] = None

    # ── plumbing ────────────────────────────────────────────────────────────
    def _client(self, timeout: float = _TIMEOUT) -> httpx.AsyncClient:
        return httpx.AsyncClient(verify=tls_context(), timeout=timeout, transport=self._transport)

    def _headers(self, extra: Optional[dict] = None) -> dict:
        return plex_headers(self._token, extra=extra)

    async def _get(self, client: httpx.AsyncClient, path: str, *, params: Optional[dict] = None,
                   headers: Optional[dict] = None, allow_404: bool = False) -> Optional[dict]:
        try:
            r = await client.get(f"{self._base}{path}", params=params, headers=self._headers(headers))
        except httpx.HTTPError as e:
            raise PlexError(f"Plex {path}: {type(e).__name__}") from e
        from src.services import key_health
        await key_health.server_token("plex", self._token, r.status_code)
        if allow_404 and r.status_code == 404:
            return None
        if r.status_code != 200:
            raise PlexError(f"Plex {path}: HTTP {r.status_code}")
        return r.json().get("MediaContainer") or {}

    # ── facts ───────────────────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        return _CAPABILITIES

    def is_server_key(self, value) -> bool:
        return is_plex_key(value)

    def deep_link(self, key: str) -> Optional[str]:
        """The item in Plex Web. Needs the machine id from ``ping()``; without
        it, the server's web root (the same fallback the proposals use)."""
        if not is_plex_key(key):
            return None
        if not self._server_id:
            return f"{self._base}/web/index.html"
        return (f"{self._base}/web/index.html#!/server/{self._server_id}"
                f"/details?key=%2Flibrary%2Fmetadata%2F{key}")

    async def ping(self) -> ServerInfo:
        async with self._client() as c:
            mc = await self._get(c, "/")
        self._server_id = str(mc.get("machineIdentifier") or "") or None
        return ServerInfo(kind="plex", name=str(mc.get("friendlyName") or ""),
                          version=str(mc.get("version") or ""), server_id=self._server_id or "")

    # ── library ─────────────────────────────────────────────────────────────
    async def libraries(self) -> list[Library]:
        async with self._client() as c:
            mc = await self._get(c, "/library/sections")
        out = []
        for d in mc.get("Directory") or []:
            kind = _LIBRARY_KIND.get(d.get("type") or "")
            if not kind or d.get("key") is None:
                continue
            out.append(Library(key=str(d["key"]), title=str(d.get("title") or ""), kind=kind,
                               roots=tuple(str(loc["path"]) for loc in d.get("Location") or []
                                           if loc.get("path"))))
        return out

    async def items(self, library: Library, *, kinds: Sequence[ItemKind] = (),
                    since: Optional[datetime] = None) -> AsyncIterator[MediaItem]:
        """Every item of ``kinds`` in ``library``, paged. ``since`` filters on
        the added date here, after the fetch: Plex's own addedAt filter is not
        pinned by a fixture yet."""
        for kind in kinds or _DEFAULT_KINDS.get(library.kind, ()):
            type_num = _TYPE_NUM.get(kind)
            if type_num is None:
                continue
            async def fetch(start: int, size: int, _t=type_num):
                mc = await self._get(
                    c, f"/library/sections/{library.key}/all",
                    params={"type": _t, "includeGuids": 1},
                    headers={"X-Plex-Container-Start": str(start),
                             "X-Plex-Container-Size": str(size)})
                return mc.get("Metadata") or [], total_of(mc)

            async with self._client() as c:
                async for page in walk_pages(fetch, page_size=_PAGE):
                    for raw in page:
                        it = to_media_item(raw, library.key)
                        if it is None or (since and it.added_at and it.added_at < since):
                            continue
                        yield it

    async def item(self, key: str) -> Optional[MediaItem]:
        if not is_plex_key(key):
            return None
        async with self._client() as c:
            mc = await self._get(c, f"/library/metadata/{key}", params={"includeGuids": 1},
                                 allow_404=True)
        if mc is None:
            return None
        meta = mc.get("Metadata") or []
        return to_media_item(meta[0]) if meta else None

    async def children(self, key: str) -> list[MediaItem]:
        if not is_plex_key(key):
            return []
        async with self._client() as c:
            mc = await self._get(c, f"/library/metadata/{key}/children",
                                 params={"includeGuids": 1}, allow_404=True)
        if mc is None:
            return []
        return [it for it in (to_media_item(m) for m in mc.get("Metadata") or []) if it]

    async def key_exists(self, key: str) -> bool:
        """Only a 404 means gone; any other failure raises (the rule
        plex_playlists.key_exists learned the hard way)."""
        if not is_plex_key(key):
            return False
        async with self._client() as c:
            mc = await self._get(c, f"/library/metadata/{key}", allow_404=True)
        return mc is not None

    # ── people ──────────────────────────────────────────────────────────────
    async def users(self) -> list[ServerUser]:
        """The server's local accounts. accountID 1 is always the owner
        (plex_sync relies on the same rule); 0 is Plex's nameless system
        entry."""
        async with self._client() as c:
            mc = await self._get(c, "/accounts")
        out = []
        for a in mc.get("Account") or []:
            aid, name = str(a.get("id") or ""), str(a.get("name") or "").strip()
            if not aid or aid == "0" or not name:
                continue
            out.append(ServerUser(key=aid, name=name, is_admin=(aid == "1")))
        return out

    async def account_users(self) -> list[ServerUser]:
        """The plex.tv accounts with access to this server - owner, Plex Home
        users, friends - keyed by their plex.tv id, which is what a Plex
        sign-in stores (routers/auth.py). The server's own /accounts lists
        local ids instead (the owner is "1")."""
        import re
        async with httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT, transport=self._transport) as c:
            try:
                me = await c.get("https://plex.tv/api/v2/user", headers=self._headers())
                friends = await c.get("https://plex.tv/api/users",
                                      headers={**self._headers(), "Accept": "application/xml"})
            except httpx.HTTPError as e:
                raise PlexError(f"plex.tv: {type(e).__name__}") from e
        if me.status_code != 200:
            raise PlexError(f"plex.tv /api/v2/user: HTTP {me.status_code}")
        owner = me.json()
        out = [ServerUser(key=str(owner.get("id")), name=str(owner.get("username") or owner.get("title") or ""),
                          is_admin=True, email=owner.get("email"))]
        if friends.status_code == 200:
            for tag in re.findall(r"<User\b[^>]*>", friends.text):
                # XML attributes: "&amp;" in a name is "&"
                attrs = {k: html.unescape(v) for k, v in re.findall(r'(\w+)="([^"]*)"', tag)}
                if attrs.get("id"):
                    out.append(ServerUser(key=attrs["id"], name=attrs.get("username") or attrs.get("title") or "",
                                          email=attrs.get("email") or None))
        return out

    # ── phases 3 and 4 ──────────────────────────────────────────────────────
    async def user_states(self, user, *, since=None):
        raise NotImplementedError("Plex user states move behind the seam in phase 3")

    async def live_sessions(self) -> list:
        """What plays on the server now (/status/sessions, the server token):
        services/plex_sessions notices an ended play with it. Curatarr shows
        no "now playing" for Plex, so capabilities.now_playing stays False."""
        from src.services.media_server.base import LiveSession
        async with self._client() as c:
            mc = await self._get(c, "/status/sessions")
        out = []
        for m in mc.get("Metadata") or []:
            sk, ik = str(m.get("sessionKey") or ""), str(m.get("ratingKey") or "")
            if not (sk and ik):
                continue
            user, player = m.get("User") or {}, m.get("Player") or {}
            out.append(LiveSession(
                session_key=sk, user_key=str(user.get("id") or ""), item_key=ik,
                position_ms=int(m.get("viewOffset") or 0), duration_ms=int(m.get("duration") or 0) or None,
                paused=player.get("state") == "paused",
                device=player.get("title") or None, client=player.get("product") or None))
        return out

    async def plays(self, user, *, since=None):
        raise NotImplementedError("Plex plays move behind the seam in phase 3")

    async def upsert_playlist(self, user, title, keys):
        raise NotImplementedError("Plex writes move behind the seam in phase 4")

    async def upsert_collection(self, library, title, keys):
        return await self.write_collection(library, title, keys)

    # ── collections (the designer's shelves; section-wide, every account) ──
    async def _send(self, client: httpx.AsyncClient, method: str, path: str, *,
                    params: Optional[dict] = None, ok=(200,)) -> Optional[dict]:
        try:
            r = await client.request(method, f"{self._base}{path}", params=params, headers=self._headers())
        except httpx.HTTPError as e:
            raise PlexError(f"Plex {path}: {type(e).__name__}") from e
        if r.status_code not in ok:
            raise PlexError(f"Plex {path}: HTTP {r.status_code}")
        return (r.json().get("MediaContainer") or {}) if r.content else None

    async def _machine_id(self) -> str:
        if not self._server_id:
            await self.ping()
        if not self._server_id:
            raise PlexError("Plex machineIdentifier unavailable")
        return self._server_id

    def _uri(self, mid: str, keys: Sequence[str]) -> str:
        return f"server://{mid}/com.plexapp.plugins.library/library/metadata/{','.join(keys)}"

    async def collections(self, prefix: str = "", *, library_key: str) -> list[dict]:
        """The collections of one library whose title starts with ``prefix``:
        ``{"key", "title", "summary"}``, oldest first (the order Curatarr's
        shelves were made in, so each keeps its slot)."""
        async with self._client(_SLOW) as c:
            mc = await self._get(c, f"/library/sections/{library_key}/collections")
        out = [{"key": str(m["ratingKey"]), "title": str(m.get("title") or ""),
                "summary": str(m.get("summary") or "")}
               for m in mc.get("Metadata") or [] if m.get("ratingKey")
               and str(m.get("title") or "").startswith(prefix)]
        return sorted(out, key=lambda x: int(x["key"]) if x["key"].isdigit() else 0)

    async def write_collection(self, library: Library, title: str, keys: Sequence[str], *,
                               summary: str = "", reuse_key: Optional[str] = None,
                               sort_title: Optional[str] = None) -> str:
        """The collection ``title`` in ``library`` holding exactly ``keys``.
        With ``reuse_key`` that collection object is renamed and edited in
        place, so its place and visibility on the home screens stay; else a
        new one is made. Series keys stay series in a collection (no episode
        explosion, unlike a playlist)."""
        keys = [k for k in keys if is_plex_key(k)]
        if not keys:
            raise PlexError(f"collection {title!r}: no Plex keys")
        mid = await self._machine_id()
        ptype = _TYPE_NUM["series" if library.kind == "show" else "movie" if library.kind == "movie" else "artist"]
        async with self._client(_SLOW) as c:
            if reuse_key:
                key = reuse_key
                kids = await self._get(c, f"/library/collections/{key}/children")
                have = [str(m["ratingKey"]) for m in kids.get("Metadata") or [] if m.get("ratingKey")]
                want = set(keys)
                for k in [k for k in have if k not in want]:
                    await self._send(c, "DELETE", f"/library/collections/{key}/items/{k}")
                add = [k for k in keys if k not in set(have)]
                if add:
                    await self._send(c, "PUT", f"/library/collections/{key}/items",
                                     params={"uri": self._uri(mid, add)})
            else:
                mc = await self._send(c, "POST", "/library/collections", params={
                    "type": str(ptype), "smart": "0", "title": title,
                    "sectionId": str(library.key), "uri": self._uri(mid, keys)})
                meta = ((mc or {}).get("Metadata") or [{}])[0]
                key = str(meta.get("ratingKey") or "")
                if not key:
                    raise PlexError(f"collection {title!r}: Plex returned no key")
            # Title and summary through the library's edit endpoint (type 18 =
            # collection); locked, so a metadata refresh does not undo them.
            edit = {"type": "18", "id": key, "title.value": title, "title.locked": "1",
                    "summary.value": summary or "", "summary.locked": "1"}
            if sort_title:
                edit.update({"titleSort.value": sort_title, "titleSort.locked": "1"})
            await self._send(c, "PUT", f"/library/sections/{library.key}/all", params=edit)
        return key

    async def upload_poster(self, key: str, jpeg: bytes) -> None:
        """An item's own poster (a collection or playlist); it becomes the selected one."""
        if not is_plex_key(key):
            raise PlexError(f"not a Plex key: {key!r}")
        headers = {**self._headers(), "Content-Type": "image/jpeg"}
        async with self._client(_SLOW) as c:
            try:
                r = await c.post(f"{self._base}/library/metadata/{key}/posters",
                                 headers=headers, content=jpeg)
            except httpx.HTTPError as e:
                raise PlexError(f"Plex poster upload: {type(e).__name__}") from e
        if r.status_code not in (200, 201, 204):
            raise PlexError(f"Plex poster upload: HTTP {r.status_code}")

    async def remove_collection(self, key: str) -> None:
        """Deletes the collection object only; its titles stay."""
        if is_plex_key(key):
            async with self._client() as c:
                await self._send(c, "DELETE", f"/library/collections/{key}")

    async def show_collection(self, library_key: str, key: str, *, own_home: bool,
                              shared_home: bool, recommended: bool) -> None:
        """Where Plex shows a collection as a row (Manage Recommendations):
        the owner's home, every other account's home (friends and Plex Home
        members alike; Plex has no per-account choice), and the library's
        Recommended tab."""
        flags = {"promotedToOwnHome": "1" if own_home else "0",
                 "promotedToSharedHome": "1" if shared_home else "0",
                 "promotedToRecommended": "1" if recommended else "0"}
        ident = f"custom.collection.{library_key}.{key}"
        async with self._client() as c:
            hubs = (await self._get(c, f"/hubs/sections/{library_key}/manage")).get("Hub") or []
            if any(h.get("identifier") == ident for h in hubs):
                await self._send(c, "PUT", f"/hubs/sections/{library_key}/manage/{ident}", params=flags)
            else:
                await self._send(c, "POST", f"/hubs/sections/{library_key}/manage",
                                 params={"metadataItemId": key, **flags})

    async def mark_played(self, user, key):
        raise NotImplementedError("Plex writes move behind the seam in phase 4")

    async def delete_item(self, key):
        raise NotImplementedError("Plex deletes move behind the seam in phase 4")

    # ── audio for the Wrap-Up's soundtrack (services/wrapup_sound) ──────────
    # Only paths of the shapes Plex hands out for a track's file and a show's
    # theme are ever streamed; a caller never names one.
    _AUDIO_PART = re.compile(r"/library/parts/\d+/\d+/file\.[A-Za-z0-9]{1,6}")
    _AUDIO_THEME = re.compile(r"/library/metadata/\d+/theme/\d+")

    async def audio_track(self, client: httpx.AsyncClient, key: str) -> Optional[dict]:
        """{"path", "duration_s", "levels"} of a track: its file and the
        loudness curve Plexamp draws (/library/streams/{id}/levels, empty
        when the server never analysed it). None without a file."""
        body = await self._get(client, f"/library/metadata/{int(key)}", allow_404=True)
        md = ((body or {}).get("Metadata") or [None])[0]
        if not md:
            return None
        part = (((md.get("Media") or [{}])[0]).get("Part") or [{}])[0]
        path = part.get("key") or ""
        if not self._AUDIO_PART.fullmatch(path):
            return None
        levels: list = []
        stream = next((x for x in part.get("Stream") or [] if x.get("streamType") == 2), None)
        if stream and stream.get("id"):
            try:
                lv = await self._get(client, f"/library/streams/{int(stream['id'])}/levels",
                                     params={"subsample": 128}, allow_404=True)
                levels = [float(x.get("v", 0)) for x in (lv or {}).get("Level") or []]
            except PlexError as e:
                logger.debug("[plex] no loudness curve for %s: %s", key, e)
        return {"path": path, "duration_s": (md.get("duration") or part.get("duration") or 0) / 1000,
                "levels": levels}

    _ALIVE_BATCH = 50

    async def items_alive(self, client: httpx.AsyncClient, keys: list) -> set:
        """Which of these item ids the server still has. Several ids go in
        one request: the server answers with the ones it has and leaves the
        others out, and a request of only dead ids is a 404, not an empty
        list."""
        alive: set = set()
        keys = [str(int(k)) for k in keys if str(k).isdigit()]
        for i in range(0, len(keys), self._ALIVE_BATCH):
            body = await self._get(client, f"/library/metadata/{','.join(keys[i:i + self._ALIVE_BATCH])}",
                                   allow_404=True)
            alive |= {str(m.get("ratingKey")) for m in (body or {}).get("Metadata") or []}
        return alive

    @staticmethod
    def _sound_of(md: dict) -> Optional[dict]:
        """{"loudness", "lra", "peak", "year"} of a track's metadata as the
        server analysed it (the values come as strings), or None when the
        answer carries no audio stream at all."""
        def num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None
        part = (((md.get("Media") or [{}])[0]).get("Part") or [{}])[0]
        stream = next((x for x in part.get("Stream") or [] if x.get("streamType") == 2), None)
        if stream is None:
            return None
        year = md.get("parentYear") or md.get("year")
        return {"loudness": num(stream.get("loudness")), "lra": num(stream.get("lra")),
                "peak": num(stream.get("peak")), "year": int(year) if str(year or "").isdigit() else None}

    async def tracks_sound(self, client: httpx.AsyncClient, keys: list) -> dict:
        """{id: _sound_of} for the tracks the server still has (services/
        wrapup_sonic). Several ids in one request; an entry that came
        without its streams is asked again on its own."""
        out: dict = {}
        keys = [str(int(k)) for k in keys if str(k).isdigit()]
        for i in range(0, len(keys), self._ALIVE_BATCH):
            body = await self._get(client, f"/library/metadata/{','.join(keys[i:i + self._ALIVE_BATCH])}",
                                   allow_404=True)
            for md in (body or {}).get("Metadata") or []:
                key, sound = str(md.get("ratingKey")), self._sound_of(md)
                if sound is None:
                    one = await self._get(client, f"/library/metadata/{int(key)}", allow_404=True)
                    sound = self._sound_of(((one or {}).get("Metadata") or [{}])[0]) or {}
                out[key] = sound
        return out

    async def audio_theme(self, client: httpx.AsyncClient, episode_key: str) -> Optional[dict]:
        """{"path"} of the theme song of an episode's show, or None."""
        body = await self._get(client, f"/library/metadata/{int(episode_key)}", allow_404=True)
        md = ((body or {}).get("Metadata") or [None])[0] or {}
        path = md.get("grandparentTheme") or md.get("theme") or ""
        if not path and md.get("grandparentRatingKey"):
            show = await self._get(client, f"/library/metadata/{int(md['grandparentRatingKey'])}", allow_404=True)
            path = (((show or {}).get("Metadata") or [{}])[0] or {}).get("theme") or ""
        return {"path": path} if self._AUDIO_THEME.fullmatch(path) else None

    # Plex Pass cinema trailers come through the server from its trailer
    # service; a local trailer is a part file like any other.
    _TRAILER = re.compile(r"/services/iva/assets/[0-9]+/video[.]mp4[?]fmt=[0-9]+&bitrate=[0-9]+")

    # The server answers a cinema trailer with a redirect to the trailer
    # service, which redirects to its CDN (Plex ->
    # video.internetvideoarchive.net -> *.cloudfront.net, a signed URL):
    # followed over HTTPS to those two only, and without the token.
    _TRAILER_CDN = re.compile(r"https://([a-z0-9-]+[.])+(internetvideoarchive[.]net|cloudfront[.]net)/[^ ]*")

    def trailer_location(self, location: str) -> Optional[str]:
        """The redirect target of a trailer when it is the trailer service's
        HTTPS CDN, else None."""
        return location if self._TRAILER_CDN.fullmatch(location or "") else None

    async def video_trailer(self, client: httpx.AsyncClient, key: str) -> Optional[dict]:
        """{"path", "duration_s"} of a film's first trailer (Plex extras), or None."""
        body = await self._get(client, f"/library/metadata/{int(key)}/extras", allow_404=True)
        for e in (body or {}).get("Metadata") or []:
            if e.get("subtype") == "trailer" or e.get("extraType") == 1:
                part = (((e.get("Media") or [{}])[0]).get("Part") or [{}])[0]
                path = part.get("key") or ""
                if self._TRAILER.fullmatch(path) or self._AUDIO_PART.fullmatch(path):
                    return {"path": path, "duration_s": (e.get("duration") or 0) / 1000}
        return None

    _ITEM_KEY = re.compile(r"\d{1,12}")

    def image_request(self, kind: str, key: str) -> Optional[tuple]:
        """(url, headers) for an item's background ("art", 1280 wide) or
        poster ("thumb", 342 wide), resized by the server itself; None for
        anything but a plain item key."""
        if kind not in ("art", "thumb") or not self._ITEM_KEY.fullmatch(str(key or "")):
            return None
        from urllib.parse import quote
        w, h = (1280, 720) if kind == "art" else (342, 513)
        src = quote(f"/library/metadata/{int(key)}/{kind}", safe="")
        return (f"{self._base}/photo/:/transcode?width={w}&height={h}&minSize=1&upscale=1&url={src}",
                {"X-Plex-Token": self._token, "Accept": "image/*"})

    def audio_request(self, kind: str, path: str) -> Optional[tuple]:
        """(url, headers) to stream ``path``, only for the shape ``kind``
        has. A part's file is served only as a download (the server
        answers 503 without the flag)."""
        if kind == "track" and self._AUDIO_PART.fullmatch(path or ""):
            return f"{self._base}{path}?download=1", {"X-Plex-Token": self._token}
        if kind == "theme" and self._AUDIO_THEME.fullmatch(path or ""):
            return f"{self._base}{path}", {"X-Plex-Token": self._token}
        if kind == "trailer" and self._TRAILER.fullmatch(path or ""):
            return f"{self._base}{path}", {"X-Plex-Token": self._token}
        if kind == "trailer" and self._AUDIO_PART.fullmatch(path or ""):
            return f"{self._base}{path}?download=1", {"X-Plex-Token": self._token}
        return None
