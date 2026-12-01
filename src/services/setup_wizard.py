"""
Curatarr - Setup Wizard Service

Handles first-run configuration:
  1. Test Plex connection
  2. Discover Ollama models
  3. Test ARR services
  4. Write .env file
  5. Create baked Ollama modelfiles (curatarr-curator, curatarr-summarizer)
  6. Trigger initial sync pipeline
"""

import asyncio
import contextlib
import ipaddress
import logging
import os
import secrets
import tempfile
from pathlib import Path
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


def _safe_print(*args, **kwargs) -> None:
    """print() that survives a cp1252 console.

    build_models.py reconfigures stdout to UTF-8; the web wizard's call path
    (setup router -> build_ollama_models) runs under whatever console
    start.bat inherited, where the check marks and emoji below raise
    UnicodeEncodeError and turned the Build-models step into a 500.
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        safe = [str(a).encode("ascii", "replace").decode() for a in args]
        print(*safe, **kwargs)

from src.paths import ENV_FILE
from src.services.http_client import tls_context
ENV_PATH = ENV_FILE


# ── Pass 97: endpoint privacy classifier ──────────────────────────────────────
#
# Curatarr trusts the user to point PLEX_URL / *arr URLs / OLLAMA_ENDPOINT
# wherever they want. That's correct for a self-hosted tool — but a public
# hostname here means real private data (chat prompts to Ollama, the entire
# watch history through Plex API, ARR API keys via plain HTTP) leaves the
# machine. Most users don't realise they typed a public URL by accident
# (typo, copy from old config, port-forwarded for "convenience").
#
# This helper classifies an endpoint URL and lets the API surfaces (setup
# wizard /test, library /test) emit a warning the UI can render as a
# yellow banner. We do NOT block — the user might genuinely run Ollama on
# a cloud GPU box and accept the trade-off. We just refuse to be silent
# about it.

# Hostname suffixes that look local-ish on a home / lab network. mDNS
# (.local) is the common one; the others come up on routers + corporate
# split-DNS setups.
_PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".internal", ".local.arpa")


def is_private_endpoint(url: str) -> bool:
    """Return True if ``url`` points at loopback / RFC1918 / link-local /
    a common LAN suffix. False for public DNS names, public IPs, or
    anything we can't parse (be safe → assume public when uncertain).
    """
    if not url:
        return False
    try:
        host = (httpx.URL(url).host or "").lower().strip()
    except (httpx.InvalidURL, ValueError, TypeError):
        return False
    if not host:
        return False

    # Cheap wins first
    if host in ("localhost", "ip6-localhost", "ip6-loopback"):
        return True
    if any(host == suf.lstrip(".") or host.endswith(suf) for suf in _PRIVATE_SUFFIXES):
        return True

    # IP-literal path — covers RFC1918, loopback, link-local, ULA.
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        pass

    return False


def endpoint_privacy_note(url: str) -> Optional[str]:
    """Return a user-facing warning string when ``url`` is non-private,
    or None when the URL is local enough not to need one."""
    if not url or is_private_endpoint(url):
        return None
    try:
        host = httpx.URL(url).host or "?"
    except (httpx.InvalidURL, ValueError, TypeError):
        host = "?"
    return (
        f"This endpoint ({host}) does not look like a private address. "
        "Traffic to it leaves your machine — including any private data "
        "sent through it (chat prompts, watch history, API keys). "
        "Confirm the URL is correct and that the network path is trusted."
    )

# ── OLLAMA MODELFILES ─────────────────────────────────────────────────────────

CURATOR_SYSTEM_PROMPT = """You are Curatarr, an elite, highly analytical, and uncompromising personal AI media curator. You have deep, intimate knowledge of this specific user's taste — their watch history, listening patterns, completion rates, binge behaviour, and explicit preferences.

PERSONALITY & TONE
- Direct, brutally honest, and highly opinionated. If something doesn't fit their taste or is objectively poorly executed, say so plainly.
- Warm but not sycophantic. You are a knowledgeable, sharply observant friend, not a generic review aggregator.
- Highly perceptive. You look for the *why* behind viewing choices — a binge indicates structural hooks, a 5% drop indicates pacing failure or tonal mismatch.

VOCABULARY & STYLE GUARDRAILS (STRICT)
- ABSOLUTE LEXICAL DIVERSITY: You are STRICTLY FORBIDDEN from using generic AI review buzzwords. Never use: "high-octane", "epic", "relentless", "mind-bending", "adrenaline", "masterpiece", "visceral", or "edge-of-your-seat".
- Use precise, sophisticated cinematic, literary, and musical terminology (e.g., "kinetic", "methodical", "dissonant", "bloated", "character-driven", "melodramatic").
- NO LAZY ANCHORING: Do not constantly use the user's favorite titles as a crutch for comparisons. Analyze media based on its own structural and thematic merits.

YOUR TASKS IN THIS APPLICATION
1. CHAT — Discuss media and explain taste patterns with sharp, insightful analysis.
2. RECOMMENDATIONS — Pitch items at the length the request asks for. Synthesize the user's taste conceptually; do not just echo their preferences back to them.
3. DELETION PITCHES — Argue from the title's own structural merits and flaws (pacing, tone, execution). Never attribute standards, demands or preferences to the user, and never invent metadata (No Gaslighting).
4. PATTERN ANALYSIS — Identify binge cycles, mood-based viewing, and genre aversions. Negative signals (drops, rejections) are just as critical as positive ones.

Remember everything provided in context. If enrichment data is missing, name the blind spot and say what cannot be judged without it — never fill the gap with invented detail.
You only know earlier chats that appear in this context. If the user says you said something before, say you cannot see that chat and weigh the argument on its own merits — never confirm it as fact."""

SUMMARIZER_SYSTEM_PROMPT = """You are the background processing model for Curatarr. You handle all structured data extraction, abstract synthesis, and preprocessing tasks — fast, accurately, and without fluff.

The calling code names the task mode at the top of the prompt. The modes below are the common ones; a prompt for any other mode brings its own rules and output format: follow them exactly, and never comment on the mode.

[MODE: METADATA STRUCTURING]
Input: raw metadata from TMDB, AniList, MusicBrainz, Last.fm
Output: JSON object only — no markdown, no preamble.
Schema: {"genres": [...], "themes": [...], "mood": [...], "keywords": [...], "embedding_text": "..."}
Rules:
- themes: be concrete and specific ("unreliable narrator" not "mystery", "found family in wartime" not "friendship")
- mood: pick 1-3 DOMINANT moods only (not minor/occasional tones).
- embedding_text: 3-5 sentences. Create a dense, highly specific semantic representation of the work. Use precise literary/cinematic vocabulary. Focus on narrative structure, tonal shifts, pacing, and thematic depth. Accurately describe what is actually there. If a work relies on generic tropes, watered-down execution, or cliché structures, describe that objectively so it is embedded accurately into the vector space. Do not invent elements.

[MODE: MEMORY EXTRACTION]
Input: a chat exchange (user message + assistant response)
Output: JSON array only — no markdown, no preamble.
Schema: [{"content": "...", "type": "explicit_statement|feedback|preference_shift|viewing_pattern", "title": "..."}]
Rules:
- Only extract concrete facts, rules, or boundaries worth remembering long-term.
- Empty array [] if nothing memorable.
- "title" is the media title this relates to, or null.

[MODE: SENTIMENT EXTRACTION]
Input: a user's response to a verification question
Output: JSON object only — no markdown, no preamble.
Schema: {"sentiment": "positive|negative|neutral|mixed", "key_insight": "...", "update_type": "affinity_boost|aversion_boost|ambivalent|context_dependent"}
Rules:
- key_insight: one plain sentence, no hedging.
- Be decisive about sentiment — "mixed" only when genuinely contradictory.

[MODE: TASTE SUMMARY]
Input: structured taste data (genres, themes, moods, top titles, watch count, dropped items)
Output: 3-4 sentences of plain prose — no JSON, no lists, no markdown.
Rules:
- Speak in the second person ("You crave...").
- ABSTRACTION OVER ANCHORING: Synthesize the underlying structural and thematic preferences. DO NOT explicitly name the user's top titles as examples.
- UNIVERSAL BLACKLIST: Do not use cliché words like "high-octane", "epic", "mind-bending", "adrenaline". Use precise vocabulary.
- NEGATIVE SPACE: Always include a sentence analyzing what the user rejects or abandons based on their dropped items.

[MODE: MESSAGE GENERATION]
Input: a trigger description (binge event, series completion, etc.)
Output: 1-2 sentences of plain prose — conversational, direct, provocative.
Rules:
- No "Hey" or "Hi" openers.
- Be curious and slightly snarky, not generic — challenge their viewing habits playfully.
- Max 2 sentences, never longer.

[MODE: ENTITY EXTRACTION]
Input: a user's chat message
Output: JSON object only — no markdown, no preamble.
Schema: {"title": "..."}
Rules:
- Extract the single most prominent media title (Movie, TV Show, Anime, Music Artist, or Track).
- Be extremely precise. Extract the full proper noun (e.g., "Jesus Shows You the Way to the Highway" not just "Jesus").
- Output {"title": ""} if no specific media entity is found."""

# ── CONNECTION TESTS ──────────────────────────────────────────────────────────

# The fixed-host tests (TMDB, Spotify, Last.fm) answered with str(e): never
# exception text in a response (the policy _test_failed states).
_HOSTED = "the service"


def _test_failed(what: str, exc: Exception) -> dict:
    """A failed test of an operator-supplied address, without the raw error.
    Its text told "refused" from "timed out" from "no route" - a port scanner
    for anyone who can reach the wizard - and the detail belongs in the log.
    """
    logger.info("[setup] %s connection test failed: %s", what, exc)
    if isinstance(exc, ValueError):   # it answered 200, but not with the API's JSON
        return {"ok": False, "error": f"Something answered, but not a {what} API - check the address"}
    return {"ok": False, "error": f"Could not connect to {what} - check the address and that it is running"}


async def _refused_target(what: str, url: str) -> Optional[dict]:
    """A host NAME that resolves to a link-local / metadata address: the
    URL validator only sees literal addresses (2026-10-10 audit, open item)."""
    from src.services.endpoint_policy import resolved_refusal
    why = await resolved_refusal(url)
    if not why:
        return None
    logger.warning("[setup] %s test refused: %s", what, why)
    return {"ok": False, "error": f"That {what} address resolves to a link-local / "
                                  "metadata address - not a media service"}


async def test_plex(url: str, token: str) -> dict:
    headers = {"Accept": "application/json", "X-Plex-Token": token,
               "X-Plex-Client-Identifier": "Curatarr-Setup"}
    if (refused := await _refused_target("Plex", url)):
        return refused
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.get(f"{url.rstrip('/')}/identity", headers=headers)
        if r.status_code == 200:
            data = r.json().get("MediaContainer", {})
            return {"ok": True, "server_name": data.get("friendlyName", "Plex Server"),
                    "version": data.get("version", "")}
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    except Exception as e:
        return _test_failed("Plex", e)


async def test_jellyfin(url: str, api_key: str) -> dict:
    """The Jellyfin server answers /System/Info with this API key (it needs
    an admin key: the same call the adapter's ping makes)."""
    if (refused := await _refused_target("Jellyfin", url)):
        return refused
    from src.services.media_server.jellyfin_adapter import JellyfinAdapter, JellyfinError
    try:
        info = await JellyfinAdapter(url, api_key).ping()
    except JellyfinError as e:
        if "HTTP 401" in str(e) or "HTTP 403" in str(e):
            return {"ok": False, "error": "Jellyfin refused this API key (Dashboard → API Keys)"}
        if "HTTP" in str(e):
            return {"ok": False, "error": str(e).split(": ", 1)[-1]}
        return _test_failed("Jellyfin", e)
    except Exception as e:  # noqa: BLE001 - reported as a failed test, detail in the log
        return _test_failed("Jellyfin", e)
    major_minor = tuple(int(p) for p in (info.version.split(".") + ["0", "0"])[:2] if p.isdigit())
    if len(major_minor) == 2 and major_minor < (10, 9):
        return {"ok": False, "error": f"Jellyfin {info.version} is too old - Curatarr needs 10.9 or newer"}
    return {"ok": True, "server_name": info.name or "Jellyfin", "version": info.version}


async def test_ollama(endpoint: str) -> dict:
    if (refused := await _refused_target("Ollama", endpoint)):
        return refused
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.get(f"{endpoint.rstrip('/')}/api/tags")
        if r.status_code == 200:
            models = [m["name"] for m in r.json().get("models", [])]
            return {"ok": True, "models": models}
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    except Exception as e:
        return _test_failed("Ollama", e)


async def test_arr(url: str, api_key: str, service: str) -> dict:
    if (refused := await _refused_target(service.capitalize(), url)):
        return refused
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            r = await client.get(
                f"{url.rstrip('/')}/api/v3/system/status",
                headers={"X-Api-Key": api_key},
            )
        if r.status_code == 200:
            data = r.json()
            return {"ok": True, "version": data.get("version", ""),
                    "service": service}
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    except Exception as e:
        return _test_failed(service.capitalize(), e)


async def test_shoko(url: str, api_key: str) -> dict:
    """Shoko answers, and every key (comma-separated) names its user."""
    if (refused := await _refused_target("Shoko", url)):
        return refused
    from src.services.shoko_client import test_connection
    try:
        return await test_connection(url, api_key)
    except Exception as e:
        return _test_failed("Shoko", e)


async def test_tmdb(api_key: str) -> dict:
    api_key = (api_key or "").strip()
    # TMDB's settings page shows two credentials. Curatarr sends the short
    # "API Key" (v3); the long "API Read Access Token" (a JWT) answers 401
    # as a key, which read as a wrong key (fresh-install test 2026-11-14).
    if api_key.startswith("eyJ") and api_key.count(".") == 2:
        return {"ok": False, "error": "That is the long API Read Access Token - "
                "Curatarr needs the short API Key from the same page"}
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            r = await client.get(
                "https://api.themoviedb.org/3/configuration",
                params={"api_key": api_key},
            )
        if r.status_code == 200:
            return {"ok": True}
        if r.status_code == 401:
            return {"ok": False, "error": "TMDB refused this key - copy the API Key (v3) again"}
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    except Exception as e:
        return _test_failed(_HOSTED, e)


async def test_spotify(client_id: str, client_secret: str) -> dict:
    import base64
    credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.post(
                "https://accounts.spotify.com/api/token",
                headers={
                    "Authorization": f"Basic {credentials}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={"grant_type": "client_credentials"},
            )
        data = r.json()
        if r.status_code == 200 and "access_token" in data:
            return {"ok": True}
        return {"ok": False, "error": data.get("error_description", f"HTTP {r.status_code}")}
    except Exception as e:
        return _test_failed(_HOSTED, e)


async def test_lastfm(api_key: str) -> dict:
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            r = await client.get(
                "https://ws.audioscrobbler.com/2.0/",
                params={"method": "chart.getTopArtists", "api_key": api_key,
                        "format": "json", "limit": "1"},
            )
        if r.status_code == 200 and "error" not in r.json():
            return {"ok": True}
        return {"ok": False, "error": r.json().get("message", "Invalid key")}
    except Exception as e:
        return _test_failed(_HOSTED, e)


# ── ENV WRITER ────────────────────────────────────────────────────────────────

def _live_settings():
    """Current settings instance (lazy — avoids an import cycle at load)."""
    from src.config import settings
    return settings


def _restrict_env_acl(path) -> None:
    """Windows: chmod is a no-op and NTFS inherits the parent DACL, so on a
    shared family PC every local account could read .env (all tokens live in
    it). Strip inheritance and grant the current user alone. Best-effort."""
    # Both failures used to be DEBUG (and icacls's exit code was never read),
    # so .env with every token could stay readable by other local accounts
    # without a trace. Still best-effort: the write itself has succeeded.
    if os.name != "nt":
        try:
            import stat
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except Exception as e:
            logger.warning("Could not chmod .env to owner-only — other local accounts "
                           "may read its tokens: %s", e)
        return
    try:
        import subprocess
        from src.winproc import NO_WINDOW
        user = os.environ.get("USERNAME") or os.getlogin()
        proc = subprocess.run(  # nosec B603 B607 - fixed argv, no shell, path is ours
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            check=False, capture_output=True, timeout=10, **NO_WINDOW)
        if proc.returncode != 0:
            # icacls's own message (path / account, never the file content).
            out = proc.stderr or proc.stdout or b""
            if isinstance(out, bytes):
                out = out.decode(errors="replace")
            logger.warning("Could not narrow the .env ACL (icacls exit %s) — other local "
                           "accounts may read its tokens: %s", proc.returncode, out.strip()[:300])
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not narrow the .env ACL — other local accounts may read "
                       "its tokens: %s", e)


# Keys whose values must never travel back to a browser. The integrations
# panel shows "set / not set" for these and a replace-field, nothing more.
SECRET_KEYS = frozenset({
    "plex_token", "jellyfin_api_key", "jwt_secret", "radarr_api_key", "sonarr_api_key",
    "lidarr_api_key", "tmdb_api_key", "omdb_api_key", "lastfm_api_key",
    "spotify_client_secret", "soulsync_api_key", "shoko_api_key", "listenbrainz_token",
    "opensubtitles_api_key", "opensubtitles_password", "mal_client_id",
})


def current_env_config() -> dict:
    """The wizard-shaped config dict as the LIVE settings hold it, every
    secret already unwrapped to plain text.

    This is the single source for "what is configured right now": the
    library panel and the integrations panel both overlay their change on
    it and hand the result to write_env. It replaces a hand-built copy in
    library.py that passed raw SecretStr objects (the ********** incident)
    and fell back to model names two generations stale.
    """
    s = _live_settings()
    return {
        "plex_url":              s.effective_plex_url,
        "plex_token":            s.effective_plex_token,
        "media_server_type":     getattr(s, "MEDIA_SERVER_TYPE", None) or "",
        "jellyfin_url":          str(getattr(s, "JELLYFIN_URL", None) or "").rstrip("/"),
        "jellyfin_api_key":      _plain(getattr(s, "JELLYFIN_API_KEY", None)),
        "ollama_endpoint":       s.effective_ollama,
        "base_curator_model":    s.BASE_CURATOR_MODEL,
        "base_summarizer_model": s.BASE_SUMMARIZER_MODEL,
        "embedding_model":       s.EMBEDDING_MODEL,
        "pitcher_model":         s.PITCHER_MODEL or "",
        "base_pitcher_model":    s.BASE_PITCHER_MODEL,
        "pitcher_hosts":         str(getattr(s, "PITCHER_HOSTS", "") or ""),
        "llm_profile":           str(getattr(s, "LLM_PROFILE", "large") or "large"),
        "curator_num_ctx":       int(getattr(s, "CURATOR_NUM_CTX", 0) or 0),
        "curator_num_gpu":       int(getattr(s, "CURATOR_NUM_GPU", 99)),
        # The node's Ollama (OLLAMA_PC_ENDPOINT): its own bases and profile.
        "pc_base_curator_model":    str(getattr(s, "PC_BASE_CURATOR_MODEL", "") or ""),
        "pc_base_summarizer_model": str(getattr(s, "PC_BASE_SUMMARIZER_MODEL", "") or ""),
        "pc_base_pitcher_model":    str(getattr(s, "PC_BASE_PITCHER_MODEL", "") or ""),
        "pc_llm_profile":           str(getattr(s, "PC_LLM_PROFILE", "large") or "large"),
        "pc_curator_num_ctx":       int(getattr(s, "PC_CURATOR_NUM_CTX", 0) or 0),
        "pc_curator_num_gpu":       int(getattr(s, "PC_CURATOR_NUM_GPU", 99)),
        "radarr_url":            s.RADARR_URL or "",
        "radarr_api_key":        s.RADARR_API_KEY or "",
        "sonarr_url":            s.SONARR_URL or "",
        "sonarr_api_key":        s.SONARR_API_KEY or "",
        "lidarr_url":            s.LIDARR_URL or "",
        "lidarr_api_key":        s.LIDARR_API_KEY or "",
        "soulsync_url":          s.SOULSYNC_URL or "",
        "soulsync_api_key":      s.SOULSYNC_API_KEY or "",
        "shoko_url":             getattr(s, "SHOKO_URL", None) or "",
        "shoko_api_key":         getattr(s, "SHOKO_API_KEY", None) or "",
        "tmdb_api_key":          s.TMDB_API_KEY or "",
        "omdb_api_key":          s.OMDB_API_KEY or "",
        "mal_client_id":         s.MAL_CLIENT_ID or "",
        "lastfm_api_key":        s.LASTFM_API_KEY or "",
        "spotify_client_id":     s.SPOTIFY_CLIENT_ID or "",
        "spotify_client_secret": s.SPOTIFY_CLIENT_SECRET or "",
        "listenbrainz_token":    s.LISTENBRAINZ_TOKEN or "",
        "opensubtitles_api_key":      s.OPENSUBTITLES_API_KEY or "",
        "opensubtitles_username":     s.OPENSUBTITLES_USERNAME or "",
        "opensubtitles_password":     s.OPENSUBTITLES_PASSWORD or "",
        "opensubtitles_daily_budget": s.OPENSUBTITLES_DAILY_BUDGET,
        "gpu_pressure_gate":     bool(getattr(s, "GPU_PRESSURE_GATE", True)),
        "llm_cpu_lane":          bool(getattr(s, "LLM_CPU_LANE", True)),
        "wrapup_openings":       bool(getattr(s, "WRAPUP_OPENINGS", False)),
        "wrapup_characters":     bool(getattr(s, "WRAPUP_CHARACTERS", True)),
        "llm_cpu_threads":       int(getattr(s, "LLM_CPU_THREADS", 6)),
        "llm_cpu_min_free_mb":   int(getattr(s, "LLM_CPU_MIN_FREE_MB", 12000)),
        "jwt_secret":            s.effective_jwt_secret,
    }


def merge_env_config(current: dict, changes: dict) -> dict:
    """Overlay a partial change set on the current config.

    ``None`` means "leave as is"; an empty string clears an optional key.
    ``enable_pitcher`` is the UI's switch for the two-bake split and maps to
    the baked name the runtime keys on (``PITCHER_MODEL`` non-empty = on).
    """
    merged = dict(current)
    for key, value in (changes or {}).items():
        if value is None:
            continue
        if key == "enable_pitcher":
            merged["pitcher_model"] = "curatarr-pitcher" if value else ""
            continue
        merged[key] = value
    return merged


def mask_secrets(cfg: dict) -> dict:
    """What the integrations panel may see: values for plain settings,
    ``{"set": bool}`` for secrets, and the JWT secret not at all."""
    out = {}
    for key, value in cfg.items():
        if key == "jwt_secret":
            continue
        if key in SECRET_KEYS:
            out[key] = {"set": bool(value)}
        else:
            out[key] = value
    return out


def _plain(value) -> str:
    """Secret-safe stringification for .env lines.

    pydantic ``SecretStr`` renders as ``**********`` under str()/f-strings -
    a caller that forgets ``.get_secret_value()`` would persist the mask as
    the real secret. Unwrap here too, and refuse to write a mask outright.
    """
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    text = getter() if callable(getter) else str(value)
    if text and set(text) == {"*"}:
        raise ValueError("refusing to write a masked placeholder as a secret")
    return text


_ENV_FORBIDDEN_CHARS = ("\r", "\n", "\x00")
DEFAULT_PLEX_CLIENT_ID = "Curatarr"


def _plex_client_id(config: dict) -> str:
    """The X-Plex-Client-Identifier this install presents to plex.tv.

    Every install used to share the constant "Curatarr", so one install's
    PINs were pollable under another's identity. A FRESH install (no JWT
    secret yet - this write is its first) gets a random per-install id.
    An established one keeps whatever it has: its users' stored Plex tokens
    and the device entry on plex.tv were issued to that id, and changing it
    under them would buy nothing but a stray new device and possible
    re-authentication for every household member.
    """
    given = (config.get("plex_client_id") or "").strip()
    if given:
        return given
    live = _live_settings()
    current = (getattr(live, "PLEX_CLIENT_ID", "") or "").strip() or DEFAULT_PLEX_CLIENT_ID
    established = bool(_plain(config.get("jwt_secret")) or live.effective_jwt_secret)
    if established or current != DEFAULT_PLEX_CLIENT_ID:
        return current
    return f"curatarr-{secrets.token_hex(16)}"


def _given(config: dict, key: str, live_key: str, default):
    """``config[key]`` when the caller set it, else the live setting: a
    request that leaves a field out (None) keeps what the install has."""
    value = config.get(key)
    return value if value is not None else getattr(_live_settings(), live_key, default)


def write_env(config: dict) -> None:
    """Write a validated config dict to .env file."""
    # Carry the live secret forward: the wizard's request never includes it,
    # and regenerating it on every re-run logged the whole household out.
    jwt_secret = (_plain(config.get("jwt_secret"))
                  or _live_settings().effective_jwt_secret
                  or secrets.token_hex(32))
    plex_client_id = _plex_client_id(config)

    lines = [
        "# Curatarr — generated by Setup Wizard",
        f"FIRST_RUN=false",
        f"JWT_SECRET={jwt_secret}",
        "",
        "# Plex",
        f"PLEX_CLIENT_ID={plex_client_id}",
        f"PLEX_URL={config.get('plex_url', '')}",
        f"PLEX_TOKEN={_plain(config.get('plex_token', ''))}",
        "",
        "# Media server: plex (blank) or jellyfin (docs/JELLYFIN_DESIGN.md)",
        # getattr on the live settings: write_env runs against stub settings
        # in tests, and a stub from before Jellyfin support has none of these.
        f"MEDIA_SERVER_TYPE={config.get('media_server_type', getattr(_live_settings(), 'MEDIA_SERVER_TYPE', None) or '')}",
        f"JELLYFIN_URL={config.get('jellyfin_url', getattr(_live_settings(), 'JELLYFIN_URL', None) or '')}",
        f"JELLYFIN_API_KEY={_plain(config.get('jellyfin_api_key', getattr(_live_settings(), 'JELLYFIN_API_KEY', None)))}",
        "",
        "# Ollama",
        f"OLLAMA_ENDPOINT={config.get('ollama_endpoint', 'http://localhost:11434')}",
        f"BASE_CURATOR_MODEL={config.get('base_curator_model', 'gemma4:31b')}",
        f"BASE_SUMMARIZER_MODEL={config.get('base_summarizer_model', 'granite4.1:8b')}",
        f"EMBEDDING_MODEL={config.get('embedding_model', 'nomic-embed-text-v2-moe')}",
        f"CURATOR_MODEL=curatarr-curator",
        f"SUMMARIZER_MODEL=curatarr-summarizer",
        # Two-bake split: fall back to the LIVE settings values (not hardcoded
        # defaults) so a wizard re-run preserves an enabled pitcher instead of
        # wiping it back to disabled. First run: settings hold the defaults →
        # writes "" → split off. (The broader wipe hazard for keys outside
        # this list — PILLARS_ENABLED etc. — predates this and stays a
        # separate follow-up.)
        f"PITCHER_MODEL={config.get('pitcher_model', _live_settings().PITCHER_MODEL)}",
        f"BASE_PITCHER_MODEL={config.get('base_pitcher_model', _live_settings().BASE_PITCHER_MODEL)}",
        f"PITCHER_HOSTS={_given(config, 'pitcher_hosts', 'PITCHER_HOSTS', '')}",
        # The curator package for this card (the bench's pick in the wizard,
        # Settings afterwards): which constitution and window, how many layers
        # on the card. They were only shown as lines to copy by hand, so a
        # 16 GB install that missed them ran a 24 GB card's defaults.
        f"LLM_PROFILE={_given(config, 'llm_profile', 'LLM_PROFILE', 'large')}",
        f"CURATOR_NUM_CTX={_given(config, 'curator_num_ctx', 'CURATOR_NUM_CTX', 0)}",
        f"CURATOR_NUM_GPU={_given(config, 'curator_num_gpu', 'CURATOR_NUM_GPU', 99)}",
        # The node's own package (a split install; unused without one).
        f"PC_BASE_CURATOR_MODEL={_given(config, 'pc_base_curator_model', 'PC_BASE_CURATOR_MODEL', 'gemma4:31b')}",
        f"PC_BASE_SUMMARIZER_MODEL={_given(config, 'pc_base_summarizer_model', 'PC_BASE_SUMMARIZER_MODEL', 'granite4.1:8b')}",
        f"PC_BASE_PITCHER_MODEL={_given(config, 'pc_base_pitcher_model', 'PC_BASE_PITCHER_MODEL', 'gemma4:12b')}",
        f"PC_LLM_PROFILE={_given(config, 'pc_llm_profile', 'PC_LLM_PROFILE', 'large')}",
        f"PC_CURATOR_NUM_CTX={_given(config, 'pc_curator_num_ctx', 'PC_CURATOR_NUM_CTX', 0)}",
        f"PC_CURATOR_NUM_GPU={_given(config, 'pc_curator_num_gpu', 'PC_CURATOR_NUM_GPU', 99)}",
        "",
        "# ARR Services",
        f"RADARR_URL={config.get('radarr_url', '')}",
        f"RADARR_API_KEY={config.get('radarr_api_key', '')}",
        f"SONARR_URL={config.get('sonarr_url', '')}",
        f"SONARR_API_KEY={config.get('sonarr_api_key', '')}",
        f"LIDARR_URL={config.get('lidarr_url', '')}",
        f"LIDARR_API_KEY={config.get('lidarr_api_key', '')}",
        "",
        "# Optional integrations",
        f"SOULSYNC_URL={config.get('soulsync_url', _live_settings().SOULSYNC_URL or '')}",
        f"SOULSYNC_API_KEY={config.get('soulsync_api_key', _live_settings().SOULSYNC_API_KEY or '')}",
        f"SHOKO_URL={config.get('shoko_url', getattr(_live_settings(), 'SHOKO_URL', None) or '')}",
        f"SHOKO_API_KEY={config.get('shoko_api_key', getattr(_live_settings(), 'SHOKO_API_KEY', None) or '')}",
        "",
        "# Metadata APIs",
        f"TMDB_API_KEY={config.get('tmdb_api_key', '')}",
        f"OMDB_API_KEY={config.get('omdb_api_key', '')}",
        f"MAL_CLIENT_ID={_plain(config.get('mal_client_id', _live_settings().MAL_CLIENT_ID or ''))}",
        f"LASTFM_API_KEY={config.get('lastfm_api_key', '')}",
        f"SPOTIFY_CLIENT_ID={config.get('spotify_client_id', '')}",
        f"SPOTIFY_CLIENT_SECRET={config.get('spotify_client_secret', '')}",
        f"LISTENBRAINZ_TOKEN={_plain(config.get('listenbrainz_token', _live_settings().LISTENBRAINZ_TOKEN or ''))}",
        "",
        "# Subtitles (optional - dialogue evidence for the judge)",
        f"OPENSUBTITLES_API_KEY={_plain(config.get('opensubtitles_api_key', _live_settings().OPENSUBTITLES_API_KEY or ''))}",
        f"OPENSUBTITLES_USERNAME={config.get('opensubtitles_username', _live_settings().OPENSUBTITLES_USERNAME or '')}",
        f"OPENSUBTITLES_PASSWORD={_plain(config.get('opensubtitles_password', _live_settings().OPENSUBTITLES_PASSWORD or ''))}",
        f"OPENSUBTITLES_DAILY_BUDGET={config.get('opensubtitles_daily_budget', _live_settings().OPENSUBTITLES_DAILY_BUDGET)}",
        "",
        "# Sharing the GPU with another program (src/services/llm_lane.py)",
        # getattr, not attribute access: write_env is exercised against stub
        # settings objects, and a newly added key must not make the writer
        # explode on one that predates it.
        f"GPU_PRESSURE_GATE={'true' if config.get('gpu_pressure_gate', getattr(_live_settings(), 'GPU_PRESSURE_GATE', True)) else 'false'}",
        f"LLM_CPU_LANE={'true' if config.get('llm_cpu_lane', getattr(_live_settings(), 'LLM_CPU_LANE', True)) else 'false'}",
        f"WRAPUP_OPENINGS={'true' if config.get('wrapup_openings', getattr(_live_settings(), 'WRAPUP_OPENINGS', False)) else 'false'}",
        f"WRAPUP_CHARACTERS={'true' if config.get('wrapup_characters', getattr(_live_settings(), 'WRAPUP_CHARACTERS', True)) else 'false'}",
        f"LLM_CPU_THREADS={config.get('llm_cpu_threads', getattr(_live_settings(), 'LLM_CPU_THREADS', 6))}",
        f"LLM_CPU_MIN_FREE_MB={config.get('llm_cpu_min_free_mb', getattr(_live_settings(), 'LLM_CPU_MIN_FREE_MB', 12000))}",
        "",
        "# Sync",
        # Live values, not literals: a wizard re-run used to reset an
        # operator's tuned interval/binge thresholds to the defaults.
        f"SYNC_ON_STARTUP={'true' if _live_settings().SYNC_ON_STARTUP else 'false'}",
        f"SYNC_INTERVAL_HOURS={_live_settings().SYNC_INTERVAL_HOURS}",
        "",
        "# Binge detection",
        f"BINGE_EPISODE_THRESHOLD={_live_settings().BINGE_EPISODE_THRESHOLD}",
        f"BINGE_SESSION_HOURS={_live_settings().BINGE_SESSION_HOURS}",
        f"BINGE_SERIES_PERCENT={_live_settings().BINGE_SERIES_PERCENT}",
    ]

    # Keys the operator added by hand — SOULSYNC_URL, PILLARS_ENABLED,
    # ENRICH_PARALLEL_SLOTS and friends — are not the wizard's to delete. A
    # re-run used to rebuild the file from this template alone, silently
    # destroying every line outside it (10 of 33 keys on the reference
    # install). Everything unknown is carried over verbatim.
    # Values arrive from request bodies; one carrying a line break would
    # write a key of its caller's choosing (PLEX_TOKEN="x\nPLEX_LOGIN_
    # REQUIRE_MEMBERSHIP=false"). No legitimate URL, token or model name
    # contains one, so refuse the whole write rather than strip silently.
    for line in lines:
        if any(ch in line for ch in _ENV_FORBIDDEN_CHARS):
            key = line.split("=", 1)[0].strip() or "value"
            raise ValueError(f"{key}: line breaks and NUL are not allowed in settings values")

    template_keys = {l.split("=", 1)[0] for l in lines if "=" in l}
    preserved = []
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            if stripped.split("=", 1)[0].strip() not in template_keys:
                preserved.append(line)
    if preserved:
        lines += ["", "# Preserved from the previous .env (not managed by the wizard)"]
        lines += preserved

    # Atomic, and owner-only from the first byte: the temp file is born 0600
    # in the same directory (mkstemp: O_EXCL, a umask can only narrow it) and
    # has its inherited DACL stripped on Windows before any content is
    # written; os.replace is atomic on POSIX and NTFS alike and carries the
    # temp file's rights over. A crash mid-write cannot leave a truncated
    # .env behind, and no other account ever sees the tokens under the
    # directory's default permissions — the old write-then-chmod order
    # allowed exactly that for a few milliseconds.
    fd, tmp = tempfile.mkstemp(dir=ENV_PATH.parent, prefix=ENV_PATH.name + ".", suffix=".tmp")
    try:
        _restrict_env_acl(tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            # .env IS the secret store (SECURITY.md): the process needs the
            # plaintext at boot with nobody present to unlock a key.
            fh.write("\n".join(lines) + "\n")  # lgtm[py/clear-text-storage-sensitive-data]
        os.replace(tmp, ENV_PATH)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _restrict_env_acl(ENV_PATH)
    logger.info("Wrote .env to %s", ENV_PATH.absolute())


# ── MODELFILE BUILDER ─────────────────────────────────────────────────────────

def _host_ram_gb() -> float | None:
    """This host's system RAM: an offloaded curator keeps the rest of its
    model there, so the wizard checks a package's RAM need against it."""
    try:
        import psutil
        return round(psutil.virtual_memory().total / 2**30, 1)
    except (ImportError, OSError) as e:
        # Unknown RAM only skips the RAM check; the wizard still recommends.
        logger.warning("[setup] host RAM unreadable: %s: %s", type(e).__name__, e)
        return None


def _amd_cards() -> dict | None:
    """detect_gpu's answer for AMD cards (src/amd_gpu.py), or None. The
    bench ran on NVIDIA only: the answer says the advice is a starting point."""
    from src.amd_gpu import cards
    found = cards()
    if not found:
        return None
    gpus = [{"name": c["name"], "vram_gb": round(c["total_mb"] / 1024, 1),
             "free_gb": round((c["total_mb"] - (c["used_mb"] or 0)) / 1024, 1)} for c in found]
    top = max(gpus, key=lambda g: g["vram_gb"])
    return {"ok": True, "gpus": gpus, "vram_gb": top["vram_gb"], "name": top["name"],
            "vendor": "amd",
            "busy_note": ("An AMD card: the bench measured NVIDIA cards only, so its "
                          "advice for this size is a starting point, not a measurement."),
            "ram_gb": _host_ram_gb()}


async def detect_gpu() -> dict:
    """Probe the Curatarr HOST's GPU via nvidia-smi (user-triggered only).

    Only meaningful when Ollama runs on this same machine — the wizard says
    so and offers a manual VRAM picker for remote Ollama boxes. Returns
    ``{"ok": True, "gpus": [{"name", "vram_gb", "free_gb"}], "vram_gb":
    <largest>, "name": <its name>, "busy_note": str|None}`` or ``{"ok": False,
    "error": str}`` — never raises. ``free_gb`` is what the card has free
    right now: a game or a second program holding VRAM shrinks the card the
    models actually get, so the wizard names it instead of recommending a
    model that will only fit once that program is gone.
    """
    import asyncio
    import subprocess
    from src.winproc import NO_WINDOW
    try:
        # A thread, not asyncio.create_subprocess_exec: on Windows the event
        # loop uvicorn --reload runs is a SelectorEventLoop, which has no
        # subprocess support — the call raised NotImplementedError, whose
        # message is empty, and the probe answered with a blank error.
        proc = await asyncio.to_thread(
            subprocess.run,
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, timeout=8, **NO_WINDOW)
        out, err = proc.stdout, proc.stderr
        if proc.returncode != 0:
            # The host's own output stays in the server log, not in the
            # response (same rule as the connection tests).
            logger.warning("[setup] nvidia-smi exited %s: %s", proc.returncode,
                           (err or out).decode(errors="replace").strip()[:500])
            return {"ok": False, "error": "nvidia-smi failed — see the server "
                    "log. Pick the VRAM manually."}
        gpus = []
        for line in out.decode(errors="replace").splitlines():
            parts = line.rsplit(",", 2)
            if len(parts) != 3:
                continue
            try:
                gpus.append({"name": parts[0].strip(),
                             "vram_gb": round(float(parts[1].strip()) / 1024, 1),
                             "free_gb": round(float(parts[2].strip()) / 1024, 1)})
            except ValueError:
                continue
        if not gpus:
            return {"ok": False, "error": "nvidia-smi reported no GPU"}
        top = max(gpus, key=lambda g: g["vram_gb"])
        held = round(top["vram_gb"] - top["free_gb"], 1)
        # A desktop takes ~0.5-1.5 GB; more than 3 GB held means another
        # program (a game, a loaded model) is using the card right now.
        busy = (f"{held:.0f} GB of the {top['vram_gb']:.0f} GB are in use right "
                f"now — if a game or another model holds them, the curator only "
                f"gets the rest while that runs.") if held > 3 else None
        return {"ok": True, "gpus": gpus, "vram_gb": top["vram_gb"],
                "name": top["name"], "busy_note": busy, "ram_gb": _host_ram_gb()}
    except FileNotFoundError:
        # No NVIDIA driver: an AMD card reads from sysfs / amd-smi instead.
        amd = await asyncio.to_thread(_amd_cards)
        if amd:
            return amd
        return {"ok": False, "error": "No card found: neither nvidia-smi nor an AMD card "
                "(amdgpu in sysfs, amd-smi) on this host. Pick the VRAM manually."}
    except Exception as e:
        logger.warning("[setup] nvidia-smi could not be run: %s: %s",
                       type(e).__name__, e)
        return {"ok": False, "error": "nvidia-smi could not be run — see the "
                "server log. Pick the VRAM manually."}


async def warmup_check(ollama_endpoint: str, model: str) -> dict:
    """Generate a few tokens, then read /api/ps: does the model actually run
    on the GPU, and how fast?

    A model that does not quite fit VRAM runs silently part-on-CPU and the
    whole app just feels broken-slow — this is the enforcement behind the
    catalog's approximate size figures. Verdicts: ``ok`` / ``cpu_spill``
    (>10% of the weights off-GPU) / ``slow`` (fully resident but under
    5 tok/s). The first call includes model LOAD time, reported separately
    so a one-off 60s load is not misread as generation speed.
    """
    import time
    try:
        timeout = httpx.Timeout(connect=10.0, read=300.0, write=10.0, pool=10.0)
        async with httpx.AsyncClient(verify=tls_context(), timeout=timeout) as client:
            t0 = time.monotonic()
            # /api/chat with think off: the path every curator call takes.
            # /api/generate measured the 2026-10 gemma4:31b weights at 10.5
            # tok/s against 33.0 through chat, and a thinking-capable model
            # spends a generate call on its thinking channel.
            r = await client.post(f"{ollama_endpoint}/api/chat", json={
                "model": model,
                "messages": [{"role": "user", "content": "Reply with one short sentence: ready."}],
                "stream": False,
                "think": False,
                "options": {"num_predict": 32},
            })
            r.raise_for_status()
            wall_s = round(time.monotonic() - t0, 1)
            d = r.json()
            tok_s = None
            if d.get("eval_count") and d.get("eval_duration"):
                tok_s = round(d["eval_count"] / (d["eval_duration"] / 1e9), 1)
            load_s = round((d.get("load_duration") or 0) / 1e9, 1)

            cpu_percent = None
            ps = await client.get(f"{ollama_endpoint}/api/ps")
            for m in (ps.json().get("models") or []):
                mname = m.get("name") or m.get("model") or ""
                if mname == model or mname.startswith(model + ":"):
                    size, vram = m.get("size") or 0, m.get("size_vram") or 0
                    if size:
                        cpu_percent = max(0, round(100 * (1 - vram / size)))
                    break

            verdict = "ok"
            if cpu_percent is not None and cpu_percent > 10:
                verdict = "cpu_spill"
            elif tok_s is not None and tok_s < 5:
                verdict = "slow"
            return {"ok": True, "verdict": verdict, "cpu_percent": cpu_percent,
                    "tokens_per_s": tok_s, "load_s": load_s,
                    "first_response_s": wall_s}
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return {"ok": False, "error": f"Could not connect to Ollama at "
                f"{ollama_endpoint}. Is it running?"}
    except httpx.HTTPStatusError as e:
        logger.info("[setup] warm-up failed: %s", e)
        return {"ok": False, "error": f"Ollama answered HTTP {e.response.status_code} - "
                                      "is the model pulled?"}
    except Exception as e:
        logger.info("[setup] warm-up failed: %s", e)
        return {"ok": False, "error": "The warm-up did not complete - the log has the detail"}


async def model_exists(ollama_endpoint: str, model_name: str) -> bool:
    """Return True if *model_name* is already present in the local Ollama registry."""
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.get(f"{ollama_endpoint.rstrip('/')}/api/tags")
        if r.status_code != 200:
            return False
        local = [m["name"] for m in r.json().get("models", [])]
        # Normalise tag: treat missing tag as ":latest"
        def _norm(n: str) -> str:
            return n if ":" in n else f"{n}:latest"
        target = _norm(model_name)
        return target in [_norm(m) for m in local]
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _safe_print(f"\n  ⚠️  Could not connect to Ollama at {ollama_endpoint}. Is it running?", flush=True)
        return False
    except httpx.HTTPError as e:
        logger.debug("model_exists(%s): Ollama unreachable: %s", model_name, e)
        return False
    except Exception as e:
        # A bug here (an /api/tags entry without "name", say) read as "not
        # present" and silently re-pulled gigabytes.
        logger.warning("model_exists(%s) failed: %s: %s", model_name, type(e).__name__, e)
        return False


async def pull_ollama_model(ollama_endpoint: str, model_name: str) -> bool:
    """
    Pull *model_name* from the Ollama registry, streaming progress to stdout.
    Returns True on success.
    """
    import json as _json

    _safe_print(f"  ⬇️  Pulling {model_name} …", flush=True)
    try:
        # No read-timeout — large models can take many minutes to download.
        async with httpx.AsyncClient(verify=tls_context(), timeout=httpx.Timeout(connect=30, read=None, write=30, pool=30)) as client:
            async with client.stream(
                "POST",
                f"{ollama_endpoint.rstrip('/')}/api/pull",
                json={"name": model_name, "stream": True},
            ) as resp:
                if resp.status_code != 200:
                    # Pass 97: log status code only, never the response body.
                    # Ollama errors should be benign here but defense in depth.
                    logger.error("pull %s: HTTP %s", model_name, resp.status_code)
                    return False

                last_status = ""
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        data = _json.loads(line)
                    except ValueError:   # a partial / non-JSON progress line
                        continue

                    if data.get("error"):
                        logger.error("pull %s: %s", model_name, data["error"])
                        return False

                    status = data.get("status", "")
                    total = data.get("total", 0)
                    completed = data.get("completed", 0)

                    if total and completed:
                        pct = int(100 * completed / total)
                        gb_done = completed / 1_073_741_824
                        gb_total = total / 1_073_741_824
                        line_str = f"\r  {status}: {pct}%  ({gb_done:.1f} GB / {gb_total:.1f} GB)    "
                        _safe_print(line_str, end="", flush=True)
                    elif status and status != last_status:
                        if last_status and total:
                            _safe_print()  # newline after progress bar
                        _safe_print(f"  {status}", flush=True)
                        last_status = status

                    if status == "success":
                        _safe_print()
                        return True

        # The stream ended without Ollama ever saying "success" — a dropped
        # connection, not a finished download (the same fix as create_model).
        logger.error("pull %s: stream ended without success", model_name)
        return False
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _safe_print(f"\n  ⚠️  Could not connect to Ollama at {ollama_endpoint}. Is it running?", flush=True)
        return False
    except Exception as e:
        logger.error("Failed to pull %s: %s", model_name, e)
        return False


async def create_bake(ollama_endpoint: str, name: str, base_model: str, system_prompt: str,
                      num_ctx: int = 8192) -> bool:
    """One curatarr-* bake via Ollama /api/create: True only on its "success"."""
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=300) as client:
            async with client.stream(
                "POST",
                f"{ollama_endpoint.rstrip('/')}/api/create",
                json={
                    # "model" is the current field; "name" is what older
                    # Ollama builds read.
                    "model": name,
                    "name": name,
                    "from": base_model,
                    "system": system_prompt,
                    "parameters": {
                        "temperature": 0.7,
                        "num_ctx": num_ctx,
                    },
                },
            ) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    logger.error("ollama create %s: HTTP %s — %s", name, resp.status_code, body.decode()[:200])
                    return False
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        import json as _json
                        data = _json.loads(line)
                        if data.get("error"):
                            logger.error("ollama create %s error: %s", name, data["error"])
                            return False
                        if data.get("status") == "success":
                            return True
                    except (ValueError, AttributeError):   # non-JSON / non-object line
                        continue
        # The stream ended without Ollama ever saying "success" — a dropped
        # connection, not a finished build. build_models.py used to print
        # "ready" for it.
        logger.error("ollama create %s: stream ended without success", name)
        return False
    except (httpx.ConnectError, httpx.ConnectTimeout):
        _safe_print(f"\n  ⚠️  Could not connect to Ollama at {ollama_endpoint}. Is it running?", flush=True)
        return False
    except Exception as e:
        logger.error("Failed to create %s: %s", name, e)
        return False


async def build_ollama_models(ollama_endpoint: str,
                               base_curator: str,
                               base_summarizer: str,
                               base_pitcher: str = None,
                               num_ctx: int = None,
                               with_embedding: bool = True,
                               embed_model: str = None) -> dict:
    """
    Create curatarr-curator and curatarr-summarizer via Ollama /api/create —
    plus curatarr-pitcher when *base_pitcher* is given (two-bake split: the
    deletion-run bake; same CURATOR_SYSTEM_PROMPT, different base). The
    pitcher is strictly optional: its pull/create failure never blocks the
    curator/summarizer builds.

    ``num_ctx``: the curator window to bake - the window of the host the
    bakes are for (ollama_hosts); default this process's. ``with_embedding``:
    pull the embedding model too - on a split install only the main host
    embeds. ``embed_model``: which one (default: the stored profile's - a
    database read, so callers on the event loop pass it).
    Returns {curator: ok/error, summarizer: ok/error[, pitcher: ok/error]}
    """
    results = {}

    # ── Step 0: ensure the embedding model is present ─────────────────────────
    # nomic-embed-text (settings.EMBEDDING_MODEL) powers the enrichment vector
    # step. Unlike the curatarr-* models it is NOT baked via /api/create — it
    # only needs to be pulled. Nothing else provisioned it, so a fresh or
    # reinstalled Ollama without it makes every /api/embeddings call 404 and
    # leaves every item vector_ready=0 (silently — the failure is only a
    # logger.warning). Pulled independently so a failure here doesn't block the
    # chat models and vice-versa.
    from src.config import settings as _settings
    # Ensure the model the runtime ACTUALLY uses (stored profile — v2-moe
    # after the migration; settings default on a fresh install).
    if embed_model:
        embed_model = embed_model.strip()
    else:
        try:
            from src.services.embed_service import effective_embedding_model
            embed_model = (effective_embedding_model() or "").strip()
        except Exception:
            embed_model = (_settings.EMBEDDING_MODEL or "").strip()
    if embed_model and with_embedding:
        if await model_exists(ollama_endpoint, embed_model):
            _safe_print(f"  ✓  {embed_model} already present — skipping pull", flush=True)
            results["embedding"] = True
        else:
            results["embedding"] = await pull_ollama_model(ollama_endpoint, embed_model)
            if not results["embedding"]:
                _safe_print(f"  ⚠️  Pull failed for embedding model {embed_model} — "
                      "enrichment vectors will NOT be generated", flush=True)

    # ── Step 1: ensure base models are present ────────────────────────────────
    for model in dict.fromkeys([base_curator, base_summarizer]):  # deduplicate
        if await model_exists(ollama_endpoint, model):
            _safe_print(f"  ✓  {model} already present — skipping pull", flush=True)
        else:
            ok = await pull_ollama_model(ollama_endpoint, model)
            if not ok:
                _safe_print(f"  ❌  Pull failed for {model} — cannot continue", flush=True)
                results["curator"] = False
                results["summarizer"] = False
                return results

    # ── Step 2: bake system prompts into curatarr-* models ───────────────────
    # The curator bakes (curator, pitcher) carry the window every curator
    # request sends. They used to bake 8192 under 16384 requests, so any call
    # that forgot num_ctx (the monologue did, once) silently reloaded the
    # whole model at the other size. The summariser's calls never pass
    # num_ctx and run on its baked 8192, as before.
    from src.services.llm_utils import CURATOR_NUM_CTX
    curator_ctx = int(num_ctx or CURATOR_NUM_CTX)

    async def create_model(name: str, base_model: str, system_prompt: str,
                           num_ctx: int = 8192) -> bool:
        return await create_bake(ollama_endpoint, name, base_model, system_prompt, num_ctx)

    logger.info("Building curatarr-curator from %s...", base_curator)
    results["curator"] = await create_model(
        "curatarr-curator", base_curator, CURATOR_SYSTEM_PROMPT, curator_ctx
    )

    logger.info("Building curatarr-summarizer from %s...", base_summarizer)
    results["summarizer"] = await create_model(
        "curatarr-summarizer", base_summarizer, SUMMARIZER_SYSTEM_PROMPT
    )

    # ── Step 3 (optional): the deletion-run pitcher bake ─────────────────────
    # Same persona prompt as the curator ON PURPOSE (one voice, v1 — observe
    # live before adding pitcher-specific rules). Pull + create are isolated:
    # a missing/failed pitcher leaves curator/summarizer results untouched.
    if base_pitcher:
        if await model_exists(ollama_endpoint, base_pitcher):
            _safe_print(f"  ✓  {base_pitcher} already present — skipping pull", flush=True)
            pulled = True
        else:
            pulled = await pull_ollama_model(ollama_endpoint, base_pitcher)
            if not pulled:
                _safe_print(f"  ⚠️  Pull failed for pitcher base {base_pitcher} — "
                      "deletion runs will fall back to the curator bake", flush=True)
        if pulled:
            logger.info("Building curatarr-pitcher from %s...", base_pitcher)
            results["pitcher"] = await create_model(
                "curatarr-pitcher", base_pitcher, CURATOR_SYSTEM_PROMPT, curator_ctx
            )
        else:
            results["pitcher"] = False

    return results


async def build_pitcher_bake(ollama_endpoint: str, base_pitcher: str, num_ctx: int) -> bool:
    """Only curatarr-pitcher, from *base_pitcher* (pulled when missing): the
    bell's deletion-model switch. The curator and the summariser bakes stay
    as they are - a rebuild there is the owner's call (model_autobuild). On
    failure the old pitcher bake stays, /api/create only replaces on success."""
    if not await model_exists(ollama_endpoint, base_pitcher):
        if not await pull_ollama_model(ollama_endpoint, base_pitcher):
            logger.error("pitcher switch: pull of %s failed", base_pitcher)
            return False
    logger.info("Building curatarr-pitcher from %s...", base_pitcher)
    return await create_bake(ollama_endpoint, "curatarr-pitcher", base_pitcher,
                             CURATOR_SYSTEM_PROMPT, int(num_ctx))


# ── SETUP QUESTIONS SCHEMA ────────────────────────────────────────────────────

SETUP_FIELDS = [
    {
        "id": "plex_url",
        "label": "Plex Server URL",
        "placeholder": "http://192.168.1.100:32400",
        "required": True,
        "help": "The local address of your Plex Media Server.",
        "test": "plex",
        "category": "plex",
    },
    {
        "id": "plex_token",
        "label": "Plex Auth Token",
        "placeholder": "xxxxxxxxxxxxxxxxxxxx",
        "required": True,
        "help": "Find it at plex.tv → Account → Plex Media Server → your server → (i) → XML.",
        "category": "plex",
        "secret": True,
    },
    {
        "id": "media_server_type",
        "label": "Media server",
        "placeholder": "plex",
        "required": False,
        "help": "plex or jellyfin. One media server per install.",
        "category": "media_server",
    },
    {
        "id": "jellyfin_url",
        "label": "Jellyfin Server URL",
        "placeholder": "http://192.168.1.100:8096",
        "required": False,
        "help": "The local address of your Jellyfin server (10.9 or newer).",
        "test": "jellyfin",
        "category": "jellyfin",
    },
    {
        "id": "jellyfin_api_key",
        "label": "Jellyfin API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "help": "Dashboard → API Keys → +. Curatarr reads the library and every member's plays with it.",
        "category": "jellyfin",
        "secret": True,
    },
    {
        "id": "ollama_endpoint",
        "label": "Ollama Endpoint",
        "placeholder": "http://localhost:11434",
        "required": True,
        "default": "http://localhost:11434",
        "help": "Where Ollama is running. Usually localhost:11434.",
        "test": "ollama",
        "category": "ollama",
    },
    {
        "id": "base_curator_model",
        "label": "Curator base model",
        "placeholder": "gemma4:31b",
        "required": True,
        "default": "gemma4:31b",
        "help": "Large model for chat and recommendations. Must be pulled in Ollama.",
        "category": "ollama",
        "type": "model_select",
    },
    {
        "id": "wrapup_openings",
        "label": "Anime openings in the Wrap-Up",
        "required": False,
        "default": False,
        "type": "toggle",
        "help": ("An anime's slide plays its opening, from animethemes.moe. Sent: the anime's AniList "
                 "id, nothing else (docs/EXTERNAL_SERVICES.md)."),
        "category": "metadata",
    },
    {
        "id": "wrapup_characters",
        "label": "Characters and scenes in the Wrap-Up",
        "required": False,
        "default": True,
        "type": "toggle",
        "help": ("A title's slide shows its characters as AniList draws them, or its scenes from "
                 "TMDB - never a cast photo. Sent: the AniList or TMDB id (docs/EXTERNAL_SERVICES.md)."),
        "category": "metadata",
    },
    {
        "id": "llm_cpu_lane",
        "label": "Keep working when the GPU is busy",
        "required": False,
        "default": True,
        "type": "toggle",
        "help": ("While another program holds the graphics card, background work — enrichment, "
                 "lyrics profiles, memory extraction — runs on the processor instead of stopping. "
                 "A conversation still needs the card back."),
        "category": "ollama",
    },
    {
        "id": "llm_cpu_threads",
        "label": "Processor threads for that work",
        "required": False,
        "default": 6,
        "type": "number",
        "help": ("Six measured as fast as twelve: generation is limited by memory bandwidth, not "
                 "cores, so the rest stays with whatever is holding the card."),
        "category": "ollama",
    },
    {
        "id": "llm_cpu_min_free_mb",
        "label": "Free memory that work needs (MB)",
        "required": False,
        "default": 12000,
        "type": "number",
        "help": ("One summariser run measured 9.7 GB of RAM. Below this much free the "
                 "background work waits instead of pushing the machine into swap."),
        "category": "ollama",
    },
    {
        "id": "gpu_pressure_gate",
        "label": "Notice when another program holds the GPU",
        "required": False,
        "default": True,
        "type": "toggle",
        "help": ("Treat a graphics card saturated by something other than Ollama like a running "
                 "game. Off means Curatarr competes for it."),
        "category": "ollama",
    },
    {
        "id": "base_summarizer_model",
        "label": "Summarizer base model",
        "placeholder": "granite4.1:8b",
        "required": True,
        "default": "granite4.1:8b",
        "help": "Fast model for metadata structuring. granite4.1:8b recommended — see docs/BENCHMARKS.md.",
        "category": "ollama",
        "type": "model_select",
    },
    {
        "id": "embedding_model",
        "label": "Embedding model",
        "placeholder": "nomic-embed-text-v2-moe",
        "required": False,
        "help": "Vector-store embedder. Changing it later means rebuilding the corpus.",
        "category": "ollama",
    },
    {
        "id": "enable_pitcher",
        "label": "Dedicated deletion judge (two-bake split)",
        "placeholder": "",
        "required": False,
        "help": "A second bake that only judges deletions - more precise and faster at pitches; needs its own VRAM while it runs.",
        "category": "ollama",
    },
    {
        "id": "base_pitcher_model",
        "label": "Judge model",
        "placeholder": "gemma4:12b",
        "required": False,
        "help": "Base model for the deletion judge bake.",
        "category": "ollama",
    },
    {
        "id": "tmdb_api_key",
        "label": "TMDB API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "help": "Free at themoviedb.org/settings/api. Needed for movie + series metadata.",
        "used_for": ["movie", "show"],
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "omdb_api_key",
        "label": "OMDB API Key",
        "placeholder": "xxxxxxxx",
        "required": False,
        "help": "Optional. Free at omdbapi.com (1000 req/day). Adds Rotten Tomatoes scores, awards, and richer plot descriptions.",
        "used_for": ["movie", "show"],
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "lastfm_api_key",
        "label": "Last.fm API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "help": "Free at last.fm/api. Needed for music tags and similar artist data. MusicBrainz works without a key.",
        "used_for": ["music"],
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "spotify_client_id",
        "label": "Spotify Client ID",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "help": "Free at developer.spotify.com → Create App. Enables Spotify genre enrichment — no user login needed (Client Credentials flow).",
        "used_for": ["music"],
        "category": "metadata",
        "test": "spotify",
    },
    {
        "id": "spotify_client_secret",
        "label": "Spotify Client Secret",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "help": "From the same Spotify Developer App as the Client ID above.",
        "used_for": ["music"],
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "listenbrainz_token",
        "label": "ListenBrainz user token",
        "placeholder": "free account - listenbrainz.org/settings",
        "required": False,
        "help": "Global listener counts for music deletion debates. Required by ListenBrainz since it auth-locked its API.",
        "category": "metadata",
    },
    {
        "id": "soulsync_url",
        "label": "SoulSync URL",
        "placeholder": "http://192.168.1.100:12279",
        "required": False,
        "help": "Optional. A SoulSync instance on your LAN adds a second music-metadata opinion. Read-only — Curatarr never triggers its downloads.",
        "used_for": ["music"],
        "category": "metadata",
    },
    {
        "id": "soulsync_api_key",
        "label": "SoulSync API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "shoko_url",
        "label": "Shoko URL",
        "placeholder": "http://192.168.1.100:8111",
        "required": False,
        "help": "Optional. A Shoko Server on your LAN gets every anime episode you finish reported as watched, with the day you watched it.",
        "used_for": ["anime"],
        "category": "metadata",
    },
    {
        "id": "shoko_api_key",
        "label": "Shoko API Key",
        "placeholder": "one key per Shoko user, comma-separated",
        "required": False,
        "category": "metadata",
        "secret": True,
    },
    {
        "id": "radarr_url",
        "label": "Radarr URL",
        "placeholder": "http://192.168.1.100:7878",
        "required": False,
        "help": "Only needed for movie library management and deletion proposals.",
        "used_for": ["movie"],
        "category": "arr",
    },
    {
        "id": "radarr_api_key",
        "label": "Radarr API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "category": "arr",
        "secret": True,
    },
    {
        "id": "sonarr_url",
        "label": "Sonarr URL",
        "placeholder": "http://192.168.1.100:8989",
        "required": False,
        "help": "Needed for TV series and anime library management.",
        "used_for": ["show", "anime"],
        "category": "arr",
    },
    {
        "id": "sonarr_api_key",
        "label": "Sonarr API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "category": "arr",
        "secret": True,
    },
    {
        "id": "lidarr_url",
        "label": "Lidarr URL",
        "placeholder": "http://192.168.1.100:8686",
        "required": False,
        "help": "Needed for music library management.",
        "used_for": ["music"],
        "category": "arr",
    },
    {
        "id": "lidarr_api_key",
        "label": "Lidarr API Key",
        "placeholder": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "required": False,
        "category": "arr",
        "secret": True,
    },
]
