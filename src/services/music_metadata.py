"""
ARR Suite LLM - Music Metadata Fetcher

Sources (all free / no mandatory key):
  1. MusicBrainz  — artist info, genres/tags, release groups (no key needed)
  2. Last.fm      — artist tags, similar artists, top tracks (LASTFM_API_KEY optional)

Falls back gracefully if services are unreachable.
"""

import asyncio
import logging
import re
from typing import Optional

import httpx

from src.config import settings
from src.cache.metadata_cache import MetadataCache
from src.services.enrichment_state import TRANSIENT, log_topup_failure
from src.services import lastfm_budget
from src.services.http_client import tls_context, USER_AGENT
from src.services.name_script import with_own_script

logger = logging.getLogger(__name__)

MB_BASE = "https://musicbrainz.org/ws/2"
MB_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
}

# MusicBrainz requires max 1 request/second globally.
# This semaphore is module-level so all concurrent enrichment tasks share it.
_MB_SEM = asyncio.Semaphore(1)
_MB_LAST_REQUEST = 0.0


_MB_PAUSE_UNTIL = 0.0
MB_PAUSE_MAX_S = 60.0
# A busy MusicBrainz sheds load with a 503 and "Retry-After: 1" (headers
# X-RateLimit-Who: search-shed / global). It can shed
# every second request, with any user agent and at one request per
# 3-4 s, so not our rate. One try per title then loses half of them, and five
# lost in a row end the music lane for the run. A short shed is waited out
# and asked again; a long one is left to the next run.
MB_TRIES = 3
_MB_SHED_AT = 0.0      # monotonic time of the last 503/429; see mb_shed_recently()
MB_RETRY_MAX_WAIT_S = 5.0


def _retry_after_s(resp: httpx.Response, default: float) -> float:
    try:
        return max(0.0, float(resp.headers.get("Retry-After", default)))
    except (TypeError, ValueError):
        return default


async def _mb_request(client: httpx.AsyncClient, url: str, params: dict) -> httpx.Response:
    """Rate-limited MusicBrainz request — max 1 req/sec globally.

    A 503 or 429 is MusicBrainz asking us to slow down: every request after
    it waits out its Retry-After (at least 2 s, at most a minute). Before,
    a throttled run went on knocking every 1.1 s.
    A short one (MB_RETRY_MAX_WAIT_S) is waited out and the same request
    asked again, up to MB_TRIES in all."""
    global _MB_LAST_REQUEST, _MB_PAUSE_UNTIL, _MB_SHED_AT
    import time
    async with _MB_SEM:
        for attempt in range(1, MB_TRIES + 1):
            # At least 1.1 s between requests, and the pause MB asked for
            now = time.monotonic()
            wait = max(1.1 - (now - _MB_LAST_REQUEST), _MB_PAUSE_UNTIL - now)
            if wait > 0:
                await asyncio.sleep(wait)
            _MB_LAST_REQUEST = time.monotonic()
            r = await client.get(url, params=params, headers=MB_HEADERS)
            if r.status_code not in (429, 503):
                return r
            _MB_SHED_AT = time.monotonic()
            asked = _retry_after_s(r, 2.0)
            pause = min(MB_PAUSE_MAX_S, max(2.0, asked))
            _MB_PAUSE_UNTIL = time.monotonic() + pause
            again = attempt < MB_TRIES and asked <= MB_RETRY_MAX_WAIT_S
            logger.info("[musicbrainz] HTTP %d (%s) - pausing %.0f s%s", r.status_code,
                        r.headers.get("X-RateLimit-Who") or "no reason given", pause,
                        f", try {attempt + 1} of {MB_TRIES} next" if again else "")
            if not again:
                return r
        return r


def mb_shed_recently(window_s: float = 600.0) -> bool:
    """MusicBrainz shed one of our requests (503/429) in the last window:
    the outage breaker names it instead of reporting plain misses."""
    import time
    return bool(_MB_SHED_AT) and time.monotonic() - _MB_SHED_AT < window_s


# The cache is its own SQLite file: every read and write goes to a worker
# thread so the event loop never waits on its lock. One handle per call
# (connections are per thread); MetadataCache is looked up at call time.
def _cache_get(cache_key: str):
    cache = MetadataCache()
    try:
        return cache.get_cache(cache_key)
    finally:
        cache.close()


def _cache_set(cache_key: str, response, days: int) -> None:
    cache = MetadataCache()
    try:
        cache.set_cache(cache_key, response, days=days)
    finally:
        cache.close()


# Match a Deezer artist URL → numeric ID. Deezer relations on MusicBrainz
# look like ``https://www.deezer.com/artist/12345`` (sometimes with a
# ``/en/`` locale segment). Anchored on the digits so a release/album
# Deezer link can't be mistaken for an artist one.
_DEEZER_ARTIST_URL_RE = re.compile(r"deezer\.com/(?:[a-z]{2}/)?artist/(\d+)")


async def fetch_deezer_id_via_mbid(mbid: str) -> Optional[str]:
    """Resolve a MusicBrainz artist MBID to its Deezer artist ID.

    Pass 52: Lidarr items carry the MusicBrainz artist MBID
    (``foreignArtistId``). Deezer — our artist-image source — doesn't
    speak MBIDs, so we bridge through MusicBrainz url-relationships:
    artists commonly link their Deezer profile, and that URL embeds the
    numeric Deezer ID. With the ID we can hit ``/artist/{id}`` directly
    instead of a popularity-sorted ``/search/artist`` guess.

    Returns the Deezer artist ID as a string, or None when the artist
    has no linked Deezer profile. Result (including the None outcome) is
    cached 60 days — the MB↔Deezer link is stable, and caching None
    stops us re-querying linkless artists on every deletion batch.
    """
    if not mbid:
        return None
    cache_key = f"mb:deezerid:{mbid}"
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached is not None:
        return cached["response"]   # may legitimately be None

    deezer_id = None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await _mb_request(
                client, f"{MB_BASE}/artist/{mbid}",
                {"inc": "url-rels", "fmt": "json"},
            )
        if r.status_code == 200:
            for rel in r.json().get("relations", []):
                resource = (rel.get("url") or {}).get("resource", "") or ""
                m = _DEEZER_ARTIST_URL_RE.search(resource)
                if m:
                    deezer_id = m.group(1)
                    break
    except Exception as e:  # noqa: BLE001 - an outage; None is not cached, so the next ask retries
        logger.debug("MB→Deezer resolve failed for mbid %s: %s", mbid, e)
        return None            # transient — do not freeze a hiccup for 60 days

    if r.status_code in (400, 404):
        deezer_id = None       # a malformed or unknown MBID: an answer, cached below
    elif r.status_code != 200:
        return None            # transient — MB throttled or down

    # Cache the outcome — including a None result, so linkless artists
    # don't trigger a fresh rate-limited MB call on every batch. Only a
    # DEFINITIVE answer lands here: MB answered 200 and either had the
    # Deezer link or provably does not.
    await asyncio.to_thread(_cache_set, cache_key, deezer_id, 60)
    return deezer_id


# ── MUSICBRAINZ ───────────────────────────────────────────────────────────────

# The first name search asked ``artist:"<name>"`` only: no alias (so a
# spelling variant of an artist's name missed it), no escaping (the ``/\`` of
# "Band H /\ Band I" broke the Lucene query) and
# no check of the hit (the first result won). It found few of the unmatched
# Spotify artists; aliases, escaping, the parts of
# "X fka Y" / "X | Y" / "X (Y)" and a name check found many more.
# Version 3: no guess between artists of the same name (mb_pick_artist);
# a name search's hit is kept with the version it was found by, and one of an
# older search is searched again.
_MB_QUERY_VERSION = 3
_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_SPLITS = (r"\s+f\.?k\.?a\.?\s+", r"\s+a\.?k\.?a\.?\s+", r"\s+\|\s+")


def _lucene_escape(text: str) -> str:
    return _LUCENE_SPECIAL.sub(r"\\\1", text)


def _fold(text: str) -> str:
    """Case, accents and punctuation folded away: "Artist EF's" and
    "Artist EF" stay apart, "Artist DL" and "Àrtist DL" meet. A name without
    Latin letters keeps its own script."""
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return with_own_script(re.sub(r"[^a-z0-9]+", " ", t).strip(), text)


def mb_name_variants(name: str) -> list:
    """The name and the names inside it: "Artist E fka Artist F" ->
    [..., "Artist E", "Artist F"], "ABC (Artist G)"
    -> [..., "ABC", "Artist G"], "/\\" as the Λ
    MusicBrainz writes."""
    name = (name or "").strip()
    out = [name]
    for sep in _SPLITS:
        parts = re.split(sep, name, flags=re.I)
        if len(parts) > 1:
            out += parts
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", name)
    if m:
        out += [m.group(1), m.group(2)]
    if "/\\" in name:
        out.append(name.replace("/\\", "Λ"))
    return list(dict.fromkeys(v.strip() for v in out if v and v.strip()))


def mb_artist_query(name: str) -> str:
    """The search: every variant as a name or an alias, escaped."""
    return " OR ".join(f'artist:"{_lucene_escape(v)}" OR alias:"{_lucene_escape(v)}"'
                       for v in mb_name_variants(name))


def mb_pick_artist(artists: list, name: str, rejected=()) -> Optional[dict]:
    """The one hit the name is unambiguous for: a single artist whose own
    name is one of the variants once folded, else a single one that has it
    as its sort name or an alias. Two or more of the same name (three bands
    of one name, from three countries) are not guessed between -
    None, and the name keeps no id. Taking the first hit had filed an
    author's id under a rapper and a tribute band's under the artist
    (a share of library artists then disagreed with the library's
    own ids)."""
    wanted = {_fold(v) for v in mb_name_variants(name)} - {""}
    own, other = [], []
    for a in artists or []:
        if not a.get("id") or a.get("id") in rejected:
            continue
        if _fold(a.get("name")) in wanted:
            own.append(a)
        elif any(_fold(n) in wanted for n in [a.get("sort-name")]
                 + [x.get("name") for x in a.get("aliases") or []] if n):
            other.append(a)
    if own:
        return own[0] if len(own) == 1 else None
    return other[0] if len(other) == 1 else None


async def mbid_fits(name: str, mbid: str) -> Optional[bool]:
    """Whether the MusicBrainz artist ``mbid`` goes by ``name``: its name,
    sort name or an alias is one of the name's variants once folded (a
    renamed artist keeps the old name as an alias). None when MusicBrainz could not be
    asked. Kept for a year: an artist's names do not move."""
    if not mbid:
        return False
    names = await artist_names(mbid)
    if names is None:
        return None
    wanted = {_fold(v) for v in mb_name_variants(name)} - {""}
    return any(_fold(n) in wanted for n in names)


async def artist_names(mbid: str) -> Optional[list]:
    """The names MusicBrainz knows ``mbid`` by (name, sort name, aliases),
    [] for an id it does not have, None when it could not be asked."""
    key = f"mb:names:{mbid}"
    cached = await asyncio.to_thread(_cache_get, key)
    if cached and isinstance(cached.get("response"), list):
        return cached["response"]
    from src.services import mb_offline
    doc = await asyncio.to_thread(mb_offline.by_mbid, mbid)
    if doc:
        return [n for n in [doc.get("name"), doc.get("sort-name")]
                + [x.get("name") for x in doc.get("aliases") or []] if n]
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            for attempt in range(3):
                r = await _mb_request(client, f"{MB_BASE}/artist/{mbid}", {"inc": "aliases", "fmt": "json"})
                if r.status_code != 503:
                    break
                await asyncio.sleep(2 * (attempt + 1))    # MusicBrainz's "slow down"
    except httpx.HTTPError as e:
        logger.debug("MusicBrainz names of %s: %s", mbid, e)
        return None
    if r.status_code in (400, 404):      # malformed or unknown MBID: no names, for good
        names: list = []
    elif r.status_code != 200:
        return None
    else:
        d = r.json()
        names = [n for n in [d.get("name"), d.get("sort-name")]
                 + [x.get("name") for x in d.get("aliases") or []] if n]
    await asyncio.to_thread(_cache_set, key, names, 365)
    return names


def _dump_artist(artist_name: str, mbid: Optional[str], rejected: set) -> Optional[dict]:
    """The artist from the local MusicBrainz dump ("Lighten API load"),
    None when the dump is off, does not hold it, or the name is ambiguous
    there (the API decides then). Blocking."""
    from src.services import mb_offline
    if mbid:
        return mb_offline.by_mbid(mbid)
    docs = mb_offline.by_name(artist_name)
    return mb_pick_artist(docs, artist_name, rejected) if docs else None


async def _live_artist(artist_name: str, mbid: Optional[str], rejected: set, cache_key: str):
    """The artist from the API: (its record, its MBID), or (None/TRANSIENT,
    None) for a definitive miss or an outage."""
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            if not mbid:
                # No id from the arr — fall back to a name search (ambiguous:
                # the first hit not excluded by the owner wins — the
                # name-collision risk the negative pin exists for).
                r = await _mb_request(
                    client, f"{MB_BASE}/artist",
                    {"query": mb_artist_query(artist_name), "limit": 10, "fmt": "json"},
                )
                if r.status_code == 400:
                    # MB refused the query itself: the name cannot be searched
                    # this way, which no retry changes. A miss, kept 7 days.
                    await asyncio.to_thread(_cache_set, cache_key,
                                            {"miss": _MB_QUERY_VERSION}, 7)
                    return None, None
                if r.status_code != 200:
                    # 429/503 is MB having a moment, not "no such artist" —
                    # neg-caching it froze a hiccup into a 7-day miss and the
                    # enrichment wrote the artist down as not found.
                    return TRANSIENT, None
                hit = mb_pick_artist(r.json().get("artists") or [], artist_name, rejected)
                if hit is None:
                    await asyncio.to_thread(_cache_set, cache_key,
                                            {"miss": _MB_QUERY_VERSION}, 7)
                    return None, None

                mbid = hit.get("id")

            # Fetch full artist details with tags — rate limited. artist-rels
            # rides along in the same call: a band's members with their roles
            # and years (members_from_relations); url-rels its Wikidata/Discogs ids.
            r2 = await _mb_request(
                client, f"{MB_BASE}/artist/{mbid}",
                {"inc": "tags+genres+ratings+artist-rels+url-rels", "fmt": "json"},
            )
            if r2.status_code in (400, 404):
                # 404: no such mbid; 400: "Invalid mbid." - not one at all.
                # Both definitive: retrying them was forever (API audit).
                await asyncio.to_thread(_cache_set, cache_key, None, 7)
                return None, None
            if r2.status_code != 200:
                return TRANSIENT, None                     # throttled / down

            data = r2.json()

    except (httpx.HTTPError, ValueError) as e:
        # An outage or a non-JSON body: TRANSIENT tells the caller, nothing is
        # cached. A response-shape bug propagates - the caller logs it.
        logger.debug("MusicBrainz error for %s: %s", artist_name, e)
        # No neg-cache on exception (timeout, DNS, etc.) — transient.
        return TRANSIENT, None
    return data, mbid



async def fetch_musicbrainz_artist(artist_name: str, mbid: Optional[str] = None,
                                   rejected=None) -> Optional[dict]:
    """Search MusicBrainz for artist info: genres, tags, disambiguation.
    ``rejected``: MBIDs the owner excluded ("Not this one") — the name search
    skips them, and a cached wrong hit is re-searched instead of returned.

    When ``mbid`` is given (Lidarr's foreignArtistId) we fetch THAT artist
    directly and skip the name search — the only reliable way to disambiguate the
    many name-colliding artists (several bands of one name, of different
    genres). The name search takes the first hit and got it wrong.

    Pass 80: negative outcomes are cached for 7 days. Before, an artist MB
    can't find (e.g. names with characters its Lucene parser dislikes — the
    canonical case is "Band H /\\ Band I", whose ``/\\`` triggers nothing
    on a query but still returns 200) hit the rate-limited MB endpoint on
    every single retry. The script then logged a MISS and immediately
    came back for the same row, so we burned MB's 1 req/s budget for hours
    on one un-findable name. The shorter TTL (vs 60d for positive hits)
    keeps the door open for MB to add the artist later, or for us to fix
    the query escaping.
    """
    rejected = set(rejected or ())
    mbid_given = bool(mbid)
    cache_key = f"mb:artist:{mbid}" if mbid else f"mb:artist:{artist_name[:60].lower()}"
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached:
        _resp = cached["response"]
        if isinstance(_resp, dict) and "miss" in _resp:
            # A miss of the current search stands; one of an older search
            # (or the plain None the first one wrote) is searched again.
            if _resp["miss"] == _MB_QUERY_VERSION:
                return None
        elif _resp is None and not mbid:
            pass
        elif not mbid and isinstance(_resp, dict) and _resp.get("qv") != _MB_QUERY_VERSION:
            pass            # found by an older name search, which guessed between namesakes
        elif not (rejected and isinstance(_resp, dict) and _resp.get("mbid") in rejected):
            return _resp
        # The cached hit is the one the owner just excluded — search again.

    data = await asyncio.to_thread(_dump_artist, artist_name, mbid, rejected)
    if data:
        mbid = data["id"]
    else:
        data, mbid = await _live_artist(artist_name, mbid, rejected, cache_key)
        if data is None or data is TRANSIENT:
            return data

    tags = sorted(
        data.get("tags", []),
        key=lambda t: t.get("count", 0), reverse=True
    )
    genres = [t["name"] for t in data.get("genres", [])]
    tag_names = [t["name"] for t in tags if t.get("count", 0) > 0][:15]

    result = {
        "mbid": mbid,
        "name": data.get("name", artist_name),
        "disambiguation": data.get("disambiguation", ""),
        "type": data.get("type", ""),          # Group / Person / Orchestra
        "country": data.get("country", ""),
        "genres": genres or tag_names[:8],
        "tags": tag_names,
        "rating": data.get("rating", {}).get("value"),   # MusicBrainz scale 0-5
        "rating_votes": (data.get("rating") or {}).get("votes-count"),
        # A band's line-up (None for a person, who has no members).
        "members": (members_from_relations(data.get("relations") or [])
                    if data.get("type") == "Group" else None),
        "source": "musicbrainz",
    }
    # Harvested along: active years, home area, links elsewhere (Wikidata/Discogs ids).
    area = data.get("area")
    extra = {"active_years": active_years(data.get("life-span")),
             "area": area.get("name") if isinstance(area, dict) else area,
             "links": data.get("urls") or _url_rels(data.get("relations")),
             "related": related_artists(data.get("relations") or [])}
    result.update({k: v for k, v in extra.items() if v})
    if not mbid_given:
        result["qv"] = _MB_QUERY_VERSION

    await asyncio.to_thread(_cache_set, cache_key, result, 60)
    return result


# ── band members ─────────────────────────────────────────────────────────────
# A member who names a band's singer must not be "corrected" from a
# same-named artist elsewhere in the library: the curator had no line-up at all. MusicBrainz has it ("member of band" relations,
# with roles and years) in the artist lookup we already make.

_MEMBER_SKIP_ATTRS = {"original", "additional", "guest", "minor"}


# MusicBrainz's link phrases, by (type, direction) from the artist's side.
_RELATED_PHRASE = {
    ("collaboration", "forward"): "collaborated on {}", ("collaboration", "backward"): "collaborators: {}",
    ("founder", "forward"): "founded {}", ("founder", "backward"): "founded by {}",
    ("subgroup", "forward"): "subgroup {}", ("subgroup", "backward"): "subgroup of {}",
    ("is person", "forward"): "performs as {}", ("is person", "backward"): "the person behind it: {}",
}


def related_artists(relations: list, limit: int = 8) -> list:
    """Other artists it worked with, founded, split into or performs as, one
    phrase each ("founded Band B"); members are their own line."""
    out = []
    for r in relations or []:
        phrase = _RELATED_PHRASE.get((r.get("type"), r.get("direction")))
        name = (r.get("artist") or {}).get("name")
        if phrase and name and phrase.format(name) not in out:
            out.append(phrase.format(name))
    return out[:limit]


def members_from_relations(relations: list) -> list:
    """A group's "member of band" relations, one entry per person:
    {name, roles, begin, end, current}. MusicBrainz files one relation per
    role ("lead vocals", then "keyboard") and a role-less one besides; they
    merge here. Current members first, then by when they joined."""
    people: dict = {}
    for rel in relations or []:
        if rel.get("type") != "member of band" or rel.get("direction") != "backward":
            continue
        person = rel.get("artist") or {}
        key = person.get("id") or person.get("name")
        if not key:
            continue
        p = people.setdefault(key, {"name": person.get("name") or "", "roles": [],
                                    "begin": None, "end": None, "current": False})
        for a in rel.get("attributes") or []:
            if a not in _MEMBER_SKIP_ATTRS and a not in p["roles"]:
                p["roles"].append(a)
        begin, end = (rel.get("begin") or "")[:4] or None, (rel.get("end") or "")[:4] or None
        if begin and (p["begin"] is None or begin < p["begin"]):
            p["begin"] = begin
        if rel.get("ended"):
            if end and (p["end"] is None or end > p["end"]):
                p["end"] = end
        else:
            p["current"] = True
    out = list(people.values())
    for p in out:
        if p["current"]:
            p["end"] = None
    return sorted(out, key=lambda p: (not p["current"], p["begin"] or "9999", p["name"]))


def active_years(span) -> str:
    """MusicBrainz life-span as "1994-2009", "since 1994" or ""."""
    if not isinstance(span, dict):
        return ""
    begin, end = (span.get("begin") or "")[:4], (span.get("end") or "")[:4]
    if begin and end:
        return f"{begin}-{end}"
    if begin:
        return f"{begin}-?" if span.get("ended") else f"since {begin}"
    return f"until {end}" if end else ""


def _url_rels(relations) -> dict:
    """The live lookup's url relations grouped like the dump's: {type: [url, ...]}."""
    out: dict = {}
    for rel in relations or []:
        url = (rel.get("url") or {}).get("resource")
        if rel.get("target-type") == "url" and url:
            out.setdefault(rel.get("type") or "link", []).append(url)
    return out


def link_id(links: dict, kind: str) -> str:
    """The Wikidata QID or Discogs artist id out of an artist's links, or ""."""
    for url in (links or {}).get(kind) or []:
        m = re.search(r"wikidata\.org/wiki/(Q\d+)$" if kind == "wikidata" else r"discogs\.com/artist/(\d+)", url)
        if m:
            return m.group(1)
    return ""


def format_members(members: list, limit: int = 10) -> str:
    """'Person A (lead vocals, since 2001), …; former: …' for the
    curator's metadata block ("" for none)."""
    def one(p):
        span = (f"since {p['begin']}" if p["current"] and p.get("begin")
                else "–".join(x for x in (p.get("begin"), p.get("end")) if x))
        bits = [", ".join(p.get("roles") or []), span]
        inner = ", ".join(b for b in bits if b)
        return f"{p['name']} ({inner})" if inner else p["name"]
    now = [one(p) for p in members if p.get("current")][:limit]
    past = [one(p) for p in members if not p.get("current")][:limit]
    return "; ".join(x for x in (", ".join(now), ("former: " + ", ".join(past)) if past else "") if x)


async def fetch_band_members(artist_name: str, mbid: Optional[str] = None) -> Optional[list]:
    """A band's members from MusicBrainz: [] for a band without a listed
    line-up, None for a person, an unknown artist or an outage (nothing to
    say then). Artist records cached before members were read get one
    artist-rels lookup of their own, cached 60 days like the record."""
    rec = await fetch_musicbrainz_artist(artist_name, mbid=mbid)
    if not rec or rec is TRANSIENT:
        return None
    if rec.get("type") != "Group":
        return None
    if rec.get("members") is not None:
        return rec["members"]
    key = f"mb:members:{rec.get('mbid')}"
    cached = await asyncio.to_thread(_cache_get, key)
    if cached:
        return cached["response"].get("members") or []
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await _mb_request(client, f"{MB_BASE}/artist/{rec['mbid']}",
                                  {"inc": "artist-rels", "fmt": "json"})
        if r.status_code != 200:
            return None
        members = members_from_relations(r.json().get("relations") or [])
    except (httpx.HTTPError, ValueError) as e:
        logger.debug("MusicBrainz members for %s: %s", artist_name, e)
        return None
    await asyncio.to_thread(_cache_set, key, {"members": members}, 60)
    return members


async def fetch_musicbrainz_album(mbid: str, album_name: str, artist_name: str) -> Optional[dict]:
    """
    Fetch album-level metadata from MusicBrainz.
    Returns tags, release year, label, track count.
    Rate-limited via _mb_request (1 req/sec globally).
    """
    # without an mbid the artist belongs in the key: many artists have a "Live"
    cache_key = (f"mb:album:{mbid}" if mbid else
                 f"mb:album:{(artist_name or '')[:60].lower()}:{album_name[:60].lower()}")
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached:
        return cached["response"]

    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            if mbid:
                r = await _mb_request(client, f"{MB_BASE}/release-group/{mbid}",
                    {"inc": "tags+genres+ratings", "fmt": "json"})
            else:
                # Search by album + artist
                r = await _mb_request(client, f"{MB_BASE}/release-group",
                    {"query": f'release:"{album_name}" AND artist:"{artist_name}"',
                     "limit": 1, "fmt": "json"})
                hits = r.json().get("release-groups", [])
                if not hits:
                    return None
                rg = hits[0]
                r = await _mb_request(client, f"{MB_BASE}/release-group/{rg['id']}",
                    {"inc": "tags+genres+ratings", "fmt": "json"})

        if r.status_code != 200:
            return None

        data = r.json()
        tags = sorted(data.get("tags", []), key=lambda t: t.get("count", 0), reverse=True)
        result = {
            "mbid": data.get("id"),
            "title": data.get("title", album_name),
            "artist": artist_name,
            "type": data.get("primary-type", ""),        # Album / Single / EP / Live
            "secondary_types": data.get("secondary-types", []),
            "year": (data.get("first-release-date") or "")[:4] or None,
            "tags": [t["name"] for t in tags if t.get("count", 0) > 0][:12],
            "rating": data.get("rating", {}).get("value"),
            "source": "musicbrainz_album",
        }
        await asyncio.to_thread(_cache_set, cache_key, result, 60)
        return result

    except Exception as e:  # noqa: BLE001 - album tags are optional; nothing is cached, the next ask retries
        logger.debug("MusicBrainz album error for %s/%s: %s", artist_name, album_name, e)
        return None


async def enrich_album(album_name: str, artist_name: str, mbid: str = None) -> Optional[dict]:
    """
    Full album enrichment: MusicBrainz album tags + Last.fm album tags.
    Returns merged profile for embedding.

    NOT YET WIRED (deliberate backlog): built for
    album-level evidence, but music proposals are currently artist-level.
    Wire it up when album debates (the album kind) get their own dossier.
    """
    cache_key = f"enriched:album:{artist_name[:30].lower()}:{album_name[:30].lower()}"
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached and cached.get("response", {}).get("source"):
        return cached["response"]

    mb_data = await fetch_musicbrainz_album(mbid, album_name, artist_name)

    # Last.fm album tags
    lastfm_key = settings.lastfm_key
    lastfm_tags = []
    lastfm_failed = False
    if lastfm_key:
        try:
            async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
                r = await lastfm_budget.get(client, {
                    "method": "album.gettoptags",
                    "artist": artist_name,
                    "album": album_name,
                    "api_key": lastfm_key,
                    "format": "json",
                    "limit": 10,
                })
            answer = lastfm_budget.read(r) or {}
            top = answer.get("toptags") if isinstance(answer.get("toptags"), dict) else {}
            lastfm_tags = [t["name"].lower() for t in lastfm_budget.as_list(top.get("tag"))
                           if t.get("name") and int(t.get("count") or 0) >= 25][:8]
        except lastfm_budget.LastfmTransient as e:
            # No verdict: the album is kept a day, not 60, so the tags come later.
            lastfm_failed = True
            log_topup_failure(logger, "[music] lastfm album tags",
                              f"{artist_name} - {album_name}", e)
        except Exception as e:
            log_topup_failure(logger, "[music] lastfm album tags",
                              f"{artist_name} - {album_name}", e)

    all_tags = list(dict.fromkeys(
        (mb_data.get("tags", []) if mb_data else []) + lastfm_tags
    ))

    result = {
        "title": album_name,
        "artist": artist_name,
        "type": mb_data.get("type", "") if mb_data else "",
        "year": mb_data.get("year") if mb_data else None,
        "tags": all_tags,
        "embedding_text": (
            f"{artist_name} — {album_name}"
            + (f" ({mb_data['year']})" if mb_data and mb_data.get("year") else "")
            + (f" [{mb_data['type']}]" if mb_data and mb_data.get("type") else "")
            + (f": {', '.join(all_tags[:8])}" if all_tags else "")
        ),
        "source": "musicbrainz_album",
    }

    await asyncio.to_thread(_cache_set, cache_key, result, 1 if lastfm_failed else 60)
    return result


# ── LAST.FM ───────────────────────────────────────────────────────────────────

async def fetch_lastfm_artist(artist_name: str) -> Optional[dict]:
    """Fetch Last.fm artist info: tags, similar artists, bio."""
    lastfm_key = settings.lastfm_key
    if not lastfm_key:
        return None

    cache_key = f"lastfm:artist:{artist_name[:60].lower()}"
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached:
        return cached["response"]   # may legitimately be None (neg-cached)

    similar_ok = True
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await lastfm_budget.get(
                client,
                {
                    "method": "artist.getinfo",
                    "artist": artist_name,
                    "api_key": lastfm_key,
                    "format": "json",
                    "autocorrect": 1,
                },
            )
            # The verdict is in the body's error code (lastfm_budget.read):
            # error 6 - under a 404 or a 200 - is the definitive "no such
            # artist" and stays cached for 7 days (Pass 80); a throttle or a
            # refused key is no verdict and caches nothing.
            answer = lastfm_budget.read(r)
            data = (answer or {}).get("artist") or {}
            if not isinstance(data, dict) or not data:
                await asyncio.to_thread(_cache_set, cache_key, None, 7)
                return None

            # Similar artists: a failure here leaves the profile without them
            # and keeps it for a day instead of 30, so they are asked again.
            r2 = await lastfm_budget.get(
                client,
                {
                    "method": "artist.getSimilar",
                    "artist": artist_name,
                    "api_key": lastfm_key,
                    "format": "json",
                    "limit": 8,
                    "autocorrect": 1,
                },
            )
            try:
                sim = lastfm_budget.read(r2) or {}
                similar = lastfm_budget.names(sim.get("similarartists"), "artist")
            except lastfm_budget.LastfmTransient:
                similar, similar_ok = [], False

    except (lastfm_budget.LastfmTransient, lastfm_budget.LastfmBudgetSpent) as e:
        logger.debug("Last.fm gave no verdict for %s: %s", artist_name, e)
        return TRANSIENT
    except (httpx.HTTPError, ValueError) as e:
        # An outage or a non-JSON body (see the MusicBrainz fetch above).
        logger.debug("Last.fm error for %s: %s", artist_name, e)
        return TRANSIENT

    tags = lastfm_budget.names(data.get("tags"), "tag")
    # Strip HTML link tail then scrub Wikipedia-style footnote citations like [4][5]
    bio_src = data.get("bio") if isinstance(data.get("bio"), dict) else {}
    bio_raw = str(bio_src.get("summary") or "").split("<a href")[0].strip()
    bio = re.sub(r'\[\d+\]', '', bio_raw).strip()
    # Collapse multiple spaces/newlines left over after stripping
    bio = re.sub(r'[ \t]{2,}', ' ', bio).strip()
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}

    result = {
        "name": data.get("name", artist_name),
        "tags": tags,
        "genres": tags[:6],
        "similar_artists": similar,
        "listeners": stats.get("listeners"),
        "playcount": stats.get("playcount"),
        "bio": bio[:500] if bio else "",
        "source": "lastfm",
    }

    await asyncio.to_thread(_cache_set, cache_key, result, 30 if similar_ok else 1)
    return result


# ── COMBINED ENRICHMENT ───────────────────────────────────────────────────────

async def enrich_artist(artist_name: str, skip_mb: bool = False, mbid: Optional[str] = None) -> Optional[dict]:
    """
    Fetch and merge artist metadata from MusicBrainz + Last.fm.
    Returns a unified profile dict.

    ``mbid`` (Lidarr's foreignArtistId) pins MusicBrainz to the EXACT artist
    instead of a name search — without it, name-colliding artists resolve to the
    wrong act (a same-named band of another genre).

    Phase 2 #38b: ``skip_mb=True`` runs Last.fm only — bypasses the
    MusicBrainz ``Semaphore(1)`` + 1 req/sec floor, which is the
    music-lane throughput killer (66% of library × 1 req/s = ~4 h).
    The returned profile has ``mbid=None`` / ``country=None`` /
    ``type=""`` / ``rating=None`` (the MB-sourced fields). Caller is
    expected to flag the row ``provisional=True`` so the #41 scheduler
    later upgrades it with a real MB call. We also bypass the
    ``artist_profile:`` MetadataCache for skip_mb fetches so a fast
    pass cannot poison a later full pass — the full pass would
    otherwise read the cached fast profile and short-circuit before
    MB ever ran.
    """
    cache_key = f"artist_profile:{mbid}" if mbid else f"artist_profile:{artist_name[:60].lower()}"

    if not skip_mb:
        # Full mode: regular read-through cache.
        cached = await asyncio.to_thread(_cache_get, cache_key)
        if cached:
            return cached["response"]

        # SoulSync FIRST: the LAN neighbour
        # aggregates 10 providers in ONE call and is the richer, actively
        # maintained source — its fields WIN the merge below. MusicBrainz
        # stays for what SoulSync lacks (type/country/rating); Last.fm is
        # skipped entirely when SoulSync already carries its fields, and
        # both remain the full fallback for installations WITHOUT SoulSync
        # (the client degrades to None when unconfigured).
        ss = None
        try:
            from src.services.soulsync_client import artist_info
            ss = await artist_info(artist_name)
        except Exception as e:
            # artist_info already degrades to None on HTTP trouble; reaching
            # here is a bug in it, and was silent (MB/Last.fm quietly took
            # over as primary).
            logger.warning("[music] SoulSync artist_info crashed for %r: %r", artist_name, e)
            ss = None
        _ss_covers_lastfm = bool(ss and ss.get("lastfm_tags")
                                 and ss.get("lastfm_bio")
                                 and ss.get("similar_artists"))
        mb, lfm = await asyncio.gather(
            fetch_musicbrainz_artist(artist_name, mbid=mbid),
            (fetch_lastfm_artist(artist_name) if not _ss_covers_lastfm
             else asyncio.sleep(0, result=None)),
            return_exceptions=True,
        )
        # An exception is an upstream that did not answer, not "no record".
        if isinstance(mb, Exception):
            log_topup_failure(logger, "[music] MusicBrainz", artist_name, mb)
            mb = TRANSIENT
        if isinstance(lfm, Exception):
            log_topup_failure(logger, "[music] Last.fm", artist_name, lfm)
            lfm = TRANSIENT
    else:
        # Fast mode: skip MB entirely + skip the artist_profile cache
        # so a fast result can't shadow a later full fetch. The outer
        # raw:music:{id_key} cache at fetch_and_prepare_raw level still
        # short-circuits identical fast requests on the same item.
        mb = None
        ss = None
        try:
            lfm = await fetch_lastfm_artist(artist_name)
        except Exception as e:
            log_topup_failure(logger, "[music] Last.fm", artist_name, e)
            lfm = TRANSIENT

    # TRANSIENT is falsy, so the test below used to read "MusicBrainz and
    # Last.fm both down" exactly like "no such artist": it cached None for
    # 7 days and the music enricher wrote the row off as "no artist record
    # found" for good. Any source that did not answer withholds the verdict.
    transient = any(x is TRANSIENT for x in (mb, lfm, ss))

    if not mb and not lfm and not ss:
        if transient:
            return TRANSIENT                 # no verdict, nothing cached
        # Pass 80: cache the merged-None outcome as well. The two sub-fetches
        # now neg-cache on their own — this layer's neg-cache is the
        # belt-and-braces: a single ``get_cache`` lookup short-circuits the
        # whole gather() so we don't even pay the await/dispatch cost when
        # an artist is reliably unfindable. 7 days matches the sub-fetches.
        # #38b: skip the cache write in fast mode — a fast-mode "no data"
        # may flip to "found" once MB is consulted in the upgrade pass.
        # A TRANSIENT from MB/Last.fm used to land here too and froze an
        # outage as "unfindable" for 7 days. Written under the key that is
        # READ above (it was always the name key, so an mbid caller never
        # saw it).
        if not skip_mb:                     # a TRANSIENT returned above
            await asyncio.to_thread(_cache_set, cache_key, None, 7)
        return None

    # Merge: SoulSync fields WIN (primary), MusicBrainz supplies the factual
    # fields SoulSync lacks (type/country/rating), Last.fm fills what's left.
    _ss = ss or {}
    genres = list(dict.fromkeys(
        _ss.get("genres", []) + _ss.get("lastfm_tags", [])
        + (mb or {}).get("genres", []) + (lfm or {}).get("genres", [])
    ))[:10]
    tags = list(dict.fromkeys(
        _ss.get("lastfm_tags", [])
        + (mb or {}).get("tags", []) + (lfm or {}).get("tags", [])
    ))[:15]
    similar = _ss.get("similar_artists") or (lfm or {}).get("similar_artists", [])

    # Bio comes pre-cleaned from fetch_lastfm_artist (citations stripped).
    # Apply a second-pass strip here as well in case the profile was cached
    # before the fix was deployed.
    raw_bio = _ss.get("lastfm_bio") or (lfm or {}).get("bio", "") or ""
    clean_bio = re.sub(r'\[\d+\]', '', raw_bio).strip()

    profile = {
        "name": artist_name,
        "mbid": (mb or {}).get("mbid") or _ss.get("musicbrainz_id"),
        "type": (mb or {}).get("type", ""),
        "country": (mb or {}).get("country", ""),
        "genres": genres,
        "tags": tags,
        "similar_artists": similar,
        "bio": clean_bio,
        "listeners": _ss.get("lastfm_listeners") or (lfm or {}).get("listeners"),
        # Kept alongside listeners since the harvest sweep: play volume and
        # MB's anti-wrong-entity disambiguation were fetched but dropped here.
        "playcount": (lfm or {}).get("playcount"),
        "disambiguation": (mb or {}).get("disambiguation", ""),
        "rating": (mb or {}).get("rating"),
        "rating_votes": (mb or {}).get("rating_votes"),
        "members": (mb or {}).get("members"),
        "active_years": (mb or {}).get("active_years") or "",
        "area": (mb or {}).get("area") or "",
        "links": (mb or {}).get("links") or {},
        "related": (mb or {}).get("related") or [],
        # SoulSync extras — mood for prompts, deezer_id lets the poster
        # path skip the MB→Deezer bridge. NOT part of embedding_text: the
        # text template stays byte-stable so the index doesn't drift.
        "mood": _ss.get("mood") or None,
        "deezer_id": (_ss.get("external_ids") or {}).get("deezer_id"),
        "metadata_source": "soulsync" if ss else ("mb+lastfm" if (mb or lfm) else "none"),
        "embedding_text": (
            f"{artist_name} — {', '.join(genres[:6])}. "
            f"Tags: {', '.join(tags[:8])}. "
            + (f"Similar to: {', '.join(similar[:5])}. " if similar else "")
            + (clean_bio[:200] if clean_bio else "")
        ),
    }

    # #38b: only write the artist_profile cache in full mode. A fast-mode
    # profile is intentionally not cached here so a subsequent full pass
    # for the same artist sees an empty profile cache + runs MB.
    # Written under the key read above as well as the name key: an mbid
    # caller reads artist_profile:<mbid>, which used to be read but never
    # written, so every mbid-pinned lookup re-fetched. A profile built while
    # one source was down lacks its fields (an MB hit with Last.fm throttled
    # has no tags or bio): kept for a day, not 30, so the next ask fills the gap.
    if not skip_mb:
        days = 1 if transient else 30
        for k in dict.fromkeys((cache_key, f"artist_profile:{artist_name[:60].lower()}")):
            await asyncio.to_thread(_cache_set, k, profile, days)
    return profile


async def enrich_track(title: str, artist: str, album: str = "") -> Optional[dict]:
    """
    Fetch track-level tags from Last.fm.
    Falls back to artist profile if track not found.
    """
    lastfm_key = settings.lastfm_key
    if not lastfm_key:
        return await enrich_artist(artist)

    cache_key = f"track:{artist[:40].lower()}:{title[:40].lower()}"
    cached = await asyncio.to_thread(_cache_get, cache_key)
    if cached:
        return cached["response"]

    # Pass 80b: helper to cache the artist-profile fallback at the *track*
    # cache_key when Last.fm doesn't know the track. Without this, the daily
    # scheduler warmer (`_warm_top_track_metadata`) and the chat track-
    # discussion path (`chat.py:1516`) re-queried Last.fm on every call for
    # any track it didn't know — same sibling bug class as the artist
    # hammer-loop, just at lower amplitude. Caching None instead would have
    # broken chat.py's ``if enr:`` truthy check (line 1520) — the user would
    # silently lose the artist-profile fallback context. So we cache the
    # actual artist fallback. 7-day TTL keeps the door open for Last.fm to
    # add the track later. Footprint cost: a per-track copy of the artist
    # profile (~1-5KB each), bounded by realistic top-N track counts.
    async def _cache_artist_fallback(cacheable: bool = True) -> Optional[dict]:
        fb = await enrich_artist(artist)
        # Never persist an outage: TRANSIENT (an upstream down) or a fallback
        # served because Last.fm itself was throttled or failing.
        if cacheable and fb is not TRANSIENT:
            await asyncio.to_thread(_cache_set, cache_key, fb, 7)
        return fb

    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await lastfm_budget.get(
                client,
                {
                    "method": "track.getInfo",
                    "artist": artist,
                    "track": title,
                    "api_key": lastfm_key,
                    "format": "json",
                    "autocorrect": 1,
                },
            )
        try:
            answer = lastfm_budget.read(r)
        except lastfm_budget.LastfmTransient:
            # Throttled, down or a refused key - often under a 200: serve
            # the fallback without freezing it for a week.
            return await _cache_artist_fallback(cacheable=False)

        track = (answer or {}).get("track") or {}
        if not isinstance(track, dict) or not track:
            return await _cache_artist_fallback()     # error 6: no such track

        tags = lastfm_budget.names(track.get("toptags"), "tag")
        result = {
            "title": title,
            "artist": artist,
            "album": album,
            "tags": tags,
            "genres": tags[:6],
            "duration_ms": track.get("duration"),
            "listeners": track.get("listeners"),
            "playcount": track.get("playcount"),
            "embedding_text": f"{title} by {artist}. Tags: {', '.join(tags[:8])}.",
        }

        await asyncio.to_thread(_cache_set, cache_key, result, 30)
        return result

    except Exception as e:
        log_topup_failure(logger, "[music] track enrich", f"{artist} - {title}", e)
        return await enrich_artist(artist)
