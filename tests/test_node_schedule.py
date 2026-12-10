"""The node's working hours (services/node_schedule, backlog 16): always,
or one daily window in this server's time; outside it the node takes no
work and a call running on it is cut off (the generation moves on, as at a
game start); "Help now" lends the card for two hours.

    python tests/test_node_schedule.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import os
from datetime import datetime

from fastapi import HTTPException

from src.config import settings
from src.routers import hosts as hosts_router
from src.services import node_schedule as ns
from src.services import ollama_hosts as oh
from src.services import pc_host

app_db()
admin = type("U", (), {"is_admin": True, "id": 1})()
at = lambda hh, mm=0: datetime(2026, 12, 8, hh, mm)  # noqa: E731

# ── the window ─────────────────────────────────────────────────────────────
check("a day window: start inside, end outside",
      ns.in_window(at(9), "09:00", "17:00") and not ns.in_window(at(17), "09:00", "17:00")
      and not ns.in_window(at(8, 59), "09:00", "17:00"))
check("a night window runs over midnight",
      ns.in_window(at(23, 30), "23:00", "08:00") and ns.in_window(at(3), "23:00", "08:00")
      and not ns.in_window(at(8), "23:00", "08:00") and not ns.in_window(at(12), "23:00", "08:00"))
check("only HH:MM times count", ns.valid_time("07:05") and not ns.valid_time("24:00")
      and not ns.valid_time("7:05") and not ns.valid_time(""))

check("nothing stored: always", ns.schedule()["mode"] == "always" and ns.allowed(at(12)))
for bad in (("window", "23:00", "23:00"), ("window", "25:00", "08:00"), ("sometimes", "", "")):
    try:
        ns.save(*bad)
        check(f"refused: {bad}", False)
    except ValueError:
        check(f"refused: {bad}", ns.schedule()["mode"] == "always")
ns.save("window", "23:00", "08:00")
check("a night window: no work at noon, work at 02:00",
      not ns.allowed(at(12), now_s=1000) and ns.allowed(at(2), now_s=1000))
ns.help_now(True, now=1000)
check("Help now: work at noon for two hours, then not",
      ns.allowed(at(12), now_s=1000 + ns.HELP_S - 1) and not ns.allowed(at(12), now_s=1000 + ns.HELP_S))
v = ns.view(at(12), now_s=1001)
check("the card's view: the window, allowed, the override's end and the server clock",
      v == {"mode": "window", "start": "23:00", "end": "08:00", "allowed": True,
            "help_until": 1000 + ns.HELP_S, "server_time": "12:00"}, v)
ns.help_now(False)
check("Help now ended early", not ns.allowed(at(12)) and ns.view(at(12))["help_until"] is None)
ns.forget()
check("stored, not only cached", ns.schedule()["mode"] == "window" and ns.schedule()["start"] == "23:00")
ns.save("always")
check("always keeps the last window for the next switch back",
      ns.schedule() | {"help_until": 0} == {"mode": "always", "start": "23:00", "end": "08:00", "help_until": 0}
      and ns.allowed(at(12)))

# ── the routing: off hours = no work, a running call cut off ───────────────
pc_host._state.update(available=True, draining=False, busy=False, off_hours=False)
gen = pc_host.generation()
pc_host.set_off_hours(True)
check("the window closes: the node takes no work and running calls are cut off",
      not pc_host._taking_work() and pc_host.generation() == gen + 1 and pc_host.status()["off_hours"])
pc_host.set_off_hours(True)
check("...once, not every poll", pc_host.generation() == gen + 1)
pc_host.set_off_hours(False)
check("the window opens: work again", pc_host._taking_work())

saved = {k: os.environ.get(k) for k in ("OLLAMA_PC_ENDPOINT", "PC_AGENT_URL", "PC_AGENT_TOKEN")}
try:
    os.environ.update(OLLAMA_PC_ENDPOINT="http://node.invalid:11434", PC_AGENT_URL="http://node.invalid:8770",
                      PC_AGENT_TOKEN="test-token")
    settings.__init__()
    check("a split install with the node answering", oh.split() and pc_host.configured() and oh.pc_reachable())
    pc_host.set_off_hours(True)
    check("off hours: no work for the node, maintenance still possible",
          not oh.pc_usable() and oh.pc_reachable())
    pc_host.set_off_hours(False)

    def call(coro):
        try:
            return asyncio.run(coro), None
        except HTTPException as e:
            return None, e

    res, err = call(hosts_router.set_node_schedule(
        hosts_router.NodeSchedule(mode="window", start="00:00", end="00:01"), user=admin))
    check("PUT schedule: stored, and it counts at once, not at the next poll",
          err is None and res["mode"] == "window" and pc_host.off_hours() == (not ns.allowed()), (res, err))
    _, err = call(hosts_router.set_node_schedule(
        hosts_router.NodeSchedule(mode="window", start="9", end="17:00"), user=admin))
    check("PUT schedule: a bad time is a 400 with its key",
          err is not None and err.status_code == 400 and getattr(err, "key", "") == "err.hosts.bad_hours")
    res, err = call(hosts_router.node_help_now(hosts_router.NodeHelp(on=True), user=admin))
    check("POST help-now: the node works now", err is None and res["allowed"] and res["help_until"]
          and not pc_host.off_hours())
    check("GET hosts carries the schedule", hosts_router.hosts_status(user=admin)["pc"]["schedule"]["mode"] == "window")
    call(hosts_router.node_help_now(hosts_router.NodeHelp(on=False), user=admin))
    call(hosts_router.set_node_schedule(hosts_router.NodeSchedule(mode="always"), user=admin))
    check("back to always: work", not pc_host.off_hours() and ns.allowed())
finally:
    for k, val in saved.items():
        if val is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = val
    settings.__init__()

check.done()
