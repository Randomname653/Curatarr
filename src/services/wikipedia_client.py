"""Wikipedia: the significance distiller and the raw article read.

``fetch_significance`` answers documented significance as a string, ``""``
for a definitive nothing (no matching article, or the distiller said NONE)
and ``None`` for anything transient — callers stamp only the first two.
``fetch_wikipedia_summary`` hands the deletion discussion the article text
itself. Both resolve the article by IMDb id first, then by name behind the
same-name guard.
"""
import asyncio
import hashlib
import logging
import re
from typing import Optional

import httpx

from src.services.enrichment_state import log_topup_failure
from src.services.http_client import USER_AGENT, tls_context
from src.services.llm_utils import (SUMMARIZER_KEEP_ALIVE, clean_llm_text, ollama_options,
                                    scrub_untrusted, strip_think_tags)
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client

logger = logging.getLogger(__name__)


def _wiki_hit_matches(query_title: str, hit_title: str, media_type: str) -> bool:
    """True when a Wikipedia search hit is plausibly the SAME work as the queried
    title. Guards against same-name collisions — Wikipedia ranks the most POPULAR
    same-name entity first, so a blind ``hits[0]`` resolved "Show C"
    to a same-named pop act, and "Show D anime" to a video game. Requires the hit's base title (sans the "(…)"
    disambiguator) to equal the queried title, and rejects a cross-medium
    disambiguator ("(album)" for a film, "(film)" for music, …)."""
    import re as _re
    def _norm(s: str) -> str:
        s = _re.sub(r"\s*\([^)]*\)\s*$", "", s or "")          # drop trailing (disambiguator)
        # keep word boundaries: the reorder check below compares word
        # multisets, which needs words to survive normalisation
        return _re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    nq, nh = _norm(query_title), _norm(hit_title)
    if not nq:
        return False
    if nq != nh:
        # Same words, different order, still the same work: the English
        # localisation of Japanese titles swaps surname/given-name order —
        # the library says "Title of A B", Wikipedia files
        # "Title of B A", and an order-sensitive equality kept
        # a reachable article invisible to significance AND to the deletion
        # discussion's deep read. Word-multiset equality accepts the
        # reorder while different words still fail.
        if sorted(nq.split()) != sorted(nh.split()):
            return False
    m = _re.search(r"\(([^)]*)\)\s*$", hit_title or "")
    disambig = (m.group(1).lower() if m else "")
    cross = {
        "movie": ("album", "song", "single", "band", "musician", "singer", "video game"),
        "anime": ("album", "song", "single", "band", "musician", "singer", "video game"),
        "show":  ("album", "song", "single", "band", "musician", "singer", "video game", "film"),
        "music": ("film", "television series", "tv series", "video game", "anime", "manga", "novel"),
    }.get(media_type, ())
    return not any(w in disambig for w in cross)


_SIG_VOCAB = re.compile(
    r"award|prize|nominat|record|guinness|influen|acclaim|best.sell|classic"
    r"|milestone|legacy|landmark|box.office|bomb|flop|canon|adapted into"
    r"|first (?:anime|film|series|game)|genre.defin"
    # documented depiction of serious historical/systemic subject matter —
    # e.g. a residential-school arc (institutional genocide,
    # church-run colonization) never reached the significance line because
    # the vocabulary only knew awards and milestones
    r"|genocide|coloniz|residential school|boarding school|slaver|atrocit"
    r"|massacre|internment|holocaust|censor|banned|controvers", re.I)


def _significance_slice(extract: str, lead_chars: int = 2500,
                        budget: int = 7000) -> str:
    """Lead + the paragraphs that actually carry significance vocabulary,
    within ``budget`` — instead of the first N chars of a long article."""
    lead = extract[:lead_chars]
    out = [lead]
    used = len(lead)
    for para in extract[lead_chars:].split("\n"):
        p = para.strip()
        if not p or not _SIG_VOCAB.search(p):
            continue
        take = p[:1200]
        if used + len(take) > budget:
            break
        out.append(take)
        used += len(take)
    return "\n".join(out)


_CAST_LINE = re.compile(r"\b[A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+)+\s+as\s+[A-Z]")


def _looks_like_cast_list(text: str) -> bool:
    """True when the text is a Wikipedia cast section rather than significance.

    "Name Name as Character" repeated is a character list, whatever the
    distiller called it. Three or more is not a passing mention: an article
    that genuinely discusses a performance names one or two roles in prose.
    """
    return len(_CAST_LINE.findall(text or "")) >= 3


# The distillation contract, kept as a module constant so its VERSION can be
# derived from it. A significance value is only as good as the prompt that
# produced it, and values were stamped "checked" forever: a title distilled
# under an earlier, weaker version of these rules kept that answer for good.
# Hashing the text means any future edit here retires the old answers by
# itself, with no constant to remember to bump.
_SIGNIFICANCE_PROMPT = """[MODE: SIGNIFICANCE EXTRACTION]
State the documented historical / cultural significance of "{title}" using ONLY the encyclopedia text below.

Significance means the text EXPLICITLY documents at least one of: awards or nominations; being a genuine first / landmark / genre-defining work; documented influence on later works; a major commercial milestone (best-selling, record-breaking, a very long run, many adaptations); canonical / "classic" status; or the work depicting / examining a serious historical atrocity or systemic injustice (genocide, colonization, residential/boarding-school systems, slavery, internment) — only when the text explicitly describes that as part of the work, and name WHAT it depicts.

These are NOT significance — if the text has only these, there is none: cast or crew names; filming location, production company or funding body; premiere date or platform; a creator's debut; being called "high-profile"; or the plot.

STRICT RULES:
- Output ONLY the significant facts themselves, as plain prose. NEVER explain your reasoning, mention "the rules" / "qualifying" / "documented milestone", say what does or does not count, or narrate your own filtering (NO "but these are not listed as…", "thus the only qualifying significance is…", "per the rules…"). Just state the facts, or NONE.
- Use ONLY facts in the text. Do NOT add evaluative words like "pioneering", "landmark", "acclaimed", "influential", "seminal" unless the text itself uses that word about THIS work.
- Do NOT editorialise or extrapolate (no "part of a surge", "signifies investment", "marks a shift", etc.).
- 1-3 plain sentences, prose only, no lists or headings.
- If the text documents no real significance (only production facts, cast, or plot), output exactly: NONE

TEXT:
{extract}"""

# Which article the distiller was handed matters as much as what it was told to
# do with it: a perfect prompt over the wrong page yields a confident "NONE".
# So the stamp covers the retrieval rules as well, and tightening them retires
# the answers they produced — the same self-retiring trick, one layer deeper.
_SIG_RETRIEVAL_VERSION = "5"   # 5: word-order-tolerant hit match (JP name reorder)
                               # 3: the library's title searched alongside the
                               #    enriched one
                               # 4: the article resolved from the IMDb id via
                               #    its Wikidata sitelink, before any name

_SIG_PROMPT_VERSION = hashlib.sha1(
    (_SIGNIFICANCE_PROMPT + _SIG_RETRIEVAL_VERSION).encode("utf-8"),
    usedforsecurity=False,
).hexdigest()[:8]

# Wikipedia states what a subject IS in its opening sentence. Scanning far past
# it was the whole bug: the article on a historical street gang mentions the
# television series it inspired somewhere in its first 1,500 characters, so a
# search for the show accepted a page about the real criminals, and the
# distiller — correctly — reported no significance.
_SIG_LEAD_CHARS = 300

# The guard only knew "may refer to". Wikipedia's disambiguation pages also open
# "usually refers to" and "most commonly refers to", both of
# which sailed through and were distilled as though they were the work.
_DISAMBIG = re.compile(
    r"\b(?:may|can|usually|commonly|most commonly|also)\s+refers?\s+to\b", re.I)


_WIKI_API = "https://en.wikipedia.org/w/api.php"


def _wiki_error(r) -> str:
    """The MediaWiki error code a 200 carries, or "" for a real answer."""
    try:
        body = r.json()
    except ValueError:
        return ""          # not JSON: the caller's own reading decides
    err = body.get("error") if isinstance(body, dict) else None
    if not err:
        return ""
    code = str((err or {}).get("code") or "error") if isinstance(err, dict) else "error"
    logger.debug("[wikipedia] error %s in a 200", code)
    return code


async def _wiki_get(client, params: dict, *, tries: int = 3):
    """One Wikipedia API call that respects being told to slow down.

    Every other rate-limited enrichment source has a throttle — TMDB raises
    a transient error carrying Retry-After, AniList holds a shared backoff
    timestamp. Wikipedia had none, which was survivable while one walker asked
    one question at a time and stops being so the moment several backfills run
    at once. A 429 answered without waiting is not a miss, and must never be
    read as one.

    Returns the last response, so callers keep their own status handling; a
    network-level failure returns None, which they already treat as transient.
    So does a 200 whose body is an ``error`` (maxlag, ratelimited, an
    internal error): MediaWiki answers those with a 200, and read as "no
    hits" they stamped a title "no article" for good.
    """
    delay = 1.0
    for attempt in range(tries):
        try:
            r = await client.get(_WIKI_API, params=params)
        except Exception:
            if attempt == tries - 1:
                return None
            await asyncio.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 200 and _wiki_error(r):
            if attempt == tries - 1:
                return None
        elif r.status_code not in (429, 503) or attempt == tries - 1:
            return r
        try:
            wait = float(r.headers.get("Retry-After", "") or delay)
        except ValueError:
            wait = delay
        await asyncio.sleep(min(wait, 30.0))
        delay *= 2
    return None


async def fetch_significance(
    title: str, media_type: str = "movie", year: Optional[int] = None,
    also_known_as: tuple = (), imdb_id: Optional[str] = None,
) -> Optional[str]:
    """Fetch a title's CULTURAL / HISTORICAL significance from Wikipedia and
    distil it by SUMMARISING the fetched text — never from model memory.

    This is the "archive pillar" knowledge the curator lacks: it reasons only
    from thin synopsis metadata, so it dismissed a landmark title as mere
    nostalgia, and when asked directly it confidently INVENTED a wrong
    creator. Grounding the significance in a real, fetched
    source — exactly like the plot grounding — gives it the facts without the
    hallucination.

    TRI-STATE return (an acclaimed thriller sat permanently
    significance-less because a transient failure was stamped as checked):
      str  — documented significance,
      ""   — DEFINITIVE nothing (no matching article, or the distiller read
             the article and said NONE) → caller may stamp checked,
      None — TRANSIENT failure (Wikipedia/summarizer error) → caller must
             NOT stamp; the walker retries next pass.
    """
    hint = {"anime": "anime", "movie": "film", "show": "television series",
            "music": "band musician"}.get(media_type, "")
    # The name a title is enriched under is not the name Wikipedia files it
    # under. Anime especially: the cache row for "Anime V: The Sequel
    # Subtitle" (the library's title, which IS the article's name) carries
    # the romanised "Romanised Anime V" inside — and the exact-match guard below
    # rightly refuses to bridge two different names, so the search could never
    # succeed. Every known name of THIS work gets a turn; names of OTHER works
    # (recommendations, franchise siblings) must never be passed here.
    def _nkey(n):
        return "".join(c for c in n.lower() if c.isalnum())
    names = [title]
    for aka in also_known_as:
        if aka and aka.strip() and _nkey(aka) not in {_nkey(n) for n in names}:
            names.append(aka.strip())
    # medium plausibility for the DIRECT-title lookup below: the exact page
    # exists but could be a same-named stranger, so its opening must read
    # like the right kind of entity before we trust it.
    plaus = {
        "music": re.compile(r"musician|band|singer|composer|record (?:producer|label)"
                            r"|DJ|discograph", re.I),
        "movie": re.compile(r"\bfilm\b|\bmovie\b", re.I),
        "show": re.compile(r"television|tv series|streaming series", re.I),
        "anime": re.compile(r"anime|manga|television", re.I),
    }.get(media_type)
    try:
        # Wikipedia's API rejects generic / browser-spoofing User-Agents with a
        # 403 — it requires a descriptive UA that includes a contact/URL.
        async with httpx.AsyncClient(verify=tls_context(), timeout=20, headers={
            "User-Agent": USER_AGENT
        }) as client:
            extract = ""
            # The strongest identity first: the IMDb id names the Wikidata
            # entity and the entity names its article. No guessing, so none of
            # the name guards below apply — a sitelinked article cannot be a
            # same-named stranger. This finds articles whose name carries a
            # disambiguator such as "(film)" or "(TV series)", which no name
            # lookup can guess. Many titles the name path would stamp empty
            # have their article reachable this way.
            if imdb_id:
                from src.services.wikidata import resolve_enwiki_article
                article = await resolve_enwiki_article(imdb_id)
                if article:
                    article, _, fragment = article.partition("#")
                    exa = await _wiki_get(client, {
                        "action": "query", "prop": "extracts", "explaintext": 1,
                        "redirects": 1, "titles": article, "format": "json",
                    })
                    if exa is None or exa.status_code != 200:
                        return None    # transient — the article exists, we know it
                    # one series of a collection article: its section, not
                    # the other entries' awards and reception
                    extract = _page_extract(exa, fragment)
                # article == "" (no entity / no enwiki page) falls through to
                # the name path — a page can exist without a sitelink; None
                # (transient) falls through too rather than failing the title.
            # DIRECT title lookup next: coded names ("Q7X3") drown in keyword
            # search — the hint pushed the actual article out of the top 5
            # while the exact page sat there all along. Each known name of the
            # work gets a turn before falling back to search.
            for name in names:
                if extract:
                    break
                ex0 = await _wiki_get(client, {
                    "action": "query", "prop": "extracts", "explaintext": 1,
                    "redirects": 1, "titles": name, "format": "json",
                })
                if ex0 is None or ex0.status_code != 200:
                    continue
                cand = _page_extract(ex0)
                if (len(cand) >= 300
                        and not _DISAMBIG.search(cand[:200])
                        and (plaus is None
                             or plaus.search(cand[:_SIG_LEAD_CHARS]))):
                    extract = cand
                if extract:
                    break
            if not extract:
                searched = False
                for name in names:
                    sr = await _wiki_get(client, {
                        "action": "query", "list": "search",
                        "srsearch": f"{name} {hint}".strip(),
                        "format": "json", "srlimit": 5,
                    })
                    if sr is None or sr.status_code != 200:
                        continue
                    searched = True
                    hits = sr.json().get("query", {}).get("search", [])
                    # Pick the first hit whose article title actually MATCHES
                    # one of this work's names — NOT a blind hits[0], which
                    # resolves same-name collisions to whatever entity
                    # Wikipedia ranks most popular.
                    page = next((h["title"] for h in hits
                                 if any(_wiki_hit_matches(n, h["title"], media_type)
                                        for n in names)), None)
                    if not page:
                        continue
                    ex = await _wiki_get(client, {
                        "action": "query", "prop": "extracts", "explaintext": 1,
                        "redirects": 1, "titles": page, "format": "json",
                    })
                    if ex is None or ex.status_code != 200:
                        # The tri-state was built because a transient failure
                        # once stamped a title significance-less for good.
                        # The search leg above learned that; this leg had not —
                        # a 429 here fell through to the "no substance" return
                        # below and became a permanent verdict.
                        return None
                    extract = _page_extract(ex)
                    if extract:
                        break
                if not searched:
                    return None    # transient — no search attempt succeeded
                if not extract:
                    logger.debug("[significance] no Wikipedia hit matched %r (%s)",
                                 names, media_type)
                    return ""      # definitive — search worked, nothing matches
            if not extract or len(extract) < 120:
                return ""      # definitive — page exists but has no substance
            # The blind [:7000] cut dropped the exact paragraphs significance
            # lives in: a film's record-breaking box-office flop
            # sits in Reception/Legacy PAST the 7k mark of a 16k article, so
            # the distiller only ever saw production trivia and said NONE.
            # Keep the lead, then cherry-pick paragraphs carrying
            # significance vocabulary, within the same total budget.
            extract = _significance_slice(extract)
    except Exception as e:
        log_topup_failure(logger, "[significance] Wikipedia", title, e)
        return None

    # Scrubbed, not fenced: the template above is hashed into the cache
    # stamp, so changing it would retire every distilled answer; the scrub
    # removes markup / role markers / special tokens from the article text
    # without touching the template.
    prompt = _SIGNIFICANCE_PROMPT.format(title=title, extract=scrub_untrusted(extract))
    # The summariser model is configured (and patched by tests and benches) on
    # media_enricher; read it there at call time so there is one value, not a copy.
    from src.services import media_enricher
    try:
        async with ollama_client(timeout=60) as client:
            r = await client.post(f"{ollama_for("enrich")}/api/chat", json={
                "model": media_enricher.SUMMARIZER_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                # One-off distill: no Ollama 5m default holding 5 GB of VRAM
                # the next chat turn's curator_start then has to evict.
                "keep_alive": SUMMARIZER_KEEP_ALIVE,
                **ollama_options(temperature=0.1, num_predict=400),
            })
        if r.status_code != 200:
            return None
        out = clean_llm_text(strip_think_tags(
            r.json().get("message", {}).get("content", "") or ""
        )).strip()
        import re as _re
        # The 8B summariser ignores "prose only" and emits headers, a meta
        # preamble, numbered/bulleted lists, or a trailing echoed "NONE". Clean
        # all of those down to the leading prose.
        out = _re.sub(r"^\s*\*\*[^\n]*\*\*\s*\n+", "", out)                       # leading **header**
        out = _re.sub(r"^\s*(?:the text|this (?:text|article|entry)|here(?:'s| is))"
                      r"[^\n:]{0,90}:\s*\n*", "", out, flags=_re.I)               # meta preamble
        out = _re.split(r"\n\s*(?:\*\*|Key\s[Pp]oints|Key\s[Ee]vidence|Conclusion\b)",
                        out, maxsplit=1)[0]                                       # drop trailing block
        out = _re.sub(r"(?:^|\n)\s*(?:\d+[.)]|[-*•])\s*", " ", out)              # flatten list items (incl. leading)
        out = _re.sub(r"\s*\bNONE\b.*$", "", out, flags=_re.I | _re.S)           # trailing echoed NONE
        out = _re.sub(r"\s{2,}", " ", out.replace("**", "")).strip()
    except Exception as e:
        log_topup_failure(logger, "[significance] distill", title, e)
        return None
    if not out or out.upper().startswith("NONE") or len(out) < 20:
        return ""              # definitive — the distiller read it and said NONE
    if _looks_like_cast_list(out):
        # The prompt already forbids returning cast or crew names, and the
        # distiller still handed back a verbatim Wikipedia "Cast" section
        # ("X as Character, Y as Character, …"). A prose rule cannot enforce
        # this; a shape check can. Recorded as "checked, nothing found" so the
        # walker does not burn the article again — the archive pillar is
        # better off knowing it has nothing than reading a character list as
        # cultural standing.
        logger.info("[significance] discarded a cast list for %r", title)
        return ""
    return out


_YEAR_RE = re.compile(r"\b(18|19|20)\d{2}\b")


def _year_fits(page_title: str, year: Optional[int]) -> Optional[bool]:
    """What a hit's "(… film)" disambiguator says about the year: True when it
    names ``year``, False when it names another one, None when it names none."""
    if not year:
        return None
    m = re.search(r"\(([^)]*)\)\s*$", page_title or "")
    years = {int(y.group()) for y in _YEAR_RE.finditer(m.group(1))} if m else set()
    if not years:
        return None
    return int(year) in years


def _lead_names_year(extract: str, year: int) -> bool:
    """The article's opening names the year (or the next: festival premieres,
    release-year drift) - "is a 1962 American romantic comedy"."""
    return any(str(y) in extract[:600] for y in (year, year + 1, year - 1))


def _fragment_section(extract: str, fragment: str) -> str:
    """The lead plus the one section a redirect points at ("An Anthology:
    Part Two" -> "An Anthology#Part Two"). The whole collection article put
    the plots and casts of other series into one series' deletion talk. The section runs to the next heading of its own level; an
    article without that heading comes back whole."""
    import re as _re
    want = " ".join(fragment.replace("_", " ").split()).casefold()
    heads = list(_re.finditer(r"(?m)^(={2,6})\s*(.+?)\s*\1\s*$", extract))
    hit = next((h for h in heads if " ".join(h.group(2).split()).casefold() == want), None)
    if hit is None:
        return extract
    level = len(hit.group(1))
    end = next((h.start() for h in heads if h.start() > hit.start() and len(h.group(1)) <= level),
               len(extract))
    lead = extract[:heads[0].start()].rstrip() if heads else ""
    return (lead + "\n\n" + extract[hit.start():end].strip()).strip()


def _page_extract(resp, fragment: str = "") -> str:
    """The extract of an extracts-query answer, cut to the section that the
    article name's own fragment or a section redirect points at. Both the
    discussion's read and the significance read go through here."""
    query = resp.json().get("query", {})
    fragment = fragment or next((r.get("tofragment") for r in query.get("redirects") or []
                                 if r.get("tofragment")), "")
    for _pid, pdata in (query.get("pages") or {}).items():
        extract = pdata.get("extract") or ""
        return _fragment_section(extract, fragment) if fragment else extract
    return ""


_PLOT_HEAD = re.compile(r"^==\s*(Plot|Plot summary|Synopsis|Story|Premise)\s*==\s*$",
                        re.IGNORECASE | re.MULTILINE)
_TOP_HEAD = re.compile(r"^==[^=].*==\s*$", re.MULTILINE)


def split_wiki_plot(extract: str, max_chars: int = 6000) -> tuple[str, str, bool]:
    """(plot, the article without it, plot_complete) from a plain-text
    Wikipedia extract; ("", extract, False) when it has no plot section.

    The discussion carried two plots: the metadata's one-paragraph teaser
    (the setup) and the article's full plot inside a long excerpt. The
    curator read the teaser as the story and judged a film without its
    ending. The full plot becomes its own block; ``plot_complete`` is False
    when the extract was cut inside it, so the label never claims an ending
    that isn't there."""
    m = _PLOT_HEAD.search(extract or "")
    if not m:
        return "", extract or "", False
    nxt = _TOP_HEAD.search(extract, m.end())
    end = nxt.start() if nxt else len(extract)
    plot = extract[m.end():end].strip()
    complete = bool(nxt) or len(extract) < max_chars
    rest = (extract[:m.start()].rstrip() + "\n\n" + extract[end:].lstrip()).strip()
    return plot, rest, complete


async def fetch_wikipedia_summary(
    title: str, media_type: str = "movie", *, max_chars: int = 6000,
    imdb_id: Optional[str] = None, year: Optional[int] = None,
) -> Optional[str]:
    """Fetch the readable text of a title's Wikipedia article (lead + the first
    sections — plot, reception, themes — up to ``max_chars``) as RAW grounding,
    no LLM distillation. Uses the same entity-match collision guard as
    ``fetch_significance`` (so "Show C" never returns a same-named pop act).

    This is for the deletion DISCUSSION, where the curator reasons far more
    precisely from the real article than from a thin synopsis, and the cost (one
    title, interactive) is affordable — the batch scan keeps the cheap distilled
    significance instead. Returns None when no matching article is found.

    Same-name works: an ``imdb_id`` resolves the article by identity
    (wikidata.resolve_enwiki_article); without one, ``year`` decides. The
    name guard alone took an animated remake for the older comedy of the
    same name, and the discussion then refused a verdict on the mixed
    record: a hit whose "(… film)" names another year is
    dropped, the one naming the right year goes first, and a film article
    with no year in its title has to name it in its opening."""
    year = int(year) if str(year or "").strip().isdigit() else None
    hint = {"anime": "anime", "movie": "film", "show": "television series",
            "music": "band musician"}.get(media_type, "")
    query = " ".join(p for p in (title, str(year) if year and media_type == "movie" else "", hint) if p)
    try:
        page_by_id = None
        if imdb_id:
            from src.services.wikidata import resolve_enwiki_article
            page_by_id = await resolve_enwiki_article(imdb_id) or None   # "" / None: fall back to the search
        async with httpx.AsyncClient(verify=tls_context(), timeout=20, headers={
            "User-Agent": USER_AGENT
        }) as client:
            if page_by_id:
                pages_to_try = [(page_by_id, True)]
            else:
                sr = await _wiki_get(client, {
                    "action": "query", "list": "search", "srsearch": query,
                    "format": "json", "srlimit": 5,
                })
                hits = (sr.json().get("query", {}).get("search", [])
                        if sr is not None and sr.status_code == 200 else [])
                named = [h["title"] for h in hits if _wiki_hit_matches(title, h["title"], media_type)]
                named = [p for p in named if _year_fits(p, year) is not False]
                # the right year in the disambiguator first, then the rest in search order
                named.sort(key=lambda p: _year_fits(p, year) is not True)
                pages_to_try = [(p, _year_fits(p, year) is True) for p in named[:2]]
            for page, year_settled in pages_to_try:
                page, _, fragment = page.partition("#")
                ex = await _wiki_get(client, {
                    "action": "query", "prop": "extracts",
                    "explaintext": 1, "redirects": 1, "titles": page, "format": "json",
                })
                if ex is None or ex.status_code != 200:
                    continue
                # a redirect onto one section of a collection article
                extract = _page_extract(ex, fragment).strip()
                if len(extract) < 120:
                    continue
                # Films only: a series' opening often names its network
                # before any year, and a missed year must not cost a
                # long-running show its article.
                if (year and media_type == "movie" and not year_settled
                        and not _lead_names_year(extract, year)):
                    continue        # a same-name article about another work
                return extract[:max_chars]
            return None
    except Exception as e:
        log_topup_failure(logger, "[wiki-summary]", title, e)
        return None
