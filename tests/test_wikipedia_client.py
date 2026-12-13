"""The Wikipedia readers (services/wikipedia_client): the hit guard, the
significance slice, the section cut and the distiller's clean-up, called
directly. Invented titles, a fake Wikipedia and a fake Ollama.

    python tests/test_wikipedia_client.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.services import media_enricher as me
from src.services import wikidata
from src.services import wikipedia_client as wc

check("media_enricher re-exports the readers its callers import",
      all(getattr(me, n) is getattr(wc, n) for n in (
          "fetch_significance", "fetch_wikipedia_summary", "_wiki_get", "_wiki_hit_matches",
          "_looks_like_cast_list", "_SIG_PROMPT_VERSION", "_SIG_RETRIEVAL_VERSION",
          "_SIGNIFICANCE_PROMPT", "_SIG_LEAD_CHARS", "_DISAMBIG")))

# ── which search hit is the work ────────────────────────────────────────────
check("the same title is the same work", wc._wiki_hit_matches("Film R", "Film R", "movie"))
check("a same-medium disambiguator is fine", wc._wiki_hit_matches("Film R", "Film R (film)", "movie"))
check("punctuation and case do not matter", wc._wiki_hit_matches("Film R: Part II", "film r part ii", "movie"))
check("a cross-medium disambiguator rejects", not wc._wiki_hit_matches("Film R", "Film R (album)", "movie"))
check("...a film is not music", not wc._wiki_hit_matches("Band Q", "Band Q (film)", "music"))
check("...and a show is not a film", not wc._wiki_hit_matches("Show C", "Show C (film)", "show"))
check("an empty title matches nothing", not wc._wiki_hit_matches("", "Film R", "movie"))
check("an unknown medium only needs the name", wc._wiki_hit_matches("Film R", "Film R (album)", "book"))

# ── the slice the distiller reads ───────────────────────────────────────────
short = "Film R is a film. " * 10
check("a short article is handed over whole", wc._significance_slice(short) == short)
lead = "L" * 2500
body = "\n".join(["Production began in a barn.", "It won the Grand Prize at a festival.",
                  "", "The cast went on tour.", "It is regarded as a classic of the genre."])
got = wc._significance_slice(lead + body)
check("past the lead only paragraphs with significance words are kept",
      got == "\n".join([lead, "It won the Grand Prize at a festival.",
                        "It is regarded as a classic of the genre."]), got[2500:])
long_para = "An award " + "x" * 2000
got = wc._significance_slice(lead + "\n" + long_para)
check("one paragraph contributes at most 1,200 characters", got == lead + "\n" + long_para[:1200])
got = wc._significance_slice(lead + "\n" + "\n".join(["An award " + "y" * 1191] * 10))
check("the budget stops the picking", len(got) <= 7000 and got.count("An award") == 3, len(got))

# ── one section of a collection article ─────────────────────────────────────
ART = ("Series AX is an anthology.\n\n\n== Production ==\nMade at once.\n\n\n"
       "== Series BV ==\nA courier.\n\n=== Plot ===\nA map.\n\n\n"
       "== Series BK ==\nA keeper.\n")
got = wc._fragment_section(ART, "Series_BV")
check("the lead plus the section, subsections included, up to the next heading of its level",
      got == "Series AX is an anthology.\n\n== Series BV ==\nA courier.\n\n=== Plot ===\nA map.", got)
check("the last section runs to the end",
      wc._fragment_section(ART, "series bk").endswith("== Series BK ==\nA keeper."))
check("a fragment with no heading keeps the whole article", wc._fragment_section(ART, "Nope") == ART)
check("an article without headings comes back whole", wc._fragment_section("Just text.", "X") == "Just text.")


class _Resp:
    def __init__(self, body, status=200, headers=None):
        self._b, self.status_code, self.headers = body, status, headers or {}

    def json(self):
        if isinstance(self._b, Exception):
            raise self._b
        return self._b


redirect = _Resp({"query": {"redirects": [{"from": "Series BV", "to": "Series AX", "tofragment": "Series BV"}],
                            "pages": {"7": {"extract": ART}}}})
check("a section redirect cuts the extract", "Series BK" not in wc._page_extract(redirect))
check("an explicit fragment wins", "A keeper." in wc._page_extract(redirect, "Series BK"))
check("no pages -> empty", wc._page_extract(_Resp({"query": {}})) == "")
check("a page without an extract -> empty", wc._page_extract(_Resp({"query": {"pages": {"-1": {}}}})) == "")

# ── what a year says ────────────────────────────────────────────────────────
check("the disambiguator names the year", wc._year_fits("Film EH (1962 film)", 1962) is True)
check("...or another one", wc._year_fits("Film EH (2011 film)", 1962) is False)
check("no year in the title says nothing", wc._year_fits("Film EH (film)", 1962) is None)
check("no year asked says nothing", wc._year_fits("Film EH (1962 film)", None) is None)
check("the opening names the year", wc._lead_names_year("Film EH is a 1963 comedy.", 1962))
check("...or not", not wc._lead_names_year("Film EH is a 1970 comedy.", 1962))

# ── MediaWiki errors inside a 200 ───────────────────────────────────────────
check("a real answer carries no error", wc._wiki_error(_Resp({"query": {}})) == "")
check("not JSON is not an error", wc._wiki_error(_Resp(ValueError("html"))) == "")
check("the error code is read", wc._wiki_error(_Resp({"error": {"code": "maxlag"}})) == "maxlag")
check("an odd error shape is still an error", wc._wiki_error(_Resp({"error": "boom"})) == "error")

# ── the distiller: what comes back is cleaned, a cast list is nothing ───────
ARTICLE = ("Film KQ is a 1999 American drama film directed by Person AA. " * 6
           + "\nIt won the Grand Prize at a festival.")


class _Wiki:
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def get(self, url, params=None):
        return _Resp({"query": {"pages": {"1": {"extract": ARTICLE}}}})


answer = {"text": ""}
posted = []


class _Ollama:
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json=None):
        posted.append(json)
        return _Resp({"message": {"content": answer["text"]}})


async def _no_id(imdb_id, **k):
    return ""

httpx.AsyncClient = _Wiki
wikidata.resolve_enwiki_article = _no_id
wc.ollama_client = _Ollama


def distil(text):
    answer["text"] = text
    posted.clear()
    return asyncio.run(wc.fetch_significance("Film KQ", "movie"))


got = distil("**Significance**\nIt won the Grand Prize at a festival.\n\nKey points:\n- prize")
check("a header and a trailing block are cut, the prose stays",
      got == "It won the Grand Prize at a festival.", got)
check("the prompt carries the title and the article", "Film KQ" in posted[0]["messages"][0]["content"]
      and "Grand Prize" in posted[0]["messages"][0]["content"])
check("NONE is definitive nothing", distil("NONE") == "")
check("too short is definitive nothing", distil("A prize.") == "")
check("a cast list is definitive nothing",
      distil("Person AU as Person BK, Person BL as Person FA, Person BC as Person EY.") == "")
saved = me.SUMMARIZER_MODEL
me.SUMMARIZER_MODEL = "model-under-test"
distil("It won the Grand Prize at a festival.")
me.SUMMARIZER_MODEL = saved
check("the summariser model is media_enricher's, read when the call is made",
      posted and posted[0]["model"] == "model-under-test", posted[:1])

# ── which article the distiller reads ───────────────────────────────────────
GOOD = "It won the Grand Prize at a festival."


class _Site:
    """A fake Wikipedia: pages by title, search hits by query, and per-request
    status codes served (with Retry-After) before the real answer."""
    pages: dict = {}
    search: dict = {}
    first: dict = {}
    asked: list = []

    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def get(self, url, params=None):
        key = params.get("titles") or "search:" + params["srsearch"]
        _Site.asked.append(key)
        if _Site.first.get(key):
            return _Resp({}, _Site.first[key].pop(0), {"Retry-After": "2"})
        if key.startswith("search:"):
            return _Resp({"query": {"search": [{"title": t} for t in _Site.search.get(key[7:], [])]}})
        page = _Site.pages.get(key)
        return _Resp({"query": {"pages": {"1": {"extract": page}} if page else {"-1": {}}}})


slept = []


class _Clock:
    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, s):
        slept.append(s)


def site(pages=(), search=(), first=(), by_id=None):
    _Site.pages, _Site.search = dict(pages), dict(search)
    _Site.first = {k: list(v) for k, v in dict(first).items()}
    _Site.asked.clear()
    slept.clear()
    answer["text"] = GOOD

    async def _by_id(imdb_id, **k):
        return by_id or ""
    wikidata.resolve_enwiki_article = _by_id


def film(name):
    return f"{name} is a 1990 drama film. " + "A keeper watches the sea. " * 15 + GOOD


httpx.AsyncClient = _Site
wc.asyncio = _Clock()
quiet = "Title KR is a story about a lighthouse keeper. " + "The sea is calm. " * 20
site(pages={"Title KR": quiet + "It was adapted as a film. " + GOOD})
check("the lead decides: a page that mentions a film only past its opening is not the film",
      len(quiet) > wc._SIG_LEAD_CHARS
      and asyncio.run(wc.fetch_significance("Title KR", "movie")) == ""
      and "search:Title KR film" in _Site.asked, _Site.asked)
site(pages={"Title KR": film("Title KR")})
check("...and a page that opens as one is read straight away",
      asyncio.run(wc.fetch_significance("Title KR", "movie")) == GOOD
      and _Site.asked == ["Title KR"], _Site.asked)

site(search={"Title KS film": ["Title KS (film)"]}, first={"Title KS (film)": [503, 503, 503]})
check("a matched article whose text never comes is transient, not definitive nothing",
      asyncio.run(wc.fetch_significance("Title KS", "movie")) is None)

# Every request goes through _wiki_get: each one is told to slow down once
# and must still end in the article.


class _Once:
    def __init__(self, *answers):
        self.answers = list(answers)

    async def get(self, url, params=None):
        return self.answers.pop(0)


site()
got = asyncio.run(wc._wiki_get(_Once(_Resp({}, 429, {"Retry-After": "2"}), _Resp({"ok": 1})), {}))
check("a 429 waits as long as Wikipedia asks, then asks again",
      got is not None and got.status_code == 200 and slept == [2.0], slept)
site()
check("...and hands the last answer back once the tries are spent",
      asyncio.run(wc._wiki_get(_Once(*[_Resp({}, 503)] * 3), {})).status_code == 503
      and slept == [1.0, 2.0], slept)
site(pages={"Title KT (film)": film("Title KT")}, first={"Title KT (film)": [429]},
     by_id="Title KT (film)")
check("slowed down: the article the IMDb id names",
      asyncio.run(wc.fetch_significance("Title KT", "movie", imdb_id="tt0900001")) == GOOD)
site(pages={"Title KU": film("Title KU")}, first={"Title KU": [429]})
check("slowed down: the direct lookup",
      asyncio.run(wc.fetch_significance("Title KU", "movie")) == GOOD)
site(pages={"Title KV (film)": film("Title KV")}, search={"Title KV film": ["Title KV (film)"]},
     first={"search:Title KV film": [429], "Title KV (film)": [429]})
check("slowed down: the search and the article it found",
      asyncio.run(wc.fetch_significance("Title KV", "movie")) == GOOD)
site(pages={"Title KW (film)": film("Title KW")}, search={"Title KW film": ["Title KW (film)"]},
     first={"search:Title KW film": [429], "Title KW (film)": [429]})
check("slowed down: the discussion's article read",
      (asyncio.run(wc.fetch_wikipedia_summary("Title KW", "movie")) or "").startswith("Title KW is"))
check("...every request was told once and asked again", slept == [2.0, 2.0], slept)

# A search hit is accepted when it matches ANY of the work's names, not
# only the one it was searched under.
site(pages={"Anime AA (TV series)": "Anime AA is an anime television series. " * 4 + GOOD},
     search={"Romanised AA anime": ["Anime AA (TV series)"]})
check("a hit on the library's name, found by searching the romanised one, is the work",
      asyncio.run(wc.fetch_significance("Romanised AA", "anime",
                                        also_known_as=("Anime AA",))) == GOOD, _Site.asked)
site(pages={"Anime AA (TV series)": "Anime AA is an anime television series. " * 4 + GOOD},
     search={"Romanised AA anime": ["Anime AA (TV series)"]})
check("...and without that name it is a stranger",
      asyncio.run(wc.fetch_significance("Romanised AA", "anime")) == "")

# The IMDb id names the Wikidata entity and the entity names its article:
# that article is read before any name, and no name guard applies to it.
STUB = "Title KX was made in a harbour town. " * 3 + GOOD
site(pages={"Title KX": film("Title KX"), "Title KX (2024 film)": STUB},
     by_id="Title KX (2024 film)")
posted.clear()
check("the article the IMDb id names is read first, and no name is looked up",
      asyncio.run(wc.fetch_significance("Title KX", "movie", imdb_id="tt0900002")) == GOOD
      and _Site.asked == ["Title KX (2024 film)"], _Site.asked)
check("...and it is taken although its opening would fail the name guards",
      120 < len(STUB) < 300 and "film" not in STUB.lower()
      and posted and "harbour town" in posted[0]["messages"][0]["content"])
site(pages={"Title KX": film("Title KX")})
check("an id Wikidata has no article for falls back to the names",
      asyncio.run(wc.fetch_significance("Title KX", "movie", imdb_id="tt0900003")) == GOOD
      and _Site.asked == ["Title KX"], _Site.asked)


async def _wikidata_down(imdb_id, **k):
    return None

site(pages={"Title KX": film("Title KX")})
wikidata.resolve_enwiki_article = _wikidata_down
check("...and so does one Wikidata could not answer for",
      asyncio.run(wc.fetch_significance("Title KX", "movie", imdb_id="tt0900004")) == GOOD
      and _Site.asked == ["Title KX"], _Site.asked)
site(pages={"Title KY (film)": film("Title KY")}, first={"Title KY (film)": [503, 503, 503]},
     by_id="Title KY (film)")
check("the id's article whose text never comes is transient, not a fall back to the names",
      asyncio.run(wc.fetch_significance("Title KY", "movie", imdb_id="tt0900005")) is None
      and "Title KY" not in _Site.asked, _Site.asked)
wc.asyncio = asyncio

check.done()
