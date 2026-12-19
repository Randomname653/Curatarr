"""A goodbye from the PC agent (Quit, logoff, shutdown) takes Curatarr's
models off the PC's card: the cut call would leave its model loaded.

    python tests/test_goodbye_unload.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.routers.hosts as hosts
import src.services.process_monitor as pm
from src.config import settings
from src.services import pc_host
from src.services.i18n import UserError

TOKEN = "t" * 24
settings.PC_AGENT_URL, settings.PC_AGENT_TOKEN = "http://pc.test:11435", TOKEN
settings.OLLAMA_PC_ENDPOINT = "http://pc.test:11434"
hosts.UNLOAD_DELAY_S = 0.0

asked: list = []


async def _unload(url=None):
    asked.append(url)
    return ["curatarr-curator"]


pm.unload_llm_models = _unload


async def say_goodbye(token):
    out = await hosts.pc_goodbye(hosts.Goodbye(reason="shutdown"), x_agent_token=token)
    from src.services.bg_tasks import _BG_TASKS
    await asyncio.gather(*list(_BG_TASKS))
    return out


pc_host._state.update(available=True, draining=False, misses=0)
out = asyncio.run(say_goodbye(TOKEN))
check("the goodbye stops work on the PC", out == {"ok": True} and not pc_host.available())
check("...and unloads Curatarr's models from the PC's Ollama", asked == ["http://pc.test:11434"], asked)

asked.clear()
try:
    asyncio.run(say_goodbye("wrong" * 5))
    refused = False
except UserError:
    refused = True
check("a goodbye without the token unloads nothing", refused and asked == [], asked)


async def _down(url=None):
    raise OSError("powered off")


pm.unload_llm_models = _down
pc_host._state.update(available=True, draining=False, misses=0)
check("a PC that cannot answer anymore still gets its goodbye",
      asyncio.run(say_goodbye(TOKEN)) == {"ok": True} and not pc_host.available())

check.done()
