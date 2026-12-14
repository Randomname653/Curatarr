"""The franchise top-up never stamps a silent AniList as "no franchise graph".

``topup_franchise`` marks raw cache docs ``relations_checked`` so the backfill
converges. A stamp written while AniList did not answer would freeze an empty
graph onto the title for good, so silence raises instead, the stamp carries
the logic version, and a checked-but-empty doc without that version (written
before failures were told apart from empty answers) is offered once more.
Driven on a real temp cache with AniList faked at the HTTP-response level.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.cache.metadata_cache import MetadataCache
from src.services import reception as rc

app_db()

V = rc.RECEPTION_LOGIC_V
_MEDIA = {
    "relations": {"edges": [{"relationType": "SEQUEL", "node": {
        "id": 9001, "idMal": 8001, "format": "TV", "seasonYear": 2021,
        "title": {"english": "Anime B Season 2"}}}]},
    "staff": {"edges": [{"role": "Series Composition", "node": {"name": {"full": "Person A"}}}]},
}

posts = []
answer = {"status": 200}


async def _post(client, body):
    posts.append(body["variables"])
    if answer["status"] != 200:
        return httpx.Response(answer["status"])
    return httpx.Response(200, json={"data": {"Media": _MEDIA}})


_orig = (rc._anilist_post, rc._offline_tags)
rc._anilist_post = _post
rc._offline_tags = lambda *a, **k: []


def _seed(key, row):
    with MetadataCache() as mc:
        mc.set_cache(key, row, days=30)


def _doc(key):
    with MetadataCache() as mc:
        hit = mc.get_cache(key)
    return (hit or {}).get("response") or {}


def _run(title, media_type="anime", **ids):
    posts.clear()
    return asyncio.run(rc.topup_franchise(title, media_type, **ids))


try:
    # -- silence is not an answer ------------------------------------------
    for status in (500, 429):
        key = f"raw:anime:Silent {status}"
        _seed(key, {"title": f"Silent {status}", "anilist_id": 7000 + status})
        answer["status"] = status
        got = _run(f"Silent {status}", anilist_id=7000 + status)
        doc = _doc(key)
        check(f"AniList {status}: asked once, nothing reported added",
              len(posts) == 1 and got is False)
        check(f"AniList {status}: the doc is NOT stamped checked",
              "relations_checked" not in doc and "relations_v" not in doc)
        answer["status"] = 200
        got = _run(f"Silent {status}", anilist_id=7000 + status)
        doc = _doc(key)
        check(f"AniList {status}: the next pass asks again and lands the graph",
              len(posts) == 1 and got is True
              and doc.get("relations_checked") is True
              and [r["title"] for r in doc.get("relations") or []] == ["Anime B Season 2"]
              and doc.get("staff") == ["Series Composition: Person A"])

    answer["status"] = 500
    _seed("raw:anime:Silent Search", {"title": "Silent Search"})
    _run("Silent Search")
    check("a failed title search is silence too, not an empty graph",
          len(posts) == 1 and "search" in posts[0]
          and "relations_checked" not in _doc("raw:anime:Silent Search"))
    answer["status"] = 200

    # -- every stamp carries the logic version -----------------------------
    _seed("raw:anime:Graph A", {"title": "Graph A", "anilist_id": 7100})
    got = _run("Graph A", anilist_id=7100)
    doc = _doc("raw:anime:Graph A")
    check("anime with a graph: stamped checked AND versioned",
          got is True and doc.get("relations_checked") is True and doc.get("relations_v") == V)

    _seed("raw:movie:Film A", {"title": "Film A", "tmdb_id": 900001})
    got = _run("Film A", "movie", tmdb_id=900001)
    doc = _doc("raw:movie:Film A")
    check("a film: asks AniList nothing, still stamped checked AND versioned",
          posts == [] and got is False
          and doc.get("relations_checked") is True and doc.get("relations_v") == V)

    # -- which checked docs are offered again ------------------------------
    _seed("raw:anime:Old Empty", {"title": "Old Empty", "anilist_id": 7200,
                                  "relations_checked": True})
    got = _run("Old Empty", anilist_id=7200)
    doc = _doc("raw:anime:Old Empty")
    check("checked-but-empty WITHOUT a version is offered again and versioned",
          len(posts) == 1 and got is True and doc.get("relations_v") == V
          and doc.get("relations"))

    _seed("raw:anime:New Empty", {"title": "New Empty", "anilist_id": 7300,
                                  "relations_checked": True, "relations_v": V})
    got = _run("New Empty", anilist_id=7300)
    check("checked-but-empty WITH a version is settled: AniList is not asked",
          posts == [] and got is False and not _doc("raw:anime:New Empty").get("relations"))

    for field, value in (("relations", [{"title": "X"}]), ("staff", ["Director: Y"]),
                         ("anidb_tags", ["drama"])):
        title = f"Old Full {field}"
        _seed(f"raw:anime:{title}", {"title": title, "anilist_id": 7400,
                                     "relations_checked": True, field: value})
        got = _run(title, anilist_id=7400)
        check(f"checked WITHOUT a version but holding {field} is settled",
              posts == [] and got is False)

    check("a doc never checked is offered",
          (_seed("raw:anime:Fresh", {"title": "Fresh", "anilist_id": 7500}),
           _run("Fresh", anilist_id=7500))[1] is True and len(posts) == 1)
finally:
    rc._anilist_post, rc._offline_tags = _orig

check.done()
