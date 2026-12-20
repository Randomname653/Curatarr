"""The bell offers an existing install the deletion-model setup the bench
recommends for each of its hosts, once.

When a new pitcher model becomes the recommended one, an update must not
change what an install runs, so the switch is offered in the bell. Per host
the advice is the first catalog pitcher that out-judges the host's curator
in the bench matrix and fits; on a split install with a small card (MoE
curator) and a large card (31b curator, qwen3.8 pitcher) that is: the 12b on
the small card, no pitcher on the large one - and then deletion runs stop
waiting for the large card's host. Switch builds only curatarr-pitcher and writes .env after the bake
stands; Keep is remembered for exactly that change.

    python tests/test_pitcher_switch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

from src.config import settings  # noqa: E402
import src.services.host_advice as ha  # noqa: E402
import src.services.notifications as nf  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pitcher_switch as ps  # noqa: E402
import src.services.setup_wizard as sw  # noqa: E402

TWELVE, QWEN, MOE, BIG = "gemma4:12b", "qwen3.8:27b", "gemma4:26b-a4b-it-qat", "gemma4:31b"
KEYS = ("OLLAMA_PC_ENDPOINT", "PITCHER_MODEL", "PITCHER_HOSTS", "BASE_PITCHER_MODEL",
        "PC_BASE_PITCHER_MODEL", "BASE_CURATOR_MODEL", "PC_BASE_CURATOR_MODEL",
        "LLM_PROFILE", "PC_LLM_PROFILE")
saved = {k: getattr(settings, k) for k in KEYS}
world = {"pc_free": True, "pc_card": 24.0, "build_ok": {}, "built": []}
writes = []
ENV_ATTR = {"base_pitcher_model": "BASE_PITCHER_MODEL", "pc_base_pitcher_model": "PC_BASE_PITCHER_MODEL",
            "pitcher_hosts": "PITCHER_HOSTS", "pitcher_model": "PITCHER_MODEL"}


async def fake_build(url, base, num_ctx):
    host = oh.host_name(url)
    world["built"].append((host, base))
    return world["build_ok"].get(host, True)


def fake_write_env(cfg):
    writes.append(dict(cfg))
    for k, attr in ENV_ATTR.items():
        if k in cfg:
            setattr(settings, attr, cfg[k])


sw.build_pitcher_bake = fake_build
sw.write_env = fake_write_env
sw.current_env_config = lambda: {k: getattr(settings, a) for k, a in ENV_ATTR.items()}
ps._reload = sw.reload_settings = lambda: None
oh.pc_usable = oh.pc_reachable = lambda: world["pc_free"]
ha.node_card = lambda: {"vram_gb": world["pc_card"]}


def setup(split=True, nas_curator=MOE, pc_curator=BIG, pitcher=True, hosts="",
          base=QWEN, pc_base=QWEN, **kw):
    """A configured install. Defaults: a split install, MoE on the main host,
    31b on the node, the qwen3.8 pitcher on the node (PITCHER_HOSTS blank)."""
    settings.OLLAMA_PC_ENDPOINT = "http://pc:11434" if split else ""
    settings.BASE_CURATOR_MODEL, settings.PC_BASE_CURATOR_MODEL = nas_curator, pc_curator
    settings.LLM_PROFILE = settings.PC_LLM_PROFILE = "large"
    settings.PITCHER_MODEL = "curatarr-pitcher" if pitcher else ""
    settings.PITCHER_HOSTS, settings.BASE_PITCHER_MODEL, settings.PC_BASE_PITCHER_MODEL = hosts, base, pc_base
    world.update(pc_free=True, pc_card=24.0, build_ok={}, built=[])
    world.update(kw)
    writes.clear()
    ps._running["on"] = False
    ps.save_state({})
    ps.forget()
    oh.forget_judge_scores()


def by_host(changes):
    return {c["host"]: (c["current"], c["desired"]) for c in changes}


try:
    print("advice")
    setup()
    check("split: the small node gets the 12b, the main node drops qwen3.8 (its 31b judges better)",
          by_host(ps.changes()) == {"main": (None, TWELVE), "pc": (QWEN, None)})
    setup(split=False, nas_curator=MOE, base=QWEN)
    check("one 16 GB host with the MoE and a qwen3.8 pitcher: the 12b instead",
          by_host(ps.changes()) == {"main": (QWEN, TWELVE)})
    setup(split=False, nas_curator=BIG, base=QWEN)
    check("one 24 GB host with the 31b: drop the pitcher, the curator judges best",
          by_host(ps.changes()) == {"main": (QWEN, None)})
    setup(split=False, nas_curator=MOE, base=TWELVE)
    check("already as advised: nothing to offer", ps.changes() == [])
    setup(split=False, nas_curator=MOE, base="mistral-small3.2:24b")
    check("a pitcher outside the catalog is the owner's choice: left alone", ps.changes() == [])
    setup(pitcher=False)
    check("split off (no PITCHER_MODEL): no second model is talked into", ps.changes() == [])
    setup(split=False, nas_curator="llama3.3:70b", base=QWEN)
    check("a curator the bench never scored: no advice", ps.changes() == [])
    setup(pc_curator=MOE, pc_base=QWEN, pc_card=8.0)
    check("a node whose card is too small for the 12b keeps no pitcher there",
          by_host(ps.changes()).get("pc") == (QWEN, None))

    print("the bell")
    setup()
    items = ps.bell_items(lang="en")
    check("one offer with Switch and Keep current", len(items) == 1
          and items[0]["action"]["key"] == "pitcher_switch"
          and items[0]["secondary"]["key"] == "pitcher_keep")
    text = items[0]["text"]
    check("...naming both hosts' changes with the bench scores",
          TWELVE in text and QWEN in text and "22.01" in text and "21.26" in text and "22.85" in text)
    check("...and that deletion runs then stop waiting for the node", "no longer wait" in text)
    setup(pc_free=False)
    check("a busy node does not hide the offer: dropping its pitcher needs no build",
          len(ps.bell_items(lang="en")) == 1 and "waits until it is free" not in ps.bell_items(lang="en")[0]["text"])
    check("the provider is registered for admins, answered in the bell",
          (nf._pitcher_switch_items, True) in nf.PROVIDERS and "pitcher_switch" not in nf.HEALTH_KINDS)

    print("keep")
    setup()
    ps.keep()
    check("Keep is remembered: the bell is quiet, nothing built or written",
          ps.bell_items(lang="en") == [] and world["built"] == [] and writes == [])
    ps.save_state({"kept": ["main:none->other:7b"]})
    ps.forget()
    check("Keep holds for its change only: another change asks again", len(ps.bell_items(lang="en")) == 1)

    print("switch")
    setup(pc_free=False)
    todo = ps.start()
    check("start marks it running; the bell shows that without a button",
          ps.bell_items(lang="en")[0]["action"] is None)
    try:
        ps.start()
        check("a second start while running is refused", False)
    except RuntimeError:
        check("a second start while running is refused", True)
    res = asyncio.run(ps.switch(todo))
    check("only the NAS builds - the 12b; the busy PC needs no build",
          world["built"] == [("main", TWELVE)] and res["switched"] == ["main", "pc"])
    check(".env: the deletion model now lives on the NAS, the PC's base untouched",
          writes[-1]["pitcher_hosts"] == "main" and writes[-1]["base_pitcher_model"] == TWELVE
          and settings.PC_BASE_PITCHER_MODEL == QWEN and settings.PITCHER_MODEL == "curatarr-pitcher")
    oh.forget_judge_scores()
    check("afterwards nothing is left to offer, and the run no longer waits for the PC",
          ps.changes() == [] and not oh.judge_waits_for_pc() and not ps._running["on"])
    items = ps.bell_items(lang="en")
    check("the bell says it is done (it promised to): one notice with OK",
          len(items) == 1 and items[0]["title"] == "Deletion model changed"
          and items[0]["action"]["key"] == "pitcher_ack")
    done = items[0]["text"] if items else ""
    check("...naming what judges where now", f"with {TWELVE} now" in done
          and f"chat model {BIG} now" in done)
    check("...that runs no longer wait for the PC, and which old model still takes disk",
          "no longer wait" in done and f"ollama rm {QWEN}" in done)
    ps.ack()
    check("OK clears it", ps.bell_items(lang="en") == [])

    setup()
    world["build_ok"]["main"] = False
    res = asyncio.run(ps.switch(ps.start()))
    check("a failed NAS build: nothing is written - the PC keeps its pitcher for now",
          writes == [] and res["switched"] == [] and settings.PITCHER_MODEL == "curatarr-pitcher")
    items = ps.bell_items(lang="en")
    check("...and the bell offers it again, saying the last switch did not finish",
          len(items) == 1 and items[0]["severity"] == "warn" and "did not finish" in items[0]["text"])

    setup(split=False, nas_curator=BIG, base=QWEN)
    asyncio.run(ps.switch(ps.start()))
    check("one 24 GB host: dropping the last pitcher switches the split off",
          writes[-1].get("pitcher_model") == "" and world["built"] == [])

    # The NAS is already as advised; the PC (MoE curator) should get the 12b.
    setup(pc_curator=MOE, pc_card=24.0, pc_free=False, nas_curator=MOE, hosts="main,pc",
          base=TWELVE, pc_base=QWEN)
    try:
        ps.start()
        check("only a build on the busy node left: refused until it is free", False)
    except RuntimeError as e:
        check("only a build on the busy node left: refused until it is free",
              "busy" in str(e) and not ps._running["on"])
    check("...and the bell says that part waits", "waits until it is free" in ps.bell_items(lang="en")[0]["text"])

    setup(split=False, nas_curator=MOE, base=TWELVE)
    try:
        ps.start()
        check("nothing to change is a ValueError (404)", False)
    except ValueError:
        check("nothing to change is a ValueError (404)", True)
finally:
    for k, v in saved.items():
        setattr(settings, k, v)
    oh.forget_judge_scores()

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
    check("...and takes only switch, keep or ack", False)
except ValidationError:
    check("...and takes only switch, keep or ack",
          PitcherSwitchRequest(action="keep").action == "keep"
          and PitcherSwitchRequest(action="ack").action == "ack")
check("new installs: the setup's default pitcher is the recommended one",
      SetupCompleteRequest.model_fields["base_pitcher_model"].default == TWELVE)

check.done()
