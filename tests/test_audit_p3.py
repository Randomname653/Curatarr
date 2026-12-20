"""Third batch from an outside code audit: threads that met on shared state,
and a few small guards. Each check is the case the old code got wrong.

    python tests/test_audit_p3.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import threading
import time

app_db()

# ── a malformed Content-Length is "unknown", not a crash ──────────────────
from src.services.http_client import declared_length  # noqa: E402

check("Content-Length: a number, absent, garbage, negative",
      [declared_length(h) for h in ({"content-length": "12"}, {}, {"content-length": "12, 12"},
                                    {"content-length": "-5"})] == [12, 0, 0, 0])

# ── a language read that began before a save does not cache the old value ─
import src.services.user_language as ul  # noqa: E402

ul._cache.clear()
real_stored = ul.stored_setting


def _slow_read(uid):
    ul._changes[uid] = ul._changes.get(uid, 0) + 1   # the user saves while this read runs
    return "de"


ul.stored_setting = _slow_read
try:
    ul.user_language(7)
finally:
    ul.stored_setting = real_stored
check("a read overtaken by a save leaves the cache empty", 7 not in ul._cache, ul._cache)

# ── the sidebar layout: a fetch from before a move is not kept ────────────
import src.services.library_sorting as ls  # noqa: E402

gen = ls._layout_gen[0]
ls.forget_layout()
check("forget_layout moves the generation on", ls._layout_gen[0] == gen + 1)

# ── pool_kept reads the dict once ─────────────────────────────────────────
import src.services.recommendations_engine as re_  # noqa: E402


class _PopsOnSecondRead(dict):
    reads = 0

    def get(self, k, d=None):
        self.reads += 1
        return super().get(k, d)

    def __getitem__(self, k):
        raise KeyError(k)   # the old code's second read, after a new run popped it

    def __contains__(self, k):
        return True


saved = re_._POOL_KEPT, dict(re_.DELETION_RUN_SUMMARY)
re_._POOL_KEPT = _PopsOnSecondRead({"movie": {"a"}})
re_.DELETION_RUN_SUMMARY["movie"] = {"stopped": False}
try:
    got = re_.pool_kept("movie")
except KeyError:
    got = "KeyError"
finally:
    re_._POOL_KEPT = saved[0]
    re_.DELETION_RUN_SUMMARY.clear()
    re_.DELETION_RUN_SUMMARY.update(saved[1])
check("pool_kept never reads the key twice", got == {"a"}, got)

# ── the pitcher switch: two starts at once claim it once ──────────────────
import src.services.pitcher_switch as ps  # noqa: E402

real_changes, real_needs = ps.changes, ps._needs_node
ps._running["on"] = False
ps.changes = lambda: (time.sleep(0.05), [{"node": "nas"}])[1]
ps._needs_node = lambda c: False
outcomes: list = []


def _start():
    try:
        ps.start()
        outcomes.append("ok")
    except RuntimeError:
        outcomes.append("busy")


try:
    threads = [threading.Thread(target=_start) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
finally:
    ps.changes, ps._needs_node = real_changes, real_needs
    ps._running["on"] = False
check("two pitcher starts at once: one runs, one is told it runs", sorted(outcomes) == ["busy", "ok"], outcomes)
