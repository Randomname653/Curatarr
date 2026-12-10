"""Test processes log to data/logs/tests.log, never into the app's live log.

Every suite that imports src.main runs init_logging, and its file handler
used to open data/logs/curatarr.log. Test "[slow] GET" lines from a battery
run would then sit in the live log while the app was down, reading like
traffic.

    python tests/test_log_setup.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import logging
import pathlib
import sys
from logging.handlers import RotatingFileHandler

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from src import log_setup  # noqa: E402
from src.paths import LOG_DIR  # noqa: E402

LIVE = LOG_DIR / "curatarr.log"
TESTS = LOG_DIR / "tests.log"


def test_a_script_under_tests_logs_to_tests_log():
    for script in (_ROOT / "tests" / "run_all.py", _ROOT / "tests" / "test_history_router.py"):
        assert log_setup.log_file(str(script)) == TESTS, script


def test_the_app_and_its_launch_steps_keep_the_live_log():
    uvicorn = pathlib.Path(sys.prefix) / "Lib" / "site-packages" / "uvicorn" / "__main__.py"
    for script in (uvicorn, _ROOT / "curatarr_tray.pyw", _ROOT / "src" / "deps_lock.py",
                   _ROOT / "tests", "-c", ""):
        assert log_setup.log_file(str(script)) == LIVE, script


def test_this_process_is_a_test_process():
    """run_all.py starts each suite as a script under tests/, or itself for
    bare suites, so no battery run reaches the live log."""
    assert log_setup.log_file() == TESTS, getattr(sys.modules["__main__"], "__file__", None)


def test_init_logging_opens_that_file():
    root = logging.getLogger()
    before = list(root.handlers)
    done = getattr(log_setup.init_logging, "_done", False)
    log_setup.init_logging._done = False
    try:
        log_setup.init_logging("INFO")
        opened = [pathlib.Path(h.baseFilename) for h in root.handlers
                  if h not in before and isinstance(h, RotatingFileHandler)]
        assert opened == [TESTS], opened
    finally:
        for h in [h for h in root.handlers if h not in before]:
            root.removeHandler(h)
            h.close()
        log_setup.init_logging._done = done


def test_a_key_in_a_url_never_reaches_a_log():
    """TMDB, OMDb and Last.fm take the key as a query parameter, so httpx's
    own error text (raise_for_status) and any logged URL carries it."""
    import io

    import httpx
    url = "https://api.themoviedb.org/3/tv/77/images?api_key=SECRETKEY123&language=en-US"
    for text in (url, f"GET {url} failed", "apikey=SECRETKEY123", "x?a=1&token=SECRETKEY123 done",
                 "https://webservice.fanart.tv/v3.2/music/abc?client_key=SECRETKEY123",
                 "https://ws.audioscrobbler.com/2.0/?method=artist.getinfo&api_key=SECRETKEY123&format=json"):
        assert "SECRETKEY123" not in log_setup.redact_secrets(text), text
    assert log_setup.redact_secrets(url).startswith("https://api.themoviedb.org/3/tv/77/images?api_key=***&language=en-US")
    assert log_setup.redact_secrets("no key here: page=2&limit=5") == "no key here: page=2&limit=5"

    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(logging.Formatter("%(message)s"))
    h.addFilter(log_setup.RedactSecretsFilter())
    lg = logging.getLogger("test_log_setup.redact")
    lg.propagate = False
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    try:
        lg.warning("fetch %s", url)
        try:
            httpx.Response(401, request=httpx.Request("GET", url)).raise_for_status()
        except httpx.HTTPStatusError as e:
            lg.warning("TMDB stills: %s", e)
            lg.exception("with a traceback")
    finally:
        lg.removeHandler(h)
    out = buf.getvalue()
    assert "SECRETKEY123" not in out, out
    assert out.count("api_key=***") >= 3, out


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
