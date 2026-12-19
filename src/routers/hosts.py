"""The machines Curatarr computes on.

POST /api/hosts/pc/goodbye   the PC agent's shutdown notice. No user login:
                             the agent proves itself with PC_AGENT_TOKEN.
GET  /api/hosts              the PC's state, for admins.
GET  /api/hosts/cards        admins: what each card does right now - the
                             lane's holder and queue, the PC's state and
                             VRAM, the container's memory.
POST /api/hosts/pc/update    admins: the node's agent moves its checkout to
                             this server's commit and restarts
                             (src/self_update, services/node_match).
PUT  /api/hosts/pc/name      admins: rename the node (empty = its own name).
PUT  /api/hosts/pc/schedule  admins: the node's working hours - always, or
                             one daily window (services/node_schedule).
POST /api/hosts/pc/help-now  admins: work outside the window for two hours
                             ({"on": false} ends it early).
"""
import asyncio
import hmac
import logging

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field

from src.database.models import User
from src.routers.auth import require_admin
from src.services import pc_host
from src.services.i18n import UserError

logger = logging.getLogger(__name__)
router = APIRouter()


class Goodbye(BaseModel):
    reason: str = Field(default="shutdown", max_length=40)


class NodeEnrich(BaseModel):
    on: bool


class NodeSchedule(BaseModel):
    mode: str = Field(max_length=10)        # "always" | "window"
    start: str = Field(default="", max_length=5)
    end: str = Field(default="", max_length=5)


class NodeHelp(BaseModel):
    on: bool = True


class NodeName(BaseModel):
    name: str = Field(default="", max_length=200)


# a cut call leaves its model loaded for keep_alive; the agent going away
# (Quit, logoff) must not leave the card full
UNLOAD_DELAY_S = 2.0


async def _unload_pc_models() -> None:
    from src.services.ollama_hosts import pc_host as pc_ollama
    from src.services.process_monitor import unload_llm_models
    pc = pc_ollama()
    if pc is None:
        return
    await asyncio.sleep(UNLOAD_DELAY_S)   # the cut calls close first
    try:
        # plain client on purpose: the guarded one refuses a PC that said goodbye
        gone = await unload_llm_models(url=pc.url)
        if gone:
            logger.info("[node] the PC said goodbye - unloaded %s from its card", ", ".join(gone))
    except Exception as e:  # noqa: BLE001 - a PC that is powering off cannot answer
        logger.info("[node] the PC said goodbye - its models could not be unloaded: %s", e)


@router.post("/pc/goodbye")
async def pc_goodbye(body: Goodbye, x_agent_token: str = Header(default="")):
    """The PC is going away: stop sending it work now, not after two
    missed polls, and take Curatarr's models off its card."""
    tok = pc_host.token()
    if not tok or not x_agent_token or not hmac.compare_digest(
            x_agent_token.encode(), tok.encode()):
        raise UserError(401, "err.hosts.token")
    pc_host.goodbye(body.reason)
    from src.services.bg_tasks import track_task
    track_task(_unload_pc_models(), name="pc goodbye unload")
    return {"ok": True}


@router.get("")
def hosts_status(user: User = Depends(require_admin)):
    """The node's state, and whether it matches this server (node_match):
    ``match`` is the commit comparison (None: this server does not know its
    own), ``why_not`` what keeps it from work."""
    from src.services import node_match, node_schedule
    from src.services.ollama_hosts import enrich_on_pc
    return {"pc": pc_host.status() | {"match": node_match.code_state(),
                                      "why_not": node_match.why_not(),
                                      "enrich_on_pc": enrich_on_pc(),
                                      "schedule": _hours_view(node_schedule)}}


def _hours_view(node_schedule):
    """The working hours for the card; an unreadable store hides the row
    instead of the whole node."""
    try:
        return node_schedule.view()
    except Exception as e:  # noqa: BLE001 - the node's state matters more than its hours
        logger.warning("[node] working hours not readable: %s", e)
        return None


def _apply_hours() -> None:
    """A changed schedule counts now, not at the next poll."""
    from src.services import node_schedule
    from src.services.ollama_hosts import split
    if split() and pc_host.available():
        pc_host.apply_hours(node_schedule.allowed())


@router.put("/pc/schedule")
async def set_node_schedule(body: NodeSchedule, user: User = Depends(require_admin)):
    """The node's working hours: ``always``, or ``window`` from ``start`` to
    ``end`` (HH:MM, this server's time, over midnight allowed)."""
    import asyncio
    from src.services import node_schedule
    if not pc_host.configured():
        raise UserError(404, "err.hosts.no_node")
    try:
        await asyncio.to_thread(node_schedule.save, body.mode, body.start, body.end)
    except ValueError:
        raise UserError(400, "err.hosts.bad_hours")
    _apply_hours()
    view = node_schedule.view()
    logger.info("[node] %s working hours: %s", pc_host.node_name(),
                "always" if view["mode"] == "always" else f"{view['start']}-{view['end']}")
    return view


@router.post("/pc/help-now")
async def node_help_now(body: NodeHelp, user: User = Depends(require_admin)):
    """Work outside the window for two hours, or stop doing so."""
    import asyncio
    from src.services import node_schedule
    if not pc_host.configured():
        raise UserError(404, "err.hosts.no_node")
    await asyncio.to_thread(node_schedule.help_now, body.on)
    _apply_hours()
    logger.info("[node] %s %s", pc_host.node_name(),
                "helps outside its working hours for two hours" if body.on else "back to its working hours")
    return node_schedule.view()


@router.put("/pc/enrich")
async def set_node_enrich(body: NodeEnrich, user: User = Depends(require_admin)):
    """The node helps with enrichment (ENRICH_ON_PC), switched in Settings
    instead of the .env by hand: written there (setup_wizard.write_env) and
    live at once - the node's enrichment drain reads it before every title,
    a run in progress included."""
    import asyncio
    from src.config import settings
    from src.services.ollama_hosts import enrich_on_pc, split
    if not split():
        raise UserError(409, "err.hosts.no_node")
    from src.services.setup_wizard import current_env_config, merge_env_config, write_env
    await asyncio.to_thread(write_env, merge_env_config(current_env_config(), {"enrich_on_pc": body.on}))
    settings.__init__()
    if enrich_on_pc() != body.on:
        # The process environment wins over the .env (a container variable).
        raise UserError(409, "err.hosts.enrich_pinned")
    logger.info("[node] %s helps with enrichment: %s", pc_host.node_name(), "on" if body.on else "off")
    return {"enrich_on_pc": body.on}


@router.get("/cards")
async def cards_now(user: User = Depends(require_admin)):
    from src.database.runner import run_read
    from src.services.compute_cards import cards
    return await run_read(cards)


@router.put("/pc/name")
async def rename_node(body: NodeName, user: User = Depends(require_admin)):
    """Name the node, like a Tdarr node; an empty name goes back to the one
    it reports (PC_AGENT_NAME on the node, else its computer name)."""
    if not pc_host.configured():
        raise UserError(404, "err.hosts.no_node")
    name = await pc_host.set_custom_name(body.name)
    return {"name": name, "name_custom": pc_host.status()["name_custom"]}


def _reason(body: dict):
    """The agent's refusal: by key where it sent one (read in the UI's
    language), else its English text."""
    r = body.get("reason_i18n")
    if isinstance(r, dict) and isinstance(r.get("i18n"), str):
        return r
    return str(body.get("reason") or "")[:200]


@router.post("/pc/update")
async def pc_update(user: User = Depends(require_admin)):
    """Bring the node's Curatarr to this server's commit, forward or back,
    and restart its agent. Sent: the token and that commit id - the agent
    fetches from its own origin, takes only a commit its main has, and
    refuses on a branch, local changes or local commits. A server that does
    not know its commit sends none: the agent fast-forwards to main."""
    if not pc_host.configured():
        raise UserError(404, "err.hosts.no_node")
    name = pc_host.node_name()
    if not pc_host.available():
        raise UserError(409, "err.hosts.away", node=pc_host.node_name(cap=True))
    import httpx
    try:
        from src.services.node_match import server_sha
        code, body = await pc_host.request_update(server_sha())
    except httpx.HTTPError as e:
        logger.warning("[node] %s: update request failed: %s: %s", name, type(e).__name__, e)
        raise UserError(502, "err.hosts.no_answer", node=name)
    if code == 501:
        raise UserError(409, "err.hosts.agent_too_old", node=pc_host.node_name(cap=True))
    if code != 200:
        raise UserError(409, "err.hosts.refused", node=pc_host.node_name(cap=True),
                        reason=_reason(body) or f"HTTP {code}")
    if not body.get("ok"):
        # The agent refused (local changes, another branch, a commit it has
        # not fetched): its reason, not "already up to date".
        logger.info("[node] %s update refused: %s", name, body.get("reason"))
        raise UserError(409, "err.hosts.refused", node=pc_host.node_name(cap=True),
                        reason=_reason(body) or "-")
    from src.services.notifications import forget_pc_update
    forget_pc_update()
    logger.info("[node] %s update: %s", name, {k: body.get(k) for k in ("ok", "updated", "reason")})
    return {"ok": bool(body.get("ok")), "updated": bool(body.get("updated")), "name": name,
            "from": body.get("from"), "to": body.get("to"), "reason": body.get("reason") or ""}
