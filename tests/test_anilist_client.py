"""The AniList client (services/anilist_client), called directly against a
mocked GraphQL endpoint: the shared pacing and backoff state, what the
by-id fetch and the title search read out of an answer, and the owner's
candidate list. Invented titles and ids throughout.

    python tests/test_anilist_client.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import time

import httpx

from src.services import anilist_client as ac
from src.services import media_enricher as me
from src.services.enrichment_state import TRANSIENT

check("media_enricher re-exports the AniList functions its callers import and tests patch",
      all(getattr(me, n) is getattr(ac, n) for n in (
          "_anilist_wait", "_anilist_note", "_anilist_status", "_anilist_resting",
          "_anilist_set_backoff", "fetch_anilist_full", "search_anilist_by_title",
          "anilist_candidates")))


def run(coro):
    return asyncio.run(coro)


def reset():
    ac._anilist_backoff_until = 0.0
    ac._anilist_off_until = 0.0
    ac._ANILIST_MIN_INTERVAL = 0.75


# ── pacing state ────────────────────────────────────────────────────────────
reset()
check("Retry-After 0.2 -> at least a second, plus the buffer",
      ac._anilist_set_backoff(httpx.Headers({"Retry-After": "0.2"})) == 4.0)
check("no Retry-After -> a minute, plus the buffer",
      ac._anilist_set_backoff(httpx.Headers({})) == 63.0)
check("an unreadable Retry-After -> a minute, plus the buffer",
      ac._anilist_set_backoff(httpx.Headers({"Retry-After": "soon"})) == 63.0)
check("... and the backoff holds that long", 61 < ac._anilist_backoff_until - time.monotonic() < 64)
reset()


class _R:
    def __init__(self, code):
        self.status_code = code

ac._anilist_status(_R(200))
check("an answer does not rest AniList", not ac._anilist_resting())
before = time.monotonic()
ac._anilist_status(_R(403))
after = time.monotonic()
check("403 rests AniList", ac._anilist_resting())
check("... for ten minutes", before + 600 <= ac._anilist_off_until <= after + 600)
reset()

real_wait = ac._anilist_wait
ac._ANILIST_MIN_INTERVAL = 0.05
ac._anilist_last_req = 0.0


async def _three_waits():
    t0 = time.monotonic()
    await asyncio.gather(real_wait(), real_wait(), real_wait())
    return time.monotonic() - t0

check("three parallel waits are spaced by the interval", run(_three_waits()) >= 0.095)
reset()

# ── the GraphQL endpoint ────────────────────────────────────────────────────
answer = {"status": 200, "json": {}, "headers": {}}
sent = []


def fake(request: httpx.Request) -> httpx.Response:
    sent.append((str(request.url), request.headers.get("user-agent"), json.loads(request.content)))
    return httpx.Response(answer["status"], json=answer["json"], headers=answer["headers"])


_RealClient = httpx.AsyncClient


class _Mocked(_RealClient):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(fake), **k)


async def _nowait():
    return None

ac._anilist_wait = _nowait
httpx.AsyncClient = _Mocked
try:
    # ── by id ───────────────────────────────────────────────────────────────
    tags = [{"name": f"tag{i}", "rank": i, "isMediaSpoiler": False} for i in range(20)]
    tags.append({"name": "spoiler", "rank": 99, "isMediaSpoiler": True})
    media = {
        "id": 501, "title": {"romaji": "Anime Romaji", "english": None},
        "description": "Line one<br>Line two " + "x" * 1200,
        "genres": ["Drama"], "tags": tags, "averageScore": None, "meanScore": 72,
        "popularity": 4321, "episodes": 12, "duration": 24,
        "startDate": {"year": 2004}, "endDate": {"year": 2005},
        "studios": {"nodes": [{"name": "Studio S"}]},
        "staff": {"edges": [{"role": "Original Creator", "node": {"name": {"full": "Person C"}}},
                            {"role": "Series Director", "node": {"name": {"full": "Person D"}}}]},
        "recommendations": {"nodes": [{"mediaRecommendation": None},
                                      {"mediaRecommendation": {"title": None}}]
                            + [{"mediaRecommendation": {"title": {"english": f"Rec {i}"}}}
                               for i in range(10)]},
    }
    reset()
    answer.update(status=200, json={"data": {"Media": media}},
                  headers={"X-RateLimit-Limit": "30", "X-RateLimit-Remaining": "20"})
    got = run(ac.fetch_anilist_full(501))
    check("asked by id, at AniList's GraphQL endpoint, with the app's user agent",
          sent[-1][0] == "https://graphql.anilist.co" and sent[-1][2]["variables"] == {"id": 501}
          and "Curatarr" in (sent[-1][1] or ""), sent[-1][:2])
    check("the answer's limit paces later calls", abs(ac._ANILIST_MIN_INTERVAL - 2.05) < 1e-9)
    check("the by-id profile", {k: got[k] for k in (
        "anilist_id", "media_type", "title", "year", "genres", "director", "studios", "rating",
        "anilist_popularity", "episodes_total", "runtime_min", "cast", "source")} == {
        "anilist_id": 501, "media_type": "anime", "title": "Anime Romaji", "year": 2004,
        "genres": ["Drama"], "director": "Person D", "studios": ["Studio S"], "rating": 7.2,
        "anilist_popularity": 4321, "episodes_total": 12, "runtime_min": 24, "cast": [],
        "source": "anilist"}, got)
    check("tags: no spoilers, the fifteen best ranked", got["tags"] == [f"tag{i}" for i in range(19, 4, -1)]
          and got["keywords"] == got["tags"], got["tags"])
    check("similar: eight entries read, the empty ones skipped",
          got["similar_titles"] == [f"Rec {i}" for i in range(6)], got["similar_titles"])
    check("overview: line breaks kept, 1000 characters",
          got["overview"].startswith("Line one\nLine two ") and len(got["overview"]) == 1000)

    media2 = dict(media, title=None, averageScore=81, staff={"edges": []}, recommendations={"nodes": []})
    reset()
    answer.update(json={"data": {"Media": media2}}, headers={})
    got = run(ac.fetch_anilist_full(502))
    check("a null title reads as empty, the weighted score wins, no director",
          (got["title"], got["rating"], got["director"], got["similar_titles"]) == ("", 8.1, None, []), got)

    answer.update(json={"data": {"Media": None}})
    check("no Media in a 200 answer: a miss", run(ac.fetch_anilist_full(503)) == {})
    answer.update(status=429, json={}, headers={"Retry-After": "30"})
    check("a throttle by id is TRANSIENT", run(ac.fetch_anilist_full(504)) is TRANSIENT)
    check("... and sets the shared backoff", ac._anilist_backoff_until - time.monotonic() > 30)
    reset()
    ac._anilist_off_until = time.monotonic() + 60
    n = len(sent)
    check("while AniList rests, by id is TRANSIENT and nobody asks",
          run(ac.fetch_anilist_full(505)) is TRANSIENT and len(sent) == n)
    reset()

    # ── by title ────────────────────────────────────────────────────────────
    def cand(i, year, english=None, romaji=None, synonyms=()):
        return {"id": i, "title": {"english": english, "romaji": romaji, "native": None},
                "synonyms": list(synonyms), "startDate": {"year": year}, "genres": ["Action"],
                "tags": [], "description": "About.", "averageScore": 60, "popularity": 10,
                "episodes": 1, "duration": 90, "studios": {"nodes": []},
                "staff": {"edges": []}, "recommendations": {"nodes": []}}

    page = [cand(1, 1999, english="Unrelated Title"),
            cand(2, 2001, romaji="Anime Z"),
            cand(3, 2010, english="Anime Z"),
            cand(4, 2012, english="Other", synonyms=["Anime Z"])]
    answer.update(status=200, json={"data": {"Page": {"media": page}}}, headers={})
    got = run(ac.search_anilist_by_title("Anime Z"))
    check("asked by title", sent[-1][2]["variables"] == {"search": "Anime Z"})
    check("no year: the first close title", (got["anilist_id"], got["title"], got["year"]) == (2, "Anime Z", 2001), got)
    check("... read the same way as by id", (got["media_type"], got["rating"], got["source"]) == ("anime", 6.0, "anilist"))
    check("a year picks the closest close title", run(ac.search_anilist_by_title("Anime Z", year=2011))["anilist_id"] == 3)
    check("a year more than two off: back to the first close title",
          run(ac.search_anilist_by_title("Anime Z", year=2030))["anilist_id"] == 2)
    check("a synonym counts as close", run(ac.search_anilist_by_title("Anime Z", rejected={2, 3}))["anilist_id"] == 4)
    check("nothing close: None", run(ac.search_anilist_by_title("Completely Different Name")) is None)
    answer.update(json={"data": {"Page": {"media": []}}})
    check("no hits: None", run(ac.search_anilist_by_title("Anime Z")) is None)
    answer.update(status=500, json={})
    check("an outage by title is TRANSIENT", run(ac.search_anilist_by_title("Anime Z")) is TRANSIENT)
    reset()

    # ── nulls inside an answer ──────────────────────────────────────────────
    # A null link costs that entry, not the title: a parser that raises reads
    # as an outage, and the title fails the same way on every run.
    full = dict(cand(7, 2005, english="Anime N"),
                tags=[{"name": "Unranked", "rank": None}, {"name": "Ranked", "rank": 80}],
                staff={"edges": [{"role": "Director", "node": {"name": {"full": "Director A"}}}]},
                studios={"nodes": [{"name": "Studio A"}]},
                recommendations={"nodes": [{"mediaRecommendation": {"title": {"romaji": "Anime R"}}}]})

    def both(**nulls):
        """What the by-id fetch and the title search read, or the crash."""
        media = {**full, "tags": full["tags"][1:], **nulls}
        answer.update(status=200, json={"data": {"Media": media, "Page": {"media": [media]}}}, headers={})
        out = []
        for ask in (lambda: ac.fetch_anilist_full(7), lambda: ac.search_anilist_by_title("Anime N")):
            try:
                got = run(ask())
                out.append((got["tags"], got["director"], got["studios"], got["similar_titles"], got["genres"]))
            except Exception as e:  # noqa: BLE001 - the crash is the finding
                out.append(repr(e))
        return out[0] if out[0] == out[1] else out

    second = {"role": "Director", "node": {"name": {"full": "Director B"}}}
    whole = (["Ranked"], "Director A", ["Studio A"], ["Anime R"], ["Action"])
    check.table("a null in the answer costs that field only, by id and by title", [
        ("nothing null", {}, whole),
        ("staff", {"staff": None}, (whole[0], None, *whole[2:])),
        ("a staff edge", {"staff": {"edges": [None, second]}}, (whole[0], "Director B", *whole[2:])),
        ("a director without a person", {"staff": {"edges": [{"role": "Director", "node": None}, second]}},
         (whole[0], "Director B", *whole[2:])),
        ("a director without a name", {"staff": {"edges": [{"role": "Director", "node": {"name": None}}]}},
         (whole[0], None, *whole[2:])),
        ("studios", {"studios": None}, (*whole[:2], [], *whole[3:])),
        ("a studio", {"studios": {"nodes": [None, {"name": "Studio B"}]}}, (*whole[:2], ["Studio B"], *whole[3:])),
        ("recommendations", {"recommendations": None}, (*whole[:3], [], whole[4])),
        ("a recommendation", {"recommendations": {"nodes": [None]}}, (*whole[:3], [], whole[4])),
        ("a tag's rank", {"tags": full["tags"]}, (["Ranked", "Unranked"], *whole[1:])),
        ("genres", {"genres": None}, (*whole[:4], [])),
    ], lambda nulls: both(**nulls))

    # ── the owner's candidates ──────────────────────────────────────────────
    many = [dict(cand(10 + i, 2000 + i, english=f"Pick {i}" if i else None, romaji=f"Romaji {i}"),
                 description="d" * 300) for i in range(8)]
    many[1]["title"] = None
    answer.update(status=200, json={"data": {"Page": {"media": many}}})
    got = run(ac.anilist_candidates("Pick"))
    check("candidates: the first six, unscored", [c["anilist_id"] for c in got] == list(range(10, 16)))
    check("candidate shape", got[0] == {"kind": "anilist", "anilist_id": 10, "title": "Romaji 0",
                                        "year": 2000, "overview": "d" * 180}, got[0])
    check("a null title is an empty one", got[1]["title"] == "")
    check("limit is honoured", len(run(ac.anilist_candidates("Pick", limit=2))) == 2)
    answer.update(status=429, json={}, headers={"Retry-After": "10"})
    check("a throttled candidate list is empty", run(ac.anilist_candidates("Pick")) == [])
    check("... and sets the shared backoff", ac._anilist_backoff_until - time.monotonic() > 10)
    reset()
    ac._anilist_off_until = time.monotonic() + 60
    n = len(sent)
    check("while AniList rests: no candidates, nobody asked",
          run(ac.anilist_candidates("Pick")) == [] and len(sent) == n)
finally:
    httpx.AsyncClient = _RealClient
    ac._anilist_wait = real_wait
    reset()

check.done()
