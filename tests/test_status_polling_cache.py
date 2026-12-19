"""Status numbers change at walker pace; they must not be computed at poll pace.

With the Maintenance view open, the status quartet is polled every ~10s;
recomputing full-table aggregates each time would compete with every real
job. The ttl_response
memo caches each endpoint's payload for a few seconds with single-flight;
auth dependencies still run on every request, only the body is skipped.
"""
import _harness  # noqa: F401,I001 - first: temp stores


import asyncio
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from src.services.ttl_memo import ttl_response


def test_hits_within_ttl_share_one_execution():
    calls = []

    @ttl_response(60, shared=True)
    async def fn(user=None):
        calls.append(1)
        return {"n": len(calls)}

    async def run():
        a = await fn(user="x")
        b = await fn(user="y")      # different caller, same global payload
        return a, b

    a, b = asyncio.run(run())
    assert a == b == {"n": 1}
    assert len(calls) == 1


def test_keys_separate_cache_entries():
    calls = []

    class U:
        def __init__(self, i): self.id = i

    @ttl_response(60, key=lambda **kw: kw["user"].id)
    async def fn(user=None):
        calls.append(user.id)
        return {"uid": user.id}

    async def run():
        assert (await fn(user=U(1)))["uid"] == 1
        assert (await fn(user=U(2)))["uid"] == 2
        assert (await fn(user=U(1)))["uid"] == 1   # cached, no third call

    asyncio.run(run())
    assert calls == [1, 2]


def test_concurrent_cold_calls_single_flight():
    calls = []

    @ttl_response(60, shared=True)
    async def fn():
        calls.append(1)
        await asyncio.sleep(0.05)
        return "v"

    async def run():
        return await asyncio.gather(*(fn() for _ in range(8)))

    assert asyncio.run(run()) == ["v"] * 8
    assert len(calls) == 1, "a poll stampede must share one execution"


def test_exceptions_are_never_cached():
    calls = []

    @ttl_response(60, shared=True)
    async def fn():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("plex down")
        return "ok"

    async def run():
        try:
            await fn()
        except RuntimeError:
            pass
        return await fn()

    assert asyncio.run(run()) == "ok"
    assert len(calls) == 2


def test_the_polled_endpoints_are_actually_memoized():
    def src(rel):
        return (_ROOT / "src" / rel).read_text(encoding="utf-8")

    en = src("routers/enrichment.py")
    # Since issue #100 every site states its kind — keyed, or shared on
    # purpose — and the shared ones carry a trailing comment saying why,
    # so match the decorator head and the function separately.
    for anchor in ('@ttl_response(10, shared=True)', '@ttl_response(15, shared=True, stale=1800)',
                   '@ttl_response(10, shared=True, stale=600)',
                   # per user: the status counts the caller's own watch history
                   '@ttl_response(10, key=lambda **kw: kw["user_id"], stale=600)'):
        assert anchor in en, anchor
    # async when the body awaits, a plain def (memo runs it on a worker
    # thread) when it only reads the database.
    for fn_name in ('enrichment_overview', 'custodian_status_endpoint',
                    'enrichment_status', '_status_counts', 'backfill_status', '_archive_coverage'):
        assert f'async def {fn_name}' in en or f'\ndef {fn_name}' in en, fn_name
    # A plain def is memoized the same way; its body runs on a worker thread.
    assert ('@ttl_response(10, key=lambda **kw: kw["user"].id)\ndef sync_status'
            in src("routers/history.py"))
    assert '@ttl_response(30, shared=True)' in src("routers/libraries.py")


def test_invalidate_forces_the_next_call_to_recompute():
    """A write that must be visible on the next poll (a just-classified
    process) calls endpoint.invalidate(); until then the TTL rules."""
    calls = []

    @ttl_response(60, shared=True)
    async def fn(user=None):
        calls.append(1)
        return {"n": len(calls)}

    async def run():
        await fn(user="x")
        await fn(user="x")          # memo hit
        fn.invalidate()
        return await fn(user="x")   # recomputed

    assert asyncio.run(run()) == {"n": 2}
    assert len(calls) == 2


def test_stale_answer_comes_at_once_while_one_recompute_runs_behind():
    """Past the TTL but inside ``stale``: the last answer at once, one
    background recompute (not one per poll), and the next poll gets it."""
    calls = []
    release = None

    @ttl_response(0.05, shared=True, stale=60)
    async def fn(user=None):
        calls.append(1)
        if len(calls) > 1:
            try:                        # a slow rebuild (bounded: never hang the suite)
                await asyncio.wait_for(release.wait(), 1)
            except asyncio.TimeoutError:
                pass
        return {"n": len(calls)}

    async def run():
        nonlocal release
        release = asyncio.Event()
        first = await fn(user="x")
        await asyncio.sleep(0.1)        # past the TTL
        t0 = asyncio.get_running_loop().time()
        polls = [await fn(user="x") for _ in range(3)]
        waited = asyncio.get_running_loop().time() - t0
        release.set()
        await asyncio.sleep(0.01)       # the rebuild lands
        return first, polls, waited, await fn(user="x")

    first, polls, waited, after = asyncio.run(run())
    assert first == {"n": 1}
    assert polls == [{"n": 1}] * 3, polls          # served stale, no waiting
    assert waited < 0.05, waited
    assert len(calls) == 2, calls                  # one rebuild for three polls
    assert after == {"n": 2}


def test_a_failed_background_recompute_keeps_the_old_answer():
    calls = []

    @ttl_response(0.01, shared=True, stale=60)
    async def fn(user=None):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("database locked")
        return "old"

    async def run():
        await fn(user="x")
        await asyncio.sleep(0.05)
        a = await fn(user="x")
        await asyncio.sleep(0.01)
        return a, await fn(user="x")

    assert asyncio.run(run()) == ("old", "old")
