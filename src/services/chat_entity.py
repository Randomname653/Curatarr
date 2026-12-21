"""
Curatarr - chat title recognition
Which library title a chat message names: the exact and one-typo scan over
the user's own *arr library, and the curator's JSON entity extraction for
everything else.
"""

import logging
import re as _re

from src.services.enrichment_state import log_topup_failure
from src.services.ollama_hosts import host_for
from src.services.pc_guard import ollama_client

logger = logging.getLogger(__name__)


_LIB_TITLE_INDEX: dict = {"ts": 0.0, "items": []}
_LIB_TITLE_TTL_S = 600.0
# An EMPTY build (arr caches not filled yet, no arr configured, a failed
# read) is remembered too, just briefly: an uncached empty result made
# every chat turn decode all three arr blobs on the event loop again.
_LIB_TITLE_EMPTY_TTL_S = 60.0


def _norm_for_match(s: str) -> str:
    """Lower case, accents dropped, punctuation to spaces; letters of any
    script stay, so a Japanese or Cyrillic title can match too."""
    import unicodedata
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return _re.sub(r"[\W_]+", " ", s).strip()


def _library_title_index() -> list:
    """[(norm, title, category)] over the user's OWN library (sonarr/radarr/
    lidarr caches), rebuilt at most every 10 minutes. This is deterministic
    ground truth — 20k known names — so extraction can't be defeated by
    phrasing, typos around the title, or non-native grammar."""
    import time as _time
    ttl = _LIB_TITLE_TTL_S if _LIB_TITLE_INDEX["items"] else _LIB_TITLE_EMPTY_TTL_S
    if _time.time() - _LIB_TITLE_INDEX["ts"] < ttl:
        return _LIB_TITLE_INDEX["items"]
    items = []
    try:
        from src.cache.metadata_cache import MetadataCache
        mc = MetadataCache()
        try:
            for svc, cat_default, name_key in (("sonarr", "show", "title"),
                                               ("radarr", "movie", "title"),
                                               ("lidarr", "music", "artistName")):
                hit = mc.get_cache(f"arr_library:{svc}")
                resp = (hit or {}).get("response")
                rows = (resp if isinstance(resp, list)
                        else (resp or {}).get("items_raw") or (resp or {}).get("items") or [])
                for it in rows:
                    if not isinstance(it, dict):
                        continue
                    name = it.get(name_key)
                    if not name:
                        continue
                    cat = cat_default
                    if svc == "sonarr" and "anime" in (it.get("rootFolderPath") or "").lower():
                        cat = "anime"
                    n = _norm_for_match(name)
                    if len(n) >= 4 or (cat == "music" and _caps_short_name(name, n)):
                        items.append((n, name, cat))
        finally:
            mc.close()
    except Exception as e:
        # The failed attempt is stamped below, so this logs once per TTL.
        logger.warning("[chat] library title index failed: %s", e, exc_info=True)
    if items:
        _LIB_TITLE_INDEX.update(ts=_time.time(), items=items)
    else:
        # Keep the last good index (if any) but stamp the attempt, so the
        # next rebuild waits out a TTL instead of running on every turn.
        _LIB_TITLE_INDEX["ts"] = _time.time()
    return _LIB_TITLE_INDEX["items"] or items


def _caps_short_name(name: str, norm: str) -> bool:
    """A 2-3 letter artist written all in capitals ("ALI", "ELO"): matched
    case-exact, so the plain word ("Ali", "air") is no mention."""
    return 2 <= len(norm) < 4 and name.isupper() and norm.isalpha()


_MUSIC_NAMES: dict = {"ts": 0.0, "names": {}}
_MUSIC_MAX_WORDS = 6


def music_artist_names() -> dict:
    """{normalised name: name} of the household's music artists: Lidarr's when
    it is configured, else the Plex music index. Rebuilt at most every 10 minutes."""
    import time as _time
    ttl = _LIB_TITLE_TTL_S if _MUSIC_NAMES["names"] else _LIB_TITLE_EMPTY_TTL_S
    if _time.time() - _MUSIC_NAMES["ts"] < ttl:
        return _MUSIC_NAMES["names"]
    names = {n: t for n, t, cat in _library_title_index() if cat == "music"}
    if not names:
        try:
            from src.services.lyrics import plex_artists
            for a in plex_artists():
                n, name = _norm_for_match(a.get("name") or ""), a.get("name") or ""
                # all lower case ("thrown") or digits only: in a message that is a word, not a name
                if ((len(n) >= 4 or _caps_short_name(name, n))
                        and not n.replace(" ", "").isdigit() and name != name.lower()):
                    names.setdefault(n, a["name"])
        except Exception as e:  # noqa: BLE001 - no music index is no music names
            logger.debug("[chat] plex artist index unreadable: %s", e)
    _MUSIC_NAMES.update(ts=_time.time(), names=names)
    return names


def is_music_artist(title: str) -> bool:
    """True when ``title`` is an artist in the household's music library."""
    return _norm_for_match(title) in music_artist_names()


# words that make a one-word artist name in the same message a music question
_MUSIC_CONTEXT = _re.compile(
    r"\b(music|musik|songs?|lieder|album|alben|albums|tracks?|band|artist|künstler\w*|"
    r"s[äa]nger\w*|singer|rapper|concerts?|konzerte?|awards?|prizes?|\w*preise?|grammys?|"
    r"worked with|collaborat\w*|zusammengearbeitet)\b", _re.I)


def prefer_artist(detected: str | None, artist: str | None, message: str = "") -> str | None:
    """The household artist named in the message (``music_artist_in``) as the
    title when the model found none or only part of it. Without Lidarr the
    library scan holds no music, and "did Artist X win anything?" has no title
    pattern. A one-word name ("Window", "Lantern") counts only next to a music
    word, as small models often answer no title at all for one."""
    if not artist:
        return detected
    if " " in artist.strip() and (not detected or detected.lower() in artist.lower()):
        return artist
    if not detected and _MUSIC_CONTEXT.search(message or ""):
        return artist
    return detected


def anchor_domain(lib_match: tuple[str, str] | None, title: str | None) -> str | None:
    """The domain the cascade starts with: the library title's own category (a
    library anime fetched as a TMDB show lost its anime data), music for an
    artist of the household (a same-named film would win), else None."""
    if not title:
        return None
    if lib_match:
        return lib_match[1] if lib_match[0].lower() == title.lower() else None
    return "music" if is_music_artist(title) else None


def music_artist_in(message: str) -> str | None:
    """The longest library artist the message names in the artist's own
    spelling (case included), or None. A lower-case common word that happens
    to be a band name ("love", "home") is not a mention, nor is a one-word
    name opening the message, where any word is capitalised."""
    names = music_artist_names()
    if not names:
        return None
    tokens = _norm_for_match(message).split()
    best = None
    for size in range(min(_MUSIC_MAX_WORDS, len(tokens)), 0, -1):
        for i in range(len(tokens) - size + 1):
            name = names.get(" ".join(tokens[i:i + size]))
            if not name or (len(name) < 4 and message.isupper()):
                continue
            m = _re.search(rf"(?<!\w){_re.escape(name)}(?!\w)", message)
            if m and (size > 1 or message[:m.start()].strip()):
                if best is None or len(name) > len(best):
                    best = name
        if best:
            return best
    return None


# words that mark a media reference sitting NEXT to a one-word title
_MEDIA_ADJ_WORDS = {
    "movie", "film", "films", "anime", "show", "series", "season", "episode",
    "episodes", "album", "song", "track", "band", "watch", "watched",
    "watching", "seen", "rewatch", "documentary", "serie", "staffel",
    "folge", "geschaut", "gesehen", "schauen",
}


def _match_library_title(message: str) -> tuple[str, str] | None:
    """Longest library title contained verbatim (normalized, word-bounded)
    in the message → (title, category). None when nothing matches.

    Single-word titles are collision bait — a one-word film title
    matched "you shouldn't trust a studio's reputation" and hijacked the
    anchor mid-conversation. A one-word title only counts when the original
    message capitalizes it exactly, quotes it, or names a media word within
    two tokens of it. Multi-word titles stay unconditional."""
    msg = f" {_norm_for_match(message)} "
    if len(msg) < 6:
        return None
    tokens = msg.split()
    best = None
    for n, title, cat in _library_title_index():
        if f" {n} " not in msg:
            continue
        if " " not in n:
            cap = _re.search(rf"\b{_re.escape(title)}\b", message)          # exact case
            quoted = _re.search(rf"[\"'„»]{_re.escape(n)}[\"'“«]", message, _re.I)
            if not cap and not quoted:
                idxs = [i for i, t in enumerate(tokens) if t == n]
                near = any(tokens[j] in _MEDIA_ADJ_WORDS
                           for i in idxs
                           for j in range(max(0, i - 2), min(len(tokens), i + 3)))
                if not near:
                    continue
        if best is None or len(n) > len(best[0]):
            best = (n, title, cat)
    if best:
        return best[1], best[2]
    return _match_library_title_typo(tokens)


# ── one typo in one word of a multi-word title ──────────────────────────────
# A series title with one letter swapped found nothing, the curator was told
# there was no record and said so, although the series and the member's plays
# were in the library. Checked on a whole library: no false
# hits in member messages, most one-typo titles found, none as
# another title, and fast. Only when the exact scan finds
# nothing; a word under six letters must match exactly (a letter off is another
# real word there), and so must a title whose other words are all fillers.
_TYPO_FILLERS = {"the", "a", "an", "of", "and", "to", "in", "on", "my", "no", "de", "la", "le",
                 "der", "die", "das", "is", "it", "for", "with", "at", "i", "you", "me", "we",
                 "be", "or", "s"}
_TYPO_MAX_TOKENS = 200          # a pasted wall of text is not where a title hides
_TYPO_INDEX: dict = {"items": None, "sig": {}, "ks": ()}


def _typo_budget(word: str) -> int:
    return 0 if len(word) < 6 else (1 if len(word) < 9 else 2)


def _typo_distance(a: str, b: str, cap: int) -> int:
    """Edits between two words (a swap of neighbours is one), or cap+1."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    before, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if before and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], before[j - 2] + 1)
        if min(cur) > cap:
            return cap + 1
        before, prev = prev, cur
    return prev[-1]


def _typo_index() -> tuple[dict, tuple]:
    """(k words, position, the other words) -> [(word, title, category)],
    rebuilt with the library index. A leading article is dropped, so "the
    anime ag" and "anime ag" find the same title."""
    items = _library_title_index()
    if _TYPO_INDEX["items"] is not items:
        sig: dict = {}
        for n, title, cat in items:
            words = n.split()
            if len(words) > 2 and words[0] in ("the", "a", "an"):
                words = words[1:]
            if len(words) < 2:
                continue
            for i, w in enumerate(words):
                others = tuple(words[:i] + words[i + 1:])
                if _typo_budget(w) and not all(o in _TYPO_FILLERS for o in others):
                    sig.setdefault((len(words), i, others), []).append((w, title, cat))
        _TYPO_INDEX.update(items=items, sig=sig, ks=tuple(sorted({k for k, _, _ in sig})))
    return _TYPO_INDEX["sig"], _TYPO_INDEX["ks"]


def _bare_words(title: str) -> list:
    """A title's words without a leading article."""
    words = _norm_for_match(title).split()
    return words[1:] if len(words) > 1 and words[0] in ("the", "a", "an") else words


def _match_library_title_typo(tokens: list) -> tuple[str, str] | None:
    """The longest multi-word library title the message names with one
    misspelled word, or None."""
    sig, ks = _typo_index()
    tokens = tokens[:_TYPO_MAX_TOKENS]
    best = None
    for k in ks:
        for s in range(len(tokens) - k + 1):
            win = tokens[s:s + k]
            for i in range(k):
                tok = win[i]
                for w, title, cat in sig.get((k, i, tuple(win[:i] + win[i + 1:])), ()):
                    d = _typo_distance(tok, w, _typo_budget(w))
                    if tok != w and d <= _typo_budget(w):
                        score = (len(" ".join(win)), -d)
                        if best is None or score > best[0]:
                            best = (score, title, cat)
    return (best[1], best[2]) if best else None


# Entity extraction runs on the CURATOR, not the summariser: this is the
# pre-stream of a chat turn, and on a 24 GB card loading the 8B next to the
# idle-resident 20 GB curator made Ollama unload the curator — the turn then
# paid the 8B load, an evict-and-poll of up to 8 s, and a full curator reload
# before its first token. The curator is about to answer this very turn, so
# asking it costs no load at all (it starts warming it when cold). The
# summariser bake's MODE prompt does not exist in the curator bake, hence the
# neutral system message (it overrides the baked persona, as the judge's does).
_ENTITY_SYSTEM = (
    "Extract the single most prominent media title (movie, TV show, anime, "
    "music artist, album or track) the message refers to. Extract the full "
    "proper noun exactly (\"Film B\", not "
    "\"Jesus\"). If no specific media title is named, return an empty title. "
    "Answer with JSON only.")
# Small models (profile "small") often answered no title for a name in plain
# sight; worked examples fix that. Large models picked side names from them, so
# only small ones get them.
_ENTITY_EXAMPLES = (
    'Examples: "Did Artist A ever win a Grammy?" -> {"title": "Artist A"}. '
    '"Mit wem hat Band B zusammengearbeitet?" -> {"title": "Band B"}. '
    '"Is Film C worth watching?" -> {"title": "Film C"}. '
    '"What should I watch tonight?" -> {"title": ""}.')


def entity_system(profile: str | None) -> str:
    """The extraction's system message for a host of ``profile``."""
    return _ENTITY_SYSTEM + ("\n" + _ENTITY_EXAMPLES if profile == "small" else "")


_ENTITY_SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}},
                  "required": ["title"]}
# A cold curator load fits in here; past it the regex fallback answers.
_ENTITY_TIMEOUT_S = 45.0


async def _extract_entity_llm(normalized_query: str) -> str:
    """The raw JSON answer of the curator's entity extraction, or "".

    Holds the GPU slot as INTERACTIVE for the one short call so no background
    job slips in, but never waits for it: when the slot is taken (a deletion
    run, another user's reply) the regex fallback answers instead of queueing
    the pre-stream behind minutes of background work."""
    from src.services.llm_priority import INTERACTIVE, curator_busy, curator_priority
    from src.services.llm_utils import curator_payload
    if curator_busy():
        logger.info("[chat] entity extraction: GPU slot busy — regex fallback")
        return ""
    try:
        async with curator_priority("chat: identifying the title", priority=INTERACTIVE):
            host = host_for("chat")
            async with ollama_client(timeout=_ENTITY_TIMEOUT_S) as client:
                r = await client.post(
                    f"{host.url}/api/chat",
                    json=curator_payload(
                        [{"role": "system", "content": entity_system(getattr(host, "profile", None))},
                         {"role": "user", "content": normalized_query}],
                        temperature=0.0, num_predict=80, fmt=_ENTITY_SCHEMA, host=host),
                )
        if r.status_code == 200:
            return r.json().get("message", {}).get("content", "").strip()
    except Exception as e:
        log_topup_failure(logger, "[chat] entity extraction", normalized_query[:80], e)
    return ""
