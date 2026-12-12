"""The delete dialog's "Block re-import" box.

An Arr delete adds an import list exclusion unless the owner unticks the
box; it is on by default and the last choice is remembered on the device.
A media server delete (Plex, Jellyfin) has no exclusion and gets no box.
The real exclusionCheck / exclusionChoice / approveDelete run in node
against stubbed UI helpers.

    python tests/test_delete_exclusion_box.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js

import json
import re
import shutil
import subprocess
from pathlib import Path

DEL = (Path(__file__).resolve().parents[1] / "frontend" / "js" / "deletions.js").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"^export (?:async )?function %s\(.*?^\}$" % re.escape(name), DEL, re.M | re.S)
    if m is None:
        raise SystemExit(f"{name}() not found in deletions.js")
    return m.group(0).removeprefix("export ")


STUBS = """
const _MEDIA_SERVERS = new Set(['plex', 'jellyfin']);
const _EXCLUDE_KEY = 'curatarr_del_exclude';
const store = {};
const localStorage = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
const sent = [], dialogs = [];
let TICK = null;
const card = { dataset: { title: 'Film A', service: SERVICE }, classList: { add() {} } };
const btn = { closest: () => card };
const state = {};
async function confirmDialog(o) { dialogs.push(o.check || null); return { ok: true, reason: '', checked: TICK }; }
async function deleteFateLines() { return []; }
function _deleteBody() { return ''; }
async function _saveReason() { return ''; }
function btnBusy() {} function btnDone() {} function toast() {} function word(x) { return x; }
function resultError() { return ''; } function _errMsg(e) { return String(e); }
async function api(url) { sent.push(url); return { ok: true }; }
"""

RUN = """
(async () => {
  for (const tick of TICKS) { TICK = tick; await approveDelete(7, btn); }
  process.stdout.write(JSON.stringify({ sent, dialogs, store }));
})();
"""


def run(service, ticks):
    node = shutil.which("node")
    if not node:
        return None
    js = (i18n_js() + STUBS.replace("SERVICE", json.dumps(service))
          + _fn("exclusionCheck") + "\n" + _fn("exclusionChoice") + "\n" + _fn("approveDelete") + "\n"
          + RUN.replace("TICKS", json.dumps(ticks)))
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(r.stderr[:800])
    return json.loads(r.stdout)


arr = run("radarr", [False, True])
if arr is None:
    print("  (node not installed - skipped)")
else:
    first, second = arr["dialogs"]
    check("an Arr delete shows the box, ticked the first time",
          first is not None and first["checked"] is True and "re-import" in first["label"], first)
    check("unticked: the approve says exclude=false",
          arr["sent"][0].endswith("/approve?exclude=false"), arr["sent"])
    check("the next dialog remembers the unticked box",
          second["checked"] is False, second)
    check("ticked again: exclude=true, and that is remembered too",
          arr["sent"][1].endswith("/approve?exclude=true") and arr["store"] == {"curatarr_del_exclude": "1"}, arr)

    plex = run("plex", [False])
    check("a Plex delete has no box, sends the default and remembers nothing",
          plex["dialogs"] == [None] and plex["sent"][0].endswith("/approve?exclude=true")
          and plex["store"] == {}, plex)

check.done()
