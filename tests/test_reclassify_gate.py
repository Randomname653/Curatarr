"""Reclassify only where there is something to sort.

Before: with one Sonarr root folder for everything, the audit took that root
for the anime library. It asked TMDB about every series in it that AniDB
does not list, and the page showed in the sidebar for installs without any
anime. Two roots with no anime at all (TV + documentaries) made one of them
the "anime library" and offered to move its series "to TV".

Now: ``layout`` says whether anime has a root of its own (``split``) or a
quality profile says "anime"; with neither the scan stops before any lookup
and the sidebar hides the entry. Without a split nothing is moved, only
series type and quality profile are checked.

    python tests/test_reclassify_gate.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import contextmanager

import httpx  # noqa: E402

import src.services.library_sorting as ls  # noqa: E402
from src.config import settings  # noqa: E402

app_db()  # the scan reads the saved anime choice

_RealClient = httpx.AsyncClient
ANY = {"id": 1, "name": "Any"}
ANIME_QP = {"id": 2, "name": "[Anime] Remux-1080p"}


@contextmanager
def patched(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


@contextmanager
def fake_sonarr(series, roots, qps, down=False, errors=None):
    def handler(req):
        if down:
            raise httpx.ConnectError("down", request=req)
        path = req.url.path
        status = (errors or {}).get(path.rsplit("/", 1)[-1])
        if status:
            return httpx.Response(status, json={"message": "no", "description": "an error, as JSON"})
        if path.endswith("/series"):
            return httpx.Response(200, json=series)
        if path.endswith("/rootfolder"):
            return httpx.Response(200, json=[{"path": r} for r in roots])
        return httpx.Response(200, json=qps)

    def factory(*a, **kw):
        kw.pop("transport", None)
        return _RealClient(*a, transport=httpx.MockTransport(handler), **kw)
    httpx.AsyncClient = factory
    ls.forget_layout()   # each fake Sonarr is a new one
    try:
        with patched(settings, SONARR_URL="http://sonarr.lan", SONARR_API_KEY="k"):
            yield
    finally:
        httpx.AsyncClient = _RealClient


class Mapping:
    def __init__(self, anidb):
        self.tvdb_to_anidb = {t: 1 for t in anidb}


def scan(series, roots, qps, anidb=(), tmdb=None):
    """Run the scan; returns (result, tmdb lookups, whether the mapping was read)."""
    asked, mapped = [], []

    async def meta(_client, tvdb):
        asked.append(tvdb)
        return (tmdb or {}).get(tvdb, ([], False))

    async def mapping():
        mapped.append(1)
        return Mapping(anidb)
    with fake_sonarr(series, roots, qps), patched(ls, _tmdb_meta=meta, get_anime_mapping=mapping):
        res = asyncio.run(ls.scan_misclassified())
    return res, asked, bool(mapped)


def show(sid, tvdb, root, stype="standard", qp=1, genres=None):
    return {"id": sid, "tvdbId": tvdb, "title": f"Series {sid}", "rootFolderPath": root,
            "seriesType": stype, "qualityProfileId": qp, "genres": genres or []}


# ── the roots ────────────────────────────────────────────────────────────────
one = [show(1, 11, "/tv"), show(2, 12, "/tv")]
check("one root for everything: no split, it is the TV root",
      ls._pick_roots(one, [{"path": "/tv"}]) == (None, "/tv"))
check("two roots, no anime anywhere: no split (documentaries are no anime library)",
      ls._pick_roots([show(1, 11, "/tv"), show(2, 12, "/docs")],
                     [{"path": "/tv"}, {"path": "/docs"}])[0] is None)
split = [show(1, 11, "/tv"), show(2, 12, "/media/anime", "anime")]
check("anime series in a root of their own: split",
      ls._pick_roots(split, [{"path": "/tv"}, {"path": "/media/anime"}]) == ("/media/anime", "/tv"))
check("an empty root named anime next to the TV root: split",
      ls._pick_roots(one, [{"path": "/tv"}, {"path": "/AnimeShows"}]) == ("/AnimeShows", "/tv"))
check("no root folders at all", ls._pick_roots([], []) == (None, None))

# ── the layout ───────────────────────────────────────────────────────────────
check("one root, no anime profile: not applicable",
      {k: ls.layout(one, [{"path": "/tv"}], [ANY])[k] for k in ("split", "has_anime_profile", "applicable")}
      == {"split": False, "has_anime_profile": False, "applicable": False})
check("one root, an anime profile: applicable",
      ls.layout(one, [{"path": "/tv"}], [ANY, ANIME_QP])["applicable"] is True)
check("a split without an anime profile: applicable",
      ls.layout(split, [{"path": "/tv"}, {"path": "/media/anime"}], [ANY])["applicable"] is True)

# ── the scan ─────────────────────────────────────────────────────────────────
res, asked, mapped = scan(one, ["/tv"], [ANY])
check("not applicable: nothing listed, no TMDB lookup, not even the AniDB map",
      res.get("applicable") is False and not asked and not mapped
      and res["counts"] == {"to_tv": 0, "to_anime": 0, "fix_settings": 0, "uncertain": 0}, (res, asked))

mixed = [show(1, 11, "/tv"), show(2, 12, "/tv"), show(3, 13, "/tv"),
         show(4, 14, "/tv", genres=["Animation"])]
res, asked, _ = scan(mixed, ["/tv"], [ANY, ANIME_QP], anidb=[13])
fix = res["fix_settings"]
check("mixed root: the AniDB title gets series type and anime profile, in place",
      [c["sonarr_id"] for c in fix] == [3] and fix[0]["fix"]["moveFiles"] is False
      and fix[0]["fix"]["rootFolderPath"] == "/tv" and fix[0]["fix"]["seriesType"] == "anime"
      and fix[0]["fix"]["qualityProfileId"] == 2, fix)
check("mixed root: nothing to move, nothing uncertain",
      not res["to_tv"] and not res["to_anime"] and not res["uncertain"], res["counts"])
check("mixed root: TMDB is not asked about the ordinary series", asked == [], asked)
check("the scan says what it found", res.get("split") is False and res.get("applicable") is True)

anime_root = [show(1, 11, "/tv"), show(2, 12, "/anime", "anime", 2), show(3, 13, "/anime", "anime", 2)]
res, asked, _ = scan(anime_root, ["/tv", "/anime"], [ANY, ANIME_QP], anidb=[12],
                     tmdb={13: (["US"], True)})
check("split: a Western cartoon in the anime root still goes to TV, files moved",
      [c["sonarr_id"] for c in res["to_tv"]] == [3] and res["to_tv"][0]["fix"]["moveFiles"] is True
      and res["to_tv"][0]["fix"]["rootFolderPath"] == "/tv", res["to_tv"])
check("split: only the anime root's unlisted series is looked up", asked == [13], asked)

# ── the sidebar's question ───────────────────────────────────────────────────
with patched(settings, SONARR_URL="", SONARR_API_KEY=""):
    check("no Sonarr: not applicable", asyncio.run(ls.reclassify_layout())["applicable"] is False)
with fake_sonarr([], [], [], down=True):
    down = asyncio.run(ls.reclassify_layout())
check("Sonarr down: unknown, the entry stays", down["applicable"] is None and down.get("error"), down)
with fake_sonarr(split, ["/tv", "/media/anime"], [ANY]):
    check("Sonarr with a split: applicable", asyncio.run(ls.reclassify_layout())["applicable"] is True)

# ── Sonarr answers with an error, as JSON ────────────────────────────────────
for what, status in (("series", 401), ("rootfolder", 500), ("qualityprofile", 503)):
    for name, ask in (("sidebar", ls.reclassify_layout), ("scan", ls.scan_misclassified)):
        with fake_sonarr(split, ["/tv", "/media/anime"], [ANY], errors={what: status}):
            try:
                res = asyncio.run(ask())
            except Exception as e:  # noqa: BLE001 - the page would get a 500
                res = {"raised": repr(e)}
        check(f"{name}, HTTP {status} on {what}: the answer names the status",
              str(status) in (res.get("error") or "") and res.get("applicable") is None, res)
        check(f"{name}, HTTP {status} on {what}: no layout is remembered", not ls._layout_memo)

check.done()
