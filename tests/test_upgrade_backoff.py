"""The hourly upgrade pass leaves a title alone while its not-found
backoff runs.

The pass forces its keys past the run's pre-filter. Two anime that no
source knew came back every hour, each time found nothing again and each
time rebuilt the member's taste vector (NAS, 2026-12-03). All titles here
are invented.

    python tests/test_upgrade_backoff.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

conn = app_db()

from src.database.models import EnrichmentStatus  # noqa: E402
from src.services.scheduler import upgrade_candidates  # noqa: E402

now = datetime(2026, 12, 3, 12, 0)
with conn.get_db_session() as db:
    for prk, title, at, retry in [
            ("7001", "Lantern Courier", 1, None),                         # never missed
            ("7002", "Copper Tide", 2, now + timedelta(days=3)),          # missed, waiting
            ("7003", "Velvet Harbor", 3, now - timedelta(hours=1)),       # missed, due again
    ]:
        db.add(EnrichmentStatus(plex_rating_key=prk, title=title, media_category="anime",
                                enriched=True, fetch_tier="fast", provisional=True,
                                enriched_at=now - timedelta(days=10 - at), next_retry_at=retry))
    db.add(EnrichmentStatus(plex_rating_key="7004", title="Glass Meridian", media_category="anime",
                            enriched=True, fetch_tier="full", provisional=False,
                            enriched_at=now - timedelta(days=20)))
    db.commit()
    got = upgrade_candidates(db, now)

check("a provisional row is taken, the longest waiting first", got[:1] == ["7001"], got)
check("a row inside its not-found backoff is left alone", "7002" not in got, got)
check("a row whose backoff ran out is taken again", "7003" in got, got)
check("a finished row is not taken", "7004" not in got, got)

check.done()
