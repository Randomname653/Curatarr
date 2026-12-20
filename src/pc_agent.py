"""The PC agent: what the gaming PC tells a Curatarr that runs elsewhere.

Curatarr can run on an always-on server and borrow the PC's graphics card when
the PC is on and nobody plays. Game detection used to read the processes and
nvidia-smi of the machine Curatarr runs on; on the server that is the server. This
agent runs on the PC (started by the tray) and reports the raw readings:

    GET /status   ->  {"v": 1, "time": ..., "processes": [{"name", "rss_mb"}],
                        "gpu": [used_mb, total_mb, util] | "missing" | "timeout" | "error",
                        "gpu_procs": [{"name", "pct"}],   # 3D-engine share per program
                        "ram_mb": total system RAM | null, # the node's offload advice
                        "head": the commit this checkout is on | null,   # every report
                        "same_code": {"server", "head", "same"} | null,  # vs the poll's X-Curatarr-Server
                        "build": {"head", "latest", "behind", "can_update", "reason"} | null,
                        "node": {"name"},                 # PC_AGENT_NAME, else the computer name
                        "paused": bool, "paused_until": epoch s | null,  # the tray's Stop working
                        "shutting_down": bool}
    POST /update  ->  move this checkout to the server's commit (src/self_update)
                      and restart the tray: {"ok", "updated", "from", "to", "reason"}.
                      The body may name {"target": <40-hex commit>}: the
                      server's build, forward or back, and only a commit
                      this checkout's own origin/main has. Without one it
                      fast-forwards to origin/main. Where to fetch from is
                      always this checkout's origin, never the caller's.

It decides nothing. Which process is a game, and whether the card is held,
stays with Curatarr (services/process_monitor, with the owner's classified
games in its database), so that logic is not kept twice.

When the PC goes down - shutdown, logoff, the tray's Shutdown - the agent
says so twice: ``shutting_down`` in the next /status, and right away a POST
to Curatarr's /api/hosts/pc/goodbye (PC_AGENT_NOTIFY_URL), so work stops
being sent before the poll would notice. A hard power-off sends nothing;
Curatarr then sees two missed polls.

The tray's "Stop working" pauses the card for a while (``pause``): the
report says ``paused`` and Curatarr treats the node as outside its working
hours - no new work, a running call cut off, its models unloaded by the
game watcher. Three kinds: for some minutes, until the tray restarts, or
until "Resume working" (kept in PAUSE_FILE, so it survives a restart).

Every request carries PC_AGENT_TOKEN in X-Agent-Token (compared in constant
time); without a token configured the agent does not start. A poll may say
``X-Curatarr-Working: 1`` - Curatarr has work on this card right now - and the
tray turns the diamond of its icon ruby, like the web logo while a model is
at work; "0", or no poll for WORKING_TTL_S, turns it back. The readings are
process names and GPU memory - no paths, no command lines, no user data.
Allow its port in the firewall for the server address only.

    python -m src.pc_agent          run it in the foreground (testing)
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from src.services.i18n import refuse

logger = logging.getLogger(__name__)

AGENT_VERSION = 1
TOKEN_HEADER = "X-Agent-Token"
# Curatarr's work on this card, said with each poll (the tray's ruby diamond).
WORKING_HEADER = "X-Curatarr-Working"
# The commit the polling server was built from (node_match): the agent says
# whether its own checkout runs the same code (self_update.same_code).
SERVER_HEADER = "X-Curatarr-Server"
# Polls come every 5 s; three missed ones and the icon is back to normal.
WORKING_TTL_S = 15.0
DEFAULT_PORT = 11435
# Programs smaller than this are never games and never worth asking about;
# leaving them out keeps the report small (a desktop runs 300+ processes).
MIN_RSS_MB = 50
# The tray's pause kinds besides a number of minutes.
PAUSE_RESTART = "restart"    # until the tray starts again
PAUSE_RESUME = "resume"      # until "Resume working", across restarts
PAUSE_FILE = "node_pause.json"   # in DATA_DIR, only while PAUSE_RESUME holds


def _process_list() -> list[dict]:
    """Running programs with their resident memory, largest first, one
    entry per name (the largest instance)."""
    import psutil
    best: dict[str, int] = {}
    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            name = proc.info.get("name")
            mem = proc.info.get("memory_info")
        except (psutil.Error, AttributeError):
            continue
        if not name or mem is None:
            continue
        mb = int(mem.rss // (1024 * 1024))
        if mb >= MIN_RSS_MB and mb > best.get(name, -1):
            best[name] = mb
    return [{"name": n, "rss_mb": mb} for n, mb in sorted(best.items(), key=lambda kv: -kv[1])]


def _ram_total_mb():
    """The PC's total system RAM in MB (None when unreadable): a summariser
    that does not fit the card whole keeps the rest of itself there, so the
    node's advice checks a tier's RAM need against it."""
    import psutil
    try:
        return int(psutil.virtual_memory().total // (1024 * 1024))
    except (OSError, AttributeError) as e:
        logger.warning("[agent] RAM size unreadable: %s", e)
        return None


def _same_code(a: str, b: str) -> Optional[bool]:
    from src.self_update import same_code
    return same_code(a, b)


def _git_head():
    """The commit this checkout is on (build_info reads .git, no subprocess)."""
    from src.services.build_info import git_head
    return git_head()


# The largest /update body taken: {"target": "<40 hex>"} is under 60 bytes.
MAX_BODY = 1024


def _gpu_reading():
    """[used_mb, total_mb, util] (each None where nvidia-smi prints [N/A]),
    or "missing" / "timeout" / "error" - the states process_monitor knows."""
    try:
        from src.winproc import NO_WINDOW
    except ImportError:
        NO_WINDOW = {}
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, **NO_WINDOW)
    except subprocess.TimeoutExpired:
        return "timeout"
    except (FileNotFoundError, OSError):
        # No NVIDIA driver: an AMD card reads from sysfs / amd-smi instead.
        from src.amd_gpu import usage
        amd = usage()
        return [None if x is None else float(x) for x in amd] if amd else "missing"
    if out.returncode != 0 or not out.stdout.strip():
        return "error"

    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    first = out.stdout.strip().splitlines()[0]
    parts = [num(p.strip()) for p in first.split(",")]
    return (parts + [None, None, None])[:3]


class Agent:
    """The readings plus the shutting-down flag; ``serve`` puts them on HTTP."""

    def __init__(self, token: str, *, processes: Callable[[], list] = _process_list,
                 gpu: Callable[[], object] = _gpu_reading, notify_url: str = "",
                 post: Optional[Callable[[str, dict, str], None]] = None,
                 gpu_procs: Optional[Callable[[], list]] = None,
                 updates=None, apply_update: Optional[Callable[[], dict]] = None,
                 on_updated: Optional[Callable[[dict], None]] = None, name: str = "",
                 ram: Callable[[], object] = _ram_total_mb,
                 head: Callable[[], Optional[str]] = _git_head,
                 same_code: Optional[Callable[[str, str], Optional[bool]]] = None,
                 pause_file=None, clock: Callable[[], float] = time.time):
        if not token or len(token) < 16:
            raise ValueError("PC_AGENT_TOKEN must be set (16+ characters)")
        self.token = token
        self._processes = processes
        self._gpu = gpu
        self._ram = ram
        self._head = head
        if gpu_procs is None:
            from src.gpu_engine import Sampler
            gpu_procs = Sampler().sample
        self._gpu_procs = gpu_procs
        # Self-update (src/self_update): ``updates`` is a Checker for the
        # report, ``on_updated`` restarts the tray after a fast-forward.
        self._updates = updates
        self._apply_update = apply_update
        self._on_updated = on_updated
        self._update_lock = threading.Lock()
        # The node's name as it reports it; the server may rename it.
        self.name = (name or "").strip()[:40] or _computer_name()
        self.notify_url = (notify_url or "").rstrip("/")
        self._post = post or _post_json
        self.shutting_down = False
        self.server: Optional[ThreadingHTTPServer] = None
        self._working_at = 0.0
        # The server's commit from the last poll, and the answer for it:
        # one git diff per (server, head) pair, not one per poll.
        self._same_code = same_code or _same_code
        self._server_sha: Optional[str] = None
        self._same: dict = {"key": None, "value": None}
        # The tray's pause: {"kind": minutes | PAUSE_RESTART | PAUSE_RESUME,
        # "until": epoch s | None}, or None. Only PAUSE_RESUME is written down.
        self._clock = clock
        self._pause_file = pause_file
        self._pause: Optional[dict] = None
        if pause_file is not None:
            try:
                if json.loads(pause_file.read_text(encoding="utf-8")).get("kind") == PAUSE_RESUME:
                    self._pause = {"kind": PAUSE_RESUME, "until": None}
                    logger.info("[agent] paused until Resume working (from before the restart)")
            except (OSError, ValueError, AttributeError):
                pass

    def pause(self, kind) -> None:
        """Stop taking work: ``kind`` minutes, PAUSE_RESTART or PAUSE_RESUME."""
        if kind in (PAUSE_RESTART, PAUSE_RESUME):
            self._pause = {"kind": kind, "until": None}
        else:
            minutes = float(kind)
            if minutes <= 0:
                raise ValueError("a pause needs minutes > 0")
            self._pause = {"kind": int(minutes), "until": self._clock() + minutes * 60}
        self._write_pause()
        logger.info("[agent] paused (%s)", kind if not isinstance(kind, (int, float))
                    else f"{int(kind)} min")

    def resume(self) -> None:
        if self._pause is not None:
            logger.info("[agent] working again")
        self._pause = None
        self._write_pause()

    def paused(self) -> Optional[dict]:
        """The pause in force ({"kind", "until"}), or None; a timed one that
        ran out is gone."""
        p = self._pause
        if p is not None and p["until"] is not None and self._clock() >= p["until"]:
            self._pause = None
            logger.info("[agent] pause over - working again")
            return None
        return dict(p) if p else None

    def _write_pause(self) -> None:
        if self._pause_file is None:
            return
        try:
            if self._pause and self._pause["kind"] == PAUSE_RESUME:
                self._pause_file.parent.mkdir(parents=True, exist_ok=True)
                self._pause_file.write_text(json.dumps({"kind": PAUSE_RESUME}), encoding="utf-8")
            else:
                self._pause_file.unlink(missing_ok=True)
        except OSError as e:
            logger.warning("[agent] pause not saved: %s", e)

    def note_server(self, sha: Optional[str]) -> None:
        """The commit the polling server was built from (SERVER_HEADER)."""
        from src.self_update import is_commit_id
        sha = (sha or "").strip().lower()
        self._server_sha = sha if is_commit_id(sha) else None

    def same_code(self, head: Optional[str]) -> Optional[dict]:
        """{"server", "head", "same"} for the last poll's server commit, or
        None when the server did not say (an older Curatarr) or the head is
        unknown. ``same`` is None when this checkout cannot tell."""
        server = self._server_sha
        if not server or not head:
            return None
        if self._same["key"] != (server, head):
            try:
                value = self._same_code(server, head)
            except Exception as e:  # noqa: BLE001 - unknown, never fatal
                logger.warning("[agent] code comparison failed: %s", e)
                value = None
            self._same = {"key": (server, head), "value": value}
        return {"server": server, "head": head, "same": self._same["value"]}

    def note_working(self, on: bool) -> None:
        """What the last poll said about Curatarr's work on this card."""
        self._working_at = time.monotonic() if on else 0.0

    def working(self) -> bool:
        """Curatarr has work on this card: the last poll said so, recently
        (a server that stops polling leaves the icon ruby no longer than
        WORKING_TTL_S)."""
        return bool(self._working_at) and time.monotonic() - self._working_at < WORKING_TTL_S

    def authorized(self, given: Optional[str]) -> bool:
        return bool(given) and hmac.compare_digest(given.encode(), self.token.encode())

    def snapshot(self) -> dict:
        try:
            procs = self._processes()
        except Exception as e:  # noqa: BLE001 - a failed walk reports none, never kills the agent
            logger.warning("[agent] process walk failed: %s", e)
            procs = []
        try:
            gpu = self._gpu()
        except Exception as e:  # noqa: BLE001 - same for nvidia-smi
            logger.warning("[agent] GPU reading failed: %s", e)
            gpu = "error"
        try:
            gpu_procs = self._gpu_procs()
        except Exception as e:  # noqa: BLE001 - and for the engine counters
            logger.warning("[agent] per-program GPU reading failed: %s", e)
            gpu_procs = []
        try:
            ram_mb = self._ram()
        except Exception as e:  # noqa: BLE001 - and for the RAM size
            logger.warning("[agent] RAM size unreadable: %s", e)
            ram_mb = None
        try:
            head = self._head()
        except Exception as e:  # noqa: BLE001 - and for the checkout's commit
            logger.warning("[agent] commit unreadable: %s", e)
            head = None
        build = None
        if self._updates is not None:
            try:
                build = self._updates.report()
            except Exception as e:  # noqa: BLE001 - the update state is a hint, never fatal
                logger.warning("[agent] update state unreadable: %s", e)
        pause = self.paused()
        return {"v": AGENT_VERSION, "time": time.time(), "processes": procs,
                "paused": pause is not None, "paused_until": pause and pause["until"],
                "gpu": gpu, "gpu_procs": gpu_procs, "head": head, "build": build, "ram_mb": ram_mb,
                "same_code": self.same_code(head),
                # this process (the tray it runs in): a python.exe on the card
                # that is not one of these is someone's GPU work
                "own_pids": [os.getpid()],
                "node": {"name": self.name}, "shutting_down": self.shutting_down}

    def update(self, target: Optional[str] = None) -> "tuple[int, dict]":
        """(HTTP status, body) for POST /update. One at a time; a restart
        follows a move, a second later, after the answer is sent.
        ``target``: the server's commit (self_update checks it)."""
        if self._apply_update is None:
            return 501, refuse({"ok": False}, "update.why.agent_cannot")
        if self.shutting_down:
            return 409, refuse({"ok": False}, "update.why.shutting_down")
        if not self._update_lock.acquire(blocking=False):
            return 409, refuse({"ok": False}, "update.why.busy")
        try:
            # an empty string is a target too (self_update refuses it), never "no target"
            res = self._apply_update(target=target) if target is not None else self._apply_update()
        except Exception as e:  # noqa: BLE001 - reported to the caller
            res = refuse({"ok": False, "updated": False}, "update.why.failed", error=str(e)[:160])
        finally:
            self._update_lock.release()
        if self._updates is not None:
            self._updates.forget()
        if not res.get("ok"):
            # The server shows the reason; here it is for whoever reads this log.
            logger.warning("[agent] update refused: %s", res.get("reason") or "no reason given")
        if res.get("updated") and self._on_updated is not None:
            logger.info("[agent] updated to %s - restarting", (res.get("to") or "")[:7])
            threading.Timer(1.0, self._on_updated, args=(res,)).start()
        return 200, res

    def announce_shutdown(self) -> None:
        """Mark the PC as going away and tell Curatarr at once. Never raises
        and returns within a few seconds: it runs while Windows ends the
        session."""
        if self.shutting_down:
            return
        self.shutting_down = True
        logger.info("[agent] PC is shutting down - telling Curatarr")
        if not self.notify_url:
            return
        try:
            self._post(f"{self.notify_url}/api/hosts/pc/goodbye", {"reason": "shutdown"},
                       self.token)
        except Exception as e:  # noqa: BLE001 - Curatarr notices the missed polls instead
            logger.warning("[agent] goodbye to %s failed: %s", self.notify_url, e)

    # ── HTTP ────────────────────────────────────────────────────────────────
    def serve(self, host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:  # nosec B104 - the server polls it over the LAN; the firewall rule names the server
        agent = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "curatarr-agent"
            sys_version = ""

            def do_GET(self):  # noqa: N802 - http.server's naming
                if self.path.split("?", 1)[0] != "/status":
                    return self._send(404, {"error": "not found"})
                if not agent.authorized(self.headers.get(TOKEN_HEADER)):
                    return self._send(401, {"error": "token required"})
                working = self.headers.get(WORKING_HEADER)
                if working is not None:   # an older Curatarr says nothing
                    agent.note_working(working.strip() == "1")
                agent.note_server(self.headers.get(SERVER_HEADER))
                return self._send(200, agent.snapshot())

            def do_POST(self):  # noqa: N802 - http.server's naming
                if self.path.split("?", 1)[0] != "/update":
                    return self._send(404, {"error": "not found"})
                if not agent.authorized(self.headers.get(TOKEN_HEADER)):
                    return self._send(401, {"error": "token required"})
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    size = -1
                if size < 0 or size > MAX_BODY:
                    return self._send(413, {"ok": False, "reason": "body too large"})
                target = None
                if size:
                    try:
                        req = json.loads(self.rfile.read(size) or b"{}")
                    except ValueError:
                        return self._send(400, {"ok": False, "reason": "body is not JSON"})
                    target = req.get("target") if isinstance(req, dict) else None
                    if target is not None and not isinstance(target, str):
                        return self._send(400, {"ok": False, "reason": "target must be a commit id"})
                code, body = agent.update(target)
                return self._send(code, body)

            def _send(self, code: int, body: dict):
                data = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):   # quiet: the server polls every few seconds
                return

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name="curatarr-agent",
                         daemon=True).start()
        logger.info("[agent] reporting on port %d", self.server.server_address[1])
        return self.server

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


def _computer_name() -> str:
    try:
        return (socket.gethostname() or "").strip()[:40]
    except OSError:
        return ""


def _post_json(url: str, body: dict, token: str) -> None:
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json",
                                          TOKEN_HEADER: token})
    with urllib.request.urlopen(req, timeout=3) as r:  # nosec B310 - an http(s) URL from .env
        r.read()


def start_from_settings(settings, on_updated: Optional[Callable[[dict], None]] = None
                        ) -> Optional[Agent]:
    """The tray's entry: an agent when PC_AGENT_TOKEN is set, else None.
    ``on_updated`` (the tray's restart) enables POST /update. Never raises -
    the tray works without it."""
    token = (getattr(settings, "PC_AGENT_TOKEN", None) or "")
    token = token.get_secret_value() if hasattr(token, "get_secret_value") else str(token)
    if not token.strip():
        return None
    try:
        from src import self_update
        from src.paths import DATA_DIR
        agent = Agent(token.strip(), notify_url=getattr(settings, "PC_AGENT_NOTIFY_URL", "") or "",
                      updates=self_update.Checker(),
                      apply_update=self_update.apply if on_updated else None,
                      on_updated=on_updated,
                      name=getattr(settings, "PC_AGENT_NAME", "") or "",
                      pause_file=DATA_DIR / PAUSE_FILE)
        agent.serve(port=int(getattr(settings, "PC_AGENT_PORT", DEFAULT_PORT) or DEFAULT_PORT))
        return agent
    except Exception as e:  # noqa: BLE001 - a busy port or a short token must not stop the tray
        logger.warning("[agent] not started: %s", e)
        return None


if __name__ == "__main__":
    from src.config import settings as _settings
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _agent = start_from_settings(_settings)
    if _agent is None:
        raise SystemExit("PC_AGENT_TOKEN is not set (16+ characters) - nothing to run")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        _agent.announce_shutdown()
        _agent.stop()
