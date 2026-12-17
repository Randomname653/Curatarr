"""The enrichment audit tells its Activity card which stage it is in: the
arr ground truth first, then the cache scan with how many profiles it
reads, then the requeue with how many findings are requeued. Only the
findings that earned their one automatic requeue count there: one already
requeued by an earlier audit escalates instead. A dry run and a clean
cache have no requeue stage. The audit runs for real on a seeded cache;
only the arr listing is faked (empty, so the zombie walk is skipped).
All titles here are invented.

    python tests/test_audit_stage_cards.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

import src.routers.enrichment as en  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import EnrichmentFinding  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

timeline: list = []
CARD = object()


def _update(task, processed=None, total=None, message=None, level="info"):
    timeline.append((task, message))


async def _no_arr(cats):
    return []


def _seed(*rows):
    with MetadataCache() as mc:
        for prk, title, rating in rows:
            mc.set_cache(f"enriched:movie:{prk}", {"source": "tmdb+llm", "title": title,
                                                   "rating": rating, "plex_rating_key": prk,
                                                   "tmdb_id": 9000 + int(prk.split(":")[1])},
                         days=30)


def _audit(dry_run=False, task=CARD):
    timeline.clear()
    out = asyncio.run(en._audit_enrichments(dry_run=dry_run, task=task))
    return out, [m for _t, m in timeline]


def _purged(prk):
    with MetadataCache() as mc:
        return mc.get_cache(f"enriched:movie:{prk}") is None


def _keys(msgs):
    return [m.get("i18n") for m in msgs]


def _stage(msgs, key):
    return [m for m in msgs if m.get("i18n") == key]


real = (task_monitor.update, en._collect_arr_items)
task_monitor.update = _update
en._collect_arr_items = _no_arr
try:
    # ── a first audit: two incomplete profiles, one complete ────────────────
    print("first audit")
    _seed(("radarr:21", "Film AQ", 0), ("radarr:22", "Film AR", 0), ("radarr:23", "Film AS", 7.5))
    out, msgs = _audit()
    keys = _keys(msgs)
    check("every update goes to the audit's own card", all(t is CARD for t, _m in timeline))
    check("the stages run in order: ground truth, scan, requeue",
          "task.audit.ground_truth" in keys and "task.audit.auditing" in keys
          and "task.audit.requeue" in keys
          and keys.index("task.audit.ground_truth") < keys.index("task.audit.auditing")
          < keys.index("task.audit.requeue"), keys)
    check("the scan stage names how many profiles it reads",
          _stage(msgs, "task.audit.auditing") == [{"i18n": "task.audit.auditing",
                                                   "vars": {"n": {"num": 3}}}], msgs)
    check("the requeue stage names how many findings are requeued",
          _stage(msgs, "task.audit.requeue") == [{"i18n": "task.audit.requeue",
                                                  "vars": {"n": {"num": 2}}}], msgs)
    check("...the two whose cache rows were purged",
          _purged("radarr:21") and _purged("radarr:22") and not _purged("radarr:23"))
    check("each stage is reported once", len(keys) == len(set(keys)), keys)

    # ── a second audit: one finding comes back, one is new ──────────────────
    print("second audit")
    _seed(("radarr:21", "Film AQ", 0), ("radarr:24", "Film AT", 0))
    out, msgs = _audit()
    with conn.get_db_session() as db:
        sev = {f.plex_rating_key: f.severity for f in db.query(EnrichmentFinding).all()}
    check("the scan counts every profile row (the complete one too)",
          _stage(msgs, "task.audit.auditing")[0]["vars"] == {"n": {"num": 3}}, msgs)
    check("only the new finding is requeued; the returning one escalates",
          _stage(msgs, "task.audit.requeue")[0]["vars"] == {"n": {"num": 1}}
          and sev.get("radarr:21") == "error", (msgs, sev))

    # ── no requeue stage when nothing is requeued ───────────────────────────
    print("dry run, clean cache")
    _seed(("radarr:25", "Film AU", 0))
    out, msgs = _audit(dry_run=True)
    check("a dry run scans but has no requeue stage",
          "task.audit.auditing" in _keys(msgs) and "task.audit.requeue" not in _keys(msgs), msgs)
    with MetadataCache() as mc:
        mc.conn.execute("DELETE FROM api_cache WHERE cache_key LIKE '%enriched:movie:radarr:2_'")
        mc.conn.commit()
    _seed(("radarr:26", "Film AV", 6.5))
    out, msgs = _audit()
    check("a clean cache has no requeue stage",
          _stage(msgs, "task.audit.auditing")[0]["vars"] == {"n": {"num": 1}}
          and "task.audit.requeue" not in _keys(msgs), msgs)

    # ── without a card, or with a broken one ────────────────────────────────
    print("no card")
    _seed(("radarr:27", "Film AW", 0))
    out, msgs = _audit(task=None)
    check("no card: no update at all, and the audit still requeues",
          msgs == [] and out["findings"]["created"] == 1 and _purged("radarr:27"), (msgs, out))

    def _broken(*a, **k):
        raise RuntimeError("card gone")

    task_monitor.update = _broken
    _seed(("radarr:28", "Film AX", 0))
    out = asyncio.run(en._audit_enrichments(dry_run=False, task=CARD))
    check("a failing card update does not stop the audit",
          out["findings"]["created"] == 1 and _purged("radarr:28"), out)
finally:
    task_monitor.update, en._collect_arr_items = real

check.done()
