"""The summariser switch (services/summariser_switch): the bell notice, the
measurement behind its time estimate, the switch itself, the endpoints that
start them, and the summariser call they rest on.

    python tests/test_summariser_switch.py

Offline: a temp enrichment cache, DB and .env from _harness, no Ollama (the
model calls, pulls and bakes are stubbed).
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.cache.metadata_cache import MetadataCache
from src.config import settings
from src.routers import enrichment as er
from src.routers import setup as st
from src.routers.auth import get_current_user, require_admin
from src.services import archive_backfill as ab
from src.services import enrichment_jobs as ejobs
from src.services import host_advice as ha
from src.services import llm_lane as L
from src.services import llm_priority as lp
from src.services import media_enricher as me
from src.services import pc_guard
from src.services import setup_wizard as sw
from src.services import summariser_switch as ss
from src.services.app_state import get_state, set_state
from src.services.llm_utils import ollama_options
from src.services.ollama_hosts import ollama_for

ROOT = Path(__file__).resolve().parents[1]
conn = app_db()
_SAVED = {k: getattr(settings, k, None) for k in (
    "BASE_SUMMARIZER_MODEL", "BASE_CURATOR_MODEL", "SUMMARIZER_NUM_GPU", "OLLAMA_PC_ENDPOINT",
    "ENRICH_ON_PC", "PC_BASE_SUMMARIZER_MODEL", "PC_BASE_CURATOR_MODEL", "PC_SUMMARIZER_NUM_GPU")}
_SAVED_FNS = [(m, n, getattr(m, n)) for m, n in (
    (ab, "stale_raw_samples"), (me, "summarize_with_small_llm"), (me, "ollama_client"),
    (ss, "_ensure_pulled"), (ss, "_load"), (ss, "_unload"), (ss, "_build"),
    (lp, "make_room_for_summarizer"), (er, "_run_resummarise"), (ha, "node_card"),
    (L, "lane"), (pc_guard, "ollama_client"), (ss, "measure"), (ss, "switch"))]


def _env(**changes):
    """The temp .env with these values, and the settings read back from it."""
    sw.write_env(sw.merge_env_config(sw.current_env_config(), changes))
    settings.__init__()
    ss.save_state({})
    ss.forget()


def _env_text() -> str:
    return Path(sw.ENV_PATH).read_text(encoding="utf-8")


def _env_value(key: str) -> list:
    return [line.split("=", 1)[1] for line in _env_text().splitlines() if line.startswith(key + "=")]


async def _nop(*a, **k):
    return True


# ── a library with stale summaries ────────────────────────────────────────
cache = MetadataCache()
cur, old = me._PROMPT_VERSION, "v-old"
for cat, key, ver, source in [("movie", "m1", cur, "tmdb+llm"), ("movie", "m2", old, "tmdb+llm"),
                              ("movie", "m3", old, "llm"), ("music", "x1", old, "lastfm+llm"),
                              ("music", "x2", old, "lastfm+llm")]:
    cache.set_cache(f"enriched:{cat}:{key}", {"title": f"Title {key}", "source": source,
                                              "prompt_version": ver, "plex_rating_key": f"prk-{key}"})
for key in ("m2", "m3"):
    cache.set_cache(f"raw:movie:{key}", {"title": f"Title {key}", "media_type": "movie"})
# An artist known by id alone never reaches the model; one with tags does.
cache.set_cache("raw:music:x1", {"title": "Title x1", "media_type": "music"})
cache.set_cache("raw:music:x2", {"title": "Title x2", "media_type": "music", "tags": ["dub"]})
cache.conn.commit()

try:
    # ── counts in SQL, cached, only while the notice shows ────────────────
    counts = {r["key"]: r for r in ab.summary_counts(cache)}
    check("summary counts: stale polished summaries per category, in SQL",
          counts["summary:movie"]["missing"] == 2 and counts["summary:movie"]["done"] == 1
          and counts["summary:music"]["missing"] == 2, counts)
    samples = ab.stale_raw_samples(5, cache)
    check("measurement samples leave out the artist the model never sees",
          sorted(s["title"] for s in samples) == ["Title m2", "Title m3", "Title x2"], samples)

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b", summarizer_num_gpu=99)
    first = ss.stale_counts()
    cache.set_cache("enriched:show:s1", {"title": "Title s1", "source": "tvdb+llm",
                                         "prompt_version": old, "plex_rating_key": "prk-s1"})
    cache.conn.commit()
    check("stale_counts is cached: a new stale row does not show before the cache runs out",
          ss.stale_counts() == first and first["by_category"].get("movie") == 2, first)
    ss.forget()
    check("...and shows once it is dropped", ss.stale_counts()["by_category"].get("show") == 1)

    # ── the notice (this server only) ─────────────────────────────────────
    a = ss.advise()
    check("granite with a 24 GB curator: the notice recommends gemma4:12b on this server",
          a and a["changes"] == [{"host": "main", "current": "granite4.1:8b", "desired": "gemma4:12b",
                                  "offload": False, "size_gb": a["changes"][0]["size_gb"],
                                  "bench_pct": 63}]
          and a["key"] == "main:granite4.1:8b->gemma4:12b", a)
    items = ss.bell_items(lang="en")
    it = items[0] if items else {}
    check("...with Measure time, Later and Keep current",
          it.get("action", {}).get("key") == "summariser_measure"
          and it.get("secondary", {}).get("key") == "summariser_later"
          and it.get("tertiary", {}).get("key") == "summariser_keep"
          and it.get("action", {}).get("arg", "").startswith("gemma4:12b@"), it)
    check("...naming v10, the per-category counts and a percentage",
          "v10" in it.get("text", "") and "Movies 2" in it.get("text", "")
          and "63 %" in it.get("text", ""), it.get("text"))
    settings.BASE_CURATOR_MODEL = "gemma4:e4b-it-qat"
    ss.forget()
    check("a small curator's card gets a small-card tier",
          (ss.advise() or {"changes": [{}]})["changes"][0].get("desired") in ("gemma4:e4b", "qwen3.5:4b"))
    settings.BASE_CURATOR_MODEL = "gemma4:31b"
    ss.forget()

    ss.later()
    check("Later: quiet for now", ss.bell_items(lang="en") == [])
    state = ss.load_state()
    state["later_until"]["at"] = "2000-01-01T00:00:00"
    ss.save_state(state)
    check("...and back once the week is over", len(ss.bell_items(lang="en")) == 1)
    ss.keep()
    check("Keep current: quiet for this recommendation", ss.bell_items(lang="en") == [])
    settings.BASE_SUMMARIZER_MODEL = "llama3.2:3b"
    ss.forget()
    check("...and back when the recommendation changes (another key)", len(ss.bell_items(lang="en")) == 1)

    settings.BASE_SUMMARIZER_MODEL = "gemma4:12b"
    ss.forget()

    def _no_counts():
        raise AssertionError("counted")
    _real_counts, ss.stale_counts = ss.stale_counts, _no_counts
    try:
        check("a benched summariser: no notice, and nothing is counted for it", ss.bell_items(lang="en") == [])
    finally:
        ss.stale_counts = _real_counts

    # ── a split install that enriches on the node ─────────────────────────
    settings.BASE_SUMMARIZER_MODEL = "granite4.1:8b"
    settings.OLLAMA_PC_ENDPOINT = "http://node.invalid:11434"
    settings.PC_BASE_SUMMARIZER_MODEL = "granite4.1:8b"
    settings.PC_BASE_CURATOR_MODEL = "gemma4:31b"
    ha.node_card = lambda: {"vram_gb": 8.0, "name": None, "source": "agent"}
    settings.ENRICH_ON_PC = False
    ss.forget()
    a = ss.advise()
    check("split: the node is asked about too, ENRICH_ON_PC or not (it can go on any time)",
          [c["host"] for c in a["changes"]] == ["main", "pc"], a)
    settings.ENRICH_ON_PC = True
    ha.node_card = lambda: {"vram_gb": 24.0, "name": None, "source": "agent"}
    ss.forget()
    a24 = ss.advise()
    check("a node whose card holds the server's model gets the same one",
          [(c["host"], c["desired"]) for c in a24["changes"]]
          == [("main", "gemma4:12b"), ("pc", "gemma4:12b")], a24)
    settings.BASE_SUMMARIZER_MODEL = "gemma4:12b"
    ss.forget()
    a_only = ss.advise()
    check("the server already benched, the node on another model: the bell offers the node's switch",
          [(c["host"], c["desired"]) for c in a_only["changes"]] == [("pc", "gemma4:12b")], a_only)
    settings.BASE_SUMMARIZER_MODEL = "granite4.1:8b"
    ha.node_card = lambda: {"vram_gb": 8.0, "name": None, "source": "agent"}
    ss.forget()
    a = ss.advise()
    check("a smaller node card: the best tier it holds",
          [(c["host"], c["desired"]) for c in a["changes"]]
          == [("main", "gemma4:12b"), ("pc", "gemma4:e4b")], a)
    check("...and the switch writes each host's own keys",
          ss.env_changes(a) == {"base_summarizer_model": "gemma4:12b", "summarizer_num_gpu": 99,
                                "pc_base_summarizer_model": "gemma4:e4b", "pc_summarizer_num_gpu": 99})
    ha.node_card = lambda: {"vram_gb": 4.0, "name": None, "source": "agent"}
    a4 = ss.advise()
    check("a 4 GB node: an offload tier, written as -1 for the node only",
          ss.env_changes(a4)["pc_summarizer_num_gpu"] == -1
          and ss.env_changes(a4)["summarizer_num_gpu"] == 99, a4)
    ha.node_card = lambda: {"vram_gb": 2.0, "name": None, "source": "agent"}
    check("a node where no tier fits: no notice at all (never one host of two)", ss.advise() is None)
    ha.node_card = lambda: {"vram_gb": 8.0, "name": None, "source": "agent"}
    settings.BASE_SUMMARIZER_MODEL = "gemma4:12b"
    check("the re-summarise waits until every summarising host runs a benched model",
          ab.summary_offered() is False)
    settings.PC_BASE_SUMMARIZER_MODEL = "gemma4:e4b"
    check("...and opens once both do", ab.summary_offered() is True)

    settings.SUMMARIZER_NUM_GPU, settings.PC_SUMMARIZER_NUM_GPU = 99, -1
    check("placement per host: the node's own num_gpu while enrichment goes there",
          L.summarizer_gpu("pc") == {} and L.summarizer_gpu("main") == {"num_gpu": 99})
    import src.services.ollama_hosts as oh                  # noqa: E402
    _real_usable, oh.pc_usable = oh.pc_usable, lambda: True
    try:
        check("...ENRICH_ON_PC alone keeps this server's consumer here", L._enrich_host() == "main")
        with oh.pin_enrich("pc"):
            check("...and the node's consumer (pinned) gets the node's",
                  L._enrich_host() == "pc" and L.summarizer_gpu() == {})
    finally:
        oh.pc_usable = _real_usable
    check("...back on this server's value while the node is away", L._enrich_host() == "main"
          and L.summarizer_gpu() == {"num_gpu": 99})
    for k in ("OLLAMA_PC_ENDPOINT", "ENRICH_ON_PC", "PC_BASE_SUMMARIZER_MODEL",
              "PC_BASE_CURATOR_MODEL", "PC_SUMMARIZER_NUM_GPU"):
        setattr(settings, k, _SAVED[k])

    # ── the summariser call: unchanged without model=, overridable with it ─
    posted = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"message": {"content": '{"plot_summary": "A plot.", "embedding_text": "x"}'}}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            posted.append((url, json))
            return _Resp()

    me.ollama_client = lambda timeout=None: _Client()
    raw = {"title": "Some Film", "media_type": "movie", "source": "tmdb", "overview": "A plot."}
    res = asyncio.run(me.summarize_with_small_llm(raw))
    url, body = posted[-1] if posted else ("", {})
    expected = {"model": me.SUMMARIZER_MODEL, "stream": False,
                **ollama_options(temperature=0.1, num_predict=2600)}
    check("pin: without model= the summariser sends exactly the old payload to the old host",
          url == f"{ollama_for('enrich')}/api/chat"
          and {k: v for k, v in body.items() if k != "messages"} == expected
          and [m["role"] for m in body["messages"]] == ["user"]
          and (res or {}).get("source") == "tmdb+llm", (url, body))
    asyncio.run(me.summarize_with_small_llm(raw, model="gemma4:12b", url="http://cand.invalid:1",
                                            place={"num_ctx": 8192}))
    url, body = posted[-1]
    check("a measured candidate: its host, its placement (no num_gpu pin), the bake's system prompt",
          url == "http://cand.invalid:1/api/chat" and body["model"] == "gemma4:12b"
          and body["options"].get("num_ctx") == 8192 and "num_gpu" not in body["options"]
          and body["options"]["temperature"] == 0.1
          and body["messages"][0] == {"role": "system", "content": sw.SUMMARIZER_SYSTEM_PROMPT}, body)
    # ENRICH_ON_PC with a node that comes and goes between lookups: the
    # address and the placement come from one answer.
    import src.services.ollama_hosts as oh                  # noqa: E402
    settings.OLLAMA_PC_ENDPOINT, settings.ENRICH_ON_PC = "http://node.invalid:11434", True
    settings.SUMMARIZER_NUM_GPU, settings.PC_SUMMARIZER_NUM_GPU = 99, -1
    flips = {"n": 0}

    def _flipping():
        flips["n"] += 1
        return flips["n"] % 2 == 1
    _real_usable, oh.pc_usable = oh.pc_usable, _flipping
    try:
        pairs = []
        with oh.pin_enrich("pc"):
            for _ in range(4):
                posted.clear()
                asyncio.run(me.summarize_with_small_llm(raw))
                url, body = posted[-1]
                pairs.append((urlparse(url).hostname == "node.invalid", body["options"].get("num_gpu")))
    finally:
        oh.pc_usable = _real_usable
        for k in ("OLLAMA_PC_ENDPOINT", "ENRICH_ON_PC", "SUMMARIZER_NUM_GPU", "PC_SUMMARIZER_NUM_GPU"):
            setattr(settings, k, _SAVED[k])
    check("one routing answer per call: the node's url always with the node's num_gpu",
          {on_pc for on_pc, _ in pairs} == {True, False}
          and all((gpu is None) if on_pc else (gpu == 99) for on_pc, gpu in pairs), pairs)
    me.ollama_client = dict((n, f) for m, n, f in _SAVED_FNS if m is me)["ollama_client"]

    # ── measuring ─────────────────────────────────────────────────────────
    async def _true(_r):
        return True

    async def _false(_r):
        return False
    tick = iter([0.0, 4.0, 10.0, 13.0, 20.0, 26.0])
    got = asyncio.run(ss.time_calls([{}, {}, {}], _true, clock=lambda: next(tick)))
    check("time_calls: wall seconds per model-written summary", got == [4.0, 3.0, 6.0], got)
    tick = iter([0.0, 0.01, 1.0, 1.01])
    check("...a call that fell back without the model is not timed",
          asyncio.run(ss.time_calls([{}, {}], _false, clock=lambda: next(tick))) == [])
    from src.services.notifications import _word
    est = ss.estimate(6.0, 1800)
    check("estimate: seconds per summary x stale count, in hours",
          est["seconds"] == 10800 and _word(est["text"], "en") == "About 3.0 h on this machine")
    check("...in minutes below an hour", _word(ss.estimate(2.0, 300)["text"], "en") == "About 10 min on this machine")
    check("...and in German", _word(ss.estimate(2.0, 300)["text"], "de") == "Etwa 10 Min. auf diesem Rechner")
    check("the measured placement: the bake's window, all layers unless the tier offloads",
          ss.measure_place(False) == {"num_ctx": 8192, "num_gpu": 99}
          and ss.measure_place(True) == {"num_ctx": 8192})

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    three = [{"title": f"T{i}", "media_type": "movie"} for i in range(3)]
    calls, lock_during = [], []

    def _sum_returning(result):
        async def _fake(raw, *, model=None, url=None, place=None):
            calls.append((model, url, place))
            lock_during.append(await asyncio.to_thread(get_state, "enrichment_running"))
            if isinstance(result, Exception):
                raise result
            return dict(result, plot_summary="NEW TEXT")
        return _fake

    def _measure(result, samples=three):
        calls.clear()
        lock_during.clear()
        set_state(ss.SPEED_KEY, "{}")
        ss.save_state({})
        ss.forget()
        ab.stale_raw_samples = lambda n, cache=None: list(samples)
        me.summarize_with_small_llm = _sum_returning(result)
        ss._ensure_pulled = ss._load = ss._unload = _nop
        lp.make_room_for_summarizer = _nop
        a = ss.prepare("measure")
        ss.claim("measure")
        return asyncio.run(ss.measure(a))

    L.lane = lambda *a, **k: L.GPU
    before = cache.conn.execute("SELECT COUNT(*), GROUP_CONCAT(response) FROM api_cache").fetchone()
    res = _measure({"source": "tmdb+llm"})
    after = cache.conn.execute("SELECT COUNT(*), GROUP_CONCAT(response) FROM api_cache").fetchone()
    host = ss.host_url("main")
    check("measure runs the candidate on this server with its production placement",
          [c[0] for c in calls] == ["gemma4:12b"] * 3 and {c[1] for c in calls} == {host}
          and all(c[2] == {"num_ctx": 8192, "num_gpu": 99} for c in calls)
          and res.get("calls") == 3, (calls, res))
    check("...and writes nothing to the library", before == after and "NEW TEXT" not in (after[1] or ""))
    check("...holding the enrichment lock while it runs, released after",
          lock_during == ["1"] * 3 and get_state("enrichment_running") == "0", lock_during)
    sp = ss.read_speed("summarizer", "gemma4:12b", host)
    check("...the speed is kept by role, model and host", sp and sp["calls"] == 3, sp)
    items = ss.bell_items(lang="en")
    it = items[0] if items else {}
    check("the bell carries the estimate and the two ways to switch",
          "on this machine" in it.get("text", "")
          and it.get("action", {}).get("key") == "summariser_switch_now"
          and it.get("secondary", {}).get("key") == "summariser_switch_later"
          and it.get("tertiary", {}).get("key") == "summariser_keep", it)
    check("...and the busy flag is down again", ss._running["on"] is None)

    for label, result in (("rule-based fallbacks", {"source": "tmdb"}),
                          ("a failing model call", RuntimeError("connection refused"))):
        _measure(result)
        check(f"{label}: no speed stored, no estimate, the bell says why",
              ss.read_speed("summarizer", "gemma4:12b", host) is None
              and not ss.load_state().get("measured")
              and "measuring failed" in (ss.load_state().get("error") or "")
              and get_state("enrichment_running") == "0" and ss._running["on"] is None,
              ss.load_state())
    _measure({"source": "tmdb+llm"}, samples=three[:2])
    check("fewer than three samples: nothing measured",
          ss.read_speed("summarizer", "gemma4:12b", host) is None
          and "only 2" in (ss.load_state().get("error") or ""), ss.load_state())

    loads = []

    class _LoadResp:
        status_code = 500

    class _LoadClient(_Client):
        async def post(self, url, json=None):
            loads.append(json)
            return _LoadResp()

    pc_guard.ollama_client = lambda timeout=None: _LoadClient()
    ss._load = dict((n, f) for m, n, f in _SAVED_FNS if m is ss)["_load"]
    try:
        asyncio.run(ss._load(host, "gemma4:12b", {"num_ctx": 8192}))
        load_err = None
    except RuntimeError as e:
        load_err = str(e)
    check("loading checks the HTTP status and loads with the measured options",
          load_err and "500" in load_err and loads[0]["options"] == {"num_ctx": 8192}, (load_err, loads))

    # ── the switch: build first, .env after ───────────────────────────────
    built = []

    def _builder(ok_for):
        async def _fake(host, desired):
            built.append((host, desired, _env_value("BASE_SUMMARIZER_MODEL")))
            return ok_for(host, desired)
        return _fake

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b", summarizer_num_gpu=99)
    ss._build = _builder(lambda h, d: True)
    a = ss.prepare("switch")
    ss.claim("switch")
    res = asyncio.run(ss.switch(a, False, 1))
    check("switch: the bake is built while the .env still names the old model",
          built == [("main", "gemma4:12b", ["granite4.1:8b"])], built)
    check("...then the .env says the new one and the settings follow",
          res.get("ok") and _env_value("BASE_SUMMARIZER_MODEL") == ["gemma4:12b"]
          and _env_value("SUMMARIZER_NUM_GPU") == ["99"]
          and settings.BASE_SUMMARIZER_MODEL == "gemma4:12b", (res, _env_value("BASE_SUMMARIZER_MODEL")))
    check("...the lock and the busy flag are free again, the bell says it is done",
          get_state("enrichment_running") == "0" and ss._running["on"] is None
          and any(i["title"] == "Summarizer changed" for i in ss.bell_items(lang="en")))

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    before = _env_text()
    built.clear()
    ss._build = _builder(lambda h, d: False)
    a = ss.prepare("switch")
    ss.claim("switch")
    res = asyncio.run(ss.switch(a, True, 1))
    check("a failed build: the .env is never written, the settings stay",
          not res.get("ok") and _env_text() == before
          and settings.BASE_SUMMARIZER_MODEL == "granite4.1:8b", res)
    check("...the bell carries the error, lock and busy flag free",
          "failed" in (ss.load_state().get("error") or "")
          and get_state("enrichment_running") == "0" and ss._running["on"] is None)

    # A failed .env write after every build worked: the bakes go back.
    _real_write = sw.write_env

    def _broken_write(cfg):
        raise OSError("disk full")
    built.clear()
    ss._build = _builder(lambda h, d: True)
    sw.write_env = _broken_write
    try:
        a = ss.prepare("switch")
        ss.claim("switch")
        res = asyncio.run(ss.switch(a, False, 1))
    finally:
        sw.write_env = _real_write
    check(".env write fails after the build: the bake goes back to the old model, .env as it was",
          [(h, d) for h, d, _ in built] == [("main", "gemma4:12b"), ("main", "granite4.1:8b")]
          and _env_text() == before and not res.get("ok")
          and "writing .env failed" in (ss.load_state().get("error") or ""), (built, res))

    import src.services.ollama_hosts as oh                  # noqa: E402
    settings.OLLAMA_PC_ENDPOINT, settings.ENRICH_ON_PC = "http://node.invalid:11434", True
    settings.PC_BASE_SUMMARIZER_MODEL = "granite4.1:8b"
    ss.forget()
    try:
        ss.prepare("switch")
        node_away = None
    except ss.Busy as e:
        node_away = str(e)
    check("a switch that would build on the node refuses while the node is away",
          node_away and "switch once it is free" in node_away, node_away)
    _real_usable, _real_reach = oh.pc_usable, oh.pc_reachable
    oh.pc_usable = oh.pc_reachable = lambda: True
    try:
        built.clear()
        ss._build = _builder(lambda h, d: h == "main")
        a = ss.prepare("switch")
        ss.claim("switch")
        res = asyncio.run(ss.switch(a, False, 1))
        check("split: the node's build fails, this server's new bake goes back to the old model",
              [(h, d) for h, d, _ in built]
              == [("main", "gemma4:12b"), ("pc", "gemma4:e4b"), ("main", "granite4.1:8b")]
              and _env_text() == before and not res.get("ok"), built)
        built.clear()
        ss._build = _builder(lambda h, d: h == "main" and d == "gemma4:12b")
        a = ss.prepare("switch")
        ss.claim("switch")
        res = asyncio.run(ss.switch(a, False, 1))
        err = ss.load_state().get("error") or ""
        check("...and when putting it back fails too, the bell names the host and the way back",
              "This server is now on gemma4:12b; Settings > Rebuild models puts it back" in err
              and err in " ".join(i.get("text", "") for i in ss.bell_items(lang="en")), err)
    finally:
        oh.pc_usable, oh.pc_reachable = _real_usable, _real_reach
    for k in ("OLLAMA_PC_ENDPOINT", "ENRICH_ON_PC", "PC_BASE_SUMMARIZER_MODEL"):
        setattr(settings, k, _SAVED[k])
    ss.save_state({})

    # Summariser calls wait while the bake is replaced; the download does not hold them.
    seen = []

    async def _pull_seen(url, model):
        seen.append(("pull", ss.switching()))
        return True

    async def _build_seen(host, desired):
        seen.append(("build", ss.switching()))
        return True
    ss._ensure_pulled, ss._build = _pull_seen, _build_seen
    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    a = ss.prepare("switch")
    ss.claim("switch")
    asyncio.run(ss.switch(a, False, 1))
    ss._ensure_pulled = _nop
    check("the switch holds summariser calls while it builds, not while it downloads, and lets go",
          seen == [("pull", False), ("build", True)] and not ss.switching(), seen)

    # The background summariser calls outside make_room_for_summarizer wait
    # too; a user's search does not (its fallback covers the window).
    from src.services import debate_outcome, nanogenres, semantic_search, studio_notes  # noqa: E402
    hits = []

    class _SeenResp:
        status_code = 200

        def json(self):
            return {"message": {"content": "{}"}}

    def _seen_client(who):
        class _C:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None):
                hits.append(who)
                return _SeenResp()
        return lambda timeout=None: _C()

    _saved_clients = (pc_guard.ollama_client, studio_notes.ollama_client, semantic_search.ollama_client)

    async def _side_calls():
        ss._switching["on"] = True
        pc_guard.ollama_client = _seen_client("pc_guard")
        studio_notes.ollama_client = _seen_client("studio")
        semantic_search.ollama_client = _seen_client("search")
        calls = {
            "debate": asyncio.create_task(debate_outcome._ask("A title", [("user", "keep it")])),
            "nanogenre": asyncio.create_task(nanogenres._ask_name(
                {"id": 1, "grp": "film", "titles": ["A"], "genres": [], "phrases": ["x"]})),
            "studio": asyncio.create_task(studio_notes._condense("A studio", "Some text.")),
            "search": asyncio.create_task(semantic_search._summarizer_json(
                "sys", "user", {"type": "object"}, 40, 5))}
        await asyncio.sleep(0.3)
        during = {k: c.done() for k, c in calls.items()}
        sent_during = list(hits)
        ss._switching["on"] = False
        await asyncio.wait_for(asyncio.gather(*calls.values()), 10)
        return during, sent_during, list(hits)
    try:
        during, sent_during, sent_after = asyncio.run(_side_calls())
    finally:
        ss._switching["on"] = False
        pc_guard.ollama_client, studio_notes.ollama_client, semantic_search.ollama_client = _saved_clients
    check("debate labels, nanogenre names and studio notes wait while a switch runs; search does not",
          during == {"debate": False, "nanogenre": False, "studio": False, "search": True}
          and sent_during == ["search"]
          and sorted(sent_after) == ["pc_guard", "pc_guard", "search", "studio"],
          (during, sent_during, sent_after))

    async def _waiter():
        ss._switching["on"] = True
        call = asyncio.create_task(lp.make_room_for_summarizer(0))
        await asyncio.sleep(0.3)
        held = not call.done()
        ss._switching["on"] = False
        await asyncio.wait_for(call, 10)
        return held
    lp.make_room_for_summarizer = dict((n, f) for m, n, f in _SAVED_FNS if m is lp)["make_room_for_summarizer"]
    check("a background summariser call waits while a switch runs and goes on after",
          asyncio.run(_waiter()) is True)
    ss._switching["on"] = True
    try:
        asyncio.run(asyncio.wait_for(ss.wait_while_switching(limit_s=0.2, step_s=0.05), 5))
        capped = True
    except asyncio.TimeoutError:
        capped = False
    finally:
        ss._switching["on"] = False
    check("...but never for longer than the cap (a stuck switch never stops it for good)", capped)

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    ran = []

    async def _fake_resummarise(cats, user_id):
        ran.append((sorted(cats), user_id, await asyncio.to_thread(get_state, "enrichment_running")))
        await asyncio.to_thread(set_state, "enrichment_running", "0")
    er._run_resummarise = _fake_resummarise
    ss._build = _builder(lambda h, d: True)
    a = ss.prepare("switch")
    ss.claim("switch")

    async def _switch_now():
        from src.services import bg_tasks
        r = await ss.switch(a, True, 7)
        await asyncio.gather(*bg_tasks._BG_TASKS)     # the re-summarise the switch started
        return r
    res = asyncio.run(_switch_now())
    check("Switch + re-summarise now: every category, under the lock the switch handed over",
          res.get("resummarise") == "started"
          and ran == [(sorted(ab.SUMMARY_CATEGORIES), 7, "1")], (res, ran))

    # ── shutdown in the middle of a switch or a measurement ───────────────
    def _shut_down_during(kind, run):
        """Start the run as the endpoint does, drain once it hangs in a model
        call, and say what drain left behind."""
        from src.services import bg_tasks

        async def _go():
            hangs = asyncio.Event()

            async def _hang(*_a, **_k):
                hangs.set()
                await asyncio.sleep(3600)
            ss._build = ss._load = _hang
            a = ss.prepare(kind)
            ss.claim(kind)
            task = bg_tasks.track_task(run(a), name=kind)
            await asyncio.wait_for(hangs.wait(), 20)
            held = await asyncio.to_thread(get_state, "enrichment_running")
            await bg_tasks.drain(timeout=10)
            return held, task.cancelled(), await asyncio.to_thread(get_state, "enrichment_running")
        return asyncio.run(_go())

    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    before = _env_text()
    got = _shut_down_during("switch", lambda a: ss.switch(a, True, 7))
    check("shutdown stops a running switch: lock and flags free before drain returns",
          got == ("1", True, "0") and ss._running["on"] is None and not ss.switching(), got)
    check("...and the .env still names the old model", _env_text() == before)

    ab.stale_raw_samples = lambda n, cache=None: list(three)
    unloads = []

    async def _unload_noted(url, model):
        unloads.append(model)
    ss._unload = _unload_noted
    got = _shut_down_during("measure", ss.measure)
    check("shutdown stops a running measurement: lock free, the test model unloaded",
          got == ("1", True, "0") and ss._running["on"] is None and unloads == ["gemma4:12b"],
          (got, unloads))
    ss._unload = _nop

    # ── a build unloads the new bake (the next call loads it) ─────────────
    unloaded = []

    async def _unload_seen(url, model):
        unloaded.append(model)
    _real_bake = sw.create_bake

    async def _bake_ok(*a, **k):
        return True
    sw.create_bake, ss._unload, ss._ensure_pulled = _bake_ok, _unload_seen, _nop
    ss._build = dict((n, f) for m, n, f in _SAVED_FNS if m is ss)["_build"]
    try:
        ok = asyncio.run(ss._build("main", "gemma4:12b"))
    finally:
        sw.create_bake = _real_bake
    check("a build unloads the new bake so the next call reads it",
          ok and unloaded == ["curatarr-summarizer"], unloaded)

    # ── the node's RAM from its agent ─────────────────────────────────────
    from src import pc_agent                                # noqa: E402
    from src.services import pc_host                        # noqa: E402
    token = "t" * 20
    snap = pc_agent.Agent(token, processes=lambda: [], gpu=lambda: [1.0, 4096.0, 0.0],
                          gpu_procs=lambda: [], ram=lambda: 5 * 1024).snapshot()
    check("the PC agent reports its total system RAM", snap.get("ram_mb") == 5 * 1024, snap)

    def _no_ram():
        raise OSError("unreadable")
    snap_bad = pc_agent.Agent(token, processes=lambda: [], gpu=lambda: [1.0, 4096.0, 0.0],
                              gpu_procs=lambda: [], ram=_no_ram).snapshot()
    check("...and None when it cannot read it, the rest of the report intact",
          snap_bad.get("ram_mb") is None and snap_bad.get("gpu") == [1.0, 4096.0, 0.0])
    _saved_card = dict(pc_host._card)
    ha.node_card = dict((n, f) for m, n, f in _SAVED_FNS if m is ha)["node_card"]
    try:
        pc_host._card.update(vram_mb=0, stored=0, ram_mb=0, ram_stored=0, loaded=True)
        asyncio.run(pc_host._note_card({"gpu": [1.0, 4096.0, 0.0]}))
        old_agent = ha.node_card()
        settings.OLLAMA_PC_ENDPOINT, settings.ENRICH_ON_PC = "http://node.invalid:11434", True
        rec_unknown = ss.recommend(ss.card_gb("pc"), ss.ram_gb("pc"))
        asyncio.run(pc_host._note_card({"gpu": [1.0, 4096.0, 0.0], "ram_mb": 5 * 1024}))
        new_agent = ha.node_card()
        rec_known = ss.recommend(ss.card_gb("pc"), ss.ram_gb("pc"))
        stored = get_state("node_ram_mb")
    finally:
        pc_host._card.clear()
        pc_host._card.update(_saved_card)
        for k in ("OLLAMA_PC_ENDPOINT", "ENRICH_ON_PC"):
            setattr(settings, k, _SAVED[k])
    check("an agent without the field: no RAM on the node card, today's advice (e4b offloaded)",
          "ram_gb" not in old_agent and rec_unknown and rec_unknown["model"] == "gemma4:e4b",
          (old_agent, rec_unknown))
    check("with it: the node's RAM is kept like its card size and the 4 GB node gets the "
          "tier its 5 GB of RAM can hold",
          new_agent.get("ram_gb") == 5.0 and stored == str(5 * 1024)
          and rec_known and rec_known["model"] == "qwen3.5:4b", (new_agent, rec_known))

    # ── the endpoints ─────────────────────────────────────────────────────
    class _Admin:
        id, is_admin = 1, True

    app = FastAPI()
    app.include_router(st.router, prefix="/api/setup")
    app.include_router(er.router, prefix="/api/enrichment")
    app.dependency_overrides[require_admin] = lambda: _Admin()
    app.dependency_overrides[get_current_user] = lambda: _Admin()
    started = []

    async def _fake_measure(a):
        started.append(a["key"])
        ss.release()
    ss.measure = _fake_measure
    _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
    with TestClient(app) as client:
        def post(action):
            return client.post("/api/setup/summariser-switch", json={"action": action})

        set_state("enrichment_running", "1")
        r = post("measure")
        check("measure while an enrichment run goes: 409 saying why, nothing kept for the bell",
              r.status_code == 409 and "enrichment" in r.json().get("detail", "").lower()
              and not ss.load_state().get("error"), r.text)
        set_state("enrichment_running", "0")
        ss.claim("switch")
        r = post("measure")
        check("measure while the switch is busy: 409", r.status_code == 409, r.text)
        ss.release()
        L.lane = lambda *a, **k: L.CPU
        r = post("measure")
        check("measure while the card is held: 409, nothing timed on the CPU",
              r.status_code == 409 and started == [], r.text)
        L.lane = lambda *a, **k: L.GPU
        r = post("measure")
        check("measure on a free card: started", r.status_code == 200
              and r.json().get("models") == {"main": "gemma4:12b"}, r.text)
        check("...the task ran and freed the flag", started == ["main:granite4.1:8b->gemma4:12b"]
              and ss._running["on"] is None, started)
        check("Later, Keep current and OK answer 200",
              all(post(x).status_code == 200 for x in ("later", "keep", "ack")))
        r = client.post("/api/setup/summariser-switch", json={"action": "bogus"})
        check("an unknown answer: 422", r.status_code == 422)
        _env(base_summarizer_model="gemma4:12b", base_curator_model="gemma4:31b")
        check("nothing to switch to: 404", post("switch_now").status_code == 404)

        # The Knowledge page's Re-summarise (start_backfill's summary: branch).
        resum = []

        async def _fake_resum(cat, user_id):
            resum.append(cat)
            await asyncio.to_thread(set_state, "enrichment_running", "0")
        er._run_resummarise = _fake_resum
        check("Re-summarise an unknown category: 404",
              client.post("/api/enrichment/backfill/summary:nope").status_code == 404)
        _env(base_summarizer_model="granite4.1:8b", base_curator_model="gemma4:31b")
        check("...on an unbenched summariser: 409",
              client.post("/api/enrichment/backfill/summary:movie").status_code == 409)
        _env(base_summarizer_model="gemma4:12b", base_curator_model="gemma4:31b")
        set_state("enrichment_running", "1")
        check("...while the enrichment lock is held: 409",
              client.post("/api/enrichment/backfill/summary:movie").status_code == 409)
        set_state("enrichment_running", "0")
        r = client.post("/api/enrichment/backfill/summary:movie")
        check("...otherwise it starts that category", r.status_code == 200 and resum == ["movie"], r.text)

        # Running only for the categories being redone.
        set_state("enrichment_running", "1")
        ejobs._resummarising.clear()
        ejobs._resummarising.add("movie")
        er._archive_coverage.invalidate()
        rows = {s["key"]: s for s in client.get("/api/enrichment/backfill-status").json()["sources"]}
        check("a re-summarise of movies: the movie row runs, the others only wait",
              rows["summary:movie"]["running"] is True and rows["summary:movie"]["busy"] is False
              and rows["summary:show"]["running"] is False and rows["summary:show"]["busy"] is True,
              {k: (v.get("running"), v.get("busy")) for k, v in rows.items() if k.startswith("summary:")})
        ejobs._resummarising.clear()
        set_state("enrichment_running", "0")
        er._archive_coverage.invalidate()

    # ── the num_gpu flag: wizard, Settings, validation ───────────────────
    _env(summarizer_num_gpu=-1, pc_summarizer_num_gpu=-1)
    check("the wizard's offload pick reaches the .env as SUMMARIZER_NUM_GPU=-1, the node's too",
          _env_value("SUMMARIZER_NUM_GPU") == ["-1"] and _env_value("PC_SUMMARIZER_NUM_GPU") == ["-1"])
    check("a Settings change of either summariser's num_gpu asks for a rebuild",
          {"summarizer_num_gpu", "pc_summarizer_num_gpu"} <= set(st._MODEL_KEYS))
    try:
        st.ReconfigureRequest(pc_summarizer_num_gpu=-5)
        msg = ""
    except ValueError as e:
        msg = str(e)
    check("a wrong value names its own field", "pc_summarizer_num_gpu must be" in msg
          and "curator_num_gpu must" not in msg, msg)
finally:
    for m, n, f in _SAVED_FNS:
        setattr(m, n, f)
    _env(**{"base_summarizer_model": _SAVED["BASE_SUMMARIZER_MODEL"],
            "base_curator_model": _SAVED["BASE_CURATOR_MODEL"]})
    for k, v in _SAVED.items():
        setattr(settings, k, v)
    ss.release()
    cache.close()


# ── the Settings form sets the flag the way the wizard does (node rig) ────
def _fn(src: str, name: str) -> str:
    m = re.search(r"^(?:export )?function %s\(" % re.escape(name), src, re.M)
    end = re.compile(r"^\}$", re.M).search(src, m.start())
    return src[m.start():end.end()].removeprefix("export ")


def _const(src: str, name: str) -> str:
    return re.search(r"^(?:export )?const %s = .*?;$" % re.escape(name), src, re.M | re.S).group(0)


node = shutil.which("node")
if node:
    from _i18n_js import i18n_js
    settings_js = (ROOT / "frontend/js/settings.js").read_text(encoding="utf-8")
    advice_js = (ROOT / "frontend/js/host_advice.js").read_text(encoding="utf-8")
    js = (i18n_js() + "const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;');\n"
          + _const(settings_js, "_SUMMARIZER_GPU") + "\n" + _fn(settings_js, "_integrationChanges") + "\n"
          + _const(advice_js, "ADVICE_FIELDS") + "\n" + _fn(advice_js, "_fillSelect") + "\n"
          + """
const els = {};
const document = {getElementById: id => els[id] || null};
const opt = offload => ({dataset: offload ? {offload: '1'} : {}});
let _integrationsCfg = {base_summarizer_model: 'gemma4:12b', pc_base_summarizer_model: 'granite4.1:8b'};
const card = {fields: [{id: 'base_summarizer_model'}, {id: 'pc_base_summarizer_model'}]};
els['int-base_summarizer_model'] = {value: 'gemma4:e4b', selectedOptions: [opt(true)]};
els['int-pc_base_summarizer_model'] = {value: 'gemma4:12b', selectedOptions: [opt(false)]};
const both = _integrationChanges(card);
els['int-base_summarizer_model'] = {value: 'gemma4:12b', selectedOptions: [opt(false)]};
els['int-pc_base_summarizer_model'] = {value: 'granite4.1:8b', selectedOptions: [opt(false)]};
const none = _integrationChanges(card);
const _advice = {server: {current: {summarizer: 'gemma4:12b'}, advice: {installed: [], summarizer: [
  {model: 'gemma4:e4b', label: 'small', fits: true, offload: true},
  {model: 'gemma4:12b', label: 'whole', fits: true, offload: false}]}}};
const sel = {value: '', innerHTML: ''};
els['int-base_summarizer_model'] = sel;
_fillSelect('server', 'summarizer');
console.log(JSON.stringify({both, none, html: sel.innerHTML}));
""")
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8")
    out = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    if r.returncode:
        print(r.stderr[:800])
    check("Settings: an offload pick saves num_gpu -1, a whole one 99, per host",
          out.get("both") == {"base_summarizer_model": "gemma4:e4b", "pc_base_summarizer_model": "gemma4:12b",
                              "summarizer_num_gpu": -1, "pc_summarizer_num_gpu": 99}, out.get("both"))
    check("...an unchanged summariser leaves num_gpu alone", out.get("none") == {}, out.get("none"))
    html = out.get("html", "")
    check("...the select marks the offload tier, not the whole one",
          re.search(r'value="gemma4:e4b" data-offload="1"', html) is not None
          and 'value="gemma4:12b" data-offload' not in html, html)
else:
    print("  (node not installed - the Settings form is checked in the browser)")

check.done()
