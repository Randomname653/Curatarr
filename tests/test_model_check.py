"""One model list for every launcher, and "Ollama is down" is not "every
model is missing".

start.bat used to probe a hardcoded nomic-embed-text and printed
"Ollama models missing. Building / pulling now..." on an install that runs
nomic-embed-text-v2-moe from the stored profile and never had v1. The tray
already asked the profile; now both ask src/services/model_check.py, and
start.bat goes through `python build_models.py --check`.

    python tests/test_model_check.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import pathlib
import sys
from types import SimpleNamespace

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from src.services import model_check as mc  # noqa: E402


def _runner(list_rc=0, present=()):
    calls = []

    def run(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:2] == ["ollama", "list"]:
            return SimpleNamespace(returncode=list_rc)
        if cmd[:2] == ["ollama", "show"]:
            return SimpleNamespace(returncode=0 if cmd[2] in present else 1)
        raise AssertionError(cmd)
    return run, calls


def test_expected_models_come_from_the_runtime_not_the_env_default():
    real = mc.effective_embedding_model if hasattr(mc, "effective_embedding_model") else None
    import src.services.embed_service as es
    from src.config import settings
    orig_profile, orig_pitcher = es.effective_embedding_model, settings.PITCHER_MODEL
    es.effective_embedding_model = lambda: "nomic-embed-text-v2-moe"
    settings.PITCHER_MODEL = ""
    try:
        models = mc.expected_models()
        assert models[:2] == [settings.CURATOR_MODEL, settings.SUMMARIZER_MODEL]
        assert "nomic-embed-text-v2-moe" in models, "the stored profile's model, not settings.EMBEDDING_MODEL"
        assert len(models) == len(set(models))
        settings.PITCHER_MODEL = "curatarr-pitcher"
        assert mc.expected_models()[-1] == "curatarr-pitcher"
    finally:
        es.effective_embedding_model, settings.PITCHER_MODEL = orig_profile, orig_pitcher
    del real


def test_an_ollama_started_by_the_check_does_not_hold_it():
    """``ollama list`` starts the Ollama app when none runs; that app outlives
    the command and inherits its output."""
    import subprocess
    import time
    app = "import time; time.sleep(6)"
    command = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {app!r}])"

    def run(_cmd, **kw):
        return subprocess.run([sys.executable, "-c", command], **kw)

    t = time.monotonic()
    assert mc.ollama_answers(run)
    assert mc.missing_models(run=run, models=["a-model"]) == []
    assert time.monotonic() - t < 5, "waited for the app the command had started"


def test_missing_models_asks_ollama_show_for_each_expected_model():
    run, calls = _runner(present={"curatarr-curator", "nomic-embed-text-v2-moe"})
    missing = mc.missing_models(run=run, models=["curatarr-curator", "curatarr-summarizer",
                                                 "nomic-embed-text-v2-moe"])
    assert missing == ["curatarr-summarizer"]
    assert calls[0][:2] == ["ollama", "list"] and [c[2] for c in calls[1:]] == [
        "curatarr-curator", "curatarr-summarizer", "nomic-embed-text-v2-moe"]


def test_ollama_not_answering_is_none_not_everything_missing():
    run, calls = _runner(list_rc=1)
    assert mc.missing_models(run=run, models=["curatarr-curator"]) is None
    assert len(calls) == 1, "no `ollama show` when the daemon does not even list"

    def boom(cmd, **kw):
        raise FileNotFoundError("ollama")
    assert mc.missing_models(run=boom, models=["x"]) is None


def test_the_launchers_share_the_list():
    bat = (_ROOT / "start.bat").read_text(encoding="utf-8")
    assert "build_models.py --check" in bat, "start.bat asks the shared check"
    assert "ollama show nomic-embed-text" not in bat, "no hardcoded model probe in the launcher"
    assert "_MODELS_RC" in bat and "not answering" in bat, "Ollama-down is its own branch, not a build"
    tray = (_ROOT / "src/tray_app.py").read_text(encoding="utf-8")
    assert "from src.services.model_check import missing_models" in tray
    assert '"ollama", "show"' not in tray, "the tray no longer keeps its own probe"
    builder = (_ROOT / "build_models.py").read_text(encoding="utf-8")
    assert 'add_argument("--check"' in builder and "def check(" in builder



def test_bake_drift_names_what_differs_from_the_code():
    """A bake is built once; a changed prompt reached the hosts
    only by hand. Read back (/api/show) and compared, report only."""
    from types import SimpleNamespace
    import src.services.model_check as mc
    from src.config import settings
    from src.services import setup_wizard as sw
    plan = {"url": "http://host:11434", "num_ctx": 16384, "curator": "gemma4:31b",
            "summarizer": "granite4.1:8b", "pitcher": None}
    show = {
        "curatarr-curator": {"system": sw.CURATOR_SYSTEM_PROMPT.replace("\n", "\r\n") + "\n\n",
                             "details": {"parent_model": "gemma4:31b"},
                             "parameters": "top_p 0.95\nnum_ctx 16384\ntemperature 0.7"},
        "curatarr-summarizer": {"system": sw.SUMMARIZER_SYSTEM_PROMPT,
                                "details": {"parent_model": "granite4.1:8b:latest"},
                                "parameters": "num_ctx 8192\ntemperature 0.7"},
    }

    def post(url, json=None, timeout=None):
        d = show.get(json["model"])
        return SimpleNamespace(status_code=200 if d else 404, json=lambda: d)

    saved = settings.CURATOR_MODEL, settings.SUMMARIZER_MODEL
    settings.CURATOR_MODEL, settings.SUMMARIZER_MODEL = "curatarr-curator", "curatarr-summarizer"
    try:
        assert mc.bake_drift(plan, post=post) == [], "line endings and trailing blank lines do not count"
        show["curatarr-summarizer"] = {**show["curatarr-summarizer"], "system": "You have SIX distinct task modes."}
        show["curatarr-curator"] = {**show["curatarr-curator"], "details": {"parent_model": "gemma4:26b"},
                                    "parameters": "num_ctx 8192"}
        got = {d["model"]: d["reasons"] for d in mc.bake_drift(plan, post=post)}
        assert got == {"curatarr-summarizer": ["system prompt"],
                       "curatarr-curator": ["base gemma4:26b (code: gemma4:31b)", "num_ctx 8192 (code: 16384)"]}, got
        assert mc.bake_drift(plan, post=lambda *a, **k: 1 / 0) is None, "no answer is unknown, not 'no drift'"
        settings.CURATOR_MODEL = "gemma4:31b"
        assert "gemma4:31b" not in mc.expected_bakes(plan), "a raw base model is nobody's bake"
    finally:
        settings.CURATOR_MODEL, settings.SUMMARIZER_MODEL = saved

if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    sys.exit(1 if fails else 0)
