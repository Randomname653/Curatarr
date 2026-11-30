"""The bell offers an existing install the recommended deletion model once.

2026-11-30: gemma4:12b replaced qwen3.8:27b as the recommended pitcher. An
update must not change what an install runs (the config default stays
qwen3.8 for .env files without the line), so the switch is offered in the
bell: Switch rebuilds only curatarr-pitcher and writes .env after the bake
stands; Keep is remembered.

    python tests/test_pitcher_switch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.services.model_check as mc  # noqa: E402
import src.services.notifications as nf  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pitcher_switch as ps  # noqa: E402
import src.services.setup_wizard as sw  # noqa: E402

REC, OLD = "gemma4:12b", "qwen3.8:27b"

# A fake world: the bases each host bakes its pitcher from, what .env holds.
env = {"base_pitcher_model": OLD, "pc_base_pitcher_model": OLD}
world = {"split": False, "pc_free": True, "build_ok": {"main": True, "pc": True}, "built": []}
URL = {"main": "http://main:11434", "pc": "http://pc:11434"}


def fake_plan(which="main"):
    key = "base_pitcher_model" if which == "main" else "pc_base_pitcher_model"
    return {"url": URL[which], "num_ctx": 16384, "pitcher": env[key]}


async def fake_build(url, base, num_ctx):
    host = "main" if url == URL["main"] else "pc"
    world["built"].append((host, base, num_ctx))
    return world["build_ok"][host]


writes = []


def fake_write_env(cfg):
    writes.append(dict(cfg))
    env.update({k: cfg[k] for k in ("base_pitcher_model", "pc_base_pitcher_model") if k in cfg})


mc.host_plan = fake_plan
oh.split = lambda: world["split"]
oh.pc_usable = lambda: world["pc_free"]
sw.build_pitcher_bake = fake_build
sw.write_env = fake_write_env
sw.current_env_config = lambda: dict(env)


def reset(**kw):
    env.update(base_pitcher_model=OLD, pc_base_pitcher_model=OLD)
    world.update(split=False, pc_free=True, build_ok={"main": True, "pc": True}, built=[])
    world.update(kw)
    writes.clear()
    ps.save_state({})
    ps.forget()


print("targets")
reset()
check("the catalog recommends gemma4:12b", ps.recommended() == REC)
check("a qwen3.8 pitcher on the main host is a target",
      [t["host"] for t in ps.targets()] == ["main"] and ps.targets()[0]["base"] == OLD)
env["base_pitcher_model"] = None
check("no pitcher (split off): nothing to offer", ps.targets() == [])
env["base_pitcher_model"] = "mistral-small3.2:24b"
check("a custom base outside the catalog is the owner's choice: never offered",
      ps.targets() == [])
env["base_pitcher_model"] = REC + ":latest"
check("already on the recommended base (with :latest): nothing to offer", ps.targets() == [])
reset(split=True)
check("on a split install the node's pitcher is a target too",
      sorted(t["host"] for t in ps.targets()) == ["main", "pc"])

print("the bell")
reset()
items = ps.bell_items()
check("one offer with Switch and Keep", len(items) == 1
      and items[0]["action"]["key"] == "pitcher_switch"
      and items[0]["secondary"]["key"] == "pitcher_keep"
      and items[0]["kind"] == "pitcher_switch")
check("...that names both models and says chat stays", OLD in items[0]["text"]
      and REC in items[0]["text"] and "chat stays" in items[0]["text"])
check("the provider is registered for admins, answered in the bell",
      (nf._pitcher_switch_items, True) in nf.PROVIDERS and "pitcher_switch" in nf._BELL_ONLY)

print("keep")
reset()
ps.keep()
check("Keep is remembered: the bell is quiet", ps.bell_items() == [])
check("...and a switch is not started by it", world["built"] == [] and writes == [])
ps.save_state({"kept": [f"{OLD}->some-older:7b"]})
ps.forget()
check("Keep holds for its pair only: another recommendation asks again",
      len(ps.bell_items()) == 1)

print("switch")
reset()
todo = ps.start()
check("start marks the switch running; the bell shows it without a button",
      ps.bell_items()[0]["action"] is None and "Switching" in ps.bell_items()[0]["title"])
try:
    ps.start()
    check("a second start while running is refused", False)
except RuntimeError:
    check("a second start while running is refused", True)
res = asyncio.run(ps.switch(todo))
check("only the pitcher bake is built, from the recommended base, at the host's window",
      world["built"] == [("main", REC, 16384)])
check(".env gets the new base after the bake stood", writes
      and writes[-1]["base_pitcher_model"] == REC and res["switched"] == ["main"])
check("done: the bell is quiet and the switch is no longer running",
      ps.bell_items() == [] and not ps._running["on"])

reset()
world["build_ok"]["main"] = False
res = asyncio.run(ps.switch(ps.start()))
check("a failed build leaves .env alone", writes == [] and res["failed"] == ["main"])
items = ps.bell_items()
check("...and the bell offers it again, saying the last switch did not finish",
      len(items) == 1 and items[0]["severity"] == "warn" and "did not finish" in items[0]["text"])

reset(split=True)
world["build_ok"]["pc"] = False
res = asyncio.run(ps.switch(ps.start()))
check("split: the host that built is switched, the one that failed is not",
      env["base_pitcher_model"] == REC and env["pc_base_pitcher_model"] == OLD
      and res == {"switched": ["main"], "failed": ["pc"]})

reset(split=True, pc_free=False)
try:
    ps.start()
    check("a busy node refuses the switch (it would build on a gaming card)", False)
except RuntimeError as e:
    check("a busy node refuses the switch (it would build on a gaming card)",
          "busy" in str(e) and not ps._running["on"])

reset()
env["base_pitcher_model"] = REC
try:
    ps.start()
    check("nothing to switch is a ValueError (404)", False)
except ValueError:
    check("nothing to switch is a ValueError (404)", True)

print("wiring")
import inspect  # noqa: E402

from pydantic import ValidationError  # noqa: E402

from src.routers.auth import require_admin  # noqa: E402
from src.routers.setup import (PitcherSwitchRequest, SetupCompleteRequest,  # noqa: E402
                               pitcher_switch_endpoint, router)

route = next((r for r in router.routes if getattr(r, "path", "") == "/pitcher-switch"), None)
check("POST /api/setup/pitcher-switch exists", route is not None and "POST" in route.methods)
check("...and is admin-only",
      inspect.signature(pitcher_switch_endpoint).parameters["_admin"].default.dependency
      is require_admin)
try:
    PitcherSwitchRequest(action="delete")
    check("...and takes only switch or keep", False)
except ValidationError:
    check("...and takes only switch or keep",
          PitcherSwitchRequest(action="keep").action == "keep")
check("new installs: the setup's default pitcher is the recommended one",
      SetupCompleteRequest.model_fields["base_pitcher_model"].default == REC)

check.done()
