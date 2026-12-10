"""A node works only on its server's code and bakes.

services/node_match compares the node's commit with the server's build and
reads each host's bakes back (model_check.bake_drift); ollama_hosts.pc_usable
gates on it, pc_reachable (maintenance) does not. The bell says what keeps
the node out and fixes it: Update moves the node's checkout to exactly the
server's commit, forward or back (self_update.apply with a target, real git
below against throwaway repositories), Rebuild re-bakes a host's models.
With ENRICH_ON_PC a second enrichment consumer works the same queues on the
node's card, pinned there (ollama_hosts.pin_enrich).

    python tests/test_node_match.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from src import pc_agent  # noqa: E402
from src import self_update as su  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import node_match as nm  # noqa: E402
from src.services import notifications as nt  # noqa: E402
from src.services import ollama_hosts as oh  # noqa: E402
from src.services import pc_host  # noqa: E402
from src.services import summariser_switch as ss  # noqa: E402

ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]


def sh(cwd, *args):
    p = subprocess.run(["git", *ID, *args], cwd=str(cwd), capture_output=True, text=True)
    assert p.returncode == 0, (args, p.stdout, p.stderr)
    return p.stdout.strip()


def commit(repo, name):
    (Path(repo) / name).write_text(name, encoding="utf-8")
    sh(repo, "add", name)
    sh(repo, "commit", "-q", "-m", f"add {name}")
    return sh(repo, "rev-parse", "HEAD")


# ── self_update: to a target, forward and back ──────────────────────────────
check("a target must be a full commit id", not su.is_commit_id("main")
      and not su.is_commit_id("a" * 39) and not su.is_commit_id("--hard" + "a" * 34)
      and su.is_commit_id("0123456789abcdef" * 2 + "01234567"))
r = su.apply(target="origin/main")
check("...a ref or an option is refused before git runs", not r["ok"] and "commit id" in r["reason"])

if shutil.which("git") is None:
    print("  SKIP  git is not installed here")
else:
    tmp = Path(tempfile.mkdtemp(prefix="curatarr-nodematch-"))
    try:
        origin, up, node = tmp / "origin.git", tmp / "upstream", tmp / "node"
        sh(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        sh(tmp, "clone", "-q", str(origin), str(up))
        sh(up, "checkout", "-q", "-b", "main")
        c1 = commit(up, "a.txt")
        sh(up, "push", "-q", "origin", "main")
        sh(tmp, "clone", "-q", "-b", "main", str(origin), str(node))
        c2 = commit(up, "b.txt")
        c3 = commit(up, "c.txt")
        sh(up, "push", "-q", "origin", "main")

        r = su.apply(target=c2, root=node)
        check("forward to the server's commit, not past it",
              r["ok"] and r["updated"] and sh(node, "rev-parse", "HEAD") == c2
              and (node / "b.txt").exists() and not (node / "c.txt").exists(), r)
        r = su.apply(target=c2, root=node)
        check("...already there: ok, nothing moved", r["ok"] and not r["updated"])
        su.apply(target=c3, root=node)
        r = su.apply(target=c1, root=node)
        check("back to an older server's commit (reset --keep), the newer files gone",
              r["ok"] and r["updated"] and sh(node, "rev-parse", "HEAD") == c1
              and not (node / "b.txt").exists(), r)
        sh(up, "checkout", "-q", "-b", "side")
        stray = commit(up, "stray.txt")
        sh(up, "push", "-q", "origin", "side")
        sh(node, "fetch", "-q", "origin", "side")
        r = su.apply(target=stray, root=node)
        check("a commit main does not have is refused, even when the checkout knows it",
              not r["ok"] and "not on main" in r["reason"] and sh(node, "rev-parse", "HEAD") == c1, r)
        (node / "a.txt").write_text("my edit", encoding="utf-8")
        r = su.apply(target=c3, root=node)
        check("local changes: refused, the edit kept",
              not r["ok"] and "local changes" in r["reason"]
              and (node / "a.txt").read_text(encoding="utf-8") == "my edit")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

# ── the agent: its commit in every report, a target in POST /update ─────────
TOKEN = "t" * 24
applied = []


def fake_apply(target=None):
    applied.append(target)
    return {"ok": True, "updated": False, "from": "a" * 40, "to": "a" * 40, "reason": ""}


agent = pc_agent.Agent(TOKEN, processes=lambda: [], gpu=lambda: [1.0, 2.0, 3.0], gpu_procs=lambda: [],
                       apply_update=fake_apply, on_updated=lambda r: None, head=lambda: "d" * 40)
check("every report carries the checkout's commit", agent.snapshot()["head"] == "d" * 40)
srv = agent.serve(host="127.0.0.1", port=0)
port = srv.server_address[1]


def post(body: bytes):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/update", data=body, method="POST",
                                 headers={pc_agent.TOKEN_HEADER: TOKEN,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    code, _ = post(json.dumps({"target": "c" * 40}).encode())
    check("POST /update hands the target to self_update", code == 200 and applied == ["c" * 40])
    code, _ = post(b"")
    check("...no body: the fast-forward as before", code == 200 and applied[-1] is None)
    code, _ = post(b"{not json")
    check("...a body that is not JSON: 400, nothing applied", code == 400 and len(applied) == 2)
    code, _ = post(json.dumps({"target": 7}).encode())
    check("...a target that is not text: 400", code == 400 and len(applied) == 2)
    code, _ = post(json.dumps({"target": "c" * 40, "pad": "x" * 2000}).encode())
    check("...an oversized body: 413", code == 413 and len(applied) == 2)
finally:
    agent.stop()

sent = []


async def fake_post(url, tok, body):
    sent.append(body)
    return 200, {"ok": True}

settings.PC_AGENT_URL = "http://node.invalid:11435"
asyncio.run(pc_host.request_update("e" * 40, post=fake_post))
asyncio.run(pc_host.request_update(None, post=fake_post))
check("the server sends its commit, or nothing when it does not know it",
      sent == [{"target": "e" * 40}, {}])

# ── the gate ────────────────────────────────────────────────────────────────
SERVER, OTHER = "5" * 40, "6" * 40
saved = {k: getattr(settings, k) for k in ("OLLAMA_PC_ENDPOINT", "PC_AGENT_URL", "PC_AGENT_TOKEN",
                                           "ENRICH_ON_PC")}
real = {"server_sha": nm.server_sha, "snapshot": pc_host.snapshot, "refresh": nm.refresh}
report = {"head": SERVER}
try:
    settings.OLLAMA_PC_ENDPOINT, settings.PC_AGENT_TOKEN = "http://node.invalid:11434", TOKEN
    pc_host._state.update(available=True, draining=False, busy=False, snapshot={})
    pc_host.snapshot = lambda: report
    nm.server_sha = lambda: SERVER
    nm.refresh = lambda host: False
    nm.set_drift("pc", [])
    check("same commit, no drift: the node takes work", oh.pc_usable() and nm.fit() and nm.why_not() == [])
    report = {"head": OTHER}
    check("another commit: no work, but still reachable for maintenance",
          not oh.pc_usable() and oh.pc_reachable() and "code 6666666" in nm.why_not()[0])
    check("...so chat stays on the server", oh.ollama_for("chat") == settings.effective_ollama)
    report = {"build": {"head": SERVER}}
    check("an older agent's update check counts as its commit", oh.pc_usable())
    report = {}
    check("a node that has not said which commit: no work", not oh.pc_usable())
    nm.server_sha = lambda: None
    check("a server that does not know its own commit: no gate", oh.pc_usable())
    nm.server_sha = lambda: SERVER
    report = {"head": SERVER}
    nm.set_drift("pc", [{"model": "curatarr-curator", "reasons": ["system prompt"],
                         "changes": [{"what": "prompt"}]}])
    check("a drifting bake on the node: no work", not oh.pc_usable() and oh.pc_reachable())
    nm.set_drift("pc", None)
    check("a bake check that got no answer gates nothing", oh.pc_usable())

    # ── the enrichment pin ──────────────────────────────────────────────────
    settings.ENRICH_ON_PC = True
    check("enrichment stays on the server without the pin, ENRICH_ON_PC or not",
          oh.ollama_for("enrich") == settings.effective_ollama)
    with oh.pin_enrich("pc"):
        check("...the node's consumer (pinned) goes to the node", oh.ollama_for("enrich") == oh.pc_host().url)
        report = {"head": OTHER}
        check("...and back to the server the moment the node stops fitting",
              oh.ollama_for("enrich") == settings.effective_ollama)
        report = {"head": SERVER}
    check("...the pin ends with its block", oh.enrich_pin() is None)
    check("enrich_on_pc needs a split install and the setting", oh.enrich_on_pc())

    async def _pinned_child():
        return oh.enrich_pin()

    async def _parent():
        with oh.pin_enrich("pc"):
            return await asyncio.create_task(_pinned_child())
    check("a task started under the pin inherits it", asyncio.run(_parent()) == "pc")

    # ── the summariser switch always covers both hosts ───────────────────────
    settings.ENRICH_ON_PC = False
    check("a split install switches the node's summariser too, ENRICH_ON_PC or not",
          ss.enrich_hosts() == ["main", "pc"])

    # ── the bell ────────────────────────────────────────────────────────────
    admin = type("U", (), {"is_admin": True, "id": 1})()
    nt._pc_update_hidden["until"] = 0.0
    report = {"head": OTHER, "build": {"head": OTHER, "reason": ""}}
    item = nt.localise(nt._pc_update_items()[0], "en")
    check("other code: the bell says the node gets no work, Update moves it to the server's version",
          item["kind"] == "pc_update" and "gets no work" in item["text"] and "6666666" in item["text"]
          and "5555555" in item["text"] and "forward or back" in item["text"]
          and item["action"]["key"] == "pc_update" and item["action"]["label"].startswith("Update "), item)
    de = nt.localise(nt._pc_update_items()[0], "de")
    check("...in German from de.json", "keine Arbeit" in de["text"] and de["action"]["label"].endswith("aktualisieren"))
    report = {"head": OTHER, "build": {"head": OTHER, "reason": "on feature, not main"}}
    item = nt.localise(nt._pc_update_items()[0], "en")
    check("...a checkout that cannot move: why, no button", item["action"] is None and "on feature" in item["text"])
    report = {}
    item = nt.localise(nt._pc_update_items()[0], "en")
    check("...a node that has not said: no button, what to do", item["action"] is None and "git pull" in item["text"])
    report = {"head": SERVER}
    check("same code: nothing in the bell", nt._pc_update_items() == [])
    pc_host._state.update(available=False)
    report = {"head": OTHER}
    check("a node that is away: nothing in the bell", nt._pc_update_items() == [])
    pc_host._state.update(available=True)

    nm.set_drift("main", [{"model": "curatarr-curator", "reasons": ["system prompt"],
                           "changes": [{"what": "prompt"}]}])
    nm.set_drift("pc", [{"model": "curatarr-summarizer", "reasons": ["base x (code: y)"],
                         "changes": [{"what": "base", "have": "base-old:8b", "want": "base-new:12b"}]}])
    items = [nt.localise(i, "en") for i in nt._bake_drift_items()]
    by = {i["action"]["arg"]: i for i in items}
    check("a drifting bake: one Rebuild item per host",
          sorted(by) == ["main", "pc"] and all(i["action"]["key"] == "rebuild_models"
                                               and i["action"]["label"] == "Rebuild" for i in items), items)
    check("...the server's: what changed, under a minute, no gate",
          "system prompt" in by["main"]["text"] and "under a minute" in by["main"]["text"]
          and "gets no work" not in by["main"]["text"])
    check("...the node's: a new base is downloaded first, and it gets no work until then",
          "base-new:12b" in by["pc"]["text"] and "downloads" in by["pc"]["text"]
          and "gets no work" in by["pc"]["text"])
    de = nt.localise(nt._bake_drift_items()[0], "de")
    check("...in German", de["action"]["label"] == "Neu bauen" and "System-Prompt" in de["text"])
    saved_prov = nt.PROVIDERS
    nt.PROVIDERS = [(nt._bake_drift_items, True)]
    try:
        n = nt.system_notifications(admin)
    finally:
        nt.PROVIDERS = saved_prov
    check("...in the bell itself, counted on its badge, the words filled in",
          all(i["place"] == "bell" and i["title"] and "i18n" not in i for i in n["items"])
          and n["needs_action"] == 2, n)
    raw = nt._bake_drift_items()[0]
    nt.localise(raw, "en")
    check("localise leaves the provider's item as it was", "i18n" in raw and "label" in raw["action"])
    nm.forget("main")
    check("forget makes the next look check again", nm._stale("main"))
finally:
    for k, v in saved.items():
        setattr(settings, k, v)
    nm.server_sha, pc_host.snapshot, nm.refresh = real["server_sha"], real["snapshot"], real["refresh"]
    pc_host._state.update(available=False, snapshot=None)
    nm.set_drift("main", None)
    nm.set_drift("pc", None)

# ── the endpoints ───────────────────────────────────────────────────────────
from src.routers import hosts as hosts_router  # noqa: E402
from src.routers import setup as setup_router  # noqa: E402
from src.services import i18n  # noqa: E402

admin = type("U", (), {"is_admin": True, "id": 1})()
asked = []


async def fake_request(target=None, post=None):
    asked.append(target)
    return 200, {"ok": True, "updated": True, "from": OTHER, "to": SERVER, "reason": ""}

saved_fns = (pc_host.configured, pc_host.available, pc_host.request_update, nm.server_sha)
try:
    pc_host.configured = pc_host.available = lambda: True
    pc_host.request_update = fake_request
    nm.server_sha = lambda: SERVER
    res = asyncio.run(hosts_router.pc_update(user=admin))
    check("POST /api/hosts/pc/update asks the node for the server's commit",
          asked == [SERVER] and res["to"] == SERVER)
finally:
    pc_host.configured, pc_host.available, pc_host.request_update, nm.server_sha = saved_fns

built, checked = [], []


async def fake_build(url, curator, summarizer, **kw):
    built.append(url)
    return {"curator": True, "summarizer": True}

saved_fns = (setup_router.build_ollama_models, oh.pc_usable, oh.pc_reachable, nm.check_drift)
saved_ep = settings.OLLAMA_PC_ENDPOINT
try:
    settings.OLLAMA_PC_ENDPOINT = "http://node.invalid:11434"
    setup_router.build_ollama_models = fake_build
    oh.pc_usable, oh.pc_reachable = (lambda: False), (lambda: True)
    nm.check_drift = lambda host: checked.append(host) or []
    res = asyncio.run(setup_router.build_models_endpoint(None, host="pc", _gate=None))
    check("Rebuild on a node that gets no work still runs (reachable is enough), then reads the bakes back",
          res["curator"] and built == ["http://node.invalid:11434"] and checked == ["pc"], (built, checked))
finally:
    setup_router.build_ollama_models, oh.pc_usable, oh.pc_reachable, nm.check_drift = saved_fns
    settings.OLLAMA_PC_ENDPOINT = saved_ep

en, de_d = i18n.dictionary("en"), i18n.dictionary("de")
keys = [k for k in en if k.startswith(("bell.node_", "bell.bake_drift", "bell.drift_", "bell.rebuil",
                                       "nodes.same_code", "nodes.other_code", "nodes.bakes_drift"))]
check("every new text is in both dictionaries", len(keys) >= 23 and all(k in de_d for k in keys))

check.done()
