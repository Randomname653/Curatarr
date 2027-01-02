"""Verified-data assembly for curator prompts (NO LLM, no network).

``build_verified_data`` assembles the full verified dataset for a title from
the two caches the enrichment pipeline keeps — the polished ``enriched:*``
profile merged with the ``raw:*`` API cache — and ``format_verified_block``
renders it as the prompt block. Feed it wherever the curator reasons about a
title (delete pitch, discussion, re-eval, recommendations) so the model argues
from cached facts instead of a synopsis stub or its own memory.
"""

import logging
from typing import Optional

from src.prompts.shared import VERIFIED_HEAD
from src.cache.metadata_cache import MetadataCache
from src.services import anime_awards
from src.services.llm_utils import scrub_untrusted
from src.services.rating_value import rating_number
from src.services.wikidata import format_wikidata_line, mark_counted_prizes

logger = logging.getLogger(__name__)


def _vd_first(cache, keys: list):
    """First non-empty cached profile dict among ``keys`` (cache-only)."""
    for k in keys:
        try:
            hit = cache.get_cache(k)
        except Exception as e:
            # A cache that cannot be read is not "no profile" - the prompt
            # then goes out without the verified facts.
            logger.warning("[enricher] verified-data cache read failed for %s: %s", k, e)
            hit = None
        if hit:
            resp = hit.get("response")
            if isinstance(resp, dict) and resp:
                return resp
    return None


def build_verified_data(
    title: str,
    media_type: str,
    *,
    tmdb_id=None, tvdb_id=None, anilist_id=None, anidb_id=None,
    plex_rating_key=None,
    cache_id=None, cache=None,
) -> Optional[dict]:
    """Assemble the full VERIFIED dataset for a title from cache — NO LLM, no
    live fetch. Merges the polished ``enriched:*`` profile (themes, keywords,
    mood, plot_summary, director, cast) with the ``raw:*`` API cache (extended
    plot, writer, awards/extra_context, country). Returns None when nothing is
    cached. ``cache`` may be injected so a batch caller opens one handle."""
    owns = cache is None
    if owns:
        cache = MetadataCache()
    try:
        # plex_rating_key here is the arr doc-id ("sonarr:123" / "radarr:456")
        # for library items — and the enrichment pipeline keys EVERY library
        # item's profile under exactly that ("enriched:anime:sonarr:123"). It's
        # the most reliable id we have (an anime may be cached under its
        # anilist_id but NOT its tvdb/tmdb), so include it as a lookup key, not
        # just for the raw_prefetch. Ordered after the hard external ids but
        # before the weak title[:40] fallback.
        id_keys = [v for v in (cache_id, anilist_id, anidb_id, tmdb_id, tvdb_id, plex_rating_key) if v]
        t40 = (title or "")[:40]
        if t40:
            id_keys.append(t40)
        enriched = _vd_first(cache, [f"enriched:{media_type}:{k}" for k in id_keys]) or {}
        # The enriched profile embeds the resolved external ids it was built from.
        # The OMDb-only fields (writer / awards / extended plot) and the Wikipedia
        # significance live on the ID-keyed raw entry (e.g. raw:anime:900001) — a
        # doc-id-only lookup (raw:anime:sonarr:123) misses them, so a deletion-
        # pitch DISCUSSION got a thin profile with no significance/writer even
        # though the data existed. Fold the embedded ids into the raw lookup.
        raw_id_keys = list(id_keys)
        for _f in ("anilist_id", "tmdb_id", "tvdb_id", "anidb_id", "_anilist_id", "_tmdb_id"):
            _v = enriched.get(_f)
            if _v and _v not in raw_id_keys:
                raw_id_keys.append(_v)
        raw_keys = []
        if plex_rating_key:
            raw_keys.append(f"raw_prefetch:{plex_rating_key}")
        raw_keys += [f"raw:{media_type}:{k}" for k in raw_id_keys]
        # Field-level MERGE, not first-hit: the data is fragmented across keys, so
        # take each field from the highest-priority entry that actually has it
        # (doc-id / prefetch win for overview etc.; the id-keyed raw fills in
        # significance + OMDb).
        raw = {}
        for _k in raw_keys:
            _hit = cache.get_cache(_k)
            _resp = _hit.get("response") if _hit else None
            if isinstance(_resp, dict):
                for _fk, _fv in _resp.items():
                    if _fv not in (None, "", [], 0) and raw.get(_fk) in (None, "", [], 0):
                        raw[_fk] = _fv
        if not enriched and not raw:
            return None

        def pick(*vals):
            for v in vals:
                if v not in (None, "", [], 0):
                    return v
            return None

        _music = media_type == "music" or raw.get("media_type") == "music"
        _year = pick(enriched.get("year"), raw.get("year"))
        _imdb_id = pick(raw.get("imdb_id"), enriched.get("imdb_id"))
        _id = (_imdb_details(_imdb_id) if not _music else None) or {}
        _ao = (_anime_offline(raw, anilist_id, pick(enriched.get("title"), raw.get("title"), title),
                              int(_year) if str(_year or "").isdigit() else None)
               if media_type == "anime" else None) or {}

        def _longer_text(*vals):
            best = ""
            for v in vals:
                if isinstance(v, str) and len(v.strip()) > len(best):
                    best = v.strip()
            return best or None

        return {
            "media_type":     media_type,
            "title":          pick(enriched.get("title"), raw.get("title"), title),
            "year":           pick(enriched.get("year"), raw.get("year")),
            "genres":         pick(enriched.get("genres"), raw.get("genres")),
            # Prefer whichever API plot is FULLER — OMDb's "full" plot is
            # sometimes a one-liner that would displace a rich TMDB overview
            # if trusted by source alone — then the LLM plot_summary.
            "plot":           pick(_longer_text(raw.get("overview_extended"), raw.get("overview")), enriched.get("plot_summary")),
            # Alias so the dict is also consumable by chat._build_hidden_context
            # (which reads plot_summary/overview) when cached as a thread anchor.
            "plot_summary":   pick(_longer_text(raw.get("overview_extended"), raw.get("overview")), enriched.get("plot_summary")),
            "themes":         enriched.get("themes"),
            "keywords":       pick(enriched.get("keywords"), raw.get("keywords")),
            "mood":           enriched.get("mood"),
            "director":       pick(enriched.get("director"), raw.get("director")),
            "writer":         raw.get("writer"),
            "source_author":  raw.get("source_author"),
            "source_kind":    raw.get("source_kind"),
            "cast":           pick(enriched.get("cast_top3"), raw.get("cast")),
            # Music has no 0-10 score: its rating is MusicBrainz's 0-5 (mb_rating below).
            "rating":         None if _music else pick(rating_number(raw.get("rating")),
                                                       rating_number(enriched.get("rating"))),
            # Vote MASS next to the score (TMDB vote_count / OMDb imdbVotes):
            # 7.4/10 means something different at 50 votes and at 500k. scored_by is
            # MAL's equivalent (rides the Jikan passthrough); AniList
            # popularity is list-adds, engagement mass rather than votes.
            "vote_count":     pick(raw.get("vote_count"), enriched.get("vote_count")),
            "scored_by":      raw.get("scored_by"),
            "anilist_popularity": raw.get("anilist_popularity"),
            "content_rating": raw.get("content_rating"),
            # IMDb's own rating and vote count (weekly local dataset): the
            # size signal niche titles have even with no article or award.
            "imdb_score":     _imdb(pick(raw.get("imdb_id"), enriched.get("imdb_id"))),
            "country":        raw.get("country"),
            "seasons":        raw.get("seasons"),
            "episodes_total": pick(raw.get("episodes_total"), _ao.get("episodes")),
            "runtime_min":    pick(raw.get("runtime_min"), _ao.get("runtime_min"), _id.get("runtime")),
            # IMDb's datasets ("Lighten API load"): years on air, the crew behind
            # the look and sound, the cast with their roles, each season's rating.
            "imdb_genres":    _id.get("genres"),
            "imdb_years":     _id.get("years"),
            "imdb_crew":      _id.get("crew"),
            "imdb_roles":     _id.get("roles"),
            "imdb_seasons":   _id.get("seasons"),
            "studios":        pick(raw.get("studios"), _ao.get("studios")),
            # The anime database's median score across its sites, format and airing status.
            "anime_score":    _ao.get("score"),
            "anime_format":   _ao.get("format"),
            "airing_status":  _ao.get("status"),
            "studio_note":    _studio_note_for(cache, raw.get("studios")),
            "director_note":  _director_note_for(cache, pick(enriched.get("director"),
                                                             raw.get("director"))),
            "extra_context":  raw.get("extra_context"),
            "source":         pick(enriched.get("source"), raw.get("source")),
            # imdb_id drives the dynamic OMDb top-up (ensure_verified_data);
            # omdb_checked stops it (and the bulk backfill) re-querying.
            "imdb_id":        pick(raw.get("imdb_id"), enriched.get("imdb_id")),
            "omdb_checked":   bool(raw.get("omdb_checked")),
            "ratings_checked": bool(raw.get("ratings_checked")),
            # OMDb full harvest: critic scores + box office (Ratings array)
            "rt_score":       raw.get("rt_score"),
            "metacritic":     raw.get("metacritic"),
            "box_office":     raw.get("box_office"),
            # Wikipedia-sourced cultural/historical significance (archive pillar);
            # significance_checked stops the just-in-time top-up re-querying.
            "significance":         raw.get("significance"),
            "wikidata":             raw.get("wikidata"),
            # Wikidata names only the ceremony for these, so they come apart.
            "anime_prizes":         [] if _music else anime_awards.prizes_of(
                anime_awards.stored(cache), (title, raw.get("title"), enriched.get("title")), _year,
                film=media_type == "movie" or _ao.get("format") == "MOVIE"),
            "significance_checked": bool(raw.get("significance_checked")),
            # Community reception (AniList/MAL/TMDB reviews, condensed);
            # reception_checked stops the just-in-time top-up re-querying.
            "reception":         raw.get("reception"),
            "reception_checked": bool(raw.get("reception_checked")),
            # multi-season awareness: how the LAST season landed (reviews
            # attach to season entries — the finale is invisible from S1)
            "finale_reception":  raw.get("finale_reception"),
            # Typed franchise graph (AniList) + AniDB community tags (weekly
            # offline snapshot); relations_checked gates the light catch-up.
            "relations":         raw.get("relations"),
            "relations_checked": bool(raw.get("relations_checked")),
            "anidb_tags":        raw.get("anidb_tags"),
            "staff":             raw.get("staff"),
            # Music-artist fields (musicbrainz+lastfm).
            "discogs_styles":  _discogs_styles_for(raw),
            "discogs":         _discogs_profile_for(raw) if _music else None,
            "discography":     _discography_for(raw) if _music else None,
            **(_music_more(raw, cache) if _music else {}),
            # Wikidata's genres and the Wikipedia intro (services/wikidata_music)
            "wd_genres":       raw.get("wd_genres") if raw.get("media_type") == "music" else None,
            "wiki_intro":      raw.get("wiki_intro") if raw.get("media_type") == "music" else None,
            "bio":             raw.get("bio"),
            "listeners":       raw.get("listeners"),
            "playcount":       raw.get("playcount"),
            "disambiguation":  raw.get("disambiguation"),
            "artist_type":     raw.get("type") if _music else None,
            # MusicBrainz, harvested: its 0-5 rating with votes, years, home, line-up, tags.
            **(dict(zip(("mb_rating", "mb_rating_votes"), _mb_rating(raw))) if _music
               else {"mb_rating": None, "mb_rating_votes": None}),
            "active_years":    raw.get("active_years") if _music else None,
            "area":            raw.get("area") if _music else None,
            "members":         raw.get("members") if _music else None,
            "mb_tags":         raw.get("tags") if _music else None,
            "similar_artists": raw.get("similar_artists"),
            # ListenBrainz global popularity digest (music only, own field —
            # never merged into the Last.fm listeners count); lb_checked
            # stops the just-in-time top-up re-querying.
            "lb_popularity":   raw.get("lb_popularity") if raw.get("media_type") == "music" else None,
            "lb_checked":      bool(raw.get("lb_checked")),
        }
    finally:
        if owns:
            cache.close()


def _discogs_styles_for(raw: dict) -> Optional[list]:
    """Aggregated Discogs styles for a music artist (local snapshot read)."""
    if (raw or {}).get("media_type") != "music":
        return None
    try:
        from src.services.discogs_offline import artist_styles
        return artist_styles(raw.get("name") or raw.get("title"), raw.get("discogs_artist_id")) or None
    except Exception as e:
        logger.warning("[enricher] Discogs styles read failed for %r: %s",
                       raw.get("name") or raw.get("title"), e)
        return None


def _discogs_profile_for(raw: dict) -> Optional[dict]:
    """The artist's Discogs profile (local dump read): bio, projects, groups, members."""
    try:
        from src.services.discogs_artists import profile_for
        return profile_for(raw.get("name") or raw.get("title"), raw.get("discogs_artist_id"))
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
        logger.debug("[verified] Discogs profile lookup failed: %s", e)
        return None


# A MusicBrainz rating from fewer voters says nothing about the artist.
MB_MIN_VOTES = 3


def _mb_rating(raw: dict) -> tuple:
    """(0-5 rating, votes) for an artist. A cached rating without its vote
    count takes both from the MusicBrainz dump when it is on; with no count
    at all there is no rating, since one vote would read like acclaim."""
    value, votes = raw.get("mb_rating"), raw.get("mb_rating_votes")
    if votes is None:
        try:
            from src.services.mb_offline import by_mbid
            r = (by_mbid(raw.get("mbid")) or {}).get("rating") or {}
            value, votes = r.get("value"), r.get("votes-count")
        except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
            logger.debug("[verified] dump rating lookup failed: %s", e)
            return None, None
    return (value, votes) if value is not None and votes is not None else (None, None)


def _music_more(raw: dict, cache) -> dict:
    """An artist's links to other artists, its albums' critics' lists, and its
    awards, notable works, labels and influences from Wikidata."""
    out: dict = {"related": raw.get("related") or None}
    try:
        from src.services import mb_offline
        if raw.get("mbid"):
            if not out["related"]:
                from src.services.music_metadata import related_artists
                out["related"] = related_artists((mb_offline.by_mbid(raw["mbid"]) or {}).get("relations"))
            out["album_lists"] = mb_offline.album_lists(raw["mbid"])
    except Exception as e:  # noqa: BLE001 - missing lines, not a failed profile
        logger.debug("[verified] dump relations lookup failed: %s", e)
    try:
        from src.services.wikidata_music_facts import for_artist
        out["wd_music"] = for_artist(raw, cache)
    except Exception as e:  # noqa: BLE001 - missing lines, not a failed profile
        logger.debug("[verified] Wikidata music lookup failed: %s", e)
    return out


def _discography_for(raw: dict) -> Optional[list]:
    """The artist's studio albums from the MusicBrainz dump, when it is on."""
    try:
        from src.services.mb_offline import discography
        return discography(raw.get("mbid")) or None
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
        logger.debug("[verified] discography lookup failed: %s", e)
        return None


def _director_note_for(cache, director) -> Optional[str]:
    """Cached director-reputation note (sync read; fetch is JIT-only)."""
    if not director or not isinstance(director, str):
        return None
    try:
        from src.services.studio_notes import get_director_note_cached
        return get_director_note_cached(director.split(",")[0].strip(), cache)
    except Exception as e:
        logger.warning("[enricher] director-note cache read failed for %r: %s", director, e)
        return None


def _studio_note_for(cache, studios) -> Optional[str]:
    """First cached studio-reputation note for this title's studios (sync
    read only — fetching happens in ensure_verified_data / the walker)."""
    if not studios:
        return None
    try:
        from src.services.studio_notes import get_studio_note_cached
        for s in (studios if isinstance(studios, list) else [studios])[:2]:
            note = get_studio_note_cached(s, cache)
            if note:
                return note
    except Exception as e:
        logger.warning("[enricher] studio-note cache read failed for %r: %s", studios, e)
    return None


def _anime_offline(raw: dict, anilist_id, title, year) -> Optional[dict]:
    """The anime database's own facts for an anime: the score across its
    sites, studios, format, airing status, episode length. None when unknown."""
    try:
        from src.services.anime_offline import lookup
        hit = lookup(anilist_id=anilist_id or raw.get("anilist_id"), mal_id=raw.get("mal_id"),
                     title=title, year=year if isinstance(year, int) else None)
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
        logger.debug("[verified] anime snapshot lookup failed: %s", e)
        return None
    if not hit:
        return None
    return {"score": hit.get("score_median"), "studios": hit.get("studios") or None,
            "format": hit.get("type"), "status": hit.get("status"),
            "episodes": hit.get("episodes"),
            "runtime_min": round(hit["duration_s"] / 60) if hit.get("duration_s") else None}


def _imdb_details(imdb_id) -> Optional[dict]:
    try:
        from src.services.imdb_details import details
        return details(imdb_id)
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
        logger.debug("[verified] IMDb details lookup failed: %s", e)
        return None


def _imdb(imdb_id) -> Optional[dict]:
    """{"rating", "votes"} from the local IMDb dataset, None when unknown."""
    try:
        from src.services.imdb_ratings import lookup
        hit = lookup(imdb_id)
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed profile
        logger.debug("[verified] IMDb lookup failed: %s", e)
        return None
    return {"rating": hit[0], "votes": hit[1]} if hit else None


def format_verified_block(data: Optional[dict], *, header: str = None, judge: bool = False) -> str:
    """Render the verified dataset as a curator-facing prompt block. Empty fields
    are omitted; the header forbids invention beyond what's listed. "" if no data."""
    if not data:
        return ""
    lines = [header or VERIFIED_HEAD]
    # ONE renderer feeds the chat, the judge and every pitch — so this is
    # where third-party text is marked as data (prompts.shared.UNTRUSTED_RULE
    # in the system prompts says what the markers mean) and scrubbed of
    # markup / role markers / special tokens before it meets a model.
    lines.append("<<<UNTRUSTED_SOURCE:metadata>>>")

    def add(label, val, cap=None):
        if val in (None, "", [], 0):
            return
        if isinstance(val, list):
            val = ", ".join(str(v) for v in val if v)
        # One field per line: a line break in a value would let the value
        # write a field of its own (scan_verdict reads score lines by label).
        val = " ".join(scrub_untrusted(val).split())
        if not val:
            return
        if cap and len(val) > cap:
            val = val[:cap].rsplit(" ", 1)[0] + "…"
        lines.append(f"  {label}: {val}")

    _type_label = {
        "show": "TV series", "anime": "Anime (TV series)",
        "movie": "Film", "music": "Music artist",
    }.get(data.get("media_type"))
    add("Type", _type_label)
    add("Title", data.get("title"))
    add("Year", data.get("year"))
    add("Genres", data.get("genres"))
    add("Creator/Writer", data.get("writer"))
    # Named separately from the screenwriter on purpose: "adapted from a novel
    # by X" is a different, and usually stronger, pedigree claim than who wrote
    # the script. Judging an adaptation on the adapter alone reads a novelist's
    # work as an anonymous genre piece.
    if data.get("source_author"):
        add(f"Adapted from ({(data.get('source_kind') or 'source').lower()}) by",
            data["source_author"])
    add("Director", data.get("director"))
    add("Director note", data.get("director_note"), cap=350)
    cast = data.get("cast")
    add("Cast", cast[:4] if isinstance(cast, list) else cast)
    add("Staff", data.get("staff"))
    add("Themes", data.get("themes"))
    add("Keywords", data.get("keywords"))
    add("Mood", data.get("mood"))
    add("Country", data.get("country"))
    # Format facts: the curator argues about commitment/pacing, so it needs
    # to know when a title is e.g. a short single season.
    if data.get("episodes_total"):
        fmt = f"{data['episodes_total']} episodes x {data['runtime_min']} min" \
            if data.get("runtime_min") else f"{data['episodes_total']} episodes"
        if data.get("seasons"):
            fmt = f"{data['seasons']} season(s), {fmt}"
        add("Format", fmt)
    elif data.get("runtime_min"):
        # Movies never enter the episodes branch; their length prints here.
        try:
            add("Runtime", f"{int(data['runtime_min'])} min")
        except (TypeError, ValueError):
            pass
    add("Studio", data.get("studios"))
    if data.get("media_type") in ("show", "anime"):
        add("On air", data.get("imdb_years"))
    _crew = {k: v for k, v in (data.get("imdb_crew") or {}).items() if k not in ("Director", "Writing")}
    add("Look and sound (IMDb)", "; ".join(f"{k}: {', '.join(v[:2])}" for k, v in _crew.items()), cap=400)
    if not judge:               # who plays whom helps a talk, not a keep-or-cut verdict
        add("Roles (IMDb)", (data.get("imdb_roles") or [])[:6], cap=400)
    _seasons = data.get("imdb_seasons") or []
    if len(_seasons) > 1:
        add("IMDb by season", ", ".join(f"S{n} {r:.1f}" for n, r, _v in _seasons[:12]))
    if data.get("anime_format") not in (None, "", "TV", "UNKNOWN"):
        add("Anime format", data["anime_format"])
    if data.get("airing_status") in ("ONGOING", "UPCOMING"):
        add("Status", data["airing_status"].lower())
    if data.get("anime_score"):
        try:
            add("Anime sites' score", f"{float(data['anime_score']):.1f}/10 (median across the anime sites)")
        except (TypeError, ValueError):
            pass
    add("Studio note", data.get("studio_note"), cap=350)
    add("Notable", mark_counted_prizes(str(data.get("extra_context") or "")))
    # rating can be a CONTENT rating string for anime ("PG-13 - Teens 13 or
    # older") — that rendered as "PG-13 - Teens 13 or older/10". Only format
    # numeric scores as N/10.
    try:
        _score = f"{float(data.get('rating')):g}/10"
        # Consensus mass turns the score into evidence: 7.4 from 24,193
        # votes and 7.4 from 51 votes are different facts. TMDB/OMDb votes
        # first, MAL's scored_by as the anime fallback; AniList popularity
        # is list-adds — engagement, not votes — so it gets honest wording.
        _votes = None
        for _vc in (data.get("vote_count"), data.get("scored_by")):
            try:
                if int(_vc) > 0:
                    _votes = int(_vc)
                    break
            except (TypeError, ValueError):
                continue
        if _votes:
            _score += f" ({_votes:,} votes)"
        else:
            try:
                _pop = int(data.get("anilist_popularity"))
                if _pop > 0:
                    _score += f" (on {_pop:,} AniList lists)"
            except (TypeError, ValueError):
                pass
        add("Rating", _score)
    except (TypeError, ValueError):
        add("Content rating", data.get("rating"))
    # OMDb's Rated (MPAA/TV) — distinct from the numeric score above and
    # from anime content-rating strings that ride the `rating` field.
    add("Content rating", data.get("content_rating"))
    _im = data.get("imdb_score")
    if isinstance(_im, dict) and _im.get("votes"):
        add("IMDb", f"{float(_im['rating']):g}/10 ({int(_im['votes']):,} votes)")
    critics = []
    if data.get("rt_score"):
        critics.append(f"Rotten Tomatoes {data['rt_score']}")
    if data.get("metacritic") not in (None, "", "N/A"):
        critics.append(f"Metacritic {data['metacritic']}/100")
    add("Critics", ", ".join(critics) if critics else None)
    add("Box office", data.get("box_office"))
    # music-artist lines (all None for video docs, so they simply don't print)
    add("Artist type", data.get("artist_type"))
    # MB's disambiguation is the anti-wrong-entity anchor ("UK rock band"
    # vs a same-named folk act) — grounds which entity is being judged.
    add("Disambiguation", data.get("disambiguation"))
    add("Active", data.get("active_years"))
    add("From", data.get("area"))
    _dg = data.get("discogs") or {}
    if data.get("members"):
        from src.services.music_metadata import format_members
        add("Members", format_members(data["members"], limit=8), cap=400)
    else:
        add("Members", _dg.get("members"), cap=400)
    add("Also in (Discogs)", _dg.get("groups"), cap=300)
    add("Other names and projects (Discogs)", _dg.get("aliases"), cap=300)
    add("Tags (MusicBrainz)", (data.get("mb_tags") or [])[:10])
    try:
        if data.get("mb_rating") and int(data.get("mb_rating_votes") or 0) >= MB_MIN_VOTES:
            add("MusicBrainz rating", f"{float(data['mb_rating']):g}/5 ({int(data['mb_rating_votes'])} votes)")
    except (TypeError, ValueError):
        pass
    add("Studio albums (MusicBrainz)", data.get("discography"), cap=500)
    _wdm = data.get("wd_music") or {}
    add("On record", _wdm.get("on_record"), cap=400)
    add("Critics' lists (MusicBrainz)", data.get("album_lists"), cap=500)
    add("Notable works (Wikidata)", _wdm.get("works"), cap=300)
    add("Labels (Wikidata)", _wdm.get("labels"), cap=200)
    add("Influenced by (Wikidata)", _wdm.get("influences"), cap=300)
    add("Related artists (MusicBrainz)", data.get("related"), cap=400)
    add("Styles (Discogs)", data.get("discogs_styles"))
    add("Genres (Wikidata)", data.get("wd_genres"))
    if data.get("listeners"):
        try:
            _community = f"{int(data['listeners']):,} Last.fm listeners"
            # Play VOLUME separates a broad-but-casual audience from a
            # smaller one that actually lives in the catalogue.
            try:
                _plays = int(data.get("playcount"))
                if _plays > 0:
                    _community += f", {_plays:,} plays"
            except (TypeError, ValueError):
                pass
            add("Community", _community)
        except (TypeError, ValueError):
            add("Community", data.get("listeners"))
    lb = data.get("lb_popularity")
    if isinstance(lb, dict) and lb.get("total_listens"):
        _lb_line = (f"{lb['total_listens']:,} catalogue listens across "
                    f"{lb.get('n_release_groups', 0)} release groups")
        _lb_top = (lb.get("albums") or [None])[0]
        if _lb_top and _lb_top.get("name"):
            _lb_line += (f"; top album '{_lb_top['name']}' "
                         f"{_lb_top.get('listeners', 0):,} listeners")
        add("Global listening (ListenBrainz)", _lb_line)
    _lp_label, _lp_text = _lyrics_line(data.get("lyrics"))
    if _lp_label:
        add(_lp_label, _lp_text, cap=700)
    sim = data.get("similar_artists")
    add("Similar artists", sim[:8] if isinstance(sim, list) else sim)
    add("Bio", data.get("bio"), cap=650)
    if not data.get("bio") and not data.get("wiki_intro"):
        add("Bio (Discogs)", _dg.get("profile"), cap=650)
    if data.get("wiki_intro") and data.get("wiki_intro") != data.get("bio"):
        add("Wikipedia", data.get("wiki_intro"), cap=650)
    add("Significance", data.get("significance"), cap=600)
    # Wikidata facts sit NEXT to the distilled prose, never inside it. They are
    # statements from a graph, so they need no summarising and carry no risk of
    # a model rewriting them; keeping them separate also makes it obvious to a
    # reader which line was distilled and which was simply looked up.
    if data.get("wikidata"):
        add("On record", format_wikidata_line(data["wikidata"]), cap=400)
    if data.get("anime_prizes"):
        add("Anime prize", "won " + ", ".join(data["anime_prizes"]))
    add("Community reception", data.get("reception"), cap=900)
    add("Finale reception", data.get("finale_reception"), cap=700)
    rels = data.get("relations")
    if rels and isinstance(rels, list):
        add("Franchise", "; ".join(
            f"{r.get('type')}: {r.get('title')}" + (f" ({r['year']})" if r.get("year") else "")
            for r in rels if isinstance(r, dict) and r.get("title")))
    add("AniDB tags", data.get("anidb_tags"), cap=400)
    _mt = data.get("media_type")
    if _mt in ("show", "anime"):
        # Series editions: which cut is on disk, whether AniDB
        # knows an uncensored version — a fact from Sonarr and the offline
        # snapshot, never from prose. This is the formatter: only `data`
        # is in scope here.
        try:
            from src.services.editions import edition_by_title, edition_line
            _edl = edition_line(edition_by_title(data.get("title"), _mt))
            if _edl:
                add("Edition", _edl, cap=400)
        except Exception as e:
            logger.warning("[enricher] edition line failed for %r: %r",
                           data.get("title"), e, exc_info=True)
    add("Plot", data.get("plot"), cap=700)
    lines.append("<<<END_UNTRUSTED_SOURCE>>>")
    return "\n".join(lines)


def _lyrics_line(lp) -> tuple:
    """(label, text) for the verified block, or (None, None) without a profile:
    the profile sentence, the themes, the explicit flag, and how many tracks
    it rests on — the curator names that basis when it argues from it."""
    if not isinstance(lp, dict) or not lp.get("lyrical_profile"):
        return None, None
    b = lp.get("based_on") or {}
    text = str(lp["lyrical_profile"]).strip()
    if lp.get("themes"):
        text += " Themes: " + ", ".join(str(x) for x in lp["themes"][:8]) + "."
    text += " Explicit: " + ("yes" if lp.get("explicit") else "no") + "."
    return f"Lyrics ({b.get('with_text', '?')} of {b.get('tracks', '?')} tracks on file)", text
