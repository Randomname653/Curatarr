"""The subtitle fallback leg reads the enrichment cache on a worker thread.

``_acquire_fallbacks`` looks the anime ids up in the enrichment cache
(``subtitle_provider.anime_ids_for``, a SQLite read) before asking the
operator's subtitle service. Called straight from the coroutine, that read
ran on the event-loop thread and the loop guard logged it as
``subtitle_signals.py (_acquire_fallbacks) [enrichment.db]``.

    python tests/test_subtitle_fallback_off_loop.py
"""
from _harness import check  # noqa: I001 - first: temp stores


from _checks import loop_guarded  # noqa: E402

from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import subtitle_provider as sp  # noqa: E402
from src.services import subtitle_signals as ss  # noqa: E402

with MetadataCache() as cache:
    cache.set_cache("raw:anime:Some Show",
                    {"anilist_id": 777, "anidb_id": 888, "tvdb_id": 999})

settings.SUBTITLE_PROVIDER_URL = "http://subs.invalid"
asked = {}


async def fake_fetch_best(**kw):
    asked.update(kw)
    return "1\n00:00:01,000 --> 00:00:02,000\nhello\n"

sp.fetch_best = fake_fetch_best


async def scenario():
    return await ss._acquire_fallbacks("rk1", "", 24.0, (1, 1),
                                       title_hint="Some Show", media_hint="anime")

res, err, sites = loop_guarded(scenario, mine=("subtitle_signals.py",))
check("the fallback still answers with the provider's text",
      err is None and isinstance(res, tuple) and res[1]["source"] == "provider")
check("the cached anime ids reach the provider",
      asked.get("anilist_id") == 777 and asked.get("anidb_id") == 888)
check("no database statement ran on the event-loop thread", not sites)
check.done()
