"""The node's tray can say "Stop working": for some minutes, until the
agent restarts, or until "Resume working". The agent reports it with each
poll, Curatarr treats the node as outside its working hours (no new work, a
running call cut off, its models unloaded by the game watcher) and the tray
mark turns grey.

    python tests/test_node_pause.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import sys
import tempfile
import time
import types
from pathlib import Path

from PIL import Image

from src import pc_agent
from src import tray_app
from src.services import pc_host

app_db()
TOKEN = "t" * 24
now = [1000.0]
tmp = Path(tempfile.mkdtemp())
pause_file = tmp / pc_agent.PAUSE_FILE


def make():
    return pc_agent.Agent(TOKEN, processes=lambda: [], gpu=lambda: [1.0, 2.0, 3.0], gpu_procs=lambda: [],
                          ram=lambda: None, head=lambda: None, pause_file=pause_file, clock=lambda: now[0])


# ── the agent ────────────────────────────────────────────────────────────────
agent = make()
snap = agent.snapshot()
check("a fresh agent works", agent.paused() is None and snap["paused"] is False and snap["paused_until"] is None)
agent.pause(30)
snap = agent.snapshot()
check("30 minutes: paused, the end in the report",
      snap["paused"] and snap["paused_until"] == 1000 + 30 * 60 and agent.paused()["kind"] == 30, snap)
check("a timed pause is not written down", not pause_file.exists())
now[0] += 30 * 60
check("the time is up: working again by itself", agent.paused() is None and not agent.snapshot()["paused"])

agent.pause(pc_agent.PAUSE_RESTART)
check("until restart: paused, no end", agent.snapshot()["paused"] and agent.snapshot()["paused_until"] is None)
check("...and gone with the restart", make().paused() is None and not pause_file.exists())

agent.pause(pc_agent.PAUSE_RESUME)
check("until resumed: written down", pause_file.exists())
again = make()
check("...and still paused after a restart", (again.paused() or {}).get("kind") == pc_agent.PAUSE_RESUME)
again.resume()
check("Resume working: working, the file gone", again.paused() is None and not pause_file.exists())
for bad in (0, -5):
    try:
        agent.pause(bad)
        check(f"a pause of {bad} minutes is refused", False)
    except ValueError:
        check(f"a pause of {bad} minutes is refused", True)
pause_file.write_text("not json", encoding="utf-8")
check("a broken pause file: working", make().paused() is None)
pause_file.unlink()

# ── the server ───────────────────────────────────────────────────────────────
pc_host._state.update(available=True, draining=False, busy=False, off_hours=False, paused=False)
gen = pc_host.generation()
pc_host.record({"paused": True, "paused_until": 5000.0})
pc_host.apply_hours(True)
st = pc_host.status()
check("a paused report: no work for the node, a running call cut off",
      not pc_host._taking_work() and pc_host.off_hours() and pc_host.generation() == gen + 1)
check("the node card shows the pause and its end", st["paused"] and st["paused_until"] == 5000.0, st)
pc_host.record({"paused": False})
pc_host.apply_hours(True)
check("the next report says working: work again", pc_host._taking_work() and not pc_host.status()["paused"])
pc_host.record({"paused": False})
pc_host.apply_hours(False)
check("not paused but outside the window: still no work", pc_host.off_hours() and not pc_host.paused())
pc_host.apply_hours(True)
pc_host.record({"paused": True, "paused_until": "soon"})
check("a paused_until that is no number is dropped", pc_host.status()["paused_until"] is None)
pc_host.record({})
check("an older agent says nothing: not paused", not pc_host.paused())

# ── the tray ─────────────────────────────────────────────────────────────────
# pystray needs a display on Linux (CI has none): a stand-in with the same
# MenuItem / Menu surface there, the real one on Windows.
try:
    import pystray  # noqa: F401
except Exception:  # noqa: BLE001 - Xlib.error.DisplayNameError and friends
    class _Item:
        def __init__(self, text, action, checked=None, radio=False, enabled=True, **_kw):
            self.text, self._action, self._checked, self._enabled = text, action, checked, enabled
            self.submenu = action if isinstance(action, _Menu) else None

        @property
        def checked(self):
            return self._checked(self) if callable(self._checked) else self._checked

        @property
        def enabled(self):
            return self._enabled(self) if callable(self._enabled) else self._enabled

        def __call__(self, icon):
            return self._action(icon, self)

    class _Menu:
        SEPARATOR = object()

        def __init__(self, *items):
            self.items = tuple(items)

    sys.modules["pystray"] = types.SimpleNamespace(MenuItem=_Item, Menu=_Menu)

agent = make()
redrawn = []
items = tray_app._pause_items(agent, lambda: redrawn.append(1))
stop, resume = items
subs = list(stop.submenu.items)
labels = [s.text for s in subs]
check("Stop working offers 15/30 min, 1/2/4 hours, until restart, until resume",
      len(subs) == 7 and labels[0] == tray_app._tr("tray.pause_minutes", n=15)
      and labels[2] == tray_app._tr("tray.pause_one_hour") and labels[4] == tray_app._tr("tray.pause_hours", n=4)
      and labels[5] == tray_app._tr("tray.pause_restart") and labels[6] == tray_app._tr("tray.pause_resume"), labels)
check("Resume working is greyed out while working", not resume.enabled)
subs[3](None)    # 2 hours
check("a choice pauses the agent and redraws the icon at once",
      (agent.paused() or {}).get("kind") == 120 and redrawn and subs[3].checked and not subs[1].checked)
check("Resume working is offered while paused", resume.enabled)
resume(None)
check("Resume working works", agent.paused() is None and not subs[3].checked and len(redrawn) == 2)
end = 1000 + 3600
check("the tooltip says until when",
      tray_app._paused_title({"until": end})
      == tray_app._tr("tray.agent_paused_until", time=time.strftime("%H:%M", time.localtime(end)))
      and tray_app._paused_title({"until": None}) == tray_app._tr("tray.agent_paused"))

icon = tray_app._brand_icon(32, paused=True)
px = [icon.getpixel((x, y)) for x in range(32) for y in range(32)]
px = [p for p in px if p[3] > 200]
check("the paused mark is grey", px and all(r == g == b for r, g, b, _a in px), px[:3])
check("...and keeps its shape", isinstance(icon, Image.Image) and icon.size == (32, 32)
      and icon.getchannel("A").getextrema() == tray_app._brand_icon(32).getchannel("A").getextrema())

check.done()
