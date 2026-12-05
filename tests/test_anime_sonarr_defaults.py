"""Anime gets a Sonarr root folder and quality profile of its own (2026-12-05).

Before: every add from Curatarr used the one Sonarr default, so anime landed
in the TV root with the TV profile, and Reclassify then offered to move it.
Reclassify itself guessed the anime root and profile from Sonarr's layout
and names, with no way to say "anime and TV share a folder".

Now: Settings → Arr apps → Sonarr has "Anime root folder" and "Anime quality
profile" ("Same as TV shows" = ""/0). An anime add (the rec's category, or a
title on AniDB) uses them; never saved, it uses the same guess Reclassify
makes. Reclassify sorts by the saved choice first. Without Sonarr nothing
changes: no fields, no page.

    python tests/test_anime_sonarr_defaults.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import contextmanager

import src.routers.library as lib  # noqa: E402
import src.services.anime_mapping as am  # noqa: E402
import src.services.arr_client as arr  # noqa: E402
import src.services.library_sorting as ls  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

app_db()

ANY = {"id": 1, "name": "Any"}
HD = {"id": 3, "name": "HD-1080p"}
ANIME_QP = {"id": 2, "name": "[Anime] Remux-1080p"}
ROOTS = [{"path": "/tv"}, {"path": "/anime"}]


def show(sid, root, stype="standard", qp=1):
    return {"id": sid, "tvdbId": 100 + sid, "title": f"Series {sid}", "rootFolderPath": root,
            "seriesType": stype, "qualityProfileId": qp}


split = [show(1, "/tv"), show(2, "/anime", "anime", 2)]
one = [show(1, "/tv"), show(2, "/tv")]


def resolve(series, roots, qps, **saved):
    return ls._resolve(series, roots, qps, saved)


# ── the resolution: saved first, the guess otherwise ─────────────────────────
r = resolve(split, ROOTS, [ANY, ANIME_QP])
check("nothing saved: the guess (anime root, anime-named profile)",
      (r["anime_root"], r["tv_root"], r["anime_pid"]) == ("/anime", "/tv", 2), r)
r = resolve(split, ROOTS, [ANY, ANIME_QP], anime_root="", anime_qp="0")
check("saved 'same as TV': no split, no anime profile, nothing to sort",
      r["anime_root"] is None and r["anime_pid"] is None and not r["anime_pids"], r)
check("... and the layout says so",
      ls.layout(split, ROOTS, [ANY, ANIME_QP], {"anime_root": "", "anime_qp": "0"})["applicable"] is False)
r = resolve(one, [{"path": "/tv"}, {"path": "/cartoons"}], [ANY, HD], anime_root="/cartoons", anime_qp="3")
check("saved on a layout the guess can't read (no 'anime' in any name): used",
      (r["anime_root"], r["anime_pid"], r["anime_pname"]) == ("/cartoons", 3, "HD-1080p"), r)
check("... so Reclassify has something to sort",
      ls.layout(one, [{"path": "/tv"}, {"path": "/cartoons"}], [ANY, HD],
                {"anime_root": "/cartoons", "anime_qp": "3"})["applicable"] is True)
r = resolve(split, ROOTS, [ANY, ANIME_QP], anime_root="/gone", anime_qp="9")
check("a saved folder or profile Sonarr no longer has: same as TV, nothing moves",
      r["anime_root"] is None and r["anime_pid"] is None, r)
r = resolve(split, ROOTS, [ANY, ANIME_QP], tv_root="/anime", tv_qp="2")
check("old TV default pointing at the guessed anime folder/profile: the guess stays",
      (r["anime_root"], r["tv_root"], r["anime_pid"], r["tv_default_pid"]) == ("/anime", "/tv", 2, 1), r)
r = resolve(split, ROOTS, [ANY, HD, ANIME_QP], tv_qp="3")
check("a saved TV profile is the TV default", r["tv_default_pid"] == 3, r)
r = resolve(split, ROOTS, [ANY, ANIME_QP], anime_root="/tv", anime_qp="1", tv_root="/tv", tv_qp="1")
check("anime saved as the TV folder and profile: same as TV",
      r["anime_root"] is None and r["anime_pid"] is None, r)
check("has_anime: a series typed anime counts, even in one root",
      ls.layout([show(1, "/tv", "anime")], [{"path": "/tv"}], [ANY])["has_anime"] is True)
check("has_anime: no anime anywhere", ls.layout(one, [{"path": "/tv"}], [ANY])["has_anime"] is False)

# ── without Sonarr: nothing to show ──────────────────────────────────────────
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


with patched(settings, SONARR_URL="", SONARR_API_KEY=""):
    shape = asyncio.run(ls.reclassify_layout())
check("no Sonarr: not applicable, no anime fields to fill",
      shape["applicable"] is False and shape.get("sonarr") is False and not shape.get("anime_root"), shape)

# ── the stored choice ────────────────────────────────────────────────────────
lib.library_set_defaults("sonarr", lib.ArrDefaultsRequest(
    root_folder_path="/tv", quality_profile_id=1, anime_root_folder_path="", anime_quality_profile_id=0), None)
d = lib._read_defaults("sonarr")
check("'same as TV' is stored, not skipped (it differs from never saved)",
      d.get("anime_root_folder_path") == "" and d.get("anime_quality_profile_id") == 0, d)
check("saved_anime_defaults reads the same rows",
      ls.saved_anime_defaults() == {"tv_root": "/tv", "tv_qp": "1", "anime_root": "", "anime_qp": "0"})


# ── the add ──────────────────────────────────────────────────────────────────
class FakeSonarr:
    def __init__(self):
        self.added = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def add_series(self, **kw):
        self.added = kw
        return {"id": 7}


class Mapping:
    def __init__(self, anidb):
        self.tvdb_to_anidb = {t: 1 for t in anidb}


def add(series_type=None, tvdb=500, anidb=(), guess=None, mapping_down=False):
    fake = FakeSonarr()
    guesses = []

    async def mapping():
        if mapping_down:
            raise RuntimeError("no mapping")
        return Mapping(anidb)

    async def layout():
        guesses.append(1)
        return guess or {}

    async def tag(_client):
        return None
    req = lib.LibraryAddRequest(service="sonarr", title="Invented Show", tvdb_id=tvdb,
                                series_type=series_type)
    with patched(settings, SONARR_URL="http://sonarr.lan", SONARR_API_KEY="k"), \
         patched(lib, _make_client=lambda *a: fake), patched(am, get_anime_mapping=mapping), \
         patched(arr, ensure_curatarr_tag=tag), patched(ls, reclassify_layout=layout):
        asyncio.run(lib.library_add(req, None))
    a = fake.added
    return (a["root_folder_path"], a["quality_profile_id"], a["series_type"]), bool(guesses)


def save(**kw):
    for k, v in kw.items():
        set_state(f"lib_default:sonarr:{k}", str(v))


def forget(*keys):
    from src.database.connection import get_db_session
    from src.database.models import AppState
    with get_db_session() as db:
        db.query(AppState).filter(AppState.key.in_([f"lib_default:sonarr:{k}" for k in keys])).delete(
            synchronize_session=False)
        db.commit()


save(anime_root_folder_path="/anime", anime_quality_profile_id=2)
check("an anime rec goes to the anime root with the anime profile",
      add("anime")[0] == ("/anime", 2, "anime"))
check("a title on AniDB counts as anime without being told",
      add(None, tvdb=600, anidb=[600])[0] == ("/anime", 2, "anime"))
check("a TV title stays on the TV defaults", add(None, tvdb=700)[0] == ("/tv", 1, "standard"))
check("no anime mapping to hand: added as before, as a TV show",
      add(None, tvdb=600, mapping_down=True)[0] == ("/tv", 1, "standard"))
check("asked for 'standard' explicitly: AniDB isn't consulted",
      add("standard", tvdb=600, anidb=[600])[0] == ("/tv", 1, "standard"))
save(anime_root_folder_path="", anime_quality_profile_id=0)
got, guessed = add("anime")
check("saved 'same as TV': anime goes to the TV root and profile, typed anime",
      got == ("/tv", 1, "anime") and not guessed, got)
forget("anime_root_folder_path", "anime_quality_profile_id")
got, guessed = add("anime", guess={"anime_root": "/anime", "anime_profile_id": 2})
check("never saved: the same guess Reclassify makes", got == ("/anime", 2, "anime") and guessed, got)
got, _ = add("anime", guess={"applicable": None, "error": "Sonarr unreachable"})
check("never saved, Sonarr can't be read: the TV defaults", got == ("/tv", 1, "anime"), got)
check("the add left the saved choice alone", get_state("lib_default:sonarr:anime_root_folder_path") is None)

check.done()
