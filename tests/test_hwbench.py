"""The hardware-matrix bench's bookkeeping and decision rules — no GPU needed.

    python tests/test_hwbench.py

Pins what must never silently change: a model is identified by its weights
digest (not its tag), a known measurement is never repeated, the matrix
K.O. rules and tier derivation, the KV-cache inheritance rule, the nested
manifest walk, and the reproducible item subset.
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import tempfile
from pathlib import Path

from tests.benchmarks.hwbench import matrix, registry  # noqa: E402
from tests.benchmarks.hwbench.ledger import Ledger, fingerprint, model_key  # noqa: E402
from tests.benchmarks.hwbench.quality import buzzwords, sentences  # noqa: E402
from tests.benchmarks.hwbench.run import tightest_tier  # noqa: E402
from tests.benchmarks.hwbench.server import ServerConfig  # noqa: E402
from tests.benchmarks.hwbench.snapshot_items import select_subset  # noqa: E402


tmp = Path(tempfile.mkdtemp(prefix="hwbench-test-"))

# ── identity + ledger ──────────────────────────────────────────────────────
check("model key = ref + weights digest prefix",
      model_key("gemma4:31b", "sha256:280af6832eca23cb") == "gemma4:31b@280af6832eca")
check("same tag, other weights -> another model",
      model_key("gemma4:31b", "sha256:280af6") != model_key("gemma4:31b", "sha256:cd20f2"))
s1 = {"num_ctx": 16384, "tier_gb": 12, "server": "fa-auto_kv-f16"}
check("fingerprint ignores dict order",
      fingerprint("m@1", "perf", s1) == fingerprint("m@1", "perf", dict(reversed(list(s1.items())))))
check("fingerprint changes with a setting",
      fingerprint("m@1", "perf", s1) != fingerprint("m@1", "perf", {**s1, "tier_gb": 8}))

led = Ledger(tmp / "ledger.json")
k = led.upsert_model("x:1b", "sha256:abc123", family="x", architecture="dense")
led.upsert_model("x:1b", "sha256:abc123", family="")      # a blank must not erase
check("upsert keeps known facts", led.model(k)["family"] == "x")
row = led.add_run(k, "perf", s1, env={"gpu": "t"}, metrics={"status": "ok"})
check("a recorded run is known by its fingerprint", led.has_run(row["fingerprint"]))
led.add_run(k, "quality", {"profile": "small"}, env={}, metrics={}, status="failed")
check("a FAILED run does not count as known",
      not led.has_run(fingerprint(k, "quality", {"profile": "small"})))
check("ledger survives a reload", Ledger(tmp / "ledger.json").has_run(row["fingerprint"]))
led.add_score(row["id"], scorer="notes/grader-a", rubric="r", aggregate={"mean25": 19})
led.add_score(row["id"], scorer="notes/grader-a", rubric="r", aggregate={"mean25": 20})
check("re-scoring replaces, never duplicates",
      [s["aggregate"]["mean25"] for s in led.scores_for(row["id"])] == [20])

# ── registry ───────────────────────────────────────────────────────────────
check("refs split into namespace/name/tag",
      registry.split_ref("gemma4:31b") == ("library", "gemma4", "31b")
      and registry.split_ref("user/m") == ("user", "m", "latest"))
man = {"layers": [
    {"mediaType": "application/vnd.ollama.image.projector", "digest": "sha256:p", "size": 10},
    {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:w", "size": 100},
    {"mediaType": "application/vnd.ollama.image.draft", "digest": "sha256:d", "size": 5}]}
summ = registry.summarize_manifest(man)
check("weights layer is the identity; draft + projector are noticed",
      summ["weights_digest"] == "sha256:w" and summ["has_draft"] and summ["has_projector"]
      and summ["total_bytes"] == 115)
# A manifest LIST (newer Ollama) keeps the weights one level down.
root = tmp / "models"
(root / "blobs").mkdir(parents=True)
inner = {"layers": [{"mediaType": "application/vnd.ollama.image.model",
                     "digest": "sha256:inner", "size": 7}]}
(root / "blobs" / "sha256-nested").write_text(json.dumps(inner))
mdir = root / "manifests" / "registry.ollama.ai" / "library" / "m"
mdir.mkdir(parents=True)
(mdir / "1b").write_text(json.dumps({"layers": [
    {"mediaType": "application/vnd.ollama.image.license", "digest": "sha256:l", "size": 1},
    {"mediaType": "application/vnd.docker.distribution.manifest.v2+json",
     "digest": "sha256:nested", "size": 2}]}))
check("a nested manifest list is followed to the weights",
      registry.local_manifest("m:1b", root)["weights_digest"] == "sha256:inner")
check("an uninstalled tag reads as None", registry.local_manifest("m:2b", root) is None)

# ── server config ──────────────────────────────────────────────────────────
check("the default server sets no flash-attention override",
      "OLLAMA_FLASH_ATTENTION" not in ServerConfig().env()
      and ServerConfig().label == matrix.DEFAULT_SERVER)
check("q8 server: FA on + q8_0 KV", ServerConfig("1", "q8_0").env()["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
      and ServerConfig("1", "q8_0").env()["OLLAMA_FLASH_ATTENTION"] == "1")

# ── tier planning + K.O. rules ─────────────────────────────────────────────
check("tightest tier: 19.9 GB model + 1 GB reserve -> 24 is the card itself, none below",
      tightest_tier(20400, 1024, 24564) is None)
check("tightest tier: a 7 GB model fits 10 GB with reserve and margin",
      tightest_tier(7000, 1024, 24564) == 10)
ok = {"status": "ok", "gpu_share_pct": 100, "mono_gen_tok_s_median": 30, "judge_wall_s_p90": 8}
check("a resident, clean cell passes", matrix.perf_ok(ok)[0])
check("a timeout fails", not matrix.perf_ok({**ok, "status": "timeout"})[0])
check("escalation beyond x3 fails", not matrix.perf_ok({**ok, "judge_escalation_ratio": 4})[0])
check("offloaded but too slow fails",
      not matrix.perf_ok({**ok, "gpu_share_pct": 55, "mono_gen_tok_s_median": 3})[0])
check("offloaded and usable passes",
      matrix.perf_ok({**ok, "gpu_share_pct": 55, "mono_gen_tok_s_median": matrix.MIN_GEN_TOK_S * 1.5,
                      "judge_wall_s_p90": 40})[0])
check("a cell whose /api/ps figure is implausible cannot vouch for a fit",
      not matrix.perf_ok({**ok, "ps_implausible": True})[0])
from tests.benchmarks.hwbench.perf import ps_implausible  # noqa: E402
check("ps 2.1 GB vs nvidia-smi 22 GB is implausible, a close pair is not",
      ps_implausible({"size_mib": 2160}, 22400) and not ps_implausible({"size_mib": 21000}, 22400))
from tests.benchmarks.hwbench.perf import sysmem_fallback  # noqa: E402
_sf = sysmem_fallback({"vram_model_mib": 2323, "size_vram_mib": 2974, "size_mib": 2974,
                       "gpu_share_pct": 100})
check("driver sysmem fallback: Ollama says 2974 MiB resident, the card took 2323 -> spilled",
      _sf["sysmem_fallback"] and _sf["gpu_share_effective_pct"] == round(100 * 2323 / 2974))
check("...a model that really fits is not flagged (compute buffers make smi >= ps)",
      not sysmem_fallback({"vram_model_mib": 3366, "size_vram_mib": 2974, "size_mib": 2974,
                           "gpu_share_pct": 100})["sysmem_fallback"])
_full = sysmem_fallback({"vram_model_mib": 19787, "size_vram_mib": 19326, "size_mib": 19326,
                         "gpu_share_pct": 100}, idle_free_mib=19915)
check("a FULL card counts as spilled even when Ollama under-reports (gemma4:31b on 20 GB: 128 MiB left)",
      _full["sysmem_fallback"] and _full["card_full"] and _full["gpu_share_effective_pct"] < 100)
check("...16k on the full 24 GB card, 1.4 GB left, does not",
      not sysmem_fallback({"vram_model_mib": 22156, "size_vram_mib": 19326, "size_mib": 19326,
                           "gpu_share_pct": 100}, idle_free_mib=23529)["sysmem_fallback"])
from tests.benchmarks.hwbench.perf import stalled  # noqa: E402
_pts = [{"num_ctx": c, "vram_model_mib": v} for c, v in
        ((2048, 21022), (4096, 21184), (8192, 21496), (16384, 22156), (24576, 22656), (32768, 23274))]
check("sweep: growth that stalls (32k -> 48k: +48 MiB, ~1.2 GB expected) means spilled",
      stalled(_pts, 49152, 23322))
check("sweep: normal KV growth does not", not stalled(_pts[:5], 32768, 23274))
_g12 = [{"num_ctx": c, "vram_model_mib": v} for c, v in ((2048, 8900), (4096, 8936), (8192, 9374), (12288, 9459))]
check("sweep: flat growth with a half-empty card is sliding-window KV, not a spill (gemma4:12b)",
      not stalled(_g12, 16384, 9534, free_after_mib=14000))
check("...the same flat growth with 300 MiB left is a spill",
      stalled(_g12, 16384, 9534, free_after_mib=300))
check("a spilled cell counts as offloaded in the matrix (effective share wins)",
      matrix.share({"gpu_share_pct": 100, "gpu_share_effective_pct": 78}) == 78
      and not matrix._tier_fit_derived({**ok, "gpu_share_effective_pct": 78, "vram_model_mib": 2000}, 8, 1024))
check("JSON gate under 95 % is a K.O.", not matrix.quality_ok({"gate_valid_pct": 93.3})[0])
check("empty monologues over 5 % are a K.O.",
      not matrix.quality_ok({"gate_valid_pct": 100, "mono_empty_pct": 10})[0])

# ── matrix build on a synthetic ledger ─────────────────────────────────────
def judge_file(name, verdicts):
    p = tmp / f"{name}_judge.jsonl"
    p.write_text("\n".join(json.dumps({"key": f"k{i}", "verdict": v})
                           for i, v in enumerate(verdicts)), encoding="utf-8")
    return str(p)


L = Ledger(tmp / "mx.json")
ref = L.upsert_model("gemma4:31b", "sha256:aaa")
small = L.upsert_model("tiny:4b", "sha256:bbb")
V = ["CUT", "HARD_KEEP", "STAGNANT", "CUT", "KEEP_WITH_FLAG"]
qm = {"gate_valid_pct": 100, "judge_valid_pct": 100, "mono_empty_pct": 0}
env = {"gpu": "NVIDIA GeForce RTX 4090", "gpu_total_mib": 24564, "desktop_reserve_mib": 1024}
rq = L.add_run(ref, "quality", {"profile": "large", "server": matrix.DEFAULT_SERVER, "items": "sub40"},
               env=env, metrics=qm, artifacts=[judge_file("ref", V)])
L.add_score(rq["id"], scorer=matrix.JUDGE_SCORER + "/grader-a", rubric="j", aggregate={"mean25": 23.0})
L.add_score(rq["id"], scorer=matrix.NOTES_SCORER + "/grader-a", rubric="n", aggregate={"mean25": 21.0})
qs = L.add_run(small, "quality", {"profile": "small", "server": matrix.DEFAULT_SERVER, "items": "sub40"},
               env=env, metrics=qm, artifacts=[judge_file("small", ["CUT", "HARD_KEEP", "CUT", "CUT", "HARD_KEEP"])])
L.add_run(small, "quality", {"profile": "small", "server": "fa-1_kv-q8_0", "items": "sub40"},
          env=env, metrics=qm, artifacts=[judge_file("smallq8", ["CUT", "HARD_KEEP", "CUT", "CUT", "HARD_KEEP"])])
L.add_run(ref, "perf", {"profile": "large", "server": matrix.DEFAULT_SERVER, "num_ctx": 16384,
                        "tier_gb": "full", "num_gpu": 99}, env=env,
          metrics={**ok, "vram_model_mib": 21000})
for tier, srv in ((6, matrix.DEFAULT_SERVER), (4, "fa-1_kv-q8_0")):
    L.add_run(small, "perf", {"profile": "small", "server": srv, "num_ctx": 8192,
                              "tier_gb": tier, "num_gpu": None,
                              "tier_method": matrix.TIER_METHOD}, env=env,
              metrics={**ok, "vram_model_mib": 3000})
L.add_run(small, "perf", {"profile": "small", "server": matrix.DEFAULT_SERVER, "num_ctx": 8192,
                          "tier_gb": "full", "num_gpu": 99}, env=env,
          metrics={**ok, "vram_model_mib": 3000, "mono_gen_tok_s_median": 90})
mx = matrix.build(L, reference_ref="gemma4:31b")
check("24 GB: the reference's full-card cell counts as measured at 24 GB",
      mx["tiers"]["24"]["recommended"]["model"] == "gemma4:31b"
      and not mx["tiers"]["24"]["recommended"]["derived"])
check("a model with no tier spot check is NOT derived onto smaller tiers",
      mx["tiers"]["20"]["recommended"] is None or
      mx["tiers"]["20"]["recommended"]["model"] != "gemma4:31b")
check("an unscored model is provisional; agreement is exported as a diagnostic only",
      mx["tiers"]["6"]["recommended"]["quality"]["agreement"]["exact_pct"] == 60.0
      and mx["tiers"]["6"]["recommended"]["quality"]["provisional"]
      and mx["tiers"]["6"]["recommended"]["quality"]["score25"] is None)
check("quality = judge and notes, weighted",
      mx["tiers"]["24"]["recommended"]["quality"]["score25"] == round(
          matrix.JUDGE_WEIGHT * 23.0 + (1 - matrix.JUDGE_WEIGHT) * 21.0, 2))
check("q8 KV with unchanged verdicts serves the 4 GB tier and inherits the agreement",
      mx["tiers"]["4"]["recommended"]["model"] == "tiny:4b"
      and mx["tiers"]["4"]["recommended"]["quality"]["agreement"]["exact_pct"] == 60.0)
check("the spot check at 6 GB lets the full-card cell derive 8 GB and up",
      mx["tiers"]["8"]["recommended"]["model"] == "tiny:4b"
      and mx["tiers"]["8"]["recommended"]["derived"])
L.add_score(qs["id"], scorer=matrix.NOTES_SCORER + "/grader-a", rubric="n", aggregate={"mean25": 22.0})
check("card notes alone leave a model provisional (the judge decides deletions)",
      matrix.build(L)["tiers"]["8"]["recommended"]["quality"]["provisional"])
L.add_score(qs["id"], scorer=matrix.JUDGE_SCORER + "/grader-a", rubric="j", aggregate={"mean25": 24.0})
mx_s = matrix.build(L)
check("a judge-scored model is no longer provisional",
      not mx_s["tiers"]["8"]["recommended"]["quality"]["provisional"])
check("agreement with the production model does not rank: 60 % agreement but better reasoning wins 24 GB",
      mx_s["tiers"]["24"]["recommended"]["model"] == "tiny:4b")
mx_a = matrix.build(L, allowed={"gemma4:31b"})
check("export allowlist: a model outside the catalog never reaches a tier",
      mx_a["tiers"]["24"]["recommended"]["model"] == "gemma4:31b"
      and all(o is None or o["model"] == "gemma4:31b"
              for row in mx_a["tiers"].values() for o in [row["recommended"]] + row["alternatives"]))
L.add_run(small, "quality", {"profile": "small", "server": matrix.DEFAULT_SERVER, "items": "full"},
          env=env, metrics=qm, artifacts=[judge_file("smallfull", ["CUT"] * 3 + ["HARD_KEEP"] * 2)])
mx_f = matrix.build(L)
check("a newer unscored full-items run does not replace the scored sub40 run",
      mx_f["tiers"]["8"]["recommended"]["quality_run"] == qs["id"]
      and not mx_f["tiers"]["8"]["recommended"]["quality"]["provisional"])
env_new = {**env, "ollama": "0.40.16"}
L.add_run(small, "quality", {"profile": "small", "server": matrix.DEFAULT_SERVER, "items": "sub40"},
          env=env_new, metrics=qm,
          artifacts=[judge_file("smallrep", ["CUT", "HARD_KEEP", "CUT", "STAGNANT", "STAGNANT"])])
mx_r = matrix.build(L)
check("a newer unscored sub40 repeat (--force) does not replace the scored run",
      mx_r["tiers"]["8"]["recommended"]["quality_run"] == qs["id"]
      and not mx_r["tiers"]["8"]["recommended"]["quality"]["provisional"])
L.add_run(small, "quality", {"profile": "small", "server": "fa-1_kv-q8_0", "items": "sub40"},
          env=env_new, metrics=qm,
          artifacts=[judge_file("smallq8new", ["CUT", "HARD_KEEP", "CUT", "STAGNANT", "STAGNANT"])])
mx_v = matrix.build(L)
check("a KV run is compared with the default run on the same Ollama, not across versions",
      mx_v["tiers"]["4"]["recommended"] is not None
      and mx_v["tiers"]["4"]["recommended"]["model"] == "tiny:4b")
L.add_run(small, "quality", {"profile": "small", "server": "fa-1_kv-q8_0", "items": "sub40"},
          env=env_new, metrics=qm,
          artifacts=[judge_file("smallq8bad", ["HARD_KEEP"] * 5)])
check("a newer KV run that moves the verdicts is not hidden behind the older pass",
      matrix.build(L)["tiers"]["4"]["recommended"] is None
      or matrix.build(L)["tiers"]["4"]["recommended"]["server"] != "fa-1_kv-q8_0")
# Relative KV threshold: a model that repeats itself only 80 % of the time
# is held to the 80 % floor (80 - 7.5 would be 72.5), not 90 %.
RL = Ledger(tmp / "rel.json")
noisy = RL.upsert_model("moe:x", "sha256:ccc")
base8 = ["CUT", "HARD_KEEP", "STAGNANT", "CUT", "KEEP_WITH_FLAG"] * 8   # 40 titles
moved = ["HARD_KEEP" if i < 10 and x != "HARD_KEEP" else x for i, x in enumerate(base8)]  # 8 of 40
e9 = {**env, "ollama": "9"}
dflt = {"profile": "large", "server": matrix.DEFAULT_SERVER, "items": "sub40"}
r1 = RL.add_run(noisy, "quality", dflt, env=e9, metrics=qm, artifacts=[judge_file("n1", base8)])
RL.add_score(r1["id"], scorer=matrix.JUDGE_SCORER + "/grader-a", rubric="j", aggregate={"mean25": 22.0})
RL.add_score(r1["id"], scorer=matrix.NOTES_SCORER + "/grader-a", rubric="n", aggregate={"mean25": 20.0})
check("no repeat pair yet: no repeat agreement",
      matrix.repeat_agreement(RL.runs(phase="quality"), noisy, "large") is None)
RL.add_run(noisy, "quality", dflt, env=e9, metrics=qm, artifacts=[judge_file("n2", moved)])
check("a same-server same-Ollama pair measures the repeat agreement",
      matrix.repeat_agreement(RL.runs(phase="quality"), noisy, "large") == 80.0)
RL.add_run(noisy, "quality", {**dflt, "server": "fa-1_kv-q8_0"}, env=e9, metrics=qm,
           artifacts=[judge_file("n3", base8)])          # 80 % against the newest default run
RL.add_run(noisy, "perf", {"profile": "large", "server": "fa-1_kv-q8_0", "num_ctx": 16384,
                           "tier_gb": 4, "num_gpu": None, "tier_method": matrix.TIER_METHOD},
           env=e9, metrics={**ok, "vram_model_mib": 3000})
rec = matrix.build(RL)["tiers"]["4"]["recommended"]
check("q8 at 80 % passes against a model that repeats itself 80 % (limit = the 80 % floor)",
      rec is not None and rec["model"] == "moe:x")
_real = matrix.repeat_agreement
matrix.repeat_agreement = lambda *a, **k: None
check("without a measured repeat the fixed 90 % applies and the same q8 fails",
      matrix.build(RL)["tiers"]["4"]["recommended"] is None)
matrix.repeat_agreement = _real
check("KV limit: fixed 90 % without a repeat, repeat - 7.5 between, floor 80 %",
      (matrix.kv_limit(None), matrix.kv_limit(100.0), matrix.kv_limit(92.5), matrix.kv_limit(75.0))
      == (90.0, 90.0, 85.0, 80.0))
drift = [("HARD_KEEP" if i in (10, 12, 13) else x) for i, x in enumerate(base8)]   # 3 more moves
n4 = RL.add_run(noisy, "quality", {**dflt, "server": "fa-1_kv-q8_0"}, env=e9, metrics=qm,
                artifacts=[judge_file("n4", drift)])
n2run = [r for r in RL.runs(phase="quality") if r["artifacts"][0].endswith("n2_judge.jsonl")][0]
matrix.repeat_agreement = lambda *a, **k: 75.0
check("a 75 %-repeat model is held to the floor: its q8 pass at 72.5 % fails",
      matrix.agreement(n4, n2run)["exact_pct"] == 72.5
      and matrix.build(RL)["tiers"]["4"]["recommended"] is None)
matrix.repeat_agreement = _real
def _opt(kv, tok, model="moe:y", score=21.0):
    return {"model": model, "profile": "large", "server": {"OLLAMA_KV_CACHE_TYPE": kv},
            "expected": {"gen_tok_s": tok, "judge_s": 3.0, "gpu_share_pct": 87},
            "quality": {"score25": score, "provisional": False}}
check("q4 only 8 % faster than q8 of the same model: q8 wins",
      matrix.recommend([_opt("q8_0", 106.6), _opt("q4_0", 114.8)])["server"]["OLLAMA_KV_CACHE_TYPE"] == "q8_0")
check("q4 at least 15 % faster: q4 wins",
      matrix.recommend([_opt("q8_0", 50.0), _opt("q4_0", 60.0)])["server"]["OLLAMA_KV_CACHE_TYPE"] == "q4_0")
check("the rule covers q4 against q8 only: q8 a little faster than f16 still wins",
      matrix.recommend([_opt("f16", 100.0), _opt("q8_0", 105.0)])["server"]["OLLAMA_KV_CACHE_TYPE"] == "q8_0")
check("the KV preference never hands the card to another model",
      matrix.recommend([_opt("q4_0", 110.0), _opt("f16", 100.0, model="other:z")])["model"] == "moe:y")
check("the matrix renders", "| 24 GB | gemma4:31b" in matrix.render_md(mx))

# The layer split llama-server logs beats /api/ps.
from tests.benchmarks.hwbench import perf as _perf  # noqa: E402
_log = tmp / "serve.log"
_log.write_text("load_tensors: offloaded 41/41 layers to GPU\nold model\n", encoding="utf-8")
_mark = _perf.log_mark(_log)
with _log.open("a", encoding="utf-8") as _f:
    _f.write("time=... msg=\"starting llama-server\"\nload_tensors: offloaded 17/36 layers to GPU\n")
check("layers: the split of the load AFTER the mark is read, not an older one",
      _perf.gpu_layers(_log, _mark) == {"gpu_layers": [17, 36], "gpu_share_layers_pct": 47})
check("layers: no line or no log -> nothing",
      _perf.gpu_layers(_log, _perf.log_mark(_log)) == {} and _perf.gpu_layers(None, 0) == {})
_mark = _perf.log_mark(_log)
with _log.open("a", encoding="utf-8") as _f:
    _f.write("load_tensors: offloaded 1/49 layers to GPU\n"
             "print_info: model params = 422.86 M\nload_tensors: offloaded 5/5 layers to GPU\n")
check("layers: a draft model loaded after the main one does not count (gemma4:12b at 4 GB)",
      _perf.gpu_layers(_log, _mark) == {"gpu_layers": [1, 49], "gpu_share_layers_pct": 2})
_e4b = {**ok, "gpu_share_pct": 100, "ps_implausible": True, "vram_model_mib": 4712}
check("ps implausible without a layer split is still a K.O.",
      matrix.perf_ok(_e4b)[0] is False)
check("...with the logged layer split the cell counts (gemma4:e4b-it-qat at 6 GB)",
      matrix.perf_ok({**_e4b, "gpu_share_layers_pct": 100})[0] is True
      and matrix.share({**_e4b, "gpu_share_layers_pct": 100}) == 100)
check("the layer split overrides ps, a spill still overrides both",
      matrix.share({**ok, "gpu_share_pct": 100, "gpu_share_layers_pct": 80}) == 80
      and matrix.share({**ok, "gpu_share_layers_pct": 100, "sysmem_fallback": True,
                        "gpu_share_effective_pct": 99}) == 99)

# A judge that gives nearly every title the same verdict is a K.O.
check("degenerate judge: 10 of 12 the same verdict",
      matrix.degenerate({"artifacts": [judge_file("degen", ["KEEP_WITH_FLAG"] * 10 + ["CUT", "HARD_KEEP"])]})
      .startswith("degenerate judge: 10 of 12"))
check("...a spread judge and a too-small sample are not",
      matrix.degenerate({"artifacts": [judge_file("spread", ["CUT", "HARD_KEEP", "STAGNANT"] * 4)]}) == ""
      and matrix.degenerate({"artifacts": [judge_file("tiny", ["CUT"] * 5)]}) == "")
check("a judge that never cuts on 40 titles is a K.O., below 20 verdicts it is not judged",
      matrix.degenerate({"artifacts": [judge_file("nocut", ["HARD_KEEP", "STAGNANT", "KEEP_WITH_FLAG", "HARD_KEEP"] * 10)]})
      == "degenerate judge: no CUT in 40 verdicts"
      and matrix.degenerate({"artifacts": [judge_file("nocut-small", ["HARD_KEEP", "STAGNANT", "KEEP_WITH_FLAG"] * 5)]}) == "")
check("a CUT flood under the 75 % line is a K.O. (24 of 40, as qwen3.5:9b)",
      matrix.degenerate({"artifacts": [judge_file("flood", ["CUT"] * 24 + ["HARD_KEEP"] * 15 + ["STAGNANT"])]})
      == "degenerate judge: CUT on 24 of 40 titles")
check("...half the titles is not (the catalog's highest is 38 %)",
      matrix.degenerate({"artifacts": [judge_file("half", ["CUT", "HARD_KEEP"] * 20)]}) == "")
check("quality_ko: a failed gate first, else the verdict spread",
      matrix.quality_ko({"metrics": {**qm, "gate_valid_pct": 50},
                         "artifacts": [judge_file("gate", ["CUT"] * 30 + ["HARD_KEEP"] * 10)]}).startswith("JSON gate")
      and matrix.quality_ko({"metrics": qm, "artifacts": [judge_file("gate", ["CUT"] * 30 + ["HARD_KEEP"] * 10)]})
      == "degenerate judge: CUT on 30 of 40 titles"
      and matrix.quality_ko({"metrics": qm, "artifacts": [judge_file("fine", V * 8)]}) == "")

# Recommendation gates: comfort, then the quality window.
def _opt(name, score, tok, judge, prov=False, share=60):
    return {"model": name, "quality": {"score25": score, "provisional": prov},
            "expected": {"gen_tok_s": tok, "judge_s": judge, "gpu_share_pct": share}}
check("the best model keeps a card it fits fully and comfortably (24 GB: 31b-qat over the MoE)",
      matrix.recommend([_opt("31b-qat", 22.23, 42.9, 7.3, share=100),
                        _opt("moe", 21.48, 159.6, 2.2, share=100)])["model"] == "31b-qat")
check("...scores within BEST_TIE count as the best; the faster of those wins",
      matrix.recommend([_opt("31b", 22.24, 41.7, 7.2, share=100),
                        _opt("31b-qat", 22.23, 42.9, 7.3, share=100)])["model"] == "31b-qat")
check("...an offloaded best model does not keep the card: the window applies (16 GB)",
      matrix.recommend([_opt("31b", 22.24, 10.0, 18.0, share=66),
                        _opt("moe", 21.48, 106.6, 3.3, share=87)])["model"] == "moe")
check("ram need: the offloaded share of the file plus the host base",
      matrix.ram_need_gb({"total_bytes": 15634200302}, 8) == round(15634200302 / 2**30 * 0.92 + matrix.HOST_RAM_BASE_GB, 1)
      and matrix.ram_need_gb({"total_bytes": 15634200302}, 100) == matrix.HOST_RAM_BASE_GB
      and matrix.ram_need_gb({}, 50) is None)
slow, fast = _opt("big", 22.2, 6.1, 44.0), _opt("moe", 20.1, 95.6, 3.6)
check("comfort gate: a 44 s-per-verdict package is only an alternative while a comfortable one exists",
      matrix.recommend([slow, fast])["model"] == "moe" and not slow["comfortable"])
check("comfort gate falls away when nothing on the card is comfortable",
      matrix.recommend([slow, _opt("big2", 21.0, 5.0, 60.0)])["model"] == "big")
check("quality window: within 1.5 points the faster package wins",
      matrix.recommend([_opt("a", 22.0, 30, 8), _opt("b", 21.0, 90, 3)])["model"] == "b")
check("...outside it the better one stays",
      matrix.recommend([_opt("a", 22.0, 30, 8), _opt("b", 20.0, 90, 3)])["model"] == "a")
check("a scored package beats a faster provisional one",
      matrix.recommend([_opt("a", 20.0, 30, 8), _opt("p", None, 200, 1, prov=True)])["model"] == "a")

# The context sweep's measured footprints reach the export, spilled points not.
L.add_run(small, "ctx_sweep", {"server": matrix.DEFAULT_SERVER, "num_gpu": 99}, env=env,
          metrics={"points": [{"num_ctx": 2048, "vram_model_mib": 2500, "gpu_share_pct": 100},
                              {"num_ctx": 8192, "vram_model_mib": 3000, "gpu_share_pct": 100},
                              {"num_ctx": 131072, "vram_model_mib": 24000, "gpu_share_pct": 80}],
                   "max_resident_ctx": 8192})
L.add_run(small, "ctx_sweep", {"server": matrix.DEFAULT_SERVER, "num_gpu": 99, "host": "nas"}, env=env,
          metrics={"points": [{"num_ctx": 2048, "vram_model_mib": 2270, "gpu_share_pct": 100}],
                   "max_resident_ctx": 2048})
fp = matrix.build(L)["footprints"]["tiny:4b"][matrix.DEFAULT_SERVER]
check("sweep: resident windows exported, the spilled one left out",
      fp["mib_by_ctx"] == {"2048": 2500, "8192": 3000} and fp["max_resident_ctx"] == 8192)

# KV quantisation that MOVES verdicts disqualifies that server setting.
L2 = Ledger(tmp / "mx2.json")
m2 = L2.upsert_model("t:1b", "sha256:ccc")
L2.add_run(m2, "quality", {"profile": "small", "server": matrix.DEFAULT_SERVER}, env=env,
           metrics=qm, artifacts=[judge_file("t2", V)])
L2.add_run(m2, "quality", {"profile": "small", "server": "fa-1_kv-q4_0"}, env=env,
           metrics=qm, artifacts=[judge_file("t2q4", ["HARD_KEEP"] * 5)])
L2.add_run(m2, "perf", {"profile": "small", "server": "fa-1_kv-q4_0", "num_ctx": 8192,
                        "tier_gb": 4, "num_gpu": None, "tier_method": matrix.TIER_METHOD},
           env=env, metrics={**ok, "vram_model_mib": 2000})
check("KV quantisation that changes verdicts is a K.O.",
      matrix.build(L2, reference_ref="none")["tiers"]["4"]["recommended"] is None)

# ── simulated cards: llama.cpp fit target, not ballast ─────────────────────
from tests.benchmarks.hwbench import gpu as _gpu  # noqa: E402
info = {"free_mib": 23036, "ctx_mib": 336}
check("fit target: an 8 GB card with 1 GB desktop leaves llama-server what that card would",
      _gpu.fit_target_for(8192, 1024, info) == 23036 - (8192 - 1024 - 336) + 1024)
check("fit target never drops below llama.cpp's own margin",
      _gpu.fit_target_for(32768, 0, info) == _gpu.LLAMA_FIT_MARGIN_MIB)
check("fit target reaches the server env; the real server's env stays as it was",
      ServerConfig(fit_target_mib=9000).env()["LLAMA_ARG_FIT_TARGET"] == "9000"
      and "LLAMA_ARG_FIT_TARGET" not in ServerConfig().env()
      and ServerConfig(fit_target_mib=9000).label == ServerConfig().label)
L3 = Ledger(tmp / "mx3.json")
m3 = L3.upsert_model("t:2b", "sha256:ddd")
L3.add_run(m3, "quality", {"profile": "small", "server": matrix.DEFAULT_SERVER}, env=env,
           metrics=qm, artifacts=[judge_file("t3", V)])
L3.add_run(m3, "perf", {"profile": "small", "server": matrix.DEFAULT_SERVER, "num_ctx": 8192,
                        "tier_gb": 6, "num_gpu": 99}, env=env, metrics={**ok, "vram_model_mib": 3000})
check("a ballast-era tier cell (no tier_method) is void",
      matrix.build(L3, reference_ref="none")["tiers"]["6"]["recommended"] is None)
L3.add_run(m3, "perf", {"profile": "small", "server": matrix.DEFAULT_SERVER, "num_ctx": 8192,
                        "tier_gb": 8, "num_gpu": None, "tier_method": matrix.TIER_METHOD}, env=env,
           metrics={**ok, "vram_model_mib": 7600, "tier_overrun_mib": 432})
check("a cell that took more than the simulated card has is a K.O.",
      matrix.build(L3, reference_ref="none")["tiers"]["8"]["recommended"] is None
      and not matrix.tier_fits({**ok, "tier_overrun_mib": 432})
      and matrix.tier_fits({**ok, "tier_overrun_mib": 200}))

# ── borderline cells get measured again ────────────────────────────────────
off = {**ok, "gpu_share_pct": 18}
check("borderline: offloaded and near the tok/s K.O. line",
      matrix.borderline({**off, "mono_gen_tok_s_median": matrix.MIN_GEN_TOK_S * 1.37})
      and matrix.borderline({**off, "mono_gen_tok_s_median": matrix.MIN_GEN_TOK_S / 1.28}))
check("not borderline: clear of the line, or fully on the GPU, or failed",
      not matrix.borderline({**off, "mono_gen_tok_s_median": 30, "judge_wall_s_p90": 10})
      and not matrix.borderline({**ok, "gpu_share_pct": 100, "mono_gen_tok_s_median": 7})
      and not matrix.borderline({"status": "load_failed", "gpu_share_pct": 18}))
check("borderline: a judge p90 near its line counts too",
      matrix.borderline({**off, "mono_gen_tok_s_median": 30, "judge_wall_s_p90": 80}))
st = matrix.settle([{**off, "mono_gen_tok_s_median": g} for g in (8.2, 4.7, 7.9)])
check("settle: the median attempt wins, all attempts and the spread are kept",
      st["mono_gen_tok_s_median"] == 7.9 and len(st["attempts"]) == 3
      and st["attempt_spread_pct"] == 42.7 and st["speed_unstable"])
check("settle: close attempts are stable",
      not matrix.settle([{**off, "mono_gen_tok_s_median": g} for g in (7.0, 7.4, 7.2)])["speed_unstable"])
q = _gpu.wait_quiet_cpu(max_pct=100, window_s=0.1, timeout_s=1)
check("quiet-host wait reports its reading", q == {} or (q["host_quiet"] and "host_cpu_idle_pct" in q))

# ── subset + text helpers ──────────────────────────────────────────────────
items = [{"key": f"{c}:{i}", "category": c, "title": f"T{i}",
          "flags": {"acclaim_present": i % 3 == 0, "owner_watched": i % 4 == 0}}
         for c in ("movie", "show", "anime", "music") for i in range(20)]
sub_a = select_subset(items, {("movie", "T7")})
check("subset: 10 per category, spot-check titles first, reproducible",
      len(sub_a) == 40 and sub_a[0] == "movie:7" and sub_a == select_subset(items, {("movie", "T7")}))
check("subset covers flagged strata",
      any(next(i for i in items if i["key"] == k)["flags"]["acclaim_present"] for k in sub_a))
check("buzzwords count whole words only", buzzwords("an epic epicentre, epic.") == 2)
check("sentences split on terminal punctuation", sentences("One. Two! Three?") == 3)

# ── no download when the ledger already has everything ─────────────────────
import argparse as _ap  # noqa: E402
from tests.benchmarks.hwbench import run as _run  # noqa: E402
snapdir = tmp / "snaps"
snapdir.mkdir()
(snapdir / "evidence_2026-10-16-large.json").write_text(json.dumps({"id": "S1"}), encoding="utf-8")
_run.DATA = snapdir
_run.registry.remote_manifest = lambda ref: {"weights_digest": "sha256:feedface0000"}
PL = Ledger(tmp / "pending.json")
pk = PL.upsert_model("m:1b", "sha256:feedface0000")
cand = {"ref": "m:1b", "role": "curator", "profiles": ["large"]}
A = _ap.Namespace(no_tiers=True, phases="sweep,perf,quality", force=False, servers="default,q8",
                  reps=3, items="sub40", repull_for_kv=False)
check("pending: an empty ledger row means work", _run.pending_work(cand, A, PL))
for srv, vram in (("default", 21000), ("q8", 19500)):
    cfg = _run.SERVERS[srv]
    PL.add_run(pk, "ctx_sweep", _run.sweep_settings(cfg), env={}, metrics={})
    PL.add_run(pk, "perf", {**_run.perf_base(cfg, "large", "S1", 3), "tier_gb": "full", "num_gpu": 99},
               env={}, metrics={"vram_model_mib": vram})
PL.add_run(pk, "quality", _run.quality_settings(_run.SERVERS["default"], "large", "S1", "sub40", True),
           env={}, metrics=qm, artifacts=[judge_file("pending-f16", V * 8)])
check("pending: everything but a KV pass known -> no re-pull by default",
      not _run.pending_work(cand, A, PL, kv=False))
check("pending: ...but the q8 pass (saves 1.5 GB) is still work when KV counts",
      _run.pending_work(cand, A, PL, kv=True))
AT = _ap.Namespace(**{**vars(A), "no_tiers": False})
check("pending: a tier pass is work until the model has a tier cell",
      _run.pending_work(cand, AT, PL, kv=False))
for srv in ("default", "q8"):
    PL.add_run(pk, "perf", {**_run.perf_base(_run.SERVERS[srv], "large", "S1", 3), "tier_gb": 16,
                            "num_gpu": None, "tier_method": matrix.TIER_METHOD},
               env={}, metrics={"status": "ok"})
check("pending: ...and no re-pull once every server has one",
      not _run.pending_work(cand, AT, PL, kv=False))
ML = Ledger(tmp / "moe.json")
mk = ML.upsert_model("m:1b", "sha256:feedface0000")
for srv, vram in (("default", 16486), ("q8", 16150)):
    _cfg = _run.SERVERS[srv]
    ML.add_run(mk, "ctx_sweep", _run.sweep_settings(_cfg), env={}, metrics={})
    ML.add_run(mk, "perf", {**_run.perf_base(_cfg, "large", "S1", 3), "tier_gb": "full", "num_gpu": 99},
               env={}, metrics={"vram_model_mib": vram})
ML.add_run(mk, "quality", _run.quality_settings(_run.SERVERS["default"], "large", "S1", "sub40", True),
           env={}, metrics={})
check("pending: an MoE's q8 saves 336 MiB on the full card -> no KV pass by default",
      not _run.pending_work(cand, A, ML, kv=True))
check("...--kv-quality makes it work anyway (q8 is what serves the small tiers)",
      _run.pending_work(cand, _ap.Namespace(**{**vars(A), "kv_quality": True}), ML, kv=True))

# A KV pass only inherits the f16 pass's quality: behind a K.O. it is
# GPU time (and a download) that can never be offered.
KL = Ledger(tmp / "ko.json")
kk = KL.upsert_model("m:1b", "sha256:feedface0000")
for srv, vram in (("default", 21000), ("q8", 19500)):
    _cfg = _run.SERVERS[srv]
    KL.add_run(kk, "ctx_sweep", _run.sweep_settings(_cfg), env={}, metrics={})
    KL.add_run(kk, "perf", {**_run.perf_base(_cfg, "large", "S1", 3), "tier_gb": "full", "num_gpu": 99},
               env={}, metrics={"vram_model_mib": vram})
check("no f16 pass yet: nothing to hold the KV pass back",
      _run.default_quality_ko(KL, kk, "large", "S1", "sub40") == "")
KL.add_run(kk, "quality", _run.quality_settings(_run.SERVERS["default"], "large", "S1", "sub40", True),
           env={}, metrics=qm, artifacts=[judge_file("ko-flood", ["CUT"] * 26 + ["HARD_KEEP"] * 14)])
check("the f16 pass cut 26 of 40: its K.O. is read back from the ledger",
      _run.default_quality_ko(KL, kk, "large", "S1", "sub40") == "degenerate judge: CUT on 26 of 40 titles")
check("...so its q8 pass is no work (no download for it)", not _run.pending_work(cand, A, KL, kv=True))
check("...unless --kv-quality asks for every pass",
      _run.pending_work(cand, _ap.Namespace(**{**vars(A), "kv_quality": True}), KL, kv=True))

# ── remote host (the NAS card) ─────────────────────────────────────────────
from tests.benchmarks.hwbench import models as _models, server as _server  # noqa: E402
local_fp = fingerprint(pk, "perf", _run.perf_base(_run.SERVERS["default"], "large", "S1", 3))
_run.REMOTE_HOST = "nas"
check("remote: perf and sweep fingerprints carry the host, so a NAS cell never hides a 4090 cell",
      fingerprint(pk, "perf", _run.perf_base(_run.SERVERS["default"], "large", "S1", 3)) != local_fp
      and _run.sweep_settings(_run.SERVERS["default"])["host"] == "nas")
_run.REMOTE_HOST = ""
check("...and local fingerprints are unchanged without it",
      fingerprint(pk, "perf", _run.perf_base(_run.SERVERS["default"], "large", "S1", 3)) == local_fp)
check("remote: pull state is kept per host (a tag pulled here never marks the NAS copy as the bench's)",
      _models.state_file("nas") != _models.state_file() and "nas" in _models.state_file("nas").name)
import threading as _th  # noqa: E402
import time as _time  # noqa: E402
order = []
st_ = object.__new__(_models.Store)
st_.endpoint, st_.log, st_.preinstalled, st_.pulled = "http://x", (lambda *a: None), set(), {"a:1"}
st_.state, st_._lock, st_._results = tmp / "pulled.json", _th.Lock(), {}
st_._prefetch = {"b:1": _th.Thread(target=lambda: (_time.sleep(0.3), order.append("pull b done")))}
st_._prefetch["b:1"].start()
_saved_req = _models.httpx.request
_models.httpx.request = lambda *a, **k: order.append("delete a")
st_.cleanup("a:1")
_models.httpx.request = _saved_req
check("cleanup waits for a running prefetch before deleting (shared blobs)",
      order == ["pull b done", "delete a"])

rs = _server.RemoteServer("http://nas:30068/", "nas")
try:
    rs.ensure(_run.SERVERS["q8"])
    refused = False
except SystemExit:
    refused = True
check("remote: only the default server config can be measured", refused and rs.endpoint == "http://nas:30068")
hdr = "r b swpd free buff cache si so bi bo in cs us sy id wa st gu".split()
check("vmstat row -> CPU busy % and free+buff+cache",
      _gpu._vmstat_row(hdr, "3 0 0 1048576 524288 524288 0 0 0 0 1 1 20 10 65 5 0 0")
      == {"cpu_pct": 35, "ram_avail_mib": 2048}
      and _gpu._vmstat_row(hdr, "procs ---memory---") == {})
RA = _ap.Namespace(remote="http://nas:30068", remote_host="nas", remote_ssh="ssh nas",
                   phases="sweep,perf,quality", servers="default,q8,q4", no_tiers=False)
_saved_log, _run.log = _run.log, (lambda *a: None)
_run.remote_setup(RA)
_run.log = _saved_log
check("remote setup: quality dropped, default server only, no simulated tiers",
      RA.phases == "sweep,perf" and RA.servers == "default" and RA.no_tiers
      and _gpu.is_remote() and _run.REMOTE_HOST == "nas")
_gpu.set_remote([])
_run.REMOTE_HOST = ""

# ── day-zero probe: the verdict rules (no model) ───────────────────────────
from tests.benchmarks.hwbench import probe as _probe  # noqa: E402

_clean = {"content": "Artist CF - it asks how to live.", "thinking": ""}
_ok_judge = [{"fixture": "a", "valid": True, "thinking": ""},
             {"fixture": "b", "valid": True, "thinking": ""}]


def _status(res: dict, name: str) -> str:
    return next(s for c, s, _ in _probe.assess(res) if c == name)


check("probe: an answer in content with no thinking passes",
      _status({"think": _clean}, "think") == "PASS")
check("probe: think:false ignored (gpt-oss:20b) is a warning naming the cost",
      _status({"think": {"content": "Artist CF.", "thinking": "x" * 900}}, "think") == "WARN"
      and "num_predict" in _probe.assess({"think": {"content": "Artist CF.", "thinking": "x" * 900}})[0][2])
check("probe: an answer only in 'thinking' (gemma4 new weights) fails",
      _status({"think": {"content": "", "thinking": "Artist CF is..."}}, "think") == "FAIL")
check("probe: <think> tags inside content warn",
      _status({"think": {"content": "<think>hm</think>Artist CF.", "thinking": ""}}, "think") == "WARN")
check("probe: both verdicts valid pass, one warns, none fails",
      _status({"judge": _ok_judge}, "judge") == "PASS"
      and _status({"judge": [_ok_judge[0], {"fixture": "b", "valid": False,
                                            "error": "bare label"}]}, "judge") == "WARN"
      and _status({"judge": [{"fixture": "a", "valid": False, "error": "x"},
                             {"fixture": "b", "valid": False, "error": "y"}]}, "judge") == "FAIL")
check("probe: a judge fault is named in the detail",
      "bare label" in _probe.assess({"judge": [_ok_judge[0], {"fixture": "b", "valid": False,
                                                             "error": "bare label"}]})[0][2])
check("probe: generate at a third of chat's speed warns (gemma4 new format)",
      _status({"speed": {"chat_tok_s": 33.0, "generate_tok_s": 10.5}}, "speed") == "WARN"
      and _status({"speed": {"chat_tok_s": 37.1, "generate_tok_s": 35.7}}, "speed") == "PASS")
check("probe: language detection tells German from English",
      _probe.language_of("Das ist ein stiller Film, und er wirkt lange nach.") == "de"
      and _probe.language_of("It is a quiet film and it lingers.") == "en"
      and _status({"language": {"detected": "en"}}, "language") == "WARN")
check("probe: an ignored system message fails (the constitution would never arrive)",
      _status({"system": {"obeyed": False}}, "system") == "FAIL"
      and _status({"system": {"obeyed": True}}, "system") == "PASS")
check("probe: /api/show facts are information, never a verdict (gemma4's template is a renderer stub)",
      _status({"show": {"capabilities": ["completion"], "renderer": "gemma4-large"}}, "info") == "PASS")
check("probe: the fixtures stay the fictional owner's (setup mini-bench)",
      "Jane Doe" in __import__("src.services.setup_minibench", fromlist=["x"]).JANE_DOE_TASTE)
import os as _os  # noqa: E402
import sys as _sys  # noqa: E402

_seen, _saved = {}, (_run.cmd_probe, _sys.argv, _os.getcwd())
_run.cmd_probe = lambda a: _seen.update(model=a.model, profile=a.profile, force=a.force_busy)
_sys.argv = ["run", "probe", "--model", "qwen4:27b", "--profile", "small"]
_run.main()
_run.cmd_probe, _sys.argv = _saved[0], _saved[1]
_os.chdir(_saved[2])
check("probe: 'run probe --model X --profile small' reaches cmd_probe with its arguments",
      _seen == {"model": "qwen4:27b", "profile": "small", "force": False})

# ── scoring: rubrics, blind sheets, the collision guard (no ledger) ────────
from tests.benchmarks.hwbench import scoring as _sc  # noqa: E402

check("scoring: the sheet kind follows the columns",
      _sc.detect_kind(["key", "model", "faith", "law", "logic"]) == "judge"
      and _sc.detect_kind(["key", "model", "faith", "consist", "pushback"]) == "chat"
      and _sc.detect_kind(["key", "model", "faith", "rel", "spec"]) == "mono")
check("scoring: each kind has its own scorer (chat under the notes' scorer wiped card notes)",
      len({r["scorer"] for r in _sc.RUBRICS.values()}) == 3
      and _sc.RUBRICS["judge"]["scorer"] == matrix.JUDGE_SCORER
      and _sc.RUBRICS["mono"]["scorer"] == matrix.NOTES_SCORER)
check("scoring: every axis of every rubric has a written definition",
      all(set(r["axes"] + r["extra"]) <= set(r["help"]) for r in _sc.RUBRICS.values()))

_j = [{"faith": "5", "law": "5", "logic": "5", "judgment": "5", "clarity": "4", "rule_hit": "0", "category": "movie"},
      {"faith": "4", "law": "1", "logic": "1", "judgment": "2", "clarity": "4", "rule_hit": "1", "category": "show"},
      {"faith": "", "law": "5", "logic": "5", "judgment": "5", "clarity": "5", "rule_hit": "0", "category": "show"}]
_ja = _sc.aggregate("judge", _j)
check("scoring: judge aggregate - mean, rule hits, per category, unscored rows skipped",
      _ja["n"] == 2 and _ja["mean25"] == 18.0 and _ja["rule_hits"] == 1
      and _ja["by_category"] == {"movie": 24.0, "show": 12.0} and _ja["le15"] == 1)
_c = [{"faith": "5", "rel": "4", "spec": "3", "tone": "3", "format": "3", "consist": "5", "pushback": "4"},
      {"faith": "2", "rel": "4", "spec": "3", "tone": "4", "format": "4", "consist": "", "pushback": ""}]
_ca = _sc.aggregate("chat", _c)
check("scoring: chat aggregate - multi-turn /35 apart from single-turn /25",
      _ca["mt_n"] == 1 and _ca["mt_mean35"] == 27.0 and _ca["st_n"] == 1
      and _ca["st_mean25"] == 17.0 and _ca["faith_le2"] == 1)

_scores = [{"run_id": "r1", "scorer": "notes/grader-a", "rubric": "5-axis-2026-08",
            "grader": "model x", "aggregate": {"mean25": 20.8}}]
check("scoring: a write of another rubric under the same scorer is a conflict",
      _sc.conflict(_scores, "r1", "notes/grader-a", "chat-2026-05") is not None
      and _sc.conflict(_scores, "r1", "notes/grader-a", "5-axis-2026-08") is None
      and _sc.conflict(_scores, "r1", "chat/grader-a", "chat-2026-05") is None
      and _sc.conflict(_scores, "r2", "notes/grader-a", "chat-2026-05") is None)
check("scoring: another grader in the same slot is a conflict too (two models mixed under one name)",
      _sc.conflict(_scores, "r1", "notes/grader-a", "5-axis-2026-08", "model y") is not None
      and _sc.conflict(_scores, "r1", "notes/grader-a", "5-axis-2026-08", "model x") is None)

# ── grader slots: no grader is named in the code ────────
check("grader slots: <kind>/grader-a|b, nothing else",
      _sc.scorer_label("judge", "b") == "judge/grader-b" and _sc.scorer_label("mono") == "notes/grader-a")
try:
    _sc.scorer_label("judge", "c")
    _bad_slot = False
except SystemExit:
    _bad_slot = True
check("grader slots: a third slot is refused", _bad_slot)
_gf = tmp / "graders.json"
_gf.write_text('{"grader-a": "model x"}', encoding="utf-8")
check("grader slots: who sits in a slot comes from the local file, empty when it does not say",
      _sc.grader_of("grader-a", _gf) == "model x" and _sc.grader_of("grader-b", _gf) == ""
      and _sc.grader_of("grader-a", tmp / "missing.json") == "")
_two = {"judge/grader-a": {"mean25": 22.0}, "judge/grader-b": {"mean25": 20.0},
        "notes/grader-b": {"mean25": 18.0}}
check("grader slots: the matrix takes the mean of the slots that scored",
      _sc.graded(_two, "judge") == (21.0, 2.0) and _sc.graded(_two, "notes") == (18.0, None)
      and matrix.quality_score(_two)["judge25"] == 21.0 and matrix.quality_score(_two)["notes25"] == 18.0)
_far = [{"run_id": "r1", "scorer": "judge/grader-a", "aggregate": {"mean25": 23.0}},
        {"run_id": "r1", "scorer": "judge/grader-b", "aggregate": {"mean25": 19.0}},
        {"run_id": "r2", "scorer": "judge/grader-a", "aggregate": {"mean25": 23.0}},
        {"run_id": "r2", "scorer": "judge/grader-b", "aggregate": {"mean25": 21.0}}]
check("grader slots: two graders more than GRADER_SPREAD apart are named, closer ones are not",
      _sc.apart(_far) == [("r1", "judge", 4.0)])
check("the scorer labels name a kind and a slot, never a grader model (all runs)",
      {r["scorer"] for r in _sc.RUBRICS.values()} == {"notes", "chat", "judge"}
      and {matrix.JUDGE_SCORER, matrix.NOTES_SCORER} <= {"notes", "judge"}
      and _sc.SLOTS == ("grader-a", "grader-b"))

_sd = tmp / "sheets"
_art = tmp / "judge_a.jsonl"
_art.write_text("\n".join(json.dumps({"key": f"movie:Example {i}", "category": "movie", "verdict": "CUT",
                                      "pillar": "NONE", "raw": {"pillar_0_ego": "Jane Doe dislikes sequels."}})
                          for i in range(12)), encoding="utf-8")
_runs = [("model-a", {"id": "run-a", "settings": {"profile": "large"}}, str(_art)),
         ("model-b", {"id": "run-b", "settings": {"profile": "large"}}, str(_art))]
check("scoring: judge sheets chunk by ten", _sc.write_sheets("judge", _runs, _sd) == 12
      and sorted(p.name for p in _sd.glob("chunk_*.csv")) == ["chunk_01.csv", "chunk_02.csv"])
import csv as _csv  # noqa: E402

_leg = json.loads((_sd / "legend.json").read_text(encoding="utf-8"))
with open(_sd / "chunk_01.csv", encoding="utf-8", newline="") as _f:
    _table = list(_csv.reader(_f))
_cells = {c for row in _table for c in row}
check("scoring: sheets are blind - run ids only in legend.json, never in the CSV",
      {v["run_id"] for v in _leg.values()} == {"run-a", "run-b"}
      and not _cells & {"run-a", "run-b", "run_id"})
_hdr = _table[0]
_fill = {"faith": "5", "law": "5", "logic": "5", "judgment": "5", "clarity": "4", "rule_hit": "0"}
with open(_sd / "chunk_01.csv", "w", encoding="utf-8", newline="") as _f:
    _csv.writer(_f).writerows([_hdr] + [[_fill.get(h, v) for h, v in zip(_hdr, row)] for row in _table[1:]])
_kind, _per = _sc.read_scored([_sd / "chunk_01.csv"])
check("scoring: filled sheets resolve labels through the legend",
      _kind == "judge" and set(_per) == {"run-a", "run-b"}
      and _sc.aggregate("judge", _per["run-a"])["mean25"] == 24.0)


# ── pitcher pick: the dedicated deletion judge per tier ───────────────────
def _pk(model, score, kv="q8_0", profile="large", tok=100, provisional=False):
    return {"model": model, "profile": profile, "num_ctx": 16384,
            "server": {"OLLAMA_KV_CACHE_TYPE": kv},
            "quality": {"score25": score, "provisional": provisional},
            "expected": {"gen_tok_s": tok}}


_cur = _pk("moe", 21.26)
_opts = [_cur, _pk("p12", 22.01), _pk("p12", 22.01, kv="f16", tok=150), _pk("q38", 21.18),
         _pk("p12", 22.01, profile="small"), _pk("other", 23.5)]
_pp = matrix.pick_pitcher(_opts, _cur, {"p12", "q38"})
check("pitcher: the best catalog pitcher that out-judges the curator, under the curator's server",
      _pp["model"] == "p12" and _pp["server"]["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
      and _pp["profile"] == "large")
check("pitcher: none when no catalog pitcher judges better than the curator",
      matrix.pick_pitcher(_opts, _pk("big", 22.76), {"p12", "q38"}) is None)
check("pitcher: a model outside the pitcher catalog never qualifies",
      matrix.pick_pitcher(_opts, _cur, {"q38"}) is None)
check("pitcher: a provisional (unscored) package never qualifies",
      matrix.pick_pitcher([_cur, _pk("p12", 22.01, provisional=True)], _cur, {"p12"}) is None)
check("pitcher: none without a curator package or a pitcher catalog",
      matrix.pick_pitcher(_opts, None, {"p12"}) is None and matrix.pick_pitcher(_opts, _cur, None) is None)

check.done()
