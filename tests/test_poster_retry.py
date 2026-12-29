"""A poster the server could not fetch in time is asked for again before its
frame gives up, so a busy minute leaves no empty cards behind.

    python tests/test_poster_retry.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "frontend" / "js"
RIG = """
// The page the modules expect at load; nothing here draws.
const nothing = new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive ? () => '' : nothing, apply: () => nothing, construct: () => nothing, set: () => true});
for (const k of ['document', 'window', 'localStorage', 'sessionStorage', 'matchMedia', 'MutationObserver', 'IntersectionObserver', 'ResizeObserver', 'location'])
  Object.defineProperty(globalThis, k, {value: nothing, configurable: true, writable: true});
const {hideOnError} = await import('./js/ui.js');
const timers = [];
globalThis.setTimeout = (fn, ms) => { timers.push([fn, ms]); };
function image() {
  const frame = {broken: false, classList: {add: () => { frame.broken = true; }}};
  const img = {isConnected: true, dataset: {}, style: {}, asked: 0, frame, _src: '/api/image/proxy?src=x', _set: 'a 185w'};
  img.closest = () => frame;
  Object.defineProperty(img, 'src', {get: () => img._src, set: v => { img._src = v; img.asked++; }});
  Object.defineProperty(img, 'srcset', {get: () => img._set, set: v => { img._set = v; }});
  return img;
}
const state = i => ({asked: i.asked, hidden: i.style.display === 'none', broken: i.frame.broken, src: i._src, set: i._set});
const out = {steps: [], waits: []};
const a = image();
for (let n = 0; n < 5; n++) {
  hideOnError(a);
  out.steps.push(state(a));
  const t = timers.shift();
  if (t) { out.waits.push(t[1]); t[0](); }
}
out.end = state(a);
const gone = image();
hideOnError(gone);
gone.isConnected = false;
timers.shift()?.[0]();
out.gone = state(gone);
console.log(JSON.stringify(out));
"""

node = shutil.which("node")
if check("node is there to run the rig", bool(node)):
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(JS, Path(tmp, "js"))
        Path(tmp, "package.json").write_text('{"type": "module"}', encoding="utf-8")
        Path(tmp, "rig.js").write_text(RIG, encoding="utf-8")
        p = subprocess.run([node, "rig.js"], cwd=tmp, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if check("the rig ran", p.returncode == 0, p.stderr[:1500]):
        got = json.loads(p.stdout)
        first, end, waits = got["steps"][0], got["end"], got["waits"]
        check("a first failure does not give up the frame", not first["hidden"] and not first["broken"], first)
        check("it is asked for twice more, the same picture, then the frame stays empty",
              end == {"asked": 2, "hidden": True, "broken": True, "src": "/api/image/proxy?src=x", "set": "a 185w"}, end)
        check("the second wait is longer, and both outlast a short hiccup",
              len(waits) == 2 and 3000 <= waits[0] < waits[1] <= 30000, waits)
        check("a card that left the page is not loaded again", got["gone"]["asked"] == 0, got["gone"])

check.done()
