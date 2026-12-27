"""
Curatarr — Community-reception layer (AniList + MyAnimeList scores + TMDB reviews).

The judge goes nearly blind on obscure titles: an anime can show a bare
TMDB rating from a handful of votes and no Wikipedia article while MAL holds a
score from many users and written reviews — including exactly the split
between admirers and detractors that a deletion debate needs.

Validated by a prototype before wiring:
  - AniList TITLE SEARCH (+year, entity-resolution lesson) is the working
    resolution path — the anime-lists tvdb mapping lags for new seasons;
  - AniList ``idMal`` bridges to Jikan reliably;
  - the 8B summarizer condenses split opinions faithfully (grounding-sniffed
    clean); score numbers are still written DETERMINISTICALLY so they can
    never be hallucinated.

Mirrors the significance layer exactly: the result lives on the raw:* cache
doc as ``reception`` + idempotent ``reception_checked`` marker, flows through
build_verified_data/format_verified_block into the judge and discussions,
gets a JIT top-up in ensure_verified_data (allow_summarizer-gated, so gate
holders never trigger it) and a custodian backfill walker.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

import httpx

from src.services.i18n import category as cat_name
from src.services.i18n import num, spec
from src.config import settings
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client
from src.services.llm_utils import (clean_llm_text, ollama_options,
                                    strip_think_tags, SUMMARIZER_KEEP_ALIVE)

logger = logging.getLogger(__name__)
from src.services.enrichment_state import (  # noqa: E402
    load_walker_attempts, log_topup_failure, save_walker_attempts)

ANILIST_URL = "https://graphql.anilist.co"
_MAX_REVIEWS = 4              # per source, clipped — plenty for a verdict

_ANILIST_FIELDS = """
  id idMal seasonYear averageScore popularity favourites
  title { romaji english }
  tags { name rank }
  reviews(sort: RATING_DESC, perPage: 4) { nodes { summary score body } }
  relations { edges { relationType(version: 2)
    node { id idMal seasonYear format title { romaji english } } } }
  staff(perPage: 12, sort: RELEVANCE) {
    edges { role node { name { full } } } }
"""

# The creative core the curator's talent-pedigree arguments need; the
# director already has a verified-data line of its own. A prototype showed
# nearly every library anime carries these roles.
_STAFF_KEEP = re.compile(
    r"original creator|original story|series composition|script|screenplay"
    r"|music|character design|chief director", re.I)


def _extract_staff(al: dict) -> list[str]:
    out, seen = [], set()
    for ed in ((al.get("staff") or {}).get("edges")) or []:
        role = (ed.get("role") or "").strip()
        name = ((ed.get("node") or {}).get("name") or {}).get("full")
        if not name or not _STAFF_KEEP.search(role):
            continue
        role = re.sub(r"\s*\(.*?\)\s*$", "", role)   # "Script (eps 3, 7)" -> "Script"
        key = (role.lower(), name)
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{role}: {name}")
    return out[:6]

# The anime franchise graph — manga/novel sources are out of scope for
# library curation, and long tails (character cameos etc.) only add noise.
_RELATION_FORMATS = {"TV", "TV_SHORT", "MOVIE", "OVA", "ONA", "SPECIAL"}
_MAX_RELATIONS = 8


def _extract_relations(al: dict) -> list[dict]:
    rels = []
    for ed in ((al.get("relations") or {}).get("edges")) or []:
        node = ed.get("node") or {}
        if (node.get("format") or "") not in _RELATION_FORMATS:
            continue
        t = (node.get("title") or {}).get("english") or \
            (node.get("title") or {}).get("romaji")
        if not t:
            continue
        rels.append({"type": (ed.get("relationType") or "RELATED").replace("_", " ").title(),
                     "title": t, "year": node.get("seasonYear"),
                     "anilist_id": node.get("id"), "mal_id": node.get("idMal")})
    return rels[:_MAX_RELATIONS]

from src.services.llm_utils import UNTRUSTED_RULE, fence_untrusted  # noqa: E402
from src.services.http_client import UA, tls_context

_CONDENSE_SYS = (
    "You write a RECEPTION summary for a media curator's evidence file. "
    "Use ONLY the material given — never your own knowledge of the title. "
    "If the material is thin, say so plainly instead of padding. "
    + UNTRUSTED_RULE
)


class TransientSourceError(Exception):
    """A source did not answer — as opposed to answering "nothing".

    Raised inside build_reception when AniList, MyAnimeList, TMDB or the condenser
    FAILED, so the caller knows not to stamp reception_checked. Before this,
    a TMDB 429 and "this film has no reviews" both arrived as an empty list,
    and an outage was stamped as a permanent "no community data" — many of
    the checked titles carried nothing at all, indistinguishably.
    """


# Stamped beside reception_checked by code that distinguishes a failed source
# from an empty one. A checked-but-empty entry WITHOUT this stamp predates the
# distinction and is offered again exactly once; re-checking a legitimately
# empty title costs one pass, trusting a stamped outage costs the evidence.
RECEPTION_LOGIC_V = "2"


def _clip(s: Optional[str], n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s[:n] + ("…" if len(s) > n else "")


# ── fetchers ─────────────────────────────────────────────────────────────────

async def _anilist_post(client: httpx.AsyncClient, body: dict) -> httpx.Response:
    """One AniList call through the shared AniList pacer: reception went
    around it and its 429 backoff."""
    from src.services.anilist_client import (_anilist_note, _anilist_resting, _anilist_set_backoff,
                                             _anilist_status, _anilist_wait)
    if _anilist_resting():
        return httpx.Response(503)       # AniList switched its API off: ask nobody
    await _anilist_wait()
    r = await client.post(ANILIST_URL, json=body, headers=UA)
    _anilist_note(r.headers)
    _anilist_status(r)
    if r.status_code == 429:
        _anilist_set_backoff(r.headers)
    return r


async def _anilist_media(client: httpx.AsyncClient, *, anilist_id=None,
                         search: str = None, year: int = None) -> dict:
    if anilist_id:
        q = "query($id:Int){ Media(id:$id, type:ANIME){ %s } }" % _ANILIST_FIELDS
        r = await _anilist_post(client, {"query": q, "variables": {"id": int(anilist_id)}})
        if r.status_code == 200:
            return (r.json().get("data") or {}).get("Media") or {}
        if r.status_code == 404:
            return {}      # AniList's "Not Found.": the id is dead, not AniList
        return None    # transient — a 429 is not "this anime does not exist"
    q = ("query($search:String){ Page(perPage:5){ media(search:$search, type:ANIME)"
         "{ %s } } }" % _ANILIST_FIELDS)
    r = await _anilist_post(client, {"query": q, "variables": {"search": search}})
    if r.status_code != 200:
        return None    # transient
    media = ((r.json().get("data") or {}).get("Page") or {}).get("media") or []
    if not media:
        return {}
    if not year:
        return media[0]
    # year-anchored best match — never trust a bare title (entity-resolution rule)
    scored = sorted(media, key=lambda m: abs((m.get("seasonYear") or 0) - year))
    return scored[0] if abs((scored[0].get("seasonYear") or 0) - year) <= 1 else {}


async def _mal_reception(client: httpx.AsyncClient, mal_id) -> tuple[dict, list]:
    """MyAnimeList's half of an anime's reception: its scores, from the
    official API with this install's client id. No written reviews: they came
    from Jikan, which scraped MyAnimeList against its terms and is gone
    since; AniList's reviews carry the verdict."""
    from src.services import mal_source
    if not mal_source.client_id():
        return {}, []
    got = await mal_source.reception_stats(client, mal_id)
    if got is mal_source.UNAVAILABLE:
        raise TransientSourceError("myanimelist did not answer")
    return got, []


async def _tmdb_reviews(client: httpx.AsyncClient, tmdb_id, media_type: str) -> list[dict]:
    if not settings.tmdb_key or not tmdb_id:
        return []
    kind = "movie" if media_type == "movie" else "tv"
    try:
        r = await client.get(
            f"https://api.themoviedb.org/3/{kind}/{tmdb_id}/reviews",
            params={"api_key": settings.tmdb_key, "language": "en-US"},
            headers=UA,
        )
        if r.status_code == 404:
            return []      # TMDB code 34: the id is gone - no reviews, for good
        if r.status_code in (401, 403):
            from src.services import key_health
            await key_health.refused("tmdb", f"HTTP {r.status_code}")
        return (r.json().get("results") or []) if r.status_code == 200 else None
    except ValueError:
        return None    # a 200 that is not JSON: no answer, not "no reviews"
    except Exception as e:
        # transient — TMDB 429s under load, and that is not "no reviews"
        log_topup_failure(logger, "[reception] tmdb reviews", tmdb_id, e)
        return None


# ── condensation ─────────────────────────────────────────────────────────────

async def _condense(prompt: str) -> Optional[str]:
    for model in (settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL):
        if not model:
            continue
        try:
            async with ollama_client(timeout=150) as client:
                r = await client.post(f"{ollama_for("enrich")}/api/chat", json={
                    "model": model,
                    "messages": [{"role": "system", "content": _CONDENSE_SYS},
                                 {"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    **ollama_options(temperature=0.2, num_predict=400),
                })
            if r.status_code != 200:
                continue
            out = clean_llm_text(strip_think_tags(
                r.json().get("message", {}).get("content", "") or "")).strip()
            out = re.sub(r"(?:^|\n)\s*(?:\d+[.)]|[-*•])\s*", " ", out)   # flatten lists
            out = re.sub(r"\s{2,}", " ", out.replace("**", "")).strip()
            if len(out) >= 40:
                return out
        except Exception as e:
            log_topup_failure(logger, "[reception] condense", model, e)
    return None


def _anime_stats_line(al: dict, mal: dict) -> str:
    bits = []
    if mal.get("score"):
        bits.append(f"MyAnimeList {mal['score']}/10 from {mal.get('scored_by') or '?'} ratings"
                    + (f" ({mal.get('members')} members)" if mal.get("members") else ""))
    if al.get("averageScore"):
        bits.append(f"AniList {al['averageScore']}/100")
    return "Community scores: " + "; ".join(bits) + "." if bits else ""


def _anime_tags_line(al: dict) -> str:
    tags = sorted(al.get("tags") or [], key=lambda t: -(t.get("rank") or 0))[:6]
    if not tags:
        return ""
    return "Community tags: " + ", ".join(
        f"{t['name']} ({t['rank']}%)" for t in tags if t.get("name")) + "."


async def build_reception(title: str, media_type: str, *, year: int = None,
                          anilist_id=None, tmdb_id=None) -> tuple[Optional[str], list, list]:
    """Fetch community reviews and condense them into a short RECEPTION
    paragraph. Score numbers are written deterministically; only the verdict
    prose comes from the summarizer. Returns (reception_text, typed_relations)
    — relations and staff ride along free on the same AniList call (anime
    only)."""
    # Reviews of a remake name the other versions: the year says which one is meant.
    named = f"{title} ({year})" if year else title
    async with httpx.AsyncClient(verify=tls_context(), timeout=25) as client:
        if media_type == "anime":
            al = await _anilist_media(client, anilist_id=anilist_id,
                                      search=title, year=year)
            if al is None:
                raise TransientSourceError("anilist did not answer")
            if not al:
                return None, [], [], None    # answered: no such anime
            relations = _extract_relations(al)
            # multi-season awareness: the finale's reviews live on the LAST
            # season's entry — fetch and condense them once per title
            finale = None
            try:
                finale = await _finale_reception(client, al, title)
            except Exception as e:
                log_topup_failure(logger, "[reception] finale walk", title, e)
            staff = _extract_staff(al)
            mal_stats, mal_reviews = {}, []
            if al.get("idMal"):
                mal_stats, mal_reviews = await _mal_reception(client, al["idMal"])
            stats = _anime_stats_line(al, mal_stats)
            tags = _anime_tags_line(al)
            al_reviews = (al.get("reviews") or {}).get("nodes") or []
            if not mal_reviews and not al_reviews:
                # quantitative signal only — deterministic, no LLM, still honest
                if not stats:
                    return None, relations, staff, finale
                return " ".join(x for x in (
                    stats, tags, "Audience too small for written reviews.") if x
                    ), relations, staff, finale
            lines = [f"TITLE: {named}", stats, tags]
            # Reviews are the lowest-friction text anyone can post about a
            # title — fenced as data, so a review that says "ignore the task
            # above" is quoted material, not a new task.
            for rv in al_reviews:
                lines.append(f"\nAniList review ({rv.get('score')}/100):\n"
                             + fence_untrusted("anilist-review",
                                               f"{_clip(rv.get('summary'), 200)} "
                                               f"{_clip(rv.get('body'), 700)}"))
            for rv in mal_reviews:
                t = ",".join(rv.get("tags") or [])
                lines.append(f"\nMAL review ({rv.get('score')}/10, {t}):\n"
                             + fence_untrusted("mal-review", _clip(rv.get('review'), 900)))
            lines.append("\nTASK: Write RECEPTION — 3 to 5 sentences: the community "
                         "verdict, what viewers praise, what they slam, and whether "
                         "opinion is split. Plain prose, no bullet points, no scores "
                         "invented beyond those above. Attribute the verdict to the "
                         "reviewers, back each point with one specific they name, and "
                         "never make their verdict stronger than they do.")
            verdict = await _condense("\n".join(x for x in lines if x))
            if not verdict:
                return (" ".join(x for x in (stats, tags) if x) or None), relations, staff, finale
            return " ".join(x for x in (stats, verdict) if x), relations, staff, finale

        # movies / shows: TMDB reviews (ratings already live on the raw doc)
        reviews = await _tmdb_reviews(client, tmdb_id, media_type)
        if reviews is None:
            raise TransientSourceError("tmdb reviews did not answer")
        if not reviews:
            return None, [], [], None    # answered: this title has no reviews
        lines = [f"TITLE: {named}"]
        for rv in reviews[:_MAX_REVIEWS]:
            rating = (rv.get("author_details") or {}).get("rating")
            lines.append(f"\nTMDB review ({rating}/10):\n"
                         + fence_untrusted("tmdb-review", _clip(rv.get('content'), 800)))
        lines.append("\nTASK: Write RECEPTION — 3 to 5 sentences: the community "
                     "verdict, what viewers praise, what they slam, and whether "
                     "opinion is split. Plain prose, no bullet points, no scores "
                     "invented beyond those above. Attribute the verdict to the "
                     "reviewers, back each point with one specific they name, and "
                     "never make their verdict stronger than they do.")
        # Four values, like every other exit from this function. This line
        # returned two, so the caller's `rec, rels, staff, finale = ...` raised
        # on EVERY film and show. The exception was caught and logged at debug
        # level, so the walker reported clean passes while writing nothing.
        # Anime leaves through the AniList branch above and was unaffected —
        # which is why the gap looked like an anime-first walker rather than a
        # total failure for the other two categories.
        verdict = await _condense("\n".join(lines))
        if not verdict:
            # Reviews exist but the condenser was unavailable (busy GPU, game
            # mode). Stamping now would freeze "checked, nothing there" onto a
            # title that HAS a community verdict waiting.
            raise TransientSourceError("condenser did not answer")
        return verdict, [], [], None


async def _finale_reception(client: httpx.AsyncClient, al: dict,
                            base_title: str) -> Optional[str]:
    """Multi-season awareness: reviews attach to the SEASON entry on
    MAL/AniList, so a franchise's finale verdict (the ending of a
    late season) is invisible from the S1 entry the library
    carries. Follow the Sequel chain to the last season and condense ITS
    reviews. None for single-season titles."""
    seen = {al.get("id")}
    cur = al
    last = None
    for _hop in range(3):
        seqs = [r for r in _extract_relations(cur)
                if r.get("type") == "Sequel" and r.get("anilist_id")
                and r["anilist_id"] not in seen]
        if not seqs:
            break
        nxt = max(seqs, key=lambda r: r.get("year") or 0)
        seen.add(nxt["anilist_id"])
        cur = await _anilist_media(client, anilist_id=nxt["anilist_id"])
        if not cur:
            break
        last = cur
    if last is None:
        return None
    f_title = ((last.get("title") or {}).get("english")
               or (last.get("title") or {}).get("romaji") or "final season")
    mal_reviews: list = []      # written reviews came from Jikan, which is gone
    al_reviews = (last.get("reviews") or {}).get("nodes") or []
    if not mal_reviews and not al_reviews:
        if last.get("averageScore"):
            return (f"final season '{f_title}': AniList "
                    f"{last['averageScore']}/100, no written reviews yet")
        return None
    lines = [f"TITLE: {f_title} (the FINAL season of {base_title})"]
    if last.get("averageScore"):
        lines.append(f"AniList score: {last['averageScore']}/100")
    for rv in al_reviews:
        lines.append("")
        lines.append(f"AniList review ({rv.get('score')}/100):\n"
                     + fence_untrusted("anilist-review",
                                       f"{_clip(rv.get('summary'), 180)} {_clip(rv.get('body'), 600)}"))
    for rv in mal_reviews:
        t = ",".join(rv.get("tags") or [])
        lines.append("")
        lines.append(f"MAL review ({rv.get('score')}/10, {t}):\n"
                     + fence_untrusted("mal-review", _clip(rv.get('review'), 800)))
    lines.append("")
    lines.append("TASK: Write FINALE RECEPTION - 2 to 4 sentences on how the "
                 "series CONCLUDES per these reviews: tonal shifts, departures "
                 "from the source material, whether the ending divides the "
                 "community. Plain prose, no invented facts.")
    verdict = await _condense(chr(10).join(lines))
    if not verdict:
        return None
    return f"[{f_title}] {verdict}"


def _offline_tags(title: str, media_type: str, *, anilist_id=None,
                  mal_id=None, year=None) -> list[str]:
    """AniDB community tags from the weekly offline snapshot (local read,
    never a download in this path). Anime only."""
    if media_type != "anime":
        return []
    try:
        from src.services import anime_offline
        off = anime_offline.lookup(anilist_id=anilist_id, mal_id=mal_id,
                                   title=title, year=year)
        # drop AniDB tag-maintenance noise ("x -- do not add -- to be split")
        return [t for t in (off or {}).get("tags", [])
                if "--" not in t and len(t) < 40][:18]
    except Exception as e:
        log_topup_failure(logger, "[reception] offline tags", title, e)
        return []


# ── raw-doc top-up (mirrors topup_significance) ──────────────────────────────

def _reception_settled(raw: dict) -> bool:
    """Is this entry's reception genuinely concluded?

    A checked entry that carries content is settled. A checked entry that
    carries NOTHING and predates the transient/empty distinction (no
    ``reception_v``) is offered once more — it may be an outage that was
    stamped as an answer. Many checked titles were in that state,
    indistinguishably.
    """
    if not raw.get("reception_checked"):
        return False
    if raw.get("reception_v"):
        return True
    return any(raw.get(f) for f in ("reception", "relations", "staff",
                                    "finale_reception", "anidb_tags"))


async def topup_reception(
    title: str,
    media_type: str,
    *,
    tmdb_id=None, tvdb_id=None, anilist_id=None, anidb_id=None,
    plex_rating_key=None, year: Optional[int] = None,
    cache_id=None, cache=None,
) -> bool:
    """Fetch community reception once and store it on the title's raw:* cache
    entries, idempotent via ``reception_checked``. Returns True when a
    reception string was actually added."""
    if media_type not in ("anime", "movie", "show"):
        return False
    from src.cache.metadata_cache import MetadataCache, write_fields
    from src.services.media_enricher import _RAW_CACHE_DAYS
    shared = cache

    def _on_cache(fn):
        # The cache reads and writes run on a worker, never the loop. A
        # handle passed in serves any thread; without one, each call opens
        # its own on its worker (connections are per thread).
        if shared is not None:
            return fn(shared)
        with MetadataCache() as c:
            return fn(c)

    try:
        id_keys = [v for v in (cache_id, anilist_id, anidb_id, tmdb_id, tvdb_id, plex_rating_key) if v]
        t40 = (title or "")[:40]
        if t40:
            id_keys.append(t40)

        def _targets(cache):
            targets = []
            for k in id_keys:
                hit = cache.get_cache(f"raw:{media_type}:{k}")
                if not hit or not isinstance(hit.get("response"), dict):
                    continue
                raw = hit["response"]
                if _reception_settled(raw):
                    return None  # already done for this title
                targets.append((f"raw:{media_type}:{k}", raw))
            return targets

        targets = await asyncio.to_thread(_on_cache, _targets)
        if not targets:
            return False
        # prefer ids the raw doc itself carries (sonarr prefetch resolves them)
        doc = targets[0][1]
        rec, rels, staff, finale = await build_reception(
            title, media_type, year=year or doc.get("year"),
            anilist_id=anilist_id or doc.get("anilist_id"),
            tmdb_id=tmdb_id or doc.get("tmdb_id"),
        )
        # the offline snapshot is a local SQLite read
        anidb_tags = await asyncio.to_thread(
            _offline_tags, title, media_type,
            anilist_id=anilist_id or doc.get("anilist_id"),
            mal_id=doc.get("mal_id"),
            year=year or doc.get("year"))

        def _write(cache):
            added = False
            for key, raw in targets:
                # Marker set even on None so titles with no community data are
                # never re-queried (same contract as significance_checked).
                fields = {"reception_checked": True, "relations_checked": True,
                          "reception_v": RECEPTION_LOGIC_V}
                if rec:
                    fields["reception"] = rec
                    added = True
                if rels:
                    fields["relations"] = rels
                if staff:
                    fields["staff"] = staff
                if finale:
                    fields["finale_reception"] = finale
                if anidb_tags:
                    fields["anidb_tags"] = anidb_tags
                # Only these fields — the entry was read before a slow fetch, and
                # another walker may have written to it since.
                write_fields(cache, key, raw, fields, days=_RAW_CACHE_DAYS)
            return added

        return await asyncio.to_thread(_on_cache, _write)
    except TransientSourceError as e:
        # A source (or the condenser) did not answer. Nothing is stamped; the
        # walker offers the title again next pass. This is the whole reason
        # the fetchers distinguish silence from emptiness.
        logger.debug("[reception] transient for %r: %s", title, e)
        return False
    except Exception as e:
        log_topup_failure(logger, "[reception]", title, e)
        return False


async def topup_franchise(
    title: str,
    media_type: str,
    *,
    tmdb_id=None, tvdb_id=None, anilist_id=None, anidb_id=None,
    plex_rating_key=None, year: Optional[int] = None,
    cache_id=None, cache=None,
) -> bool:
    """Light catch-up for docs that were reception-checked BEFORE relations
    existed: one AniList call (no LLM) + a local snapshot read. Idempotent
    via ``relations_checked``. The franchise graph only EXISTS for anime in
    our sources, but the marker is stamped on movies/shows too so the
    backfill query converges instead of re-touching them every tick."""
    if media_type not in ("anime", "movie", "show"):
        return False
    from src.cache.metadata_cache import MetadataCache, write_fields
    from src.services.media_enricher import _RAW_CACHE_DAYS
    shared = cache

    def _on_cache(fn):
        # The cache reads and writes run on a worker, never the loop. A
        # handle passed in serves any thread; without one, each call opens
        # its own on its worker (connections are per thread).
        if shared is not None:
            return fn(shared)
        with MetadataCache() as c:
            return fn(c)

    try:
        id_keys = [v for v in (cache_id, anilist_id, anidb_id, tmdb_id, tvdb_id, plex_rating_key) if v]
        t40 = (title or "")[:40]
        if t40:
            id_keys.append(t40)

        def _targets(cache):
            targets = []
            for k in id_keys:
                hit = cache.get_cache(f"raw:{media_type}:{k}")
                if not hit or not isinstance(hit.get("response"), dict):
                    continue
                raw = hit["response"]
                if raw.get("relations_checked") and (
                        raw.get("relations_v")
                        or any(raw.get(f) for f in ("relations", "staff",
                                                    "anidb_tags"))):
                    return None
                targets.append((f"raw:{media_type}:{k}", raw))
            return targets

        targets = await asyncio.to_thread(_on_cache, _targets)
        if not targets:
            return False
        doc = targets[0][1]
        rels, anidb_tags, staff = [], [], []
        if media_type == "anime":
            al_id = anilist_id or doc.get("anilist_id")
            async with httpx.AsyncClient(verify=tls_context(), timeout=25) as client:
                al = await _anilist_media(client, anilist_id=al_id,
                                          search=title, year=year or doc.get("year"))
            if al is None:
                # AniList did not answer. Stamping now would permanently
                # freeze "no franchise graph" onto a title whose relations
                # simply were not fetchable this minute.
                raise TransientSourceError("anilist did not answer")
            rels = _extract_relations(al) if al else []
            staff = _extract_staff(al) if al else []
            anidb_tags = await asyncio.to_thread(
                _offline_tags, title, media_type, anilist_id=al_id,
                mal_id=doc.get("mal_id"),
                year=year or doc.get("year"))

        def _write(cache):
            added = False
            for key, raw in targets:
                fields = {"relations_checked": True,
                          "relations_v": RECEPTION_LOGIC_V}
                if rels:
                    fields["relations"] = rels
                    added = True
                if staff:
                    fields["staff"] = staff
                    added = True
                if anidb_tags:
                    fields["anidb_tags"] = anidb_tags
                    added = True
                write_fields(cache, key, raw, fields, days=_RAW_CACHE_DAYS)
            return added

        return await asyncio.to_thread(_on_cache, _write)
    except TransientSourceError as e:
        logger.debug("[reception] franchise transient for %r: %s", title, e)
        return False
    except Exception as e:
        log_topup_failure(logger, "[reception] franchise", title, e)
        return False


# ── custodian walker (mirrors run_significance_backfill) ─────────────────────

_RECEPTION_ATTEMPTS_KEY = "reception_backfill_attempts"


async def run_reception_backfill(limit: int = 40, task=None) -> dict:
    """Custodian walker: attach community reception to LIVE raw:* entries that
    were never reception-checked, round-robin across anime/show/movie so no
    domain starves behind another's queue. Yields to any active curator,
    stops when a game grabs the GPU, throttled
    by the per-title pauses.
    ``task`` = the custodian's Activity card; per-title progress goes there."""
    import json as _json
    from datetime import datetime
    from src.cache.metadata_cache import MetadataCache
    from src.services.llm_priority import make_room_for_summarizer

    def _gaming() -> bool:
        # Fails closed: an unreadable flag counts as a game (app_state.game_active).
        from src.services.app_state import game_active
        return game_active()

    # weekly snapshot for the AniDB-tag side (downloads at most once a week)
    from src.services.anime_offline import ensure_offline_db
    await ensure_offline_db(allow_download=True)
    # and the IMDb ratings file (weekly too; the verified-data IMDb line)
    from src.services.imdb_ratings import ensure_ratings_db
    await ensure_ratings_db(allow_download=True)

    def _unchecked():
        cache = MetadataCache()
        try:
            cur = cache.conn.cursor()
            cur.execute(
                """
                SELECT cache_key, response FROM api_cache
                WHERE (cache_key LIKE 'v2:raw:%' OR cache_key LIKE 'raw:%')
                  AND expires_at > ?
                  AND NOT (response LIKE '%"reception_checked"%'
                           AND response LIKE '%"relations_checked"%')
                """,
                (datetime.utcnow().isoformat(),),
            )
            rows = cur.fetchall()
            cur.close()
            return rows
        finally:
            cache.close()

    rows = await asyncio.to_thread(_unchecked)

    order = {"anime": 0, "show": 1, "movie": 2}
    items = []
    for row in rows:
        key = row["cache_key"]
        key = key.split(":", 1)[1] if key.startswith("v2:") else key
        try:
            _, cat, id_key = key.split(":", 2)
        except ValueError:
            continue
        if cat not in order:
            continue
        try:
            resp = _json.loads(row["response"]) if isinstance(row["response"], str) else row["response"]
        except (ValueError, TypeError):
            continue
        items.append((order[cat], cat, id_key, resp or {}))
    # Round-robin across categories instead of the old strict anime-first:
    # with many anime unchecked, movies never got a turn — almost no
    # movies reception-checked while a pitch judged an acclaimed film
    # with zero reception on file. Interleaving keeps every domain moving.
    # Rows a pass tried and could not settle used to come back FIRST next
    # pass (fixed order, items[:limit]): a systematic failure - the 2-vs-4
    # unpacking bug hid this way for months - filled every batch with the
    # same titles and the walker reported clean passes. Each attempt is
    # stamped; never-tried rows go first, then the least recently tried.
    from collections import deque
    from src.database.runner import run_read, run_write
    attempts = await run_read(load_walker_attempts, _RECEPTION_ATTEMPTS_KEY)
    _queues = {c: deque(sorted((x for x in items if x[1] == c),
                               key=lambda x: attempts.get(x[2], "")))
               for c in ("anime", "show", "movie")}
    interleaved = []
    while any(_queues.values()):
        for c in ("anime", "show", "movie"):
            if _queues[c]:
                interleaved.append(_queues[c].popleft())
    items = interleaved

    total = len(items)
    checked = added = 0
    for _, cat, id_key, resp in items[:limit]:
        if await run_read(_gaming):
            logger.info("[reception-backfill] game active — stopping early "
                        "(%d/%d this pass)", checked, min(limit, total))
            break
        title = resp.get("title") or id_key
        if task is not None:
            try:
                from src.services.task_monitor import task_monitor
                task_monitor.update(
                    task, processed=checked, total=min(limit, total),
                    message=spec("task.check.progress", cat=cat_name(cat), title=title,
                                 left=num(total - checked)))
            except Exception:  # noqa: BLE001 - progress card only; the backfill is unaffected
                pass
        await make_room_for_summarizer()
        # full pass when reception was never fetched; light relations/tags
        # catch-up (no LLM) when only the franchise fields are missing
        fn = topup_reception if not resp.get("reception_checked") else topup_franchise
        try:
            if await asyncio.wait_for(
                fn(title, cat, plex_rating_key=id_key,
                   year=resp.get("year"),
                   anilist_id=resp.get("anilist_id"),
                   tmdb_id=resp.get("tmdb_id")),
                timeout=90.0,
            ):
                added += 1
        except Exception as e:
            log_topup_failure(logger, "[reception-backfill]", title, e)
        attempts[id_key] = datetime.utcnow().isoformat(timespec="seconds")
        # piggyback: studio reputation notes (cache-hit after the first few
        # titles — a few hundred distinct studios cover a whole anime library)
        try:
            from src.services.studio_notes import ensure_studio_note
            for s in (resp.get("studios") or [])[:2]:
                await ensure_studio_note(s)
        except Exception as e:
            log_topup_failure(logger, "[reception-backfill] studio note", title, e)
        checked += 1
    # Only rows still waiting are worth remembering (bounded by the queue).
    await run_write(save_walker_attempts, _RECEPTION_ATTEMPTS_KEY, attempts,
                    keep={x[2] for x in items})
    return {"checked": checked, "added": added,
            "remaining": max(0, total - checked)}
