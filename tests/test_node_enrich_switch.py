"""The node helps with enrichment by a switch in Settings, not by editing
the .env.

PUT /api/hosts/pc/enrich writes ENRICH_ON_PC through setup_wizard.write_env
(the suite's own .env, _harness) and reloads the settings, so it is live at
once: the node's enrichment drain reads ollama_hosts.enrich_on_pc() before
every title. A value pinned in the process environment wins over the .env;
the switch says so instead of pretending.

    python tests/test_node_enrich_switch.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import os

from fastapi import HTTPException  # noqa: E402

from src.config import settings  # noqa: E402
from src.routers import hosts as hosts_router  # noqa: E402
from src.services import ollama_hosts as oh  # noqa: E402
from src.services import setup_wizard as sw  # noqa: E402

admin = type("U", (), {"is_admin": True, "id": 1})()


def put(on: bool):
    try:
        return asyncio.run(hosts_router.set_node_enrich(hosts_router.NodeEnrich(on=on), user=admin)), None
    except HTTPException as e:
        return None, e


def env_line() -> str:
    text = sw.ENV_PATH.read_text(encoding="utf-8") if sw.ENV_PATH.exists() else ""
    return next((ln for ln in text.splitlines() if ln.startswith("ENRICH_ON_PC=")), "")


saved_env = {k: os.environ.get(k) for k in ("OLLAMA_PC_ENDPOINT", "ENRICH_ON_PC")}
try:
    os.environ.pop("OLLAMA_PC_ENDPOINT", None)
    os.environ.pop("ENRICH_ON_PC", None)
    settings.__init__()
    _, err = put(True)
    check("no node configured: refused, nothing written",
          err is not None and err.status_code == 409 and getattr(err, "key", "") == "err.hosts.no_node"
          and env_line() == "")

    os.environ["OLLAMA_PC_ENDPOINT"] = "http://node.invalid:11434"
    settings.__init__()
    res, err = put(True)
    check("on: written to the .env and live in this process at once",
          err is None and res == {"enrich_on_pc": True} and env_line() == "ENRICH_ON_PC=true"
          and oh.enrich_on_pc(), (res, err, env_line()))
    check("...the wizard's own view of the config carries it", sw.current_env_config()["enrich_on_pc"] is True)
    check("...and the node's status shows it",
          hosts_router.hosts_status(user=admin)["pc"]["enrich_on_pc"] is True)
    res, err = put(False)
    check("off again: written and live", err is None and env_line() == "ENRICH_ON_PC=false" and not oh.enrich_on_pc())

    os.environ["ENRICH_ON_PC"] = "false"
    settings.__init__()
    _, err = put(True)
    check("a value pinned in the environment wins: the switch says so",
          err is not None and getattr(err, "key", "") == "err.hosts.enrich_pinned" and not oh.enrich_on_pc())
finally:
    for k, v in saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    settings.__init__()

check.done()
