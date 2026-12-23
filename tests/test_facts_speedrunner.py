"""scripts/facts_speedrunner.py prints its tables and picks its sources.

The source names come from archive_backfill.coverage() as translation specs,
not as text. Offline: the walkers are replaced, nothing is fetched.

    python tests/test_facts_speedrunner.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import contextlib
import io
import sys

app_db()

import scripts.facts_speedrunner as fs  # noqa: E402
from src.services.archive_backfill import coverage  # noqa: E402

real = coverage()
check("coverage() names its sources with specs", all(isinstance(s["label"], dict) for s in real["sources"]))
fake = {**real, "sources": [{**s, "missing": 3, "pct": 40.0} for s in real["sources"]]}
fs.coverage = lambda: fake
ran = []


async def run_source(key, **_kw):
    ran.append(key)
    return {"visited": 3, "added": 1}


fs.run_source = run_source


def call(*args):
    """(exit code, printed text, sources run) of one call."""
    ran.clear()
    out, argv = io.StringIO(), sys.argv
    sys.argv = ["facts_speedrunner.py", *args]
    try:
        with contextlib.redirect_stdout(out):
            code = asyncio.run(fs.main())
    finally:
        sys.argv = argv
    return code, out.getvalue(), list(ran)


code, text, keys = call("--dry-run")
check("a dry run prints the coverage and writes nothing", code == 0 and not keys and "would run:" in text, text)
code, text, keys = call("--only", "omdb")
check("a real run names its source in English, before and after",
      code == 0 and keys == ["omdb"] and "-- coverage now --" in text and "i18n" not in text, text)
code, text, keys = call("--skip-significance")
check("--skip-significance skips that one source only",
      code == 0 and "significance" not in keys and "reception" in keys, keys)

check.done()
