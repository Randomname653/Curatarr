"""
Curatarr - Configuration
Loaded from .env (written by Setup Wizard on first run).
"""

import time
from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import field_validator, HttpUrl
from pydantic.types import SecretStr
from typing import Literal, Optional

from src.paths import ROOT, ENV_FILE


# OpenSubtitles: one API key per APPLICATION is their rule; an app that makes
# its users create their own key gets banned (their getting-started page).
# This is Curatarr's consumer key, shipped like any client app's; each user
# signs in with their own OpenSubtitles account, and downloads count against
# that account. A user's own OPENSUBTITLES_API_KEY in .env is ignored and
# dropped on the next Settings save.
OPENSUBTITLES_APP_KEY = "nj9z0I8feXIvuGCcUtZS3rIyPYP37IlZ"


# service -> (monotonic time the pause ends, the key it was paused for).
# A service whose answer says this key cannot be served (Last.fm's "Pro
# required", a refused key) is held back for a while: every "no key, skip"
# path then covers it, instead of each title waiting on a call that cannot
# succeed. A new key lifts the pause at once.
_PAUSED: dict = {}


def pause_service(service_id: str, value: str, seconds: float) -> None:
    _PAUSED[service_id] = (time.monotonic() + seconds, value)


def _paused(service_id: str, value: str) -> bool:
    p = _PAUSED.get(service_id)
    return bool(p) and p[1] == value and time.monotonic() < p[0]


class Settings(BaseSettings):
    # ── App ──────────────────────────────────────────────────────────────────
    APP_NAME: str = "Curatarr"
    # Beta: feature-complete enough to run a household, not
    # stable enough to promise anything. One declaration only —
    # the file headers deliberately carry no version.
    VERSION: str = "2.1.0"
    # HOST is the BIND address only (0.0.0.0 = serve the LAN, intentional for
    # the multi-user household). It is NOT a navigable origin — browser-facing
    # defaults (PLEX_REDIRECT_URI, CORS_ORIGINS) stay localhost-based and must
    # be overridden together with PORT if that ever changes.
    HOST: str = "0.0.0.0"  # nosec B104 - a LAN-shared household server binds LAN by design (see SECURITY.md)
    PORT: int = 8000
    DEBUG: bool = False
    FIRST_RUN: bool = True   # set to False by setup wizard after completion

    # ── Security ─────────────────────────────────────────────────────────────
    JWT_SECRET: Optional[SecretStr] = None

    # ── Database ─────────────────────────────────────────────────────────────
    # Anchored to the repo/app root (src/paths.py) so the app works from ANY
    # working directory — tray launcher, autostart shortcut, frozen build.
    DATABASE_URL: str = f"sqlite:///{(ROOT / 'data' / 'curatarr.db').as_posix()}"
    CHROMADB_PATH: str = str(ROOT / "data" / "chromadb")
    ENRICHMENT_CACHE: str = str(ROOT / "data" / "cache" / "enrichment.db")

    @field_validator("DATABASE_URL", "CHROMADB_PATH", "ENRICHMENT_CACHE", mode="after")
    @classmethod
    def _anchor_relative_paths(cls, v: str) -> str:
        """Re-anchor RELATIVE overrides from an old .env ("./data/…") to ROOT.
        Absolute user overrides pass through untouched."""
        if v.startswith("sqlite:///"):
            p = v[len("sqlite:///"):]
            if not Path(p).is_absolute():
                return f"sqlite:///{(ROOT / p.removeprefix('./')).as_posix()}"
            return v
        if v and not Path(v).is_absolute():
            return str(ROOT / v.removeprefix("./"))
        return v

    # ── Plex ─────────────────────────────────────────────────────────────────
    PLEX_URL: Optional[HttpUrl] = None
    PLEX_TOKEN: Optional[SecretStr] = None
    # The historical shared default, kept for installs that never had their
    # own: the setup wizard writes a random per-install id on a FRESH install
    # (setup_wizard._plex_client_id) and leaves an established one alone.
    PLEX_CLIENT_ID: str = "Curatarr"
    PLEX_REDIRECT_URI: HttpUrl = "http://localhost:8000"

    # ── Media server choice (docs/JELLYFIN_DESIGN.md) ───────────────────────
    # Exactly one media server per running install. Unset = Plex, which every
    # install before Jellyfin support runs. Jellyfin support is being built:
    # its read path exists, nothing switches to it yet.
    MEDIA_SERVER_TYPE: Optional[Literal["plex", "jellyfin"]] = None
    JELLYFIN_URL: Optional[HttpUrl] = None
    JELLYFIN_API_KEY: Optional[SecretStr] = None
    # How often the live sessions are read (history tier A): a play is seen
    # when its session ends past 80 %. Backs off to 5 min after a quiet day.
    JELLYFIN_SESSION_POLL_S: int = 45
    # Plex: how often to look whether a play ended, so its history is fetched
    # within minutes instead of at the daily sync (services/plex_sessions).
    # Tripled when nothing played for an hour; 0 = off.
    PLEX_SESSION_POLL_S: int = 300

    @field_validator("PLEX_URL", "JELLYFIN_URL", "MEDIA_SERVER_TYPE", mode="before")
    @classmethod
    def _blank_optional_url_is_none(cls, v):
        # A hand-edited (or older-wizard-written) ``PLEX_URL=`` used to fail
        # HttpUrl parsing and brick startup with a validation error. Blank
        # means unset - the setup wizard, not a traceback, handles unset.
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("OLLAMA_ENDPOINT", "PLEX_REDIRECT_URI", "PLEX_CLIENT_ID", mode="before")
    @classmethod
    def _blank_url_falls_back_to_default(cls, v, info):
        if isinstance(v, str) and not v.strip():
            return cls.model_fields[info.field_name].default
        return v

    # ── Ollama ───────────────────────────────────────────────────────────────
    OLLAMA_ENDPOINT: HttpUrl = "http://localhost:11434"
    # ── Model names — set these in .env, do not edit here ────────────────────
    # Baked modelfile names (created by python build_models.py)
    CURATOR_MODEL: str = "curatarr-curator"
    SUMMARIZER_MODEL: str = "curatarr-summarizer"
    # Legacy fallback only — the ACTIVE model lives in the app_state embedding
    # profile (embed_service.effective_embedding_model). Default = the v2
    # stack so a fresh install never builds the retired v1 corpus.
    EMBEDDING_MODEL: str = "nomic-embed-text-v2-moe"
    # Route deletion proposals through the 4-pillar LLM judge
    # (src/services/pillars.py) instead of the legacy taste-mismatch pitch.
    # ON by default — this is the intended mode; the legacy pitch is only a
    # fallback for constrained setups (the wizard's write_env doesn't emit
    # this key, so a fresh install gets THIS value, not .env.example's).
    PILLARS_ENABLED: bool = True
    # Where a chat turn's context goes (services/chat_prompt.LAYOUTS):
    # "classic" in the system message, "cache" in front of the user's newest
    # message so the system message and the history stay the same turn to
    # turn and Ollama's prompt cache can keep them. Experimental: "classic".
    CHAT_PROMPT_LAYOUT: str = "classic"
    # Open deletion proposals each category keeps (recommendations_engine's
    # pool): the Deletions view pages through them ten at a time, and a run
    # judges only as many new titles as the pool lacks. Clamped to 10-200.
    DELETION_POOL_SIZE: int = 50
    # Where the designer's collections show as rows on Plex: "all" = the
    # owner's home and every other account's home (Plex has no per-account
    # choice), "owner" = the owner's home only, "off" = only in the
    # library's Collections tab. The library's Recommended tab shows them
    # unless "off".
    COLLECTIONS_ON_HOME: str = "all"
    # Autonomous self-learning: capture generalizable curation principles from
    # the owner's DEBATES with the curator (shadow), novelty-check them, and
    # inject the ACTIVE ones into the judge. On by default — a captured
    # principle stays 'shadow' (surfaced, not affecting judgments) until the
    # owner promotes it, so this is safe on a fresh install. See
    # src/services/curator_principles.py.
    PRINCIPLES_ENABLED: bool = True
    # Once you trust the shadow captures, flip this on to let NEW / REFINEMENT
    # principles activate AUTOMATICALLY (a CONTRADICTION always waits for you).
    # Off by default — the supervised shadow rollout comes first.
    PRINCIPLE_AUTO_ACTIVATE: bool = False
    # Primary models — .env is the single source of truth.
    # Defaults here are only used when .env has no entry.
    BASE_CURATOR_MODEL: str = "gemma4:31b"         # chat + recommendations
    BASE_SUMMARIZER_MODEL: str = "gemma4:12b"   # enrichment + memory extraction
    # Two-bake split (benchmark, tests/benchmarks/model_baselines.csv):
    # qwen3.8:27b won the pipeline bench (metadata-anchored pitches, collision
    # flagging, data-bound refusals, 3.1s vs 7.5s median at 16k ctx; pillar
    # stresstest 100% GREEN) but lost the chat bench (sycophancy + anchor-less
    # confabulation) — so it serves ONLY the deletion run (judge + pitch
    # monologue) as a dedicated bake, while the curator bake keeps chat and
    # everything else. Empty PITCHER_MODEL = split disabled: deletion runs use
    # the curator bake (graceful degradation for installs without the bake).
    # The 4090 (24 GB) can never co-host both bakes — llm_priority's
    # evict_others choreographs the swaps.
    # The recommended base is gemma4:12b. On all 103 bench
    # titles it agrees with the gemma4:31b reference on 80 % of verdicts
    # (qwen3.8: 69 %), cuts a title the 31b keeps hard once (qwen3.8: 4x),
    # scores higher in the blind judge pass with no rule breaks, and needs
    # 9 GB instead of 18 at 2.2 s a verdict. It too failed the chat bench.
    # The default HERE stays qwen3.8:27b on purpose: it only applies to an
    # .env without the line, i.e. installs that run a qwen3.8 pitcher bake
    # today, and an update must not change their configured base under
    # them. New installs get the 12b from the setup (which always writes
    # the line); existing ones are offered the switch once in the bell
    # (notifications._pitcher_switch_items).
    PITCHER_MODEL: str = ""
    # Which hosts bake and use the deletion model on a split install: "main"
    # (this server), "pc" (the node) or "main,pc". Blank = the PC, the rule
    # before this existed (ollama_hosts.pitcher_hosts). A host without one
    # judges with its own curator.
    PITCHER_HOSTS: str = ""
    BASE_PITCHER_MODEL: str = "qwen3.8:27b"
    # ── Why granite4.1:8b again (after Phase A briefly used 3b)? ──────────
    # Phase A (finale, single v5 prompt, 200 items × 4 models)
    # picked granite4.1:3b based on best curated pass-rate at the time.
    # Phase A3 (three-round A/B/C bench, v5.1/v5.2/v5.3 × 3
    # models × 100 items, see the tournament_round2 report)
    # showed granite4.1:8b + v5.2 (with the new NO-FILL rule) is the more
    # stable production combination:
    #   - 98% pass-rate median across R1/R2/R3
    #   - 0% cast hallucinations
    #   - 2.1pp std-dev (lowest of all 9 combos)
    #   - 14s p50 (slower than 3b but acceptable)
    # The VRAM trade-off (~7GB vs 3GB for 3b) is handled by the existing
    # llm_priority.py eviction policy — when Curator becomes active the
    # Summarizer is evicted cleanly within ~1s. Defense layers (Idea-A
    # archetype blacklist + Idea-C number self-correction loop) stay.
    # gemma4:12b replaced it (preferred over granite4.1:8b in 63 %
    # of blind pairwise comparisons on the summariser bench, half the errors);
    # gemma4:e4b and qwen3.5:4b are the small-card tiers (model_catalog).
    # Backup models — defined in .env for easy switching, not yet used in code.
    BACKUP_CURATOR_MODEL: str = "laguna-xs.2:q4_K_M"
    BACKUP_SUMMARIZER_MODEL: str = "granite4.1:3b"   # speed fallback / VRAM-constrained mode
    # ── Hardware profile ───────────────────────────────────────────────────
    # "large" is the tuned default: a 27-31B curator on a 24 GB card, 16k
    # context. "small" is for 8B-14B quantised curators on 8-12 GB cards: an
    # 8k context by default, and the judge gets a compact checklist version
    # of the pillar constitution (pillars.PILLAR_CONSTITUTION_COMPACT) that
    # small models follow more reliably than the full prose. Pillar III does
    # not depend on either — the deletion loop enforces it in Python.
    LLM_PROFILE: str = "large"
    # Curator context window in tokens. 0 = the profile's default (16384 for
    # "large", benchmarked on a 4090 with nomic resident; 8192 for "small").
    # Every curator call sends the SAME value: a mismatch between two calls
    # reloads the model. Run `python build_models.py` after changing it so the
    # baked default matches too.
    CURATOR_NUM_CTX: int = 0
    # Curator layers placed on the GPU. 99 = all of them (the default: a
    # partly offloaded 20 GB curator is too slow to chat with). -1 = let Ollama
    # decide — on a card that cannot hold the model plus its context, Ollama
    # then splits it across GPU and CPU instead of failing to load it at all.
    CURATOR_NUM_GPU: int = 99
    # Summariser layers placed on the GPU, the same switch. 99 = all of them;
    # -1 = let Ollama split. The wizard writes -1 when the picked summariser
    # does not fit the card whole (gemma4:e4b / qwen3.5:4b on a 4-6 GB card
    # with RAM offload): with all layers pinned, llama.cpp's fit step aborts
    # instead of offloading. The CPU lane (llm_lane) still overrides it.
    SUMMARIZER_NUM_GPU: int = 99
    # When True, <think>...</think> blocks are stripped from LLM responses.
    # Set False — current models (gemma4:12b, gemma4:31b) do not emit think blocks.
    # Keep this flag so switching to a reasoning model only requires an .env change.
    LLM_THINK_TAGS: bool = False
    # Max concurrent big-model (curator) generations across the WHOLE server.
    # A single GPU can only run one without spilling to CPU, so the default 1
    # serializes chat + recommendations + proactive + verification: a second
    # user (or job) queues for the slot instead of dragging every response to
    # a crawl. Raise only if the host has VRAM for parallel big generations.
    MAX_CONCURRENT_CURATOR: int = 1

    # ── ARR Services ─────────────────────────────────────────────────────────
    RADARR_URL: Optional[str] = None
    RADARR_API_KEY: Optional[str] = None
    SONARR_URL: Optional[str] = None
    SONARR_API_KEY: Optional[str] = None
    LIDARR_URL: Optional[str] = None
    LIDARR_API_KEY: Optional[str] = None
    # Read timeout for a FULL library listing (/api/v1/artist, /api/v3/movie,
    # /api/v3/series): the time an arr may take to start and keep streaming.
    # Lidarr computes per-artist statistics first — slow on a large
    # artist list — so the old 60-90 s budgets failed every time on a big
    # library. Connecting still fails within 10 s, so a down arr is quick.
    ARR_LISTING_TIMEOUT_S: int = 240

    # ── Metadata APIs ────────────────────────────────────────────────────────
    TMDB_API_KEY: Optional[str] = None
    # OpenSubtitles (api.opensubtitles.com v1) — the fallback when a title has
    # no downloadable sidecar track. Free tiers are tiny (5/day anonymous,
    # 10-20 with a login); a VIP account raises it to 1000/day, which is what
    # makes this usable for whole scans. USERNAME/PASSWORD are only needed to
    # claim an account's quota: with the key alone you get the anonymous tier.
    # Keep the daily budget BELOW the account's real cap so a second consumer
    # (Bazarr et al.) sharing the account cannot be starved by us.
    # Optional self-hosted subtitle service (see subtitle_provider.py for the
    # HTTP contract). Nothing is bundled and no public archive is contacted —
    # leave unset unless you run one yourself; Curatarr works fine without it,
    # titles simply carry no dialogue line.
    SUBTITLE_PROVIDER_URL: Optional[str] = None
    SUBTITLE_PROVIDER_API_KEY: Optional[str] = None
    OPENSUBTITLES_API_KEY: Optional[str] = None   # retired: read by nothing (one key per app)
    OPENSUBTITLES_USERNAME: Optional[str] = None
    OPENSUBTITLES_PASSWORD: Optional[str] = None
    OPENSUBTITLES_DAILY_BUDGET: int = 400
    # MyAnimeList API v2 client id (a free app at myanimelist.net/apiconfig,
    # type "other"): anime scores, genres and the title search when AniList
    # misses. Without it MyAnimeList is not asked at all (services/mal_source.py;
    # Jikan, the keyless scraper, is gone).
    MAL_CLIENT_ID: Optional[str] = None
    OMDB_API_KEY: Optional[str] = None   # optional — free at omdbapi.com, 1000 req/day
    # Calls per UTC day before OMDb lookups wait for tomorrow (the free
    # tier's 1,000; a patron key allows more). 0 = no budget.
    OMDB_DAILY_LIMIT: int = 1000
    LASTFM_API_KEY: Optional[str] = None         # music tags + similar artists (optional)
    # Last.fm's terms cap an app at 50,000 calls a month and 2 a second (services/lastfm_budget);
    # 0 turns the monthly count off.
    LASTFM_MONTHLY_BUDGET: int = 45000
    # SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET were for genres from the
    # Spotify API; gone (its terms forbid feeding its content to an
    # AI model). An old .env line is ignored ("extra": "allow").
    # SoulSync (optional LAN neighbour): aggregated music metadata from its 10
    # enrichment workers (genres, last.fm tags/bio, external ids per artist +
    # album). Read-only consumer — Curatarr never triggers downloads.
    SOULSYNC_URL: Optional[str] = None           # e.g. http://192.168.1.100:8008
    SOULSYNC_API_KEY: Optional[str] = None       # sk_… from SoulSync settings
    # Shoko Server (optional LAN neighbour, the anime library manager): every
    # finished anime episode is reported there as watched, with the date it
    # was watched (services/shoko_sync.py). Shoko keeps watched state per
    # Shoko user and a key acts as its user, so the key field takes one key
    # per Shoko user, comma-separated; each is matched to a Curatarr user by
    # the Plex usernames set on that Shoko user. Without both, nothing runs.
    SHOKO_URL: Optional[str] = None              # e.g. http://192.168.1.100:8111
    SHOKO_API_KEY: Optional[str] = None
    # AniList: no key needed (public GraphQL)
    # MusicBrainz: no key needed
    # Plex login accepts only accounts the configured server knows (owner,
    # Plex Home users, shared friends); the FIRST account must be the server
    # owner. Without this, any plex.tv account created in a minute could log
    # in from the LAN. Off only if /accounts does not list a legit member.
    PLEX_LOGIN_REQUIRE_MEMBERSHIP: bool = True
    # A GPU saturated by something other than Ollama (an image-generation
    # job, a benchmark) counts as a game: LLM-heavy background work yields.
    GPU_PRESSURE_GATE: bool = True
    # While the GPU is held by something else, summariser-class work moves to
    # the processor instead of stopping (src/services/llm_lane.py). With
    # another GPU program on the card a summariser prompt still completes on
    # a few threads and never touches the GPU, while the large curator model
    # cannot even start its model server there.
    # Six threads are as fast as twelve (generation is memory-bandwidth
    # bound), so the rest of the CPU stays with whatever else is running.
    LLM_CPU_LANE: bool = True
    LLM_CPU_THREADS: int = 6
    # The lane costs memory, not only cores: a summariser run needs several
    # GB of system RAM (weights, KV cache and the mapped file pages), and
    # the program holding the card usually wants RAM too. Below this much free the lane stays
    # closed instead of pushing the machine into swap.
    LLM_CPU_MIN_FREE_MB: int = 12000
    # Poster cache on disk is unauthenticated by design (see image_proxy);
    # a total budget stops a LAN client from filling the disk with variants.
    IMAGE_CACHE_MAX_MB: int = 1024
    # ListenBrainz global popularity (music evidence). A free account token
    # is REQUIRED — LB locked these endpoints behind auth after AI-scraper
    # abuse ("you need to provide an Auth token"). listenbrainz.org/settings.
    LISTENBRAINZ_TOKEN: Optional[str] = None

    # ── Sync ─────────────────────────────────────────────────────────────────
    SYNC_ON_STARTUP: bool = True
    SYNC_INTERVAL_HOURS: int = 24

    # ── Binge detection ──────────────────────────────────────────────────────
    BINGE_EPISODE_THRESHOLD: int = 3      # episodes in ONE sitting = binge (sittings from the plays' own gaps)
    BINGE_SESSION_HOURS: int = 6          # a sitting that ended within this many hours still counts as "just now"
    BINGE_SERIES_PERCENT: float = 0.5     # >50% of season in 48h = binge

    # ── Enrichment & game-pause ──────────────────────────────────────────────
    # ENRICHMENT_TTL_DAYS / ENRICHMENT_REFRESH_BATCH_SIZE fed the retired TTL
    # refresh (profiles are invalidated by _source_hash / prompt version, not
    # by age). An old .env line is ignored ("extra": "allow").
    # ARR pre-enrichment batch: items per daily custodian run (arr_pre_enrich).
    # Each item takes ~15-25s (TMDB + LLM + embedding). 80 ≈ 20-30 min a day.
    ARR_PRE_ENRICH_BATCH: int = 80
    # Comma-separated extra game .exe names (e.g. "GameOne.exe,GameTwo.exe").
    # Tier-1 launcher signals and DB-classified processes are always checked first.
    EXTRA_GAME_PROCESSES: str = ""

    # ── CORS ─────────────────────────────────────────────────────────────────
    # Override via .env as JSON: CORS_ORIGINS=["http://myserver:8000"]
    CORS_ORIGINS: list = ["http://localhost:8000", "http://127.0.0.1:8000"]
    # Opt-in Host-header allow-list against DNS rebinding, comma-separated,
    # "*.example.com" wildcards allowed: ALLOWED_HOSTS=curatarr.lan,192.168.1.20
    # Empty = no Host check. A default list would lock out every install
    # reached by IP, hostname or proxy name. Loopback names always pass.
    ALLOWED_HOSTS: str = ""
    # Cloudflare Access at the origin (services/cf_access.py): requests under
    # these public names (comma-separated, "*.example.com" allowed) must carry
    # a valid Access token, so the reverse proxy can't be reached around
    # Cloudflare. Team = "<team>.cloudflareaccess.com", AUD = the Access
    # application's audience tag. LAN names are never checked.
    CF_ACCESS_HOSTS: str = ""
    CF_ACCESS_TEAM_DOMAIN: str = ""
    CF_ACCESS_AUD: str = ""

    # ── The gaming PC as a second machine (src/pc_agent.py, services/pc_host.py)
    # Curatarr on a NAS borrows the PC's card. The PC's tray runs an agent
    # that reports its processes and GPU, so game detection keeps working.
    # Both sides share PC_AGENT_TOKEN (16+ characters).
    # On the PC:   PC_AGENT_TOKEN, PC_AGENT_PORT, PC_AGENT_NOTIFY_URL (this
    #              Curatarr's LAN address, for the shutdown notice).
    # On the NAS:  PC_AGENT_TOKEN, PC_AGENT_URL (http://<pc>:<port>).
    PC_AGENT_TOKEN: Optional[SecretStr] = None
    # On the PC once Curatarr runs on the NAS: the tray starts only the agent
    # (no server, no database) and "Open Curatarr" opens PC_AGENT_NOTIFY_URL.
    PC_AGENT_ONLY: bool = False
    PC_AGENT_PORT: int = 11435
    # On the node: the name it reports (default: its computer name). The
    # server's Settings -> Maintenance can rename it for good.
    PC_AGENT_NAME: str = ""
    PC_AGENT_NOTIFY_URL: str = ""
    PC_AGENT_URL: str = ""
    # The PC's Ollama as a SECOND host (services/ollama_hosts.py). Set, and
    # with the agent reporting, chat / background curator work / enrichment
    # run on the PC while it is on and free, and on OLLAMA_ENDPOINT (the NAS)
    # otherwise; deletion runs wait for the PC; embeddings stay on
    # OLLAMA_ENDPOINT. The PC's card has its own profile (LLM_PROFILE,
    # CURATOR_NUM_CTX, CURATOR_NUM_GPU describe OLLAMA_ENDPOINT's).
    OLLAMA_PC_ENDPOINT: str = ""
    # Enrichment (the summariser) runs on OLLAMA_ENDPOINT's card; true lets
    # the node help: a second consumer takes items from the same queue on
    # its card while it is free and matches this server (node_match).
    ENRICH_ON_PC: bool = False
    # Deletion runs wait for the PC, but not forever: once it has not been
    # free for this many hours, the server judges with its own model, and
    # the PC re-judges those proposals when it is back. Negative: always
    # wait; 0: never wait.
    JUDGE_FALLBACK_HOURS: int = 72
    # use_mmap on every call to OLLAMA_ENDPOINT / to the node's Ollama
    # (ollama_hosts.OllamaHost.runner). Unset: Ollama decides. Ollama on
    # Linux loaded the summariser without mmap and kept a 4.5 GB copy in RAM
    # next to the one on the card (measured on a Linux host); true
    # makes those weights file pages the kernel can drop. Leave it unset for
    # Ollama on Windows with CUDA, where Ollama turns mmap off on purpose.
    OLLAMA_USE_MMAP: Optional[bool] = None
    PC_OLLAMA_USE_MMAP: Optional[bool] = None
    PC_LLM_PROFILE: str = "large"
    PC_CURATOR_NUM_CTX: int = 0
    PC_CURATOR_NUM_GPU: int = 99
    # SUMMARIZER_NUM_GPU for the node's summariser (ENRICH_ON_PC).
    PC_SUMMARIZER_NUM_GPU: int = 99
    # The bases the PC's bakes are built from (python build_models.py --host
    # pc). BASE_* describe OLLAMA_ENDPOINT's. The bake NAMES are the same on
    # both hosts, so the routing only ever picks a machine.
    # The container builds its main host's missing models itself, in the
    # background after start (services/model_autobuild.py); the Dockerfile
    # sets it. On the desktop start.bat does that before the server starts.
    AUTO_BUILD_MODELS: bool = False
    PC_BASE_CURATOR_MODEL: str = "gemma4:31b"
    PC_BASE_SUMMARIZER_MODEL: str = "gemma4:12b"
    PC_BASE_PITCHER_MODEL: str = "qwen3.8:27b"
    # Ask GitHub (anonymously, hourly) whether a newer build is published;
    # admins then see "Update available" under the sidebar (services/update_check.py).
    UPDATE_CHECK: bool = True
    # Outside services switched off, by their id in services/external_services
    # ("deezer,wikipedia"): no request reaches them, their keys read as unset.
    # Last.fm is off until switched on: its API terms need a Last.fm Pro
    # account, allow only a temporary cache (50 MB in all) and no images
    # Settings -> Integrations writes this line.
    DISABLED_SERVICES: str = "lastfm"
    # The Wrap-Up story's outside sources (services/wrapup_openings): anime
    # openings from animethemes.moe, character art from AniList and scene
    # stills from TMDB. Only ids leave (docs/EXTERNAL_SERVICES.md); off, nothing is asked.
    # Off until AnimeThemes confirms that apps may stream its videos (its API
    # docs say nothing on it; docs/EXTERNAL_SERVICES.md).
    WRAPUP_OPENINGS: bool = False
    WRAPUP_CHARACTERS: bool = True
    # "Lighten API load" (services/mb_offline): the MusicBrainz artist dump,
    # ~1.8 GB streamed once a week, answers artist lookups on this machine.
    LIGHTEN_API_LOAD: bool = False
    # fanart.tv (services/fanart_tv): an artist's wide background and logo on
    # the Wrap-Up's music slides. A personal or a project key; sent with the
    # artist's MusicBrainz id. Without one nothing is asked.
    FANART_API_KEY: Optional[str] = None
    # The nightly DB backup (data/backups) holds no tokens: users' Plex tokens
    # are blanked in the copy. Its files are 0600 like the live database;
    # true makes them 0640, readable by the app's group - for a NAS user in
    # that group who copies them off a share (scripts/demo/build_demo.py).
    BACKUP_GROUP_READABLE: bool = False
    # Also keep ONE snapshot of the caches and the vector store next to the
    # DB backup (backups/caches, ~2 GB on a large library). They are rebuilt
    # from their sources; only the demo builder reads them.
    BACKUP_CACHES: bool = False

    # ── API surface hardening ────────────────────────────────────────────────
    # Pass 97: Swagger / ReDoc are off by default. Curatarr binds to
    # 0.0.0.0 (see start.bat) so /api/docs is reachable from the LAN
    # and gives a free map of every endpoint to anyone who finds the
    # port. Set ENABLE_DOCS=true in .env when you need the interactive
    # API explorer for development.
    ENABLE_DOCS: bool = False

    # Development install (turn_progress.dev_details): "1" shows token counts
    # in the chat and keeps the score log. Text, so a blank value is just off.
    CURATARR_DEV_DETAILS: str = ""

    # Legacy aliases from old .env files
    PLEX_BASE_URL: str = ""
    PLEX_AUTH_TOKEN: str = ""
    OLLAMA_BASE_URL: str = ""
    OLLAMA_MODEL: str = ""
    LLM_MODEL: str = ""
    LOG_LEVEL: str = "INFO"
    DEBUG_MODE: str = "false"
    MAX_RECOMMENDATIONS: int = 10
    RECOMMENDATION_SCORE_THRESHOLD: float = 0.7
    WATCH_HISTORY_RETENTION_DAYS: int = 730
    WATCH_HISTORY_BATCH_SIZE: int = 100
    MDBLIST_API_KEY: str = ""

    # str(ENV_FILE): the .env is found next to the app root regardless of the
    # process CWD (tray launcher / autostart shortcut / frozen build).
    model_config = {"env_file": str(ENV_FILE), "env_file_encoding": "utf-8", "extra": "allow"}

    # ── outside services, switched (services/external_services) ─────────────
    def service_on(self, service_id: str) -> bool:
        """False when the owner switched the service off (DISABLED_SERVICES)."""
        off = {x.strip().lower() for x in str(self.DISABLED_SERVICES or "").split(",") if x.strip()}
        return service_id.lower() not in off

    def _key(self, service_id: str, value, *, even_paused: bool = False) -> str:
        if not self.service_on(service_id):
            return ""
        v = value.get_secret_value() if hasattr(value, "get_secret_value") else value
        v = (v or "").strip()
        if not even_paused and _paused(service_id, v):
            return ""
        return v

    # The keys the code reads: "" while the service is off, so every "no key,
    # skip" path also covers "switched off". The raw fields stay for Settings.
    @property
    def tmdb_key(self) -> str:
        return self._key("tmdb", self.TMDB_API_KEY)

    @property
    def omdb_key(self) -> str:
        return self._key("omdb", self.OMDB_API_KEY)

    @property
    def lastfm_key(self) -> str:
        return self._key("lastfm", self.LASTFM_API_KEY)

    @property
    def mal_key(self) -> str:
        return self._key("myanimelist", self.MAL_CLIENT_ID)

    @property
    def listenbrainz_key(self) -> str:
        return self._key("listenbrainz", self.LISTENBRAINZ_TOKEN)

    @property
    def opensubtitles_key(self) -> str:
        return self._key("opensubtitles", OPENSUBTITLES_APP_KEY)

    @property
    def fanart_key(self) -> str:
        return self._key("fanart", self.FANART_API_KEY)

    @property
    def effective_plex_url(self) -> str:
        if self.PLEX_URL:
            return str(self.PLEX_URL).rstrip("/")
        return self.PLEX_BASE_URL.rstrip("/")

    @property
    def effective_plex_token(self) -> str:
        if self.PLEX_TOKEN:
            return self.PLEX_TOKEN.get_secret_value()
        return self.PLEX_AUTH_TOKEN

    @property
    def effective_ollama(self) -> str:
        if self.OLLAMA_ENDPOINT:
            return str(self.OLLAMA_ENDPOINT).rstrip("/")
        return (self.OLLAMA_BASE_URL or "http://localhost:11434").rstrip("/")

    @property
    def effective_jwt_secret(self) -> str:
        if self.JWT_SECRET:
            return self.JWT_SECRET.get_secret_value()
        return ""

    @property
    def effective_radarr_url(self) -> str:
        return self.RADARR_URL.rstrip("/") if self.RADARR_URL else ""

    @property
    def effective_sonarr_url(self) -> str:
        return self.SONARR_URL.rstrip("/") if self.SONARR_URL else ""

    @property
    def effective_lidarr_url(self) -> str:
        return self.LIDARR_URL.rstrip("/") if self.LIDARR_URL else ""

    @property
    def is_configured(self) -> bool:
        """True when the minimum required credentials are present: the
        chosen media server's address and key, and the JWT secret."""
        if self.MEDIA_SERVER_TYPE == "jellyfin":
            return bool(self.JELLYFIN_URL and self.JELLYFIN_API_KEY and self.JWT_SECRET)
        return bool(
            self.effective_plex_url
            and self.effective_plex_token
            and self.JWT_SECRET
        )


settings = Settings()
