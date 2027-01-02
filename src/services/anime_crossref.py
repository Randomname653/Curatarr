"""Anime re-resolution through the TVDB -> AniDB -> AniList crossref.

The audit flags anime whose profile names a different entity than the arr
item (``wrong_entity:*``) or shares its AniList id with another title
(``id_conflict:anilist_id``). Sonarr knows the series by its TVDB id; the
anime-lists mapping names the AniDB entry of that TVDB series, and the
offline snapshot names the AniList id of that AniDB entry (year-checked).
When that chain gives ONE answer and it is not the profile's, the item gets
an automatic pin on it and re-enriches. The audit cannot see a record that
came from MyAnimeList alone, so every stored anime record is compared with
the snapshot's answer as well (``drifted``). A good share of the
pending anime findings resolve this way; the rest have several
AniDB entries per TVDB series (no main one), no AniList id, no mapping, or
no known arr year (the year check is what keeps a drifted AniDB id out),
and stay for the owner.

An item that already has a pin is never touched: the owner's pin wins, and
an automatic pin that did not fix the item is not re-pinned in a loop."""
import contextlib
import logging
import sqlite3
from typing import Optional

from src.database.connection import get_db_session
from src.services import anime_offline
from src.services.i18n import spec

logger = logging.getLogger(__name__)

NOTE = "auto: TVDB -> AniDB -> AniList crossref"
_KINDS_PREFIX = ("wrong_entity:",)
_KINDS = ("id_conflict:anilist_id",)


def main_anidb(tvdb_id: int, path=None) -> Optional[int]:
    """The AniDB entry a TVDB series maps to: the one primary row, or the
    only row. Several entries without a single primary one (one TVDB series
    split into seasons on AniDB) give None - which one is meant is a guess."""
    return main_anidbs([tvdb_id], path).get(int(tvdb_id or 0))


def main_anidbs(tvdb_ids, path=None) -> dict:
    """{TVDB id: ``main_anidb``'s answer} for the ids that have one, over one
    connection: a run over a library asks once."""
    from src.database.loop_guard import sqlite_connect
    from src.services.anime_mapping import MAPPING_DB_PATH
    path = path or MAPPING_DB_PATH
    ids = sorted({int(t) for t in tvdb_ids if t})
    if not ids or not path.exists():
        return {}
    entries: dict = {}           # TVDB id -> [(AniDB id, primary)]
    with contextlib.closing(sqlite_connect(path)) as con:
        primary = "is_primary"
        try:
            con.execute("SELECT is_primary FROM anime_mapping LIMIT 1")
        except sqlite3.OperationalError:
            primary = "1"        # a file from before the column: every row counts as primary
        for i in range(0, len(ids), 500):
            some = ids[i:i + 500]
            for tvdb, anidb, main in con.execute(
                    f"SELECT tvdb_id, anidb_id, {primary} FROM anime_mapping WHERE tvdb_id IN "  # nosec B608 - a literal and '?' placeholders
                    f"({','.join('?' * len(some))})", some):
                entries.setdefault(tvdb, []).append((anidb, main))
    out = {}
    for tvdb, rows in entries.items():
        mains = {a for a, p in rows if p}
        if len(mains) == 1:
            out[tvdb] = mains.pop()
        elif len(rows) == 1:
            out[tvdb] = rows[0][0]
    return out


def _profile_anilist(kind: str, detail: dict):
    if kind.startswith("id_conflict:"):
        return detail.get("value")
    return detail.get("profile_anilist_id")


def candidates(db) -> list[dict]:
    """The pending anime findings worth a crossref, one per arr item: Sonarr
    items with a TVDB id, a known arr year and no pin yet."""
    import json
    from src.database.models import (ArrEnrichmentStatus as AES, EnrichmentFinding as F,
                                     EnrichmentStatus as ES, MediaMatchOverride as MO)
    from src.services import enrichment_state as _ES
    pinned = {(s, a) for s, a in db.query(MO.service, MO.arr_id).all()}
    out: dict = {}
    rows = db.query(F).filter(F.status == "pending", F.category == "anime",
                              F.service == "sonarr", F.arr_id.isnot(None)).all()
    for f in rows:
        if not (f.kind in _KINDS or f.kind.startswith(_KINDS_PREFIX)):
            continue
        if ("sonarr", f.arr_id) in pinned or f.arr_id in out:
            continue
        try:
            detail = json.loads(f.detail or "{}")
        except ValueError:
            detail = {}
        out[f.arr_id] = {"arr_id": f.arr_id, "title": f.title, "kind": f.kind,
                         "profile_anilist_id": _profile_anilist(f.kind, detail),
                         "year": detail.get("arr_year")}
    for arr_id, c in list(out.items()):
        a = db.query(AES.tvdb_id, AES.title).filter(AES.service == "sonarr", AES.arr_id == arr_id).first()
        c["tvdb_id"] = a.tvdb_id if a else None
        c["title"] = c["title"] or (a.title if a else None)
        if not c["year"]:
            e = db.query(ES.sources_state).filter(ES.plex_rating_key == f"sonarr:{arr_id}").first()
            ctx = _ES.parse_sources_state(e.sources_state).get(_ES.CONTEXT_KEY) if e else None
            c["year"] = ctx.get("arr_year") if isinstance(ctx, dict) else None
        if not (c["tvdb_id"] and c["year"]):
            del out[arr_id]
    return list(out.values())


def resolve(c: dict, mapping_path=None) -> Optional[int]:
    """The AniList id the crossref names for one candidate, if it differs
    from the profile's; None when the chain breaks or agrees."""
    anidb = main_anidb(c["tvdb_id"], mapping_path)
    if not anidb:
        return None
    hit = anime_offline.lookup(anidb_id=anidb, year=int(c["year"]))
    pick = (hit or {}).get("anilist_id")
    if not pick or str(pick) == str(c.get("profile_anilist_id") or ""):
        return None
    return int(pick)


def drifted(db) -> list[dict]:
    """Sonarr anime whose stored record is another work than the snapshot says
    (the film, a special or another season), with the right id in ``pick``."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.models import (ArrEnrichmentStatus as AES, MediaMatchOverride as MO,
                                     SeriesEdition as SE)
    pinned = {a for (a,) in db.query(MO.arr_id).filter(MO.service == "sonarr")}
    years = dict(db.query(SE.arr_id, SE.year).filter(SE.service == "sonarr", SE.year.isnot(None)))
    rows = [r for r in db.query(AES.arr_id, AES.title, AES.tmdb_id, AES.tvdb_id).filter(
                AES.service == "sonarr", AES.category == "anime", AES.tvdb_id.isnot(None))
            if r.arr_id not in pinned and r.arr_id in years]
    stored = []                  # (AniList id, MyAnimeList id) of each row's record
    with MetadataCache() as cache:
        for i in range(0, len(rows), 100):      # raw records are large: a few at a time
            part = rows[i:i + 100]
            raw = cache.get_cache_many([f"raw:anime:{k}" for r in part for k in (r.tmdb_id, r.tvdb_id) if k])
            for r in part:
                hit = raw.get(f"raw:anime:{r.tmdb_id}") or raw.get(f"raw:anime:{r.tvdb_id}")
                rec = (hit or {}).get("response") or {}
                stored.append((rec.get("anilist_id"), rec.get("mal_id")))
    known = [(r, have[0]) for r, have in zip(rows, anime_offline.entries_for_records(stored)) if have]
    anidb = main_anidbs(r.tvdb_id for r, _ in known)
    picks = anime_offline.anilist_for_titles([(r.title, years[r.arr_id], anidb.get(r.tvdb_id)) for r, _ in known])
    return [{"arr_id": r.arr_id, "title": r.title, "pick": pick, "profile_anilist_id": have}
            for (r, have), pick in zip(known, picks) if pick and pick != have]


def pin(c: dict, anilist_id: int) -> bool:
    """Write the automatic pin and close the item's findings (the weekly
    audit re-raises after the grace week if the pin did not fix it)."""
    from src.database.models import MediaMatchOverride as MO
    from src.services import enrichment_state as _ES
    with get_db_session() as db:
        if db.query(MO.id).filter(MO.service == "sonarr", MO.arr_id == c["arr_id"]).first():
            return False      # pinned meanwhile (the owner was faster)
        db.add(MO(service="sonarr", arr_id=c["arr_id"], category="anime", title=c.get("title"),
                  anilist_id=anilist_id, note=NOTE, created_by=None))
        _ES.resolve_item_findings(db, f"sonarr:{c['arr_id']}", note=NOTE)
        db.commit()
    return True


async def run_anime_crossref(task=None) -> dict:
    """Custodian task: pin and re-enrich every anime finding the crossref
    settles and every stored record of another work. No model, no network:
    local SQLite files."""
    from src.database.runner import run_read, run_write
    from src.services.match_override import _purge_and_requeue_item
    from src.services import kb_overview as _kb

    def _cands():
        with get_db_session() as db:
            found = {c["arr_id"]: c for c in candidates(db)}
            return list({**found, **{c["arr_id"]: c for c in drifted(db)}}.values())

    cands = await run_read(_cands)
    pinned = []
    for i, c in enumerate(cands):
        if task is not None:
            try:
                from src.services.task_monitor import task_monitor
                task_monitor.update(task, processed=i, total=len(cands),
                                    message=spec("task.crossref.pinned", n=len(pinned)))
            except Exception:  # noqa: BLE001 - progress card only
                pass
        anilist = c.get("pick") or await run_read(resolve, c)
        if not anilist or not await run_write(pin, c, anilist):
            continue
        await run_write(_purge_and_requeue_item, "sonarr", c["arr_id"], "anime")
        pinned.append(c["arr_id"])
        logger.info("[anime-crossref] %s (sonarr:%s): profile AniList %s -> %s",
                    c.get("title"), c["arr_id"], c.get("profile_anilist_id"), anilist)
    if pinned:
        _kb.invalidate()
    logger.info("[anime-crossref] %d candidates, %d pinned", len(cands), len(pinned))
    return {"candidates": len(cands), "pinned": len(pinned)}
