"""The library page reads its profiles in batches, not with a query per title
and key shape, and every title still gets the profile the single lookups
found. All titles and ids are invented.

    python tests/test_library_page_lookup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from types import SimpleNamespace

app_db()

import src.cache.metadata_cache as mc_mod  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.routers import library as lib  # noqa: E402

LONG = "A very long invented title that goes past forty characters"


def arr_item(svc, i):
    if svc == "lidarr":
        return {"id": i, "artistName": f"Artist {i}", "foreignArtistId": f"mb-{i}"}
    return {"id": i, "title": f"Title {i}" if i % 9 else f"{LONG} {i}", "tmdbId": None if i % 11 == 0 else 1000 + i,
            "tvdbId": 2000 + i, "seriesType": "anime" if i % 2 else "standard"}


def shapes(svc, it):
    """Every key a profile can sit under, best first, spelled out by hand."""
    if svc == "lidarr":
        return [f"music:{k}" for k in (it["artistName"][:40], f"lidarr:{it['id']}", it["foreignArtistId"])]
    ids = [it["tmdbId"], *([it["tvdbId"]] if svc == "sonarr" else []), f"{svc}:{it['id']}", it["title"][:40]]
    mts = ["movie"] if svc == "radarr" else ["anime", "show"] if it["seriesType"] == "anime" else ["show", "anime"]
    return [f"{mt}:{k}" for mt in mts for k in ids if k]


def seed(svc, n):
    """Each title's records under changing shapes: none, one, two, raw only, raw without a text."""
    with MetadataCache() as mc:
        for i in range(1, n + 1):
            ks = shapes(svc, arr_item(svc, i))
            first, later = ks[i % len(ks)], ks[-1]
            if i % 6 == 1:
                mc.set_cache(f"enriched:{first}", {"plot_summary": f"first {svc} {i}", "source": "s"})
            elif i % 6 == 2:
                mc.set_cache(f"enriched:{first}", {"plot_summary": f"first {svc} {i}"})
                mc.set_cache(f"enriched:{later}", {"plot_summary": f"later {svc} {i}"})
                mc.set_cache(f"raw:{ks[0]}", {"overview": "a raw text never beats a profile"})
            elif i % 6 == 3:
                mc.set_cache(f"raw:{ks[0]}", {"title": "no text here"})
                mc.set_cache(f"raw:{later}", {"overview": f"raw {svc} {i}"})
            elif i % 6 == 4:
                mc.set_cache(f"raw:{first}", {"bio": f"bio {svc} {i}"})
            elif i % 6 == 5:
                mc.set_cache(f"enriched:{first}", {"plot_summary": "expired"}, days=-1)


def one_by_one(svc, it, cache):
    """The rule, asked one key at a time."""
    for k in shapes(svc, it):
        if (row := cache.get_cache(f"enriched:{k}")):
            return row["response"]["plot_summary"]
    for k in shapes(svc, it):
        resp = (cache.get_cache(f"raw:{k}") or {}).get("response") or {}
        if resp.get("overview") or resp.get("bio"):
            return resp.get("overview") or resp.get("bio")
    return ""


STATEMENTS = []
real_open = mc_mod._open


def counted(path):
    con = real_open(path)
    con.set_trace_callback(STATEMENTS.append)
    return con


mc_mod._open = counted      # the page reads in a worker thread, on a connection of its own


def page(svc, n):
    """(titles -> synopsis as the page shows it, SELECTs on the cache)"""
    async def arr(_service, *, force_refresh=False):
        return [arr_item(svc, i) for i in range(1, n + 1)], [], {"source": "cache", "age_s": 1, "ttl_s": 900}
    lib._fetch_arr_library = arr
    STATEMENTS.clear()
    out = asyncio.run(lib.library_items(
        svc, sort="title_asc", needs_enrichment=False, root_filter=None, curatarr_only=False, search=None,
        limit=2000, refresh=False, _user=SimpleNamespace(id=1, is_admin=True)))
    return {i["id"]: i["synopsis"] for i in out["items"]}, sum("FROM api_cache" in s for s in STATEMENTS)


for svc in ("radarr", "sonarr", "lidarr"):
    seed(svc, 250)
    _, few = page(svc, 20)
    got, many = page(svc, 250)
    with MetadataCache() as mc:
        want = {i: one_by_one(svc, arr_item(svc, i), mc) for i in range(1, 251)}
    wrong = {i: (got.get(i), want[i]) for i in want if got.get(i) != want[i]}
    check(f"{svc}: every title shows the text the single lookups find", not wrong and len(got) == 250,
          dict(list(wrong.items())[:3]))
    check(f"{svc}: the seed covers profiles, raw texts and titles with nothing",
          {"first", "raw", "bio", ""} <= {(w.split() or [""])[0] for w in want.values()})
    # 250 titles are three batches; a batch asks each key shape at most once, as a profile and as a raw record
    check(f"{svc}: queries grow with the batches, not with the titles",
          0 < few <= 16 and many <= 3 * 16, (few, many))

check("an empty library asks nothing", page("radarr", 0) == ({}, 0))

# ── a cache that cannot be read leaves the page standing ─────────────────────
broken = SimpleNamespace(get_cache_many=lambda keys: 1 / 0)
check("a failed lookup gives every title an empty answer, in step with the titles",
      list(lib._enrichment_lookups("radarr", [arr_item("radarr", i) for i in range(1, 121)], broken)) == [None] * 120)

check.done()
