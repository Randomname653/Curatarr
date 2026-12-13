"""The enrichment outage breaker says which kind of outage stopped a category.

A busy MusicBrainz sheds load with HTTP 503; those requests come back as
misses, and the old message ("78% not_found ... upstream API likely
degraded") sent the owner looking for a fault on our side.
"""
from _harness import check  # noqa: I001 - first: temp stores

import time

from src.services import enrichment_pipeline as ep
from src.services import music_metadata as mm

mm._MB_SHED_AT = 0.0
plain, plain_card = ep._abort_reason("music", 0.78, 50)
check("no shed on record: a generic 'no source' reason with the share",
      "78% of the last 50 music items got no data from any source" in plain
      and "MusicBrainz" not in plain, plain)

mm._MB_SHED_AT = time.monotonic()
busy, busy_card = ep._abort_reason("music", 0.78, 50)
check("a recent 503 names MusicBrainz as busy", busy.startswith("MusicBrainz is busy"), busy)
check("...and says the items come back next run", "retried on the next" in busy, busy)
check("other categories never name MusicBrainz",
      "MusicBrainz" not in ep._abort_reason("anime", 0.6, 50)[0])

check("the task card goes through the dictionary, in the reader's language",
      plain_card == {"i18n": "task.enrich.abort_no_source",
                     "vars": {"cat": {"i18n": "bell.cat.music"}, "pct": 78, "n": 50}}
      and busy_card["i18n"] == "task.enrich.abort_mb_busy", (plain_card, busy_card))

mm._MB_SHED_AT = time.monotonic() - 3600
check("an old shed no longer counts", not mm.mb_shed_recently())
mm._MB_SHED_AT = 0.0

check.done()
