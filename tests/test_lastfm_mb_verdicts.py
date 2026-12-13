"""Last.fm and MusicBrainz answers land in the right bucket.

Last.fm puts its verdict in the body's error code; the HTTP status around
it is not reliable. "Not found" (6) under a 404 was read as an outage, so
every unknown artist stayed due for good, and a throttle (29) under a 200
was read as "not found" and cached for a week (API audit).
MusicBrainz: "Invalid mbid." (400) was retried forever, and a 503 did not
slow us down. All names here are invented.

    python tests/test_lastfm_mb_verdicts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
import time
from types import SimpleNamespace

import httpx

app_db()

import src.services.lastfm_budget as lb  # noqa: E402
import src.services.music_metadata as mm  # noqa: E402
from src.services.enrichment_state import TRANSIENT  # noqa: E402

mm.settings = SimpleNamespace(lastfm_key="test-key")
calls: list = []
answers: dict = {}          # method -> (status, json body or text)


async def fake_get(client, params):
    calls.append(params["method"])
    status, body = answers[params["method"]]
    if isinstance(body, str):
        return httpx.Response(status, text=body)
    return httpx.Response(status, json=body)

lb.get = fake_get


def artist(name, n=[0]):
    n[0] += 1
    return asyncio.run(mm.fetch_lastfm_artist(f"{name} {n[0]}"))


# ── the artist ───────────────────────────────────────────────────────────────
print("artist")
answers["artist.getinfo"] = (404, {"error": 6, "message": "The artist you supplied could not be found"})
check("error 6 under a 404 is 'no such artist', not an outage", artist("Artist BK") is None)
answers["artist.getinfo"] = (200, {"error": 6, "message": "The artist you supplied could not be found"})
check("error 6 under a 200 is 'no such artist' too", artist("Artist BK") is None)
calls.clear()
asyncio.run(mm.fetch_lastfm_artist("Artist BK 2"))
check("...and the miss is kept: no second call", calls == [], calls)

answers["artist.getinfo"] = (200, {"error": 29, "message": "Rate Limit Exceeded"})
check("a throttle under a 200 is no verdict", artist("Artist CB") is TRANSIENT)
calls.clear()
asyncio.run(mm.fetch_lastfm_artist("Artist CB 4"))
check("...and nothing is cached: it is asked again", calls == ["artist.getinfo"], calls)
answers["artist.getinfo"] = (429, {"error": 29, "message": "Rate Limit Exceeded"})
check("a throttle under a 429 is no verdict", artist("Artist CB") is TRANSIENT)
answers["artist.getinfo"] = (502, "<html>Bad Gateway</html>")
check("a gateway page is no verdict", artist("Artist CB") is TRANSIENT)

seen = []


class Grab(logging.Handler):
    def emit(self, record):
        seen.append((record.levelno, record.getMessage()))

logging.getLogger("src.services.lastfm_budget").addHandler(Grab())
answers["artist.getinfo"] = (403, {"error": 26, "message": "Suspended API key"})
check("a suspended key is no verdict either", artist("Artist CV") is TRANSIENT)
artist("Artist CV")
check("...and says so once as a warning", [lv for lv, m in seen if "error 26" in m] == [logging.WARNING], seen)

answers["artist.getinfo"] = (200, {"artist": {"name": "Artist CM", "tags": {"tag": {"name": "shoegaze"}},
                                              "bio": {"summary": "A band. <a href='x'>more</a>"},
                                              "stats": {"listeners": "1200", "playcount": "9000"}}})
answers["artist.getSimilar"] = (200, {"error": 29, "message": "Rate Limit Exceeded"})
got = artist("Artist CM")
check("one tag as a bare dict is read", got and got["tags"] == ["shoegaze"], got)
check("a throttled similar-artists call leaves the profile without them", got and got["similar_artists"] == [], got)
answers["artist.getSimilar"] = (200, {"similarartists": {"artist": [{"name": "Artist DJ"}, {"name": "Artist DN"}]}})
got = artist("Artist CM")
check("similar artists are read", got and got["similar_artists"] == ["Artist DJ", "Artist DN"], got)
answers["artist.getinfo"] = (200, {"artist": {"name": "Artist JA", "tags": ""}})
got = artist("Artist JA")
check("no tags (an empty string) reads as none", got and got["tags"] == [], got)

# ── the track ────────────────────────────────────────────────────────────────
print("track")


async def fallback(name, *a, **k):
    return {"name": name, "source": "fallback"}

mm.enrich_artist = fallback
answers["track.getInfo"] = (200, {"error": 29, "message": "Rate Limit Exceeded"})
got = asyncio.run(mm.enrich_track("Song One", "Artist BK"))
check("a throttled track serves the artist", got and got["source"] == "fallback", got)
calls.clear()
asyncio.run(mm.enrich_track("Song One", "Artist BK"))
check("...without freezing it for a week", calls == ["track.getInfo"], calls)
answers["track.getInfo"] = (404, {"error": 6, "message": "Track not found"})
asyncio.run(mm.enrich_track("Song Two", "Artist BK"))
calls.clear()
asyncio.run(mm.enrich_track("Song Two", "Artist BK"))
check("an unknown track keeps the artist fallback", calls == [], calls)

# ── MusicBrainz ──────────────────────────────────────────────────────────────
print("musicbrainz")


class FakeMB:
    def __init__(self, status, headers=None, body=None):
        self.status, self.headers, self.body, self.n = status, headers or {}, body or {}, 0

    async def get(self, url, params=None, headers=None):
        self.n += 1
        return httpx.Response(self.status, headers=self.headers, json=self.body)


mm._MB_LAST_REQUEST = 0.0
busy = FakeMB(503, {"Retry-After": "30"})
asyncio.run(mm._mb_request(busy, "https://mb.test/x", {}))
left = mm._MB_PAUSE_UNTIL - time.monotonic()
check("a 503 makes the next MusicBrainz call wait its Retry-After", 29 < left <= 30, left)
check("... and a long one is not waited out here: one try", busy.n == 1, busy.n)
mm._MB_PAUSE_UNTIL = 0.0


class SheddingMB:
    """MusicBrainz shedding load: 503 + Retry-After 1, then the answers given."""
    def __init__(self, statuses):
        self.statuses, self.n = list(statuses), 0

    async def get(self, url, params=None, headers=None):
        self.n += 1
        st = self.statuses.pop(0)
        hdr = {"Retry-After": "1", "X-RateLimit-Who": "search-shed"} if st == 503 else {}
        return httpx.Response(st, headers=hdr, json={})


mm._MB_PAUSE_UNTIL = 0.0
shed = SheddingMB([503, 200])
r = asyncio.run(mm._mb_request(shed, "https://mb.test/x", {}))
check("a short shed is waited out and asked again", r.status_code == 200 and shed.n == 2, shed.n)
mm._MB_PAUSE_UNTIL = 0.0
shed = SheddingMB([503] * 5)
r = asyncio.run(mm._mb_request(shed, "https://mb.test/x", {}))
check(f"... at most {mm.MB_TRIES} tries, then the 503 goes back (the title stays due)",
      r.status_code == 503 and shed.n == mm.MB_TRIES, shed.n)
mm._MB_PAUSE_UNTIL = 0.0


async def mb_invalid(client, url, params):
    return httpx.Response(400, json={"error": "Invalid mbid."})

real_req = mm._mb_request
mm._mb_request = mb_invalid
got = asyncio.run(mm.fetch_musicbrainz_artist("Artist BK", mbid="not-an-mbid"))
check("'Invalid mbid.' is a definitive miss, not an outage", got is None, got)
got = asyncio.run(mm.fetch_musicbrainz_artist("Artist BK & Artist CB"))
check("a query MusicBrainz refuses is a miss too", got is None, got)

mb_asked = []


async def mb_invalid_counted(client, url, params):
    mb_asked.append(url)
    return httpx.Response(400, json={"error": "Invalid mbid."})

mm._mb_request = mb_invalid_counted
mbid = "00000000-0000-4000-8000-00000000abcd"
check("the Deezer link of a refused MBID is None", asyncio.run(mm.fetch_deezer_id_via_mbid(mbid)) is None)
asyncio.run(mm.fetch_deezer_id_via_mbid(mbid))
check("... and that answer is kept: MusicBrainz is asked once", len(mb_asked) == 1, mb_asked)
mb_asked.clear()
check("the names of a refused MBID are [] (an answer)", asyncio.run(mm.artist_names(mbid)) == [])
asyncio.run(mm.artist_names(mbid))
check("... kept too", len(mb_asked) == 1, mb_asked)
mm._mb_request = mb_invalid


async def mb_busy(client, url, params):
    return httpx.Response(503, json={})

mm._mb_request = mb_busy
got = asyncio.run(mm.fetch_musicbrainz_artist("Artist DN"))
check("a busy MusicBrainz is still no verdict", got is TRANSIENT, got)


def counted(answer):
    """A fake MusicBrainz that logs each ask; ``answer`` is a status code,
    a (status, json) pair or an exception."""
    async def fake(client, url, params):
        mb_asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer if isinstance(answer, tuple) else (answer, {})
        return httpx.Response(status, json=body)
    return fake


def asked_twice(fn, *args):
    """The two results of asking twice, and how often MusicBrainz was asked."""
    mb_asked.clear()
    return asyncio.run(fn(*args)), asyncio.run(fn(*args)), len(mb_asked)


mm._mb_request = counted(503)
check("... and nothing is cached: the name search is asked again",
      asked_twice(mm.fetch_musicbrainz_artist, "Artist DP") == (TRANSIENT, TRANSIENT, 2))

# The MBID -> Deezer link is kept 60 days, so only a definitive answer is.
mm._mb_request = counted(503)
check("Deezer link: a busy MusicBrainz is None and not kept",
      asked_twice(mm.fetch_deezer_id_via_mbid, "00000000-0000-4000-8000-00000000abd1")
      == (None, None, 2))
mm._mb_request = counted(httpx.ConnectError("down"))
check("Deezer link: a request that raised is None and not kept",
      asked_twice(mm.fetch_deezer_id_via_mbid, "00000000-0000-4000-8000-00000000abd2")
      == (None, None, 2))
mm._mb_request = counted((200, {"relations": [
    {"url": {"resource": "https://www.deezer.com/en/album/77"}},
    {"url": {"resource": "https://www.deezer.com/en/artist/4242"}}]}))
check("Deezer link: an artist link is read and kept",
      asked_twice(mm.fetch_deezer_id_via_mbid, "00000000-0000-4000-8000-00000000abd3")
      == ("4242", "4242", 1))
mm._mb_request = counted((200, {"relations": []}))
check("Deezer link: no link on an answered MBID is None, kept",
      asked_twice(mm.fetch_deezer_id_via_mbid, "00000000-0000-4000-8000-00000000abd4")
      == (None, None, 1))
mm._mb_request = real_req

check.done()
