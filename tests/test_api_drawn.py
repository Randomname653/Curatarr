"""A JSON answer's keyed texts are drawn once, in api().

The server answers a text as English plus ``<field>_i18n`` (services/i18n:
said, failed, error_of, refuse) or as a spec in the field itself; js/api.js
``_drawn`` turns both into the sentence in the UI language, so every reader
of ``r.error`` / ``r.message`` / ``r.reason`` shows it without its own
word(). Checked with node against the function in api.js, and on the server
side that said() gives the shape it reads.

    python tests/test_api_drawn.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import re
import shutil
import subprocess
from pathlib import Path

from src.services.i18n import error_of, failed, refuse, said

ROOT = Path(__file__).resolve().parents[1]
api_src = (ROOT / "frontend/js/api.js").read_text(encoding="utf-8")
m = re.search(r"^const _SAID.*?^export function _drawn\(.*?^\}\n", api_src, re.S | re.M)
check("_drawn found in api.js",
      bool(m))

s = said("message", "msg.del.none")
check("said(): English for the log and old readers, the spec beside it",
      s["message"].startswith("Analysis returned no candidates")
      and s["message_i18n"]["i18n"] == "msg.del.none", s)
check("error_of() is said('error', ...) without ok; failed() adds ok False",
      set(error_of("err.import.no_files")) == {"error", "error_i18n"}
      and failed("err.import.no_files")["ok"] is False
      and set(refuse({}, "err.sync.busy")) == {"reason", "reason_i18n"})

node = shutil.which("node")
if not node:
    print("  (node not installed - behavioural checks skipped)")
elif m:
    js = """
const word = v => typeof v === 'string' ? v : (v && v.i18n ? 'DE:' + v.i18n : JSON.stringify(v));
%s
const out = {
  err: _drawn({ok: false, error: 'English', error_i18n: {i18n: 'err.x'}}),
  msg: _drawn({message: 'English', message_i18n: {i18n: 'msg.x'}, total: 3}),
  reason: _drawn({reason: 'English', reason_i18n: {i18n: 'err.r'}}),
  inline: _drawn({warning: {i18n: 'w.x', vars: {}}, queued_note: {i18n: 'q.x'}}),
  plain: _drawn({error: 'just text', reason: 'calibration'}),
  list: _drawn([{error_i18n: {i18n: 'x'}}]),
  arr: _drawn({detail: ['a', 'b']}),
  none: _drawn(null),
};
console.log(JSON.stringify(out));
""" % m.group(0).replace("export function", "function")
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
    out = json.loads(r.stdout.strip().splitlines()[-1]) if not r.returncode else {}
    if r.returncode:
        print(r.stderr[:600])
    check("error_i18n replaces the English error, and stays for resultError()",
          out.get("err", {}).get("error") == "DE:err.x" and out["err"].get("error_i18n"), out.get("err"))
    check("message_i18n and reason_i18n are drawn the same way; other fields untouched",
          out.get("msg", {}).get("message") == "DE:msg.x" and out["msg"].get("total") == 3
          and out.get("reason", {}).get("reason") == "DE:err.r", out)
    check("a spec in the field itself is drawn", out.get("inline") == {"warning": "DE:w.x", "queued_note": "DE:q.x"},
          out.get("inline"))
    check("plain text, codes, arrays and a top-level list pass through",
          out.get("plain") == {"error": "just text", "reason": "calibration"}
          and out.get("arr") == {"detail": ["a", "b"]}
          and out.get("list") == [{"error_i18n": {"i18n": "x"}}] and out.get("none") is None, out)

check.done()
