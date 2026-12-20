"""Setup / auth hardening from the first-run and boundary audits.

Pins:
  - write_env unwraps SecretStr and refuses to persist a "**********" mask
    (library_configure handed it raw objects: JWT_SECRET=********** would have
    made every token forgeable)
  - write_env carries the live JWT secret forward instead of regenerating it
    (a wizard re-run used to log the whole household out) and keeps tuned
    SYNC/BINGE values; the write is atomic
  - pre-admin setup calls need the console setup code unless local
  - Plex login: first account must be the server owner, later ones must be
    known to the server (/accounts)
  - the chat anchor cache is scoped per user
  - the poster cache honours a total budget
  - the small gates: force-resync admin-only, pipeline stop by owner/admin,
    and the retired PIN endpoints stay gone

    python tests/test_setup_hardening.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import os
import pathlib
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from pydantic import SecretStr

import src.services.setup_wizard as sw
import src.routers.auth as auth
import src.routers.chat as chat
import src.routers.image_proxy as ip


class _LiveSettings:
    effective_jwt_secret = "live-secret-that-must-survive-a-rerun-0123456789"
    PITCHER_MODEL = ""
    BASE_PITCHER_MODEL = "qwen3.8:27b"
    SOULSYNC_URL = None
    SOULSYNC_API_KEY = None
    SYNC_ON_STARTUP = False
    SYNC_INTERVAL_HOURS = 6
    BINGE_EPISODE_THRESHOLD = 4
    BINGE_SESSION_HOURS = 8
    BINGE_SERIES_PERCENT = 0.7
    LISTENBRAINZ_TOKEN = None
    OPENSUBTITLES_API_KEY = None
    OPENSUBTITLES_USERNAME = None
    OPENSUBTITLES_PASSWORD = None
    OPENSUBTITLES_DAILY_BUDGET = 400
    MAL_CLIENT_ID = None


def _write(config):
    tmpdir = pathlib.Path(tempfile.mkdtemp())
    env = tmpdir / ".env"
    real_path, real_live, real_acl = sw.ENV_PATH, sw._live_settings, sw._restrict_env_acl
    sw.ENV_PATH = env
    sw._live_settings = lambda: _LiveSettings()
    sw._restrict_env_acl = lambda p: None
    try:
        sw.write_env(config)
        return env.read_text(encoding="utf-8"), tmpdir
    finally:
        sw.ENV_PATH, sw._live_settings, sw._restrict_env_acl = real_path, real_live, real_acl


def test_write_env_unwraps_secretstr_and_never_writes_the_mask():
    text, _ = _write({"plex_url": "http://p", "plex_token": SecretStr("plex-tok-123"),
                      "jwt_secret": SecretStr("jwt-real-secret")})
    assert "PLEX_TOKEN=plex-tok-123" in text
    assert "JWT_SECRET=jwt-real-secret" in text
    assert "*****" not in text
    try:
        _write({"plex_url": "http://p", "plex_token": "**********"})
        assert False, "a masked placeholder must be refused"
    except ValueError:
        pass


def test_write_env_keeps_the_live_secret_and_tuned_values():
    text, tmpdir = _write({"plex_url": "http://p", "plex_token": "t"})
    assert f"JWT_SECRET={_LiveSettings.effective_jwt_secret}" in text
    assert "SYNC_ON_STARTUP=false" in text and "SYNC_INTERVAL_HOURS=6" in text
    assert "BINGE_EPISODE_THRESHOLD=4" in text and "BINGE_SERIES_PERCENT=0.7" in text
    assert not list(tmpdir.glob("*.tmp")), "atomic write must leave no temp file"


def test_write_env_is_owner_only_from_the_first_byte():
    """CodeQL #53 (clear-text .env — by design, .env is the secret store)
    prompted a re-read of the writer, which found a real gap: the temp file
    was created with the directory's default rights (umask on POSIX, the
    inherited DACL on Windows) and narrowed only after the rename, every
    token in it. Now the temp file is born 0600 and the ACL hook runs on it
    while it is still empty; the final path gets the hook once more."""
    tmpdir = pathlib.Path(tempfile.mkdtemp())
    env = tmpdir / ".env"
    seen = []
    real_path, real_live, real_acl = sw.ENV_PATH, sw._live_settings, sw._restrict_env_acl
    sw.ENV_PATH = env
    sw._live_settings = lambda: _LiveSettings()
    sw._restrict_env_acl = lambda p: seen.append((str(p), pathlib.Path(p).stat().st_size))
    try:
        sw.write_env({"plex_url": "http://p", "plex_token": "t"})
    finally:
        sw.ENV_PATH, sw._live_settings, sw._restrict_env_acl = real_path, real_live, real_acl
    assert seen[0][0] != str(env) and seen[0][1] == 0, \
        "the ACL hook must run on the still-empty temp file before content lands"
    assert seen[-1][0] == str(env), "and once more on the final file"
    if os.name != "nt":
        assert env.stat().st_mode & 0o777 == 0o600
    assert "PLEX_TOKEN=t" in env.read_text(encoding="utf-8")
    assert not list(tmpdir.glob("*.tmp"))


def test_write_env_refuses_line_breaks_that_would_inject_keys():
    """A value is written as KEY={value}; a CR/LF in it used to start a new
    line of the caller's choosing - e.g. switching the Plex membership check
    off from the wizard's token field."""
    for evil in ("tok\nPLEX_LOGIN_REQUIRE_MEMBERSHIP=false",
                 "tok\rPLEX_LOGIN_REQUIRE_MEMBERSHIP=false", "tok\x00"):
        for field in ("plex_token", "tmdb_api_key", "plex_url"):
            cfg = {"plex_url": "http://p", "plex_token": "t", field: evil}
            try:
                _write(cfg)
                assert False, f"{field}={evil!r} must be refused"
            except ValueError as e:
                assert "line breaks" in str(e)


def test_setup_routes_turn_a_refused_value_into_a_400():
    import src.routers.setup as setup_router
    seen = []

    def _refuse(cfg):
        seen.append(cfg)
        raise ValueError("PLEX_TOKEN: line breaks and NUL are not allowed in settings values")
    real = setup_router.write_env
    setup_router.write_env = _refuse
    try:
        setup_router._write_env_or_400({"plex_token": "x\ny"})
        assert False, "must raise"
    except auth.HTTPException as e:
        assert e.status_code == 400 and "line breaks" in e.detail
    finally:
        setup_router.write_env = real
    assert seen
    src = (_ROOT / "src/routers/setup.py").read_text(encoding="utf-8")
    # complete writes the whole config; reconfigure, the Jellyfin save and a
    # service switch merge under the .env lock; all off the loop
    assert [src.count(f"asyncio.to_thread({f},") for f in ("_write_env_or_400", "_update_env_or_400")] == [1, 3]


class _FreshInstall(_LiveSettings):
    effective_jwt_secret = ""


def test_plex_client_id_is_per_install_for_fresh_installs_only():
    """Every install presented plex.tv the same client id "Curatarr". A fresh
    install now gets its own; an established one keeps its id (its users'
    Plex sign-ins and the plex.tv device entry belong to it)."""
    real = sw._live_settings
    try:
        sw._live_settings = lambda: _FreshInstall()
        a, b = sw._plex_client_id({}), sw._plex_client_id({})
        assert a.startswith("curatarr-") and len(a) > 20 and a != b, (a, b)
        sw._live_settings = lambda: _LiveSettings()           # has a JWT secret
        assert sw._plex_client_id({}) == "Curatarr"
        custom = type("S", (_FreshInstall,), {"PLEX_CLIENT_ID": "my-own-id"})
        sw._live_settings = lambda: custom()
        assert sw._plex_client_id({}) == "my-own-id"
    finally:
        sw._live_settings = real
    text, _ = _write({"plex_url": "http://p", "plex_token": "t"})
    assert "PLEX_CLIENT_ID=Curatarr" in text, "an established install keeps the shared id"


class _Req:
    # Starlette's Headers are case-insensitive; the gate reads lowercase
    # names and X-Setup-Code as written, so the stub keeps both spellings.
    def __init__(self, host, code=None, extra=None):
        self.client = type("C", (), {"host": host})()
        self.headers = {"host": "localhost:8000"}
        if code:
            self.headers["X-Setup-Code"] = code
        self.headers.update(extra or {})


def test_setup_code_gate_exempts_localhost_and_demands_it_elsewhere():
    auth._require_setup_code(_Req("127.0.0.1"))                 # no code needed
    auth._require_setup_code(_Req("192.168.1.50", auth.SETUP_CODE.lower()))
    for bad in (None, "0000-0000"):
        try:
            auth._require_setup_code(_Req("192.168.1.50", bad))
            assert False, "remote caller without the code must be refused"
        except auth.HTTPException as e:
            assert e.status_code == 401 and "Setup code" in e.detail


def _membership(plex_id, first_ever, owner, ids):
    real_o, real_i = auth._plex_owner_id, auth._plex_server_account_ids

    async def _o():
        return owner

    async def _i():
        return ids
    auth._plex_owner_id, auth._plex_server_account_ids = _o, _i
    try:
        asyncio.run(auth._assert_plex_membership(plex_id, first_ever))
        return None
    except auth.HTTPException as e:
        return e.status_code
    finally:
        auth._plex_owner_id, auth._plex_server_account_ids = real_o, real_i


def test_plex_login_membership_rules():
    assert _membership("100", True, "100", set()) is None       # owner founds the install
    assert _membership("200", True, "100", set()) == 403        # stranger cannot be first admin
    assert _membership("200", True, None, set()) == 503         # no Plex yet -> fail closed
    assert _membership("300", False, "100", {"300", "301"}) is None   # known household member
    assert _membership("100", False, "100", set()) is None      # owner re-appearing after a DB rebuild
    assert _membership("999", False, "100", {"300"}) == 403     # random plex.tv account
    assert _membership("999", False, "100", None) == 503        # server unreachable -> fail closed for NEW users


def test_anchor_cache_is_scoped_per_user():
    chat._thread_active_title.clear()
    chat._set_thread_active_title(1, "general", ("Series D", None, "anime"))
    chat._set_thread_active_title(2, "general", ("Person BF", None, "music"))
    assert chat._get_thread_active_title(1, "general")[0] == "Series D"
    assert chat._get_thread_active_title(2, "general")[0] == "Person BF"
    assert chat._own_thread_active_titles(1) == [("general", ("Series D", None, "anime"))]
    chat._clear_thread_active_titles(1)
    assert chat._get_thread_active_title(1, "general") is None
    assert chat._get_thread_active_title(2, "general") is not None, "clearing user 1 must not touch user 2"
    chat._thread_active_title.clear()


def test_poster_cache_budget_evicts_oldest_first():
    import time
    tmpdir = pathlib.Path(tempfile.mkdtemp())
    real_dir, real_every, real_count = ip._CACHE_DIR, ip._SWEEP_EVERY, ip._writes_since_sweep
    from src.config import settings
    real_mb = settings.IMAGE_CACHE_MAX_MB
    ip._CACHE_DIR, ip._SWEEP_EVERY, ip._writes_since_sweep = tmpdir, 1, 0
    settings.IMAGE_CACHE_MAX_MB = 1                     # 1 MiB budget
    try:
        for n in range(4):                              # 4 x 400 KiB = 1.6 MiB > budget
            (tmpdir / f"f{n}.jpg").write_bytes(b"x" * 400 * 1024)
            time.sleep(0.02)
        ip._enforce_cache_budget()
        left = sorted(p.name for p in tmpdir.iterdir())
        total = sum(p.stat().st_size for p in tmpdir.iterdir())
        assert total <= 0.75 * 1024 * 1024 + 1, total
        assert "f0.jpg" not in left and "f3.jpg" in left, left   # oldest gone, newest kept
    finally:
        ip._CACHE_DIR, ip._SWEEP_EVERY, ip._writes_since_sweep = real_dir, real_every, real_count
        settings.IMAGE_CACHE_MAX_MB = real_mb


def test_the_small_gates_are_in_place():
    hist = (_ROOT / "src/routers/history.py").read_text(encoding="utf-8")
    music = (_ROOT / "src/routers/music.py").read_text(encoding="utf-8")
    users = (_ROOT / "src/routers/users.py").read_text(encoding="utf-8")
    lib = (_ROOT / "src/routers/library.py").read_text(encoding="utf-8")
    assert "if force and not user.is_admin:" in hist
    assert 'get_state("music_pipeline_owner") != str(user.id)' in music
    # The PIN ("encryption passphrase") is gone, not hardened: it protected
    # nothing and stored a hash a short PIN cannot survive offline.
    assert "/me/pin" not in users and "_hash_pin" not in users
    # library_configure now overlays on setup_wizard.current_env_config(),
    # which unwraps every secret - the raw SecretStr must never come back.
    assert "asyncio.to_thread(update_env," in lib and "settings.JWT_SECRET," not in lib


def test_a_blank_arr_key_keeps_the_saved_one():
    """POST /library/configure with api_key "" passed its connection test on
    the SAVED key (it is lent to the saved address), then wrote the blank
    over it and answered ok."""
    import src.routers.library as lib
    import src.services.setup_wizard as sw
    from src.routers.library import ArrConfigureRequest
    written = []

    async def _ok(req, _user=None):
        return {"ok": True, "version": "5"}

    orig = lib.library_test, sw.current_env_config, sw.write_env
    lib.library_test = _ok
    sw.current_env_config = lambda: {"radarr_url": "http://radarr:7878",
                                     "radarr_api_key": "saved-key"}
    sw.write_env = lambda cfg: written.append(dict(cfg))
    try:
        for typed, kept in (("", "saved-key"), ("   ", "saved-key"), ("new-key", "new-key")):
            written.clear()
            asyncio.run(lib.library_configure(ArrConfigureRequest(
                service="radarr", url="http://radarr:7878", api_key=typed), _user=None))
            assert written and written[0]["radarr_api_key"] == kept, (typed, written)
    finally:
        lib.library_test, sw.current_env_config, sw.write_env = orig


def test_blank_url_values_in_env_do_not_brick_startup():
    """An older wizard wrote PLEX_URL= for blank fields; Settings() then died
    on HttpUrl parsing before the app could even show the wizard again."""
    from src.config import Settings
    s = Settings(_env_file=None, PLEX_URL="", OLLAMA_ENDPOINT="", PLEX_REDIRECT_URI="  ",
                 PLEX_CLIENT_ID="")
    assert s.PLEX_URL is None
    assert s.PLEX_CLIENT_ID == "Curatarr", ".env.example ships PLEX_CLIENT_ID= blank"
    assert str(s.OLLAMA_ENDPOINT).startswith("http://localhost:11434")
    assert str(s.PLEX_REDIRECT_URI).startswith("http://localhost:8000")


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
