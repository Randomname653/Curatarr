"""
Curatarr - Setup Router

Handles the first-run setup wizard.

Auth model:
  - /status, /fields are public (the frontend wizard reads them before any
    user account exists).
  - /test, /complete, /build-models are gated by ``require_admin_or_first_run``:
    callable WITHOUT auth while no admin User exists (initial onboarding),
    admin-only thereafter (prevents post-setup SSRF + .env-overwrite by
    arbitrary callers).
"""

import asyncio
import logging

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from src.services.i18n import UserError, said, spec
from pydantic import BaseModel, Field, field_validator
from typing import Literal, Optional

from src.config import settings
from src.routers.auth import require_admin_or_first_run, require_admin
from src.services.http_client import tls_context
from src.services.endpoint_policy import (
    resolved_refusal, secret_for_target, validate_service_url)
from src.services.setup_wizard import (
    test_plex, test_jellyfin, test_ollama, test_arr, test_shoko, test_tmdb, test_lastfm,
    write_env, build_ollama_models, SETUP_FIELDS,
    endpoint_privacy_note,   # Pass 97
)

logger = logging.getLogger(__name__)

_URL_FIELDS = ("plex_url", "jellyfin_url", "ollama_endpoint", "radarr_url", "sonarr_url",
               "lidarr_url", "soulsync_url", "shoko_url")


async def _refuse_resolved(values: dict) -> None:
    """422 when a configured address NAME resolves to a link-local /
    metadata address. The validators judge literal addresses only; saving
    such a name would point every later background call (model pulls and
    builds, syncs) at the metadata service."""
    for field in _URL_FIELDS:
        url = (values.get(field) or "").strip()
        if url:
            why = await resolved_refusal(url)
            if why:
                logger.warning("[setup] %s refused: %s", field, why)
                raise UserError.of(422, why, "err.setup.address_refused", field=field)
router = APIRouter()


def _update_env_or_400(changes: dict) -> "tuple[dict, dict]":
    """``update_env`` with its ValueError (a value .env must not hold) as a 400."""
    from src.services.setup_wizard import update_env
    try:
        return update_env(changes)
    except ValueError as e:
        raise UserError.of(400, e, "err.env.write_failed")


def _write_env_or_400(cfg: dict) -> None:
    """write_env refuses values it must not persist (a line break that would
    inject another .env key, a masked secret placeholder) with ValueError -
    that is the caller's bad input, not a server fault."""
    try:
        write_env(cfg)
    except ValueError as e:
        raise UserError.of(400, e, "err.env.write_failed")


@router.get("/status")
def setup_status(request: Request):
    """Return whether setup is complete and what's configured. While no
    admin exists, also whether this browser needs the setup code and where
    it is: the wizard asks for it first, before a click runs into a 401."""
    from src.database.connection import get_db_session
    from src.routers.auth import setup_code_hint, setup_code_needed
    with get_db_session() as db:
        needs_code = setup_code_needed(request, db)
    return {
        "first_run": settings.FIRST_RUN,
        "setup_code_needed": needs_code,
        "setup_code_hint": setup_code_hint() if needs_code else "",
        "configured": settings.is_configured,
        "has_plex": bool(settings.effective_plex_url and settings.effective_plex_token),
        "media_server_type": settings.MEDIA_SERVER_TYPE or "plex",
        "has_jellyfin": bool(settings.JELLYFIN_URL and settings.JELLYFIN_API_KEY),
        "has_ollama": bool(settings.effective_ollama),
        "has_tmdb": bool(settings.TMDB_API_KEY),
        "has_lastfm": bool(settings.LASTFM_API_KEY),
        "has_radarr": bool(settings.RADARR_URL and settings.RADARR_API_KEY),
        "has_sonarr": bool(settings.SONARR_URL and settings.SONARR_API_KEY),
        "has_lidarr": bool(settings.LIDARR_URL and settings.LIDARR_API_KEY),
    }


@router.get("/fields")
def get_setup_fields():
    """The setup fields' schema (ids, defaults, required, secret); their
    names and help are in the dictionary (frontend/i18n)."""
    return {"fields": SETUP_FIELDS}


class TestRequest(BaseModel):
    service: str       # plex / ollama / radarr / sonarr / lidarr / shoko / tmdb / lastfm / spotify
    url: Optional[str] = None
    token: Optional[str] = None
    api_key: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None

    # Every service address a request carries passes the endpoint policy
    # (http(s), no query/fragment/credentials, no link-local or metadata
    # address) before anything connects to it or writes it to .env.
    _url = field_validator("url")(validate_service_url)


@router.post("/test")
async def test_connection(
    req: TestRequest,
    _gate=Depends(require_admin_or_first_run),
):
    """Test a service connection during setup.

    Pass 97: when the service is one of the endpoint-style ones (plex /
    ollama / *arr), check whether the URL points at a private address
    and attach a ``privacy_warning`` if not. Frontend renders this as a
    yellow banner. We never block — the user might legitimately point
    Ollama at a cloud GPU box — but we never go silent about it either.
    """
    # Post-setup panel: blank secrets mean "use what is saved" - the
    # browser never receives them, so it cannot echo them back. A saved
    # secret only ever travels to its saved address (endpoint_policy): a
    # new URL with a blank key field used to send it to any host.
    def _stored(name: str) -> str:
        return getattr(settings, name, None) or ""

    def _secret(supplied, stored_url, stored_secret):
        try:
            return secret_for_target(req.url, supplied, stored_url, stored_secret)
        except ValueError:
            raise UserError(400, "err.setup.new_address_key")
    if req.service == "jellyfin":
        stored_url = str(settings.JELLYFIN_URL) if settings.JELLYFIN_URL else ""
        stored_key = (settings.JELLYFIN_API_KEY.get_secret_value()
                      if settings.JELLYFIN_API_KEY else "")
        result = await test_jellyfin(req.url or stored_url,
                                     _secret(req.api_key or req.token, stored_url, stored_key))
    elif req.service == "plex":
        result = await test_plex(req.url or settings.effective_plex_url,
                                 _secret(req.token, settings.effective_plex_url,
                                         settings.effective_plex_token))
    elif req.service == "ollama":
        result = await test_ollama(req.url or settings.effective_ollama)
    elif req.service in ("radarr", "sonarr", "lidarr"):
        up = req.service.upper()
        result = await test_arr(req.url or _stored(f"{up}_URL"),
                                _secret(req.api_key, _stored(f"{up}_URL"),
                                        _stored(f"{up}_API_KEY")),
                                req.service)
    elif req.service == "shoko":
        result = await test_shoko(req.url or _stored("SHOKO_URL"),
                                  _secret(req.api_key, _stored("SHOKO_URL"),
                                          _stored("SHOKO_API_KEY")))
    elif req.service == "tmdb":
        result = await test_tmdb(req.api_key or _stored("TMDB_API_KEY"))
    elif req.service == "lastfm":
        result = await test_lastfm(req.api_key or _stored("LASTFM_API_KEY"))
    else:
        raise UserError(400, "err.setup.unknown_service", service=req.service)

    # Only the endpoint-style services have a URL to classify. TMDB /
    # Last.fm / Spotify go to fixed public hostnames by design — no
    # warning makes sense there.
    if req.service in ("plex", "jellyfin", "ollama", "radarr", "sonarr", "lidarr", "shoko"):
        # a blank field tests the saved address: classify that one
        saved = {"plex": settings.effective_plex_url, "ollama": settings.effective_ollama,
                 "jellyfin": str(settings.JELLYFIN_URL or "")}
        url = req.url or saved.get(req.service) or _stored(f"{req.service.upper()}_URL")
        warn = endpoint_privacy_note(url)
        if warn and isinstance(result, dict):
            result["privacy_warning"] = warn
    return result


@router.get("/gpu")
async def gpu_probe(_gate=Depends(require_admin_or_first_run)):
    """User-triggered nvidia-smi probe of the Curatarr host (wizard button)."""
    from src.services.setup_wizard import detect_gpu
    return await detect_gpu()


class RecommendRequest(BaseModel):
    ollama_endpoint: Optional[str] = None
    vram_gb: Optional[float] = None
    # The detected card's name: scales the bench's measured speed by memory
    # bandwidth for the hardware package (model_catalog.hardware_package).
    gpu_name: Optional[str] = Field(default=None, max_length=120)
    # The host's system RAM: a package that offloads most of its model needs
    # the rest there (model_catalog.hardware_package falls back when short).
    ram_gb: Optional[float] = Field(default=None, ge=0, le=4096)

    _url = field_validator("ollama_endpoint")(validate_service_url)


@router.post("/recommend")
async def recommend(req: RecommendRequest,
                    _gate=Depends(require_admin_or_first_run)):
    """VRAM-aware model recommendations from the bench-verified catalog.

    Also returns the Ollama server's installed tags so the wizard can mark
    zero-download choices and still offer everything already pulled.
    """
    from src.services.model_catalog import recommend_models
    installed: set = set()
    endpoint = req.ollama_endpoint or settings.effective_ollama
    tags = await test_ollama(endpoint)
    if tags.get("ok"):
        installed = set(tags.get("models") or [])
    result = recommend_models(req.vram_gb, installed, req.gpu_name, req.ram_gb)
    result["installed"] = sorted(installed)
    result["ollama_ok"] = bool(tags.get("ok"))
    return result


class MinibenchRequest(BaseModel):
    ollama_endpoint: Optional[str] = None
    vram_gb: Optional[float] = None
    gpu_name: Optional[str] = Field(default=None, max_length=120)

    _url = field_validator("ollama_endpoint")(validate_service_url)


@router.post("/minibench")
async def minibench(req: MinibenchRequest,
                    _gate=Depends(require_admin_or_first_run)):
    """About a minute of production calls on this machine (warm-up, two
    deletion verdicts, one card note) for a fictional owner: does the baked
    curator run as the bench measured? When the hardware matrix has a package
    for this card and it names the same base model, the bench runs with the
    package's context and GPU split and returns its numbers to compare."""
    from src.services.model_catalog import hardware_package
    from src.services.setup_minibench import run_minibench
    endpoint = req.ollama_endpoint or settings.effective_ollama
    await _refuse_resolved({"ollama_endpoint": endpoint})
    pkg = hardware_package(req.vram_gb, req.gpu_name) if req.vram_gb else None
    rec = (pkg or {}).get("recommended") or {}
    same = rec.get("model") == settings.BASE_CURATOR_MODEL
    # Through the curator gate, at a watching user's priority: it waits for
    # a running curator call and pauses background ones, instead of racing
    # the enrichment for the card and measuring that (a check
    # started beside the first enrichment ran into its timeout).
    from src.services.llm_priority import INTERACTIVE, curator_priority
    from src.services.setup_minibench import FIXTURES
    from src.services.task_monitor import task_monitor
    # A card in Activity, as every wait: the page's panel follows it (its
    # own id prefix), with each call as a named step and Cancel.
    card = task_monitor.create(name=spec("task.speed.name"), category="models",
                               total=len(FIXTURES) + 2, task_id=task_monitor._next_id("speed-check"))
    task_monitor.start(card)
    task_monitor.log(card, spec("task.speed.waiting"))
    try:
        async with curator_priority("speed check", priority=INTERACTIVE, url=endpoint):
            result = await run_minibench(endpoint, settings.CURATOR_MODEL, card=card,
                                         num_ctx=rec.get("num_ctx") if same else None,
                                         num_gpu=rec.get("num_gpu") if same else None,
                                         expected_gen_tok_s=((pkg.get("estimate") or {}).get("gen_tok_s")
                                                             or (rec.get("expected") or {}).get("gen_tok_s"))
                                         if same else None)
    except Exception as e:
        if card.live:
            task_monitor.error(card, spec("task.speed.failed", error=f"{type(e).__name__}: {e}"))
        raise
    if card.live:
        if result.get("ok"):
            task_monitor.done(card, spec("task.speed.done"))
        else:
            task_monitor.error(card, result.get("error_i18n") or spec("task.speed.failed", error=""))
    if same:
        result["package"] = {"tier_gb": pkg.get("tier_gb"), "model": rec.get("model"),
                             "expected": rec.get("expected"), "estimate": pkg.get("estimate"),
                             "server": {k: v for k, v in (rec.get("server") or {}).items()
                                        if k in ("OLLAMA_KV_CACHE_TYPE", "OLLAMA_FLASH_ATTENTION")}}
    return result


def _check_profile(v):
    """LLM_PROFILE: "large" (the full constitution) or "small" (the checklist)."""
    if v is None:
        return v
    v = str(v).strip().lower()
    if v not in ("large", "small"):
        raise ValueError("llm_profile must be large or small")
    return v


def _check_num_ctx(v):
    """CURATOR_NUM_CTX: 0 (the profile's window) or 4096-131072 tokens."""
    if v is not None and v != 0 and not 4096 <= v <= 131072:
        raise ValueError("curator_num_ctx must be 0 (the profile's window) or 4096-131072")
    return v


def _check_num_gpu(v, info):
    """*_NUM_GPU: -1 (Ollama splits the layers) or 0-999."""
    if v is not None and not -1 <= v <= 999:
        field = getattr(info, "field_name", None) or "num_gpu"
        raise ValueError(f"{field} must be -1 (Ollama decides) or 0-999")
    return v


class SetupCompleteRequest(BaseModel):
    # One media server per install: Plex (the default) or Jellyfin. The
    # chosen one's address and key are required; the other's may stay blank.
    media_server_type: str = "plex"
    plex_url: str = ""
    plex_token: str = ""
    jellyfin_url: str = ""
    jellyfin_api_key: str = ""
    # A finished Jellyfin connect (POST /jellyfin/connect...): the address
    # and the key Curatarr made stay on the server under this ticket.
    jellyfin_ticket: str = Field(default="", max_length=128)
    # A finished plex.tv sign-in (POST /plex/connect...): the owner's token
    # and their servers stay on the server under this ticket; the wizard
    # names the server picked. /complete then signs the owner in as well.
    plex_ticket: str = Field(default="", max_length=128)
    plex_server_id: str = Field(default="", max_length=128)
    # The programs that were open while the owner set up (the AI step asks
    # to close games first): remembered as no game / game, so the bell
    # does not ask about each of them on the first page.
    not_games: list[str] = Field(default_factory=list, max_length=200)
    games: list[str] = Field(default_factory=list, max_length=200)
    # The tone the owner picked after the model (services/curator_voice):
    # held until the owner's account exists, "" = the admin default.
    curator_voice: str = Field(default="", max_length=16)
    ollama_endpoint: str = "http://localhost:11434"
    base_curator_model: str = "gemma4:31b"
    base_summarizer_model: str = "gemma4:12b"
    # The recommended embedder (model_catalog.EMBEDDING_MODELS). A new
    # install starts on it; an install with a library keeps its model and
    # gets the switch offered in the bell (services/embedding_switch).
    embedding_model: str = "embeddinggemma"
    tmdb_api_key: str = ""
    # omdb was in SETUP_FIELDS and in the .env template from the start, but
    # never in this request model — pydantic silently dropped the value, so
    # the wizard could not actually save an OMDb key. The schema lives in
    # three places (SETUP_FIELDS, this model, the frontend forms); a test
    # now asserts the three agree.
    omdb_api_key: str = ""
    lastfm_api_key: str = ""
    radarr_url: str = ""
    radarr_api_key: str = ""
    sonarr_url: str = ""
    sonarr_api_key: str = ""
    lidarr_url: str = ""
    lidarr_api_key: str = ""
    soulsync_url: str = ""
    soulsync_api_key: str = ""
    shoko_url: str = ""
    shoko_api_key: str = ""
    listenbrainz_token: str = ""
    # Two-bake split: a dedicated deletion-judge bake (benchmarked better
    # at pitches than the chat curator). Off unless the wizard turns it on.
    enable_pitcher: bool = False
    base_pitcher_model: str = "gemma4:12b"
    # Sharing the card with another program (src/services/llm_lane.py).
    gpu_pressure_gate: bool = True
    llm_cpu_lane: bool = True
    llm_cpu_threads: int = 6
    # The Wrap-Up story's outside sources (services/wrapup_openings).
    wrapup_openings: bool = False
    wrapup_characters: bool = True
    lighten_api_load: bool = False
    # Outside services switched off in the wizard's list (services/external_services).
    disabled_services: str = "lastfm"
    fanart_api_key: str = ""
    llm_cpu_min_free_mb: int = 12000
    # The bench's package for this card (None: the defaults, large / 16k / all
    # layers on the card).
    llm_profile: Optional[str] = None
    curator_num_ctx: Optional[int] = None
    curator_num_gpu: Optional[int] = None
    # -1 when the picked summariser only runs with RAM offload on this card.
    summarizer_num_gpu: Optional[int] = None

    _urls = field_validator("plex_url", "jellyfin_url", "ollama_endpoint", "radarr_url", "sonarr_url",
                           "lidarr_url", "soulsync_url", "shoko_url")(validate_service_url)
    _profile = field_validator("llm_profile")(_check_profile)
    _ctx = field_validator("curator_num_ctx")(_check_num_ctx)
    _gpu = field_validator("curator_num_gpu", "summarizer_num_gpu")(_check_num_gpu)

    @field_validator("media_server_type")
    @classmethod
    def _known_server(cls, v):
        v = (v or "plex").strip().lower()
        if v not in ("plex", "jellyfin"):
            raise ValueError("media_server_type must be plex or jellyfin")
        return v


class ReconfigureRequest(BaseModel):
    """Partial post-setup change: every field optional, None = unchanged,
    "" = clear. Same keys the wizard writes, so one write_env serves both."""
    plex_url: Optional[str] = None
    plex_token: Optional[str] = None
    jellyfin_url: Optional[str] = None
    jellyfin_api_key: Optional[str] = None
    ollama_endpoint: Optional[str] = None
    base_curator_model: Optional[str] = None
    base_summarizer_model: Optional[str] = None
    embedding_model: Optional[str] = None
    enable_pitcher: Optional[bool] = None
    base_pitcher_model: Optional[str] = None
    tmdb_api_key: Optional[str] = None
    omdb_api_key: Optional[str] = None
    mal_client_id: Optional[str] = None
    lastfm_api_key: Optional[str] = None
    soulsync_url: Optional[str] = None
    soulsync_api_key: Optional[str] = None
    shoko_url: Optional[str] = None
    shoko_api_key: Optional[str] = None
    listenbrainz_token: Optional[str] = None
    opensubtitles_username: Optional[str] = None
    opensubtitles_password: Optional[str] = None
    opensubtitles_daily_budget: Optional[int] = None
    radarr_url: Optional[str] = None
    radarr_api_key: Optional[str] = None
    sonarr_url: Optional[str] = None
    sonarr_api_key: Optional[str] = None
    lidarr_url: Optional[str] = None
    lidarr_api_key: Optional[str] = None
    gpu_pressure_gate: Optional[bool] = None
    llm_cpu_lane: Optional[bool] = None
    llm_cpu_threads: Optional[int] = None
    wrapup_openings: Optional[bool] = None
    wrapup_characters: Optional[bool] = None
    lighten_api_load: Optional[bool] = None
    disabled_services: Optional[str] = None
    fanart_api_key: Optional[str] = None
    llm_cpu_min_free_mb: Optional[int] = None
    llm_profile: Optional[str] = None
    curator_num_ctx: Optional[int] = None
    curator_num_gpu: Optional[int] = None
    summarizer_num_gpu: Optional[int] = None
    # The node's own package (Settings > Ollama & models, the node's part).
    pc_base_curator_model: Optional[str] = None
    pc_base_summarizer_model: Optional[str] = None
    pc_base_pitcher_model: Optional[str] = None
    pc_llm_profile: Optional[str] = None
    pc_curator_num_ctx: Optional[int] = None
    pc_curator_num_gpu: Optional[int] = None
    pc_summarizer_num_gpu: Optional[int] = None

    _urls = field_validator("plex_url", "jellyfin_url", "ollama_endpoint", "radarr_url", "sonarr_url",
                           "lidarr_url", "soulsync_url", "shoko_url")(validate_service_url)
    _profile = field_validator("llm_profile", "pc_llm_profile")(_check_profile)
    _ctx = field_validator("curator_num_ctx", "pc_curator_num_ctx")(_check_num_ctx)
    _gpu = field_validator("curator_num_gpu", "pc_curator_num_gpu",
                           "summarizer_num_gpu", "pc_summarizer_num_gpu")(_check_num_gpu)


@router.post("/complete")
async def complete_setup(
    req: SetupCompleteRequest,
    background_tasks: BackgroundTasks,
    _gate=Depends(require_admin_or_first_run),
):
    """
    Finalize setup: write .env, reload the settings in this process and
    kick off model building. No restart: the wizard used to reload the page
    into a server still on FIRST_RUN=true, so a new user landed in the
    wizard again until they restarted by hand.
    """
    # Blank Plex fields used to flip FIRST_RUN=false anyway, leaving an
    # install the UI could never route back into the wizard.
    ticket = req.jellyfin_ticket
    if req.media_server_type == "jellyfin" and ticket:
        from src.services.media_server.jellyfin_connect import held
        got = held(ticket)
        if got is None:
            raise UserError(422, "err.setup.jf_expired")
        req.jellyfin_url, req.jellyfin_api_key = got
    plex_login = None   # (owner's plex.tv token, client id) to sign in with
    if req.media_server_type == "plex" and req.plex_ticket:
        from src.services.media_server.plex_connect import held as plex_held
        got = plex_held(req.plex_ticket)
        if got is None:
            raise UserError(422, "err.setup.plextv_expired")
        user_token, client_id, servers = got
        server = next((s for s in servers if s.server_id == req.plex_server_id), None)
        if server is None:
            raise UserError(422, "err.setup.pick_server")
        url = (req.plex_url or "").strip() or server.url
        if not url:
            raise UserError(422, "err.setup.server_unreachable", server=server.name)
        req.plex_url, req.plex_token = url, server.access_token
        plex_login = (user_token, client_id)
    if req.media_server_type == "jellyfin":
        if not req.jellyfin_url.strip() or not req.jellyfin_api_key.strip():
            raise UserError(422, "err.setup.jf_required")
    elif not req.plex_url.strip() or not req.plex_token.strip():
        raise UserError(422, "err.setup.plex_required")
    # Write .env - enable_pitcher becomes the baked name the runtime keys on
    cfg = req.dict()
    for k in ("jellyfin_ticket", "plex_ticket", "plex_server_id", "not_games", "games",
              "curator_voice"):
        cfg.pop(k, None)
    if plex_login:
        # The owner's token was issued to the id the sign-in used.
        cfg["plex_client_id"] = plex_login[1]
    # Blank = plex in .env, the same as every install before Jellyfin support.
    cfg["media_server_type"] = "" if req.media_server_type == "plex" else req.media_server_type
    await _refuse_resolved(cfg)
    cfg["pitcher_model"] = "curatarr-pitcher" if req.enable_pitcher else ""
    # On a worker: write_env does file I/O and, on Windows, two icacls
    # subprocesses (up to 10 s each). The 400 mapping travels with it.
    await asyncio.to_thread(_write_env_or_400, cfg)
    _reload_after_setup()
    if req.not_games or req.games:
        await asyncio.to_thread(_remember_programs, req.not_games, req.games)
    if req.curator_voice:
        from src.services.curator_voice import remember_owner_voice
        await asyncio.to_thread(remember_owner_voice, req.curator_voice)
    if ticket:
        from src.services.media_server.jellyfin_connect import release
        release(ticket)

    # A library without vectors yet starts on the chosen embedding model
    # (before the build below pulls the profile's model).
    from src.services.embedding_switch import start_profile_for_new_install
    await asyncio.to_thread(start_profile_for_new_install, req.embedding_model)

    # Build Ollama models in background (takes a moment). The pitcher bake
    # used to be unreachable from here - only the post-setup rebuild built it.
    from src.services.llm_utils import _PROFILE_NUM_CTX
    window = req.curator_num_ctx or _PROFILE_NUM_CTX.get(req.llm_profile or "large", 16384)
    background_tasks.add_task(
        build_ollama_models,
        req.ollama_endpoint,
        req.base_curator_model,
        req.base_summarizer_model,
        req.base_pitcher_model if req.enable_pitcher else None,
        num_ctx=max(4096, window),
    )

    out = {
        "status": "ok",
        **said("message", "msg.setup.saved"),
        "restart_required": False,
    }
    if plex_login:
        # The same plex.tv sign-in makes the owner's account: no second
        # "Sign in with Plex" after the wizard.
        from src.routers.auth import login_with_plex_token
        from src.services.media_server.plex_connect import release as plex_release
        try:
            out["login"] = await login_with_plex_token(plex_login[0], plex_login[1],
                                                       background_tasks)
        except HTTPException as e:
            logger.warning("[setup] sign-in after setup refused: %s", e.detail)
            out["login_error"] = e.detail
        plex_release(req.plex_ticket)
    return out


def _remember_programs(not_games: list, games: list) -> None:
    """The setup's snapshot of open programs, as answers to "is this a
    game?" - what the bell would otherwise ask one toast at a time."""
    from datetime import datetime
    from src.database.connection import get_db_session
    from src.database.models import GameProcess
    from src.services.process_monitor import invalidate_process_cache
    pairs = [(n, False) for n in not_games] + [(n, True) for n in games]
    with get_db_session() as db:
        for name, is_game in pairs:
            key = (name or "").strip().lower()[:200]
            if not key.endswith(".exe"):
                continue
            row = db.get(GameProcess, key)
            if row:
                row.is_game, row.added_at = is_game, datetime.utcnow()
            else:
                db.add(GameProcess(process_name=key, is_game=is_game))
        db.commit()
    invalidate_process_cache()
    logger.info("[setup] %d program(s) remembered as no game, %d as game",
                len(not_games), len(games))


def _reload_after_setup() -> None:
    """The settings the wizard just wrote, live in this process: the
    settings object itself, and the curator window llm_utils resolved
    from the defaults at import (the wizard may have set a smaller card's)."""
    from src.services.setup_wizard import reload_settings
    reload_settings()
    from src.services import llm_utils
    llm_utils.CURATOR_NUM_CTX = llm_utils._resolve_num_ctx()


@router.post("/build-models")
async def build_models_endpoint(
    background_tasks: BackgroundTasks,
    host: str = "main",
    _gate=Depends(require_admin_or_first_run),
):
    """Build curatarr-curator and curatarr-summarizer Ollama models
    (plus curatarr-pitcher when the two-bake split is enabled) on THIS
    install's Ollama - the plan build_models.py --host main follows: on a
    split install no pitcher here (it lives on the gaming PC), and the
    host's own curator window. ``host=pc``: the node's Ollama, with its
    own bases and window (build_models.py --host pc), while it is free."""
    from src.services.model_check import host_plan
    if host not in ("main", "pc"):
        raise UserError(422, "err.setup.bad_host")
    if host == "pc":
        # A rebuild is maintenance: a node whose bakes drift gets no work
        # (pc_usable), but it must be reachable to be fixed.
        from src.services.ollama_hosts import pc_host, pc_reachable
        if pc_host() is None:
            raise UserError(409, "err.hosts.no_node")
        if not pc_reachable():
            raise UserError(409, "err.setup.node_busy")
    plan = await asyncio.to_thread(host_plan, host)
    results = await build_ollama_models(
        plan["url"], plan["curator"], plan["summarizer"],
        base_pitcher=plan["pitcher"], num_ctx=plan["num_ctx"],
        with_embedding=bool(plan["embedding"]), embed_model=plan["embedding"])
    # Read the bakes back now: the bell's drift item and the node's gate
    # (services/node_match) follow the rebuild at once, not ten minutes on.
    from src.services import node_match
    node_match.forget(host)
    await asyncio.to_thread(node_match.check_drift, host)
    return {
        "curator": results.get("curator", False),
        "summarizer": results.get("summarizer", False),
        "pitcher": results.get("pitcher"),
    }


class PitcherSwitchRequest(BaseModel):
    action: Literal["switch", "keep", "ack"]


@router.post("/pitcher-switch")
async def pitcher_switch_endpoint(req: PitcherSwitchRequest, _admin=Depends(require_admin)):
    """The bell's answer to "a better deletion model is available"
    (services/pitcher_switch): ``switch`` rebuilds only the pitcher bake from
    the recommended base, in the background, and writes .env once it stands;
    ``keep`` remembers the decision; ``ack`` is OK on the "changed" notice."""
    from src.services import pitcher_switch as ps
    if req.action == "keep":
        return {"ok": True, "kept": await asyncio.to_thread(ps.keep)}
    if req.action == "ack":
        await asyncio.to_thread(ps.ack)
        return {"ok": True}
    try:
        todo = await asyncio.to_thread(ps.start)
    except ValueError as e:
        raise UserError.of(404, e, "err.switch.refused")
    except RuntimeError as e:
        raise UserError.of(409, e, "err.switch.refused")
    task = asyncio.create_task(ps.switch(todo))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return {"ok": True, "started": [t["host"] for t in todo]}


class EmbeddingSwitchRequest(BaseModel):
    action: Literal["switch", "switch_gpu", "keep", "ack", "undo", "cleanup", "keep_old"]


@router.post("/embedding-switch")
async def embedding_switch_endpoint(req: EmbeddingSwitchRequest, _admin=Depends(require_admin)):
    """The bell's answers around "a better search model is available"
    (services/embedding_switch): ``switch`` re-embeds the library on the
    recommended model in the background and flips at the end (``switch_gpu``:
    on the graphics card while it is free, else the CPU); ``keep``
    remembers the decision; ``ack`` is OK on "Search model changed";
    ``undo`` rolls back; ``cleanup`` removes the old index, ``keep_old``
    asks again in a week."""
    from src.services import embedding_switch as es
    if req.action == "keep":
        return {"ok": True, "kept": await asyncio.to_thread(es.keep)}
    if req.action == "ack":
        await asyncio.to_thread(es.ack)
        return {"ok": True}
    if req.action == "keep_old":
        await asyncio.to_thread(es.keep_old)
        return {"ok": True}
    if req.action == "cleanup":
        return {"ok": True, **await asyncio.to_thread(es.cleanup)}
    if req.action == "undo":
        out = await es.undo()
        if not out.get("ok"):
            raise _undo_refusal(out.get("reason"))
        return out
    try:
        c = await asyncio.to_thread(es.start, req.action == "switch_gpu")
    except ValueError as e:
        raise UserError.of(404, e, "err.switch.refused")
    except RuntimeError as e:
        raise UserError.of(409, e, "err.switch.refused")
    task = asyncio.create_task(es.switch(c, gpu=req.action == "switch_gpu"))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return {"ok": True, "model": c["desired"], "minutes": c["minutes"]}


# Strong references: a bare create_task can be collected mid-run.
_bg_tasks: set = set()

# The search model's rollback says why it could not by code
# (embedding_migration.rollback_embedding_migration).
_UNDO_KEYS = {"no_previous_profile_recorded": "err.switch.undo_no_previous",
              "already_on_previous_profile": "err.switch.undo_already"}


def _undo_refusal(reason) -> UserError:
    if reason in _UNDO_KEYS:
        return UserError(409, _UNDO_KEYS[reason])
    return UserError(409, "err.switch.undo_failed", error=reason or "nothing to undo")


class SummariserSwitchRequest(BaseModel):
    action: Literal["measure", "later", "keep", "ack", "switch_now", "switch_later"]


@router.post("/summariser-switch")
async def summariser_switch_endpoint(req: SummariserSwitchRequest, admin=Depends(require_admin)):
    """The bell's answers around "recommended summariser changed"
    (services/summariser_switch): ``measure`` (after the owner agreed in the
    dialog) times a few discarded re-summaries on the new model; ``later``
    asks again in a week; ``keep`` stays quiet until the recommendation
    changes; ``switch_now`` / ``switch_later`` build it through the model
    step and re-summarise now or leave that to the Knowledge page; ``ack``
    is OK on "Summariser changed"."""
    from src.services import summariser_switch as ss
    if req.action == "keep":
        return {"ok": True, "kept": await asyncio.to_thread(ss.keep)}
    if req.action == "later":
        await asyncio.to_thread(ss.later)
        return {"ok": True}
    if req.action == "ack":
        await asyncio.to_thread(ss.ack)
        return {"ok": True}
    kind = "measure" if req.action == "measure" else "switch"
    try:
        a = await asyncio.to_thread(ss.prepare, kind)
        # Check-and-set under a lock, then the task at once: no await in
        # between, so no request can pass the check while another starts.
        ss.claim(kind)
    except ValueError as e:
        raise UserError.of(404, e, "err.switch.refused")
    except ss.Busy as e:
        raise UserError.of(409, e, "err.switch.refused")
    try:
        coro = (ss.measure(a) if kind == "measure"
                else ss.switch(a, req.action == "switch_now", admin.id))
        task = asyncio.create_task(coro)
    except Exception:
        ss.release()
        raise
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return {"ok": True, "started": kind,
            "models": {c["host"]: c["desired"] for c in a["changes"]}}


# ── post-setup: see and change what the wizard configured ───────────────────

@router.get("/hosts-advice")
async def hosts_advice(server_vram_gb: Optional[float] = None,
                       node_vram_gb: Optional[float] = None,
                       _admin=Depends(require_admin)):
    """Per Ollama host: its card (detected, or the size passed in), the
    values set now and the bench's advice for that card - what Settings >
    Ollama & models compares and offers (services/host_advice)."""
    from src.services.host_advice import host_advice
    for v in (server_vram_gb, node_vram_gb):
        if v is not None and not 1 <= v <= 512:
            raise UserError(422, "err.setup.bad_vram")
    return await host_advice(server_vram_gb, node_vram_gb)


# A change to any of these needs a rebuild (the curator bake carries its
# window) and a restart (the window is resolved once at import).
_MODEL_KEYS = ("base_curator_model", "base_summarizer_model", "embedding_model",
               "pitcher_model", "base_pitcher_model",
               "llm_profile", "curator_num_ctx", "curator_num_gpu", "summarizer_num_gpu",
               "pc_base_curator_model", "pc_base_summarizer_model", "pc_base_pitcher_model",
               "pc_llm_profile", "pc_curator_num_ctx", "pc_curator_num_gpu",
               "pc_summarizer_num_gpu")


@router.get("/integrations")
def integrations_status(_admin=Depends(require_admin)):
    """Every integration the wizard knows, as the live settings hold it -
    plain values for URLs/models, ``{"set": bool}`` for secrets, and the
    JWT secret not at all. This is what Settings -> Integrations renders."""
    from src.services.setup_wizard import current_env_config, mask_secrets
    return {"config": mask_secrets(current_env_config()),
            "pitcher_enabled": bool(settings.PITCHER_MODEL),
            # A second machine is set up: Settings shows its models card.
            "node": bool((getattr(settings, "OLLAMA_PC_ENDPOINT", "") or "").strip())}


@router.post("/reconfigure")
async def reconfigure(req: ReconfigureRequest, _admin=Depends(require_admin)):
    """Change any subset of integration settings after setup.

    Until this existed, Plex URL/token, the Ollama endpoint, the model
    choices and every metadata key could be set exactly once - in the wizard
    - and never again except by hand-editing .env. Merges the change on the
    live config, writes atomically, reloads the process settings. Model
    changes additionally need a rebuild (POST /build-models) and a restart;
    the response says so.
    """
    changes = req.model_dump(exclude_none=True)
    if not changes:
        raise UserError(422, "err.setup.nothing")
    if "plex_url" in changes and not changes["plex_url"].strip():
        raise UserError(422, "err.setup.plex_url_empty")
    if "plex_token" in changes and not changes["plex_token"].strip():
        raise UserError(422, "err.setup.plex_token_empty")
    if settings.MEDIA_SERVER_TYPE == "jellyfin":
        for key in ("jellyfin_url", "jellyfin_api_key"):
            if key in changes and not changes[key].strip():
                raise UserError(422, "err.setup.jf_field_empty", field=key)
    await _refuse_resolved(changes)
    before, merged = await asyncio.to_thread(_update_env_or_400, changes)   # file I/O + icacls
    if "lighten_api_load" in changes:
        # Build (or remove) the MusicBrainz dump on the next custodian tick.
        from src.database.runner import run_write
        from src.services.app_state import set_state
        await run_write(set_state, "job_last_run:mb_dump", "")
        await run_write(set_state, "job_last_run:imdb_details", "")
    if any(k.startswith("opensubtitles_") for k in changes):
        # A day's pause from refused credentials ends with new ones.
        from src.services.subtitle_signals import reset_opensubtitles
        await asyncio.to_thread(reset_opensubtitles)
    models_changed = any(before.get(k) != merged.get(k) for k in _MODEL_KEYS)
    endpoints_changed = any(before.get(k) != merged.get(k)
                            for k in ("plex_url", "jellyfin_url", "ollama_endpoint"))
    logger.info("[setup] integrations reconfigured by admin: %s",
                ", ".join(sorted(changes)))
    return {"ok": True, "changed": sorted(changes),
            "models_changed": models_changed,
            "restart_recommended": models_changed or endpoints_changed}


# ── Jellyfin: found and connected without copying a key ─────────────────────
# (src/services/media_server/jellyfin_connect.py). Same gate as /test: open
# while no admin exists, the admin's afterwards.

SETUP_POLLS_PER_IP_PER_MINUTE = 30
SETUP_PW_TRIES_PER_IP = 10
SETUP_PW_WINDOW_S = 15 * 60


def _ip(request: Request) -> str:
    return (request.client.host if request.client else "") or "?"


@router.post("/plex/connect")
async def plex_connect_start(request: Request, _gate=Depends(require_admin_or_first_run)):
    """Step 1 - a plex.tv PIN for the server's owner to approve, in a new
    tab or at plex.tv/link."""
    from src.routers.auth import _enforce_pin_create_rate_limit
    from src.services.media_server.plex_connect import (PENDING_TTL_S, bind_pending, headers,
                                                       setup_client_id)
    _enforce_pin_create_rate_limit(_ip(request))
    client_id = setup_client_id()
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.post("https://plex.tv/api/v2/pins", headers=headers(client_id),
                                  params={"strong": "true"})
    except httpx.HTTPError as e:
        logger.warning("[setup] plex.tv PIN request failed: %s", e)
        raise UserError(502, "err.setup.plextv_offline")
    if r.status_code != 201:
        logger.warning("[setup] plex.tv PIN request: HTTP %s", r.status_code)
        raise UserError(502, "err.setup.plex_refused", status=r.status_code)
    pin = r.json()
    login_id, nonce = bind_pending(pin["id"], client_id)
    # No forwardUrl: plex.tv sent the approving tab back to Curatarr, a
    # second wizard on its first step; the first tab carries on by itself.
    auth_url = f"https://app.plex.tv/auth#?clientID={client_id}&code={pin['code']}"
    return {"login_id": login_id, "nonce": nonce, "code": pin["code"], "auth_url": auth_url,
            "expires_in": PENDING_TTL_S}


@router.get("/plex/connect/{login_id}")
async def plex_connect_poll(login_id: str, request: Request,
                            _gate=Depends(require_admin_or_first_run)):
    """Step 2 - poll until the PIN is approved; then the servers the
    account owns, each with the address Curatarr reaches it at. The token
    stays here under a ticket."""
    from src.services import rate_limit
    from src.services.media_server.plex_connect import (check_pending, drop_pending, headers,
                                                       hold, public, servers_for)
    rate_limit.enforce("plex-setup-poll-ip", _ip(request), SETUP_POLLS_PER_IP_PER_MINUTE, 60)
    pending = check_pending(login_id, request.headers.get("X-Plex-Login-Nonce", ""))
    if pending is None:
        raise UserError(403, "err.setup.signin_expired")
    pin_id, client_id = pending
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.get(f"https://plex.tv/api/v2/pins/{pin_id}", headers=headers(client_id))
    except httpx.HTTPError:
        raise UserError(502, "err.setup.plextv_no_answer")
    if r.status_code != 200:
        raise UserError(502, "err.setup.plextv_no_answer")
    token = r.json().get("authToken")
    if not token:
        return {"status": "pending"}
    drop_pending(login_id)
    try:
        servers = await servers_for(token, client_id)
    except Exception as e:  # noqa: BLE001 - one message for every plex.tv failure
        logger.warning("[setup] plex.tv server list failed: %s", e)
        raise UserError(502, "err.setup.plextv_no_servers")
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            u = await client.get("https://plex.tv/api/v2/user", headers=headers(client_id, token))
        account = (u.json() or {}).get("username") if u.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        account = None
    return {"status": "ok", "ticket": hold(token, client_id, servers), "account": account,
            "servers": public(servers)}


@router.get("/arr/find")
async def arr_find(request: Request, near: str = "", _gate=Depends(require_admin_or_first_run)):
    """Radarr, Sonarr and Lidarr on the LAN: ``near`` (the media server's
    host, where a NAS keeps them) first, then the host this page came from.
    Addresses only: the API key is the user's to paste."""
    from src.services.arr_find import clean_host, find_arrs
    hosts = [h for h in (clean_host(near), clean_host(request.url.hostname)) if h]
    return {"found": await find_arrs(hosts)}


@router.get("/services")
def setup_services(_gate=Depends(require_admin_or_first_run)):
    """Every outside service, what it is for and what it sends
    (services/external_services) - the wizard's and Settings' notes."""
    from src.services.external_services import public
    return {"services": public()}


class ServiceSwitchRequest(BaseModel):
    on: bool


@router.post("/services/{service_id}")
async def switch_service(service_id: str, req: ServiceSwitchRequest, _admin=Depends(require_admin)):
    """One outside service on or off (DISABLED_SERVICES): written to .env and
    live at once. Only the switchable ones; the household's own accounts and
    the system have no switch."""
    from src.services.external_services import disabled_value, public, switchable
    if service_id not in switchable():
        raise UserError(404, "err.setup.no_switch")
    value = disabled_value({service_id: req.on})
    await asyncio.to_thread(_update_env_or_400, {"disabled_services": value})
    logger.info("[setup] %s switched %s by admin", service_id, "on" if req.on else "off")
    return {"ok": True, "services": public()}


@router.get("/logo/{key}")
async def setup_logo(key: str, lan: str = "", _gate=Depends(require_admin_or_first_run)):
    """A service's logo for the wizard, fetched live from its own website
    (or from its instance on the LAN, ``lan``): none ships with Curatarr."""
    from fastapi import Response
    from src.services.setup_icons import SITES, prefetch_logos, service_logo
    if key not in SITES:
        raise UserError(404, "err.arr.unknown_service")
    prefetch_logos()    # the later steps' logos load while this one is read
    lan_url = None
    if lan:
        try:
            lan_url = validate_service_url(lan)
        except ValueError:
            raise UserError(422, "err.setup.not_service_address")
    got = await service_logo(key, lan_url)
    if not got:
        raise UserError(404, "err.setup.no_logo")
    # sandbox: a site's SVG opened on its own runs nothing in Curatarr's origin
    return Response(content=got[0], media_type=got[1],
                    headers={"Cache-Control": "private, max-age=86400",
                             "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


@router.get("/program-icon")
async def setup_program_icon(name: str, _gate=Depends(require_admin_or_first_run)):
    """The icon of a program in the AI step's list (one the setup's own
    process list holds, nothing else)."""
    from fastapi import Response
    from src.services.process_monitor import get_unknown_processes
    from src.services.setup_icons import program_icon
    names = {p["name"].lower() for p in await asyncio.to_thread(get_unknown_processes)}
    if name.lower() not in names:
        raise UserError(404, "err.setup.not_listed")
    png = await asyncio.to_thread(program_icon, name)
    if not png:
        raise UserError(404, "err.setup.no_icon")
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.get("/code")
def setup_code_check(_gate=Depends(require_admin_or_first_run)):
    """200 when the X-Setup-Code the browser sends is right (the gate
    checks it): the wizard's code step tries it once before it goes on."""
    return {"ok": True}


@router.get("/ollama/find")
async def ollama_find(request: Request, near: str = "", _gate=Depends(require_admin_or_first_run)):
    """Ollama on the LAN when the address set does not answer: in a
    container localhost is the container itself. The media
    server's host and the page's host first, then the Docker host."""
    from src.services.arr_find import clean_host, find_ollama
    hosts = [h for h in (clean_host(near), clean_host(request.url.hostname)) if h]
    return {"found": await find_ollama(hosts)}


@router.get("/processes")
def setup_processes(_gate=Depends(require_admin_or_first_run)):
    """The big programs open now: the AI step lists them while it asks to
    close games, and the setup remembers the rest as no game."""
    from src.services.process_monitor import get_unknown_processes
    return {"processes": [p["name"] for p in get_unknown_processes()]}


@router.get("/jellyfin/servers")
async def jellyfin_servers(request: Request, _gate=Depends(require_admin_or_first_run)):
    """The Jellyfin servers on the LAN, for the wizard's pick list. The host
    this page was loaded from is asked too (on a NAS, Jellyfin's likely
    home); it passes the endpoint policy like every other candidate."""
    from dataclasses import asdict
    from src.services.media_server.jellyfin_connect import find_servers
    found = await find_servers(via_host=request.url.hostname)
    return {"servers": [asdict(f) for f in found]}


class JellyfinConnectRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    _url = field_validator("url")(validate_service_url)


async def _connect_target(url: str) -> str:
    url = url.strip().rstrip("/")
    await _refuse_resolved({"jellyfin_url": url})
    return url


async def _connected(url: str, who, api_key: str) -> dict:
    """The finished connect: the key checked like a pasted one, then held
    under a ticket - the browser never sees it."""
    from src.services.media_server.jellyfin_connect import hold
    result = await test_jellyfin(url, api_key)
    if not result.get("ok"):
        if result.get("error"):
            raise UserError(502, "err.setup.jf_connect_failed", error=result["error"])
        raise UserError(502, "err.setup.jf_no_answer")
    logger.info("[setup] Jellyfin connected by its admin %s (%s %s)",
                who.name, result.get("server_name"), result.get("version"))
    return {"status": "ok", "ticket": hold(url, api_key), "url": url, "admin": who.name,
            "server_name": result.get("server_name"), "version": result.get("version")}


@router.post("/jellyfin/connect")
async def jellyfin_connect_start(req: JellyfinConnectRequest, request: Request,
                                 _gate=Depends(require_admin_or_first_run)):
    """Step 1 - a Quick Connect code for the Jellyfin admin to approve."""
    from src.routers.auth import _enforce_pin_create_rate_limit
    from src.services.media_server.jellyfin_auth import (JellyfinAuth, JellyfinAuthError,
                                                         JellyfinAuthRefused)
    from src.services.media_server.jellyfin_connect import PENDING_TTL_S, bind_pending
    _enforce_pin_create_rate_limit(_ip(request))
    url = await _connect_target(req.url)
    auth = JellyfinAuth(url)
    try:
        secret, code = await auth.initiate()
    except JellyfinAuthRefused:
        raise UserError(409, "err.setup.qc_off")
    except JellyfinAuthError as e:
        logger.warning("[setup] Jellyfin Quick Connect not started: %s", e)
        raise UserError(502, "err.setup.jf_no_answer_at")
    login_id, nonce = bind_pending(secret, auth.device_id, url)
    return {"login_id": login_id, "code": code, "nonce": nonce, "expires_in": PENDING_TTL_S}


@router.get("/jellyfin/connect/{login_id}")
async def jellyfin_connect_poll(login_id: str, request: Request,
                                _gate=Depends(require_admin_or_first_run)):
    """Step 2 - poll until the code is approved; then Curatarr's API key
    is made (or found again) and held under a ticket."""
    from src.services import rate_limit
    from src.services.media_server.jellyfin_auth import (JellyfinAuth, JellyfinAuthError,
                                                         JellyfinAuthRefused)
    from src.services.media_server.jellyfin_connect import check_pending, drop_pending
    rate_limit.enforce("jellyfin-setup-poll-ip", _ip(request), SETUP_POLLS_PER_IP_PER_MINUTE, 60)
    pending = check_pending(login_id, request.headers.get("X-Jellyfin-Login-Nonce", ""))
    if pending is None:
        raise UserError(403, "err.setup.qc_expired")
    secret, device_id, url = pending
    auth = JellyfinAuth(url, device_id=device_id)
    try:
        if not await auth.approved(secret):
            return {"status": "pending"}
        who, api_key = await auth.admin_api_key(secret=secret)
    except JellyfinAuthRefused as e:
        drop_pending(login_id)
        raise UserError(403, "err.jf.not_admin_qc" if "administrator" in str(e) else "err.jf.qc_refused")
    except JellyfinAuthError as e:
        logger.warning("[setup] Jellyfin Quick Connect poll failed: %s", e)
        raise UserError(502, "err.jf.no_answer")
    drop_pending(login_id)
    return await _connected(url, who, api_key)


class JellyfinPasswordConnect(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(default="", max_length=1024)   # Jellyfin allows an empty password
    _url = field_validator("url")(validate_service_url)


@router.post("/jellyfin/connect-password")
async def jellyfin_connect_password(req: JellyfinPasswordConnect, request: Request,
                                    _gate=Depends(require_admin_or_first_run)):
    """The same connect with the admin's name and password, for a server
    whose Quick Connect is off. The password goes to Jellyfin once and is
    never stored or logged."""
    from src.services import rate_limit
    from src.services.media_server.jellyfin_auth import (JellyfinAuth, JellyfinAuthError,
                                                         JellyfinAuthRefused)
    rate_limit.enforce("jellyfin-setup-pw-ip", _ip(request), SETUP_PW_TRIES_PER_IP, SETUP_PW_WINDOW_S,
                       "err.rate.jf_setup_pw")
    url = await _connect_target(req.url)
    try:
        who, api_key = await JellyfinAuth(url).admin_api_key(username=req.username,
                                                             password=req.password)
    except JellyfinAuthRefused as e:
        raise UserError(403, "err.jf.not_admin" if "administrator" in str(e) else "err.jf.wrong_login")
    except JellyfinAuthError as e:
        logger.warning("[setup] Jellyfin password connect failed: %s", e)
        raise UserError(502, "err.setup.jf_no_answer_at")
    return await _connected(url, who, api_key)


class JellyfinSaveRequest(BaseModel):
    ticket: str = Field(min_length=1, max_length=128)


@router.post("/jellyfin/save")
async def jellyfin_save(req: JellyfinSaveRequest, _admin=Depends(require_admin)):
    """After setup: a finished connect's address and key into the settings.
    Which server signs people in does not change here - that is the media
    server switch's job."""
    from src.services.media_server.jellyfin_connect import held, release
    got = held(req.ticket)
    if got is None:
        raise UserError(422, "err.setup.jf_expired")
    url, api_key = got
    await asyncio.to_thread(_update_env_or_400, {"jellyfin_url": url, "jellyfin_api_key": api_key})
    release(req.ticket)
    logger.info("[setup] Jellyfin address and key saved by admin")
    return {"ok": True, "url": url}


# ── the media server switch (src/services/media_server/switch.py) ───────────
# Settings -> Media server: check, switch, undo - Plex to Jellyfin and back.

class MediaServerSwitchRequest(BaseModel):
    target: str
    # {"map_user": {old name: new name}, "skip_users": [name],
    #  "map_library": {old library key: new library key},
    #  "accept_suggestions": bool, "sync_state": bool}
    options: dict = Field(default_factory=dict)

    @field_validator("target")
    @classmethod
    def _known_target(cls, v):
        v = (v or "").strip().lower()
        if v not in ("plex", "jellyfin"):
            raise ValueError("target must be plex or jellyfin")
        return v


async def _switch_call(fn, *args):
    """Awaited on the event loop: the switch starts its background task there."""
    try:
        return await fn(*args)
    except RuntimeError as e:
        raise UserError.of(409, e, "err.media.refused")


@router.get("/media-server")
def media_server_status(_admin=Depends(require_admin)):
    from src.services.media_server import switch
    return switch.status()


@router.post("/media-server/check")
async def media_server_check(req: MediaServerSwitchRequest, _admin=Depends(require_admin)):
    """The dry run, in the background: GET /media-server carries its report."""
    from src.services.media_server import switch
    return await _switch_call(switch.start_check, req.target, req.options)


@router.post("/media-server/switch")
async def media_server_switch(req: MediaServerSwitchRequest, _admin=Depends(require_admin)):
    from src.services.media_server import switch
    logger.info("[setup] media server switch to %s started by admin", req.target)
    return await _switch_call(switch.start_switch, req.target, req.options)


@router.post("/media-server/undo")
async def media_server_undo(_admin=Depends(require_admin)):
    from src.services.media_server import switch
    logger.info("[setup] media server switch undo started by admin")
    return await _switch_call(switch.start_undo)


@router.post("/media-server/forget")
def media_server_forget(_admin=Depends(require_admin)):
    from src.services.media_server import switch
    try:
        return switch.forget()
    except RuntimeError as e:
        raise UserError.of(409, e, "err.media.refused")
