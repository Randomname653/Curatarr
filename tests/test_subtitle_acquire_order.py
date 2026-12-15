"""Where a title's subtitle text comes from, and how much of it a discussion gets.

``acquire_subtitle_text`` asks the media server's own sidecar track first,
then the operator's subtitle service, then OpenSubtitles: the local file is
free, instant and matches the cut on disk, the operator's service has no
daily quota, and the public one costs quota. A source is only asked when
every source before it had nothing.

``fetch_subtitle_transcript`` samples a long transcript (beginning, middle
and end in equal parts) instead of cutting its head off, so a late shift in
register still reaches the discussion.

These checks run both against a mock Plex and faked fallbacks and record
which source was asked, in which order.

    python tests/test_subtitle_acquire_order.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.config import settings
from src.services import subtitle_provider as sp
from src.services import subtitle_signals as ss

PLEX = "http://plex.test"


def _srt(n, words=lambda i: "some words spoken here"):
    return "".join(f"{i}\n00:{i // 60:02d}:{i % 60:02d},000 --> "
                   f"00:{i // 60:02d}:{i % 60:02d},900\n{words(i)}\n\n"
                   for i in range(1, n + 1))


SIDECAR_TEXT = _srt(40, lambda i: "the local file")
PROVIDER_TEXT = _srt(40, lambda i: "the operator service")


def _movie(streams):
    return {"MediaContainer": {"Metadata": [{
        "type": "movie", "duration": 6_000_000,
        "Guid": [{"id": "imdb://tt0000001"}],
        "Media": [{"Part": [{"Stream": streams}]}]}]}}


SIDECAR = {"streamType": 3, "key": "/library/streams/9", "codec": "srt",
           "languageTag": "en", "title": "English"}
FORCED = dict(SIDECAR, title="English (Forced)", forced=True)


def _acquire(streams, *, provider=None, opensubs=("the public one", "en"),
             media_hint="anime"):
    """Run acquire_subtitle_text against a Plex whose film has ``streams``.

    ``provider`` is the operator service's answer (``False``: not configured).
    Returns (result, the sources asked in order)."""
    asked = []

    def _plex_route(req):
        path = req.url.path
        if path == "/library/metadata/1":
            asked.append("plex")
            return httpx.Response(200, json=_movie(streams))
        if path == "/library/streams/9":
            asked.append("sidecar")
            return httpx.Response(200, text=SIDECAR_TEXT)
        return httpx.Response(404)

    async def _fetch_best(**kw):
        asked.append("provider")
        return provider

    async def _fetch_opensubtitles(imdb_id, **kw):
        asked.append("opensubtitles")
        return opensubs

    orig = (ss._plex, ss.fetch_opensubtitles, sp._conf, sp.fetch_best,
            httpx.AsyncClient, settings.MEDIA_SERVER_TYPE)

    class _Mocked(orig[4]):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(_plex_route)
            super().__init__(*a, **k)

    ss._plex = lambda: (PLEX, "tok")
    ss.fetch_opensubtitles = _fetch_opensubtitles
    sp._conf = (lambda: ("", "")) if provider is False else (
        lambda: ("http://subs.test/api/v1", "k"))
    sp.fetch_best = _fetch_best
    httpx.AsyncClient = _Mocked
    settings.MEDIA_SERVER_TYPE = "plex"
    try:
        got = asyncio.run(ss.acquire_subtitle_text("1", title_hint="A Film",
                                                   media_hint=media_hint, tvdb_hint=7))
    finally:
        (ss._plex, ss.fetch_opensubtitles, sp._conf, sp.fetch_best,
         httpx.AsyncClient, settings.MEDIA_SERVER_TYPE) = orig
    return got, asked


def _source(got):
    return got[1]["source"] if isinstance(got, tuple) else got


# -- the sidecar wins, and nothing after it is asked --------------------------
got, asked = _acquire([SIDECAR], provider=PROVIDER_TEXT)
check("a sidecar track is the answer", _source(got) == "plex_sidecar"
      and got[0] == SIDECAR_TEXT)
check("with a sidecar, neither fallback is asked", asked == ["plex", "sidecar"])

# -- no usable local track: the operator's service before the public one -----
got, asked = _acquire([], provider=PROVIDER_TEXT)
check("no sidecar: the operator's service answers", _source(got) == "provider"
      and got[0] == PROVIDER_TEXT)
check("the public service is not asked when the operator's one answered",
      asked == ["plex", "provider"])

got, asked = _acquire([FORCED], provider=PROVIDER_TEXT)
check("a forced-only sidecar is not used; the operator's service answers",
      _source(got) == "provider" and "sidecar" not in asked)

for label, answer in (("has nothing", ""), ("cannot answer", None)):
    got, asked = _acquire([], provider=answer)
    check(f"the operator's service {label}: the public one is asked after it",
          asked == ["plex", "provider", "opensubtitles"]
          and _source(got) == "opensubtitles")

got, asked = _acquire([], provider=False)
check("no operator service configured: straight to the public one",
      asked == ["plex", "opensubtitles"] and _source(got) == "opensubtitles")

got, asked = _acquire([], provider=PROVIDER_TEXT, media_hint="movie")
check("a non-anime title with no ids for the operator's service goes public",
      asked == ["plex", "opensubtitles"] and _source(got) == "opensubtitles")

# -- the public service's tri-state passes through ---------------------------
got, _ = _acquire([], provider=False, opensubs=None)
check("the public service could not answer: transient None", got is None)
got, _ = _acquire([], provider=False, opensubs="")
check("the public service has nothing: definitive {}", got == {})


# -- the Level-2 transcript: sampled, not truncated --------------------------

def _transcript(acquired, max_chars=3000):
    orig = ss.acquire_subtitle_text

    async def _fake(key, **kw):
        return acquired

    ss.acquire_subtitle_text = _fake
    try:
        return asyncio.run(ss.fetch_subtitle_transcript("1", max_chars=max_chars))
    finally:
        ss.acquire_subtitle_text = orig


N = 600   # cues, one every second over 10 minutes


def _word(i):
    return f"line{i:04d} said here"


meta = {"duration_min": 10.0}
long_tx = _transcript((_srt(N, _word), meta))
parts = long_tx.split("\n[…]\n")
check("a long transcript is cut into three marked parts", len(parts) == 3)
check("the sample stays within the budget", len(long_tx) <= 3000 + 2 * len("\n[…]\n"))
check("the beginning is kept", parts[0].startswith(_word(1)))
check("the end is kept", parts[-1].endswith(_word(N)))
check("the middle of the film is sampled, not just head and tail",
      len(parts) == 3 and "line0300" in parts[1])
check("the parts between the samples are left out",
      "line0150" not in long_tx and "line0450" not in long_tx)
check("the three parts are equal in size",
      len(parts) == 3 and max(map(len, parts)) - min(map(len, parts)) <= 2)

short_tx = _transcript((_srt(150, _word), {"duration_min": 2.5}),
                       max_chars=12000)
check("a transcript within the budget comes back whole, unmarked",
      short_tx == " ".join(_word(i) for i in range(1, 151)))

check.table("no usable text gives an empty transcript", [
    ("transient", None, ""),
    ("definitive", {}, ""),
    ("a forced track (too few cues)", (_srt(20), meta), ""),
], fn=_transcript)

check.done()
