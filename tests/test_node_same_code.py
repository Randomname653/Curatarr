"""A node one changelog commit away from its server runs the same code, an update the node refuses says why, and a measured
summariser keeps its measurement while its own host's advice stands.

The changelog workflow commits CHANGELOG.md right after every merge, so a
server deployed from the merge and a node updated to main sat one commit
apart and the node got no work. The agent has git and compares
(self_update.same_code, real git below against throwaway repositories);
the server reads its answer (node_match.code_state).

    python tests/test_node_same_code.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi import HTTPException

from src import pc_agent  # noqa: E402
from src import self_update as su  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import node_match as nm  # noqa: E402
from src.services import pc_host  # noqa: E402
from src.services import summariser_switch as ss  # noqa: E402

ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def sh(cwd, *args):
    p = subprocess.run(["git", *ID, *args], cwd=str(cwd), capture_output=True, text=True)
    assert p.returncode == 0, (args, p.stdout, p.stderr)
    return p.stdout.strip()


def commit(repo, name, text):
    (Path(repo) / name).write_text(text, encoding="utf-8")
    sh(repo, "add", name)
    sh(repo, "commit", "-q", "-m", f"change {name}")
    return sh(repo, "rev-parse", "HEAD")


# ── self_update.same_code, for real ─────────────────────────────────────────
check("not two commit ids: cannot say", su.same_code("main", "a" * 40) is None
      and su.same_code("a" * 40, None) is None)
check("one commit: the same code", su.same_code("a" * 40, "a" * 40) is True)
if shutil.which("git") is None:
    print("  SKIP  git is not installed here")
else:
    tmp = Path(tempfile.mkdtemp(prefix="curatarr-samecode-"))
    try:
        sh(tmp, "init", "-q", "-b", "main")
        merge = commit(tmp, "app.py", "one")
        bot = commit(tmp, "CHANGELOG.md", "- a line")
        code = commit(tmp, "app.py", "two")
        check("a changelog-only commit apart: the same code", su.same_code(merge, bot, root=tmp) is True)
        check("...either way round", su.same_code(bot, merge, root=tmp) is True)
        check("a code change in between: other code", su.same_code(merge, code, root=tmp) is False)
        check("a commit this checkout has not fetched: cannot say",
              su.same_code(merge, "f" * 40, root=tmp) is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

# ── the agent answers for the server that polls it ──────────────────────────
TOKEN = "t" * 24
SERVER, NODE = "5" * 40, "6" * 40
asked = []


def fake_same(a, b):
    asked.append((a, b))
    return True


agent = pc_agent.Agent(TOKEN, processes=lambda: [], gpu=lambda: [1.0, 2.0, 3.0], gpu_procs=lambda: [],
                       head=lambda: NODE, same_code=fake_same)
check("no server commit said (an older Curatarr): no answer, no git",
      agent.snapshot()["same_code"] is None and asked == [])
agent.note_server("not-a-commit")
check("...a header that is not a commit id counts as none", agent.snapshot()["same_code"] is None)
srv = agent.serve(host="127.0.0.1", port=0)
saved = {k: getattr(settings, k) for k in ("PC_AGENT_URL", "PC_AGENT_TOKEN")}
real_sha = nm.server_sha
try:
    settings.PC_AGENT_URL = f"http://127.0.0.1:{srv.server_address[1]}"
    settings.PC_AGENT_TOKEN = TOKEN
    nm.server_sha = lambda: SERVER
    report = asyncio.run(pc_host._fetch(settings.PC_AGENT_URL + "/status", TOKEN))
    report2 = asyncio.run(pc_host._fetch(settings.PC_AGENT_URL + "/status", TOKEN))
    check("the poll names the server's commit and the report answers for exactly that pair",
          report["same_code"] == {"server": SERVER, "head": NODE, "same": True}, report.get("same_code"))
    check("...one comparison per pair, not one per poll", asked == [(SERVER, NODE)] and report2["same_code"]["same"])
finally:
    agent.stop()
    nm.server_sha = real_sha
    for k, v in saved.items():
        setattr(settings, k, v)

# ── the server reads the answer ─────────────────────────────────────────────
real = {"server_sha": nm.server_sha, "snapshot": pc_host.snapshot}
snap = {}
try:
    pc_host.snapshot = lambda: snap
    nm.server_sha = lambda: SERVER
    snap = {"head": NODE, "same_code": {"server": SERVER, "head": NODE, "same": True}}
    check("another commit the agent calls the same code: a match", nm.code_state()["match"] is True)
    snap = {"head": NODE, "same_code": {"server": SERVER, "head": NODE, "same": False}}
    check("...other code: no match", nm.code_state()["match"] is False)
    snap = {"head": NODE, "same_code": {"server": SERVER, "head": NODE, "same": None}}
    check("...the agent cannot tell: no match", nm.code_state()["match"] is False)
    snap = {"head": NODE, "same_code": {"server": "7" * 40, "head": NODE, "same": True}}
    check("...an answer about another server commit does not count", nm.code_state()["match"] is False)
    snap = {"head": "8" * 40, "same_code": {"server": SERVER, "head": NODE, "same": True}}
    check("...nor one about another node commit", nm.code_state()["match"] is False)
finally:
    nm.server_sha, pc_host.snapshot = real["server_sha"], real["snapshot"]

# ── a refused update says why ───────────────────────────────────────────────
from src.routers import hosts as hosts_router  # noqa: E402

admin = type("U", (), {"is_admin": True, "id": 1})()
answer = {}


async def fake_request(target=None, post=None):
    return 200, answer

saved_fns = (pc_host.configured, pc_host.available, pc_host.request_update, nm.server_sha)
try:
    pc_host.configured = pc_host.available = lambda: True
    pc_host.request_update = fake_request
    nm.server_sha = lambda: SERVER
    answer = {"ok": False, "updated": False, "reason": "tracked files have local changes"}
    try:
        asyncio.run(hosts_router.pc_update(user=admin))
        refused = None
    except HTTPException as e:
        refused = e
    check("a refusal is an error with the node's reason, not 'already up to date'",
          refused is not None and refused.status_code == 409 and "local changes" in refused.detail)
    answer = {"ok": True, "updated": False, "from": SERVER, "to": SERVER, "reason": ""}
    res = asyncio.run(hosts_router.pc_update(user=admin))
    check("...already there is still fine", res["ok"] and not res["updated"])
finally:
    pc_host.configured, pc_host.available, pc_host.request_update, nm.server_sha = saved_fns

# ── a measurement stays good while its own host's advice stands ─────────────
advice = {"key": "main:old-a->new-b|pc:old-c->new-b",
          "changes": [{"host": "main", "current": "old-a", "desired": "new-b"},
                      {"host": "pc", "current": "old-c", "desired": "new-b"}]}
measured = {"key": "main:old-a->new-b", "host": "main", "model": "new-b", "sec_per_call": 3.0}
check("the other host's line changed: the measurement still holds", ss._measured_fits(measured, advice))
check("...the same key holds anyway", ss._measured_fits(dict(measured, key=advice["key"], host="x"), advice))
check("...a measurement of another model does not",
      not ss._measured_fits(dict(measured, model="other-d"), advice))
check("...nor one on a host the advice no longer moves",
      not ss._measured_fits(measured, {"key": "pc:old-c->new-b", "changes": [advice["changes"][1]]}))

check.done()
