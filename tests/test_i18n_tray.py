"""i18n chunk 7: the tray and a node's update refusals in the reader's language.

The tray speaks the Windows display language (it runs before anyone signs
in): its menu, toasts and boxes are tray.* keys. Why an update cannot go
on (src/self_update, the node's agent) travels as ``reason`` in English
for the log and ``reason_i18n`` by key, which the Nodes page, the bell and
a refused "Update" read in the UI's language. The dictionary reader works
without fastapi: the tray's dependency box needs it before it knows.
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from _i18n_js import i18n_js

from src import self_update as su
from src import tray_app
from src.routers import hosts
from src.services import i18n

ROOT = Path(__file__).resolve().parents[1]


def fake_git(answers: dict):
    def run(cmd, **_kw):
        rc, out = answers.get(" ".join(cmd[1:]), (0, ""))
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")
    return run


CLEAN = {"rev-parse HEAD": (0, "a" * 40), "rev-parse --abbrev-ref HEAD": (0, "main"),
         "rev-parse origin/main": (0, "b" * 40), "rev-list --left-right --count HEAD...origin/main": (0, "0 3")}

print("self_update: the reason by key")
st = su.check(run=fake_git({**CLEAN, "status --porcelain --untracked-files=no": (0, " M src/x.py")}))
check("a dirty checkout: the English reason as before, the key beside it",
      st["reason"] == "tracked files have local changes" and st["reason_i18n"] == {"i18n": "update.why.dirty"}
      and i18n.word(st["reason_i18n"], "de") == "versionierte Dateien haben lokale Änderungen")
st = su.check(run=fake_git({**CLEAN, "rev-list --left-right --count HEAD...origin/main": (0, "2 3")}))
check("local commits: the plural picked by the count, in both languages",
      st["reason"] == "2 local commits not on main"
      and i18n.word(st["reason_i18n"], "de") == "2 lokale Commits, die nicht auf main sind")
st = su.check(run=fake_git({**CLEAN, "rev-parse --abbrev-ref HEAD": (0, "feature-x")}))
check("another branch keeps its name", st["reason"] == "on feature-x, not main"
      and i18n.word(st["reason_i18n"], "de") == "auf feature-x, nicht auf main")
res = su.apply(target="nope")
check("apply carries the key too", res["reason_i18n"] == {"i18n": "update.why.bad_target"} and not res["ok"])
ok = su.check(run=fake_git(CLEAN))
check("nothing to refuse: no reason, no key", ok["reason"] == "" and "reason_i18n" not in ok and ok["can_update"])

print("the router: a node's refusal in the request's language")
spec_body = {"ok": False, "reason": "the PC is shutting down", "reason_i18n": {"i18n": "update.why.shutting_down"}}
err = i18n.UserError(409, "err.hosts.refused", node="Node A", reason=hosts._reason(spec_body))
check("a spec value stays a spec and reads in German in the answer",
      "the PC is shutting down" in err.detail and "der PC fährt herunter" in err.body("de")["detail"]
      and err.body("de")["vars"]["reason"] == {"i18n": "update.why.shutting_down"})
check("an older agent's English reason is passed as it came",
      hosts._reason({"reason": "x" * 300}) == "x" * 200 and hosts._reason({}) == "")
check("a list value is still the text it printed (unchanged)",
      i18n.UserError(400, "err.hosts.refused", node=["a"], reason="r").values["node"] == "['a']")

print("the tray")
tray_app.LANG = "de"
check("Check for updates in German: count, reason by key",
      tray_app._check_text({"behind": 2, "reason": "x", "reason_i18n": {"i18n": "update.why.dirty"}})
      == "2 Updates auf main, aber diese Installation kann sie nicht übernehmen: versionierte Dateien haben lokale Änderungen."
      and tray_app._check_text({"behind": 1}) == "1 Update verfügbar - wähle Jetzt aktualisieren."
      and tray_app._check_text({}) == "Curatarr ist aktuell.")
check("...an older reason without a key is shown as it came",
      tray_app._check_text({"reason": "old text"}) == "Suche nach Updates fehlgeschlagen: old text.")
tray_app.LANG = "en"
check("...and in English, as it read before", tray_app._check_text({"behind": 1}) == "1 update available - choose Update now."
      and tray_app._check_text({}) == "Curatarr is up to date.")
src = (ROOT / "src" / "tray_app.py").read_text(encoding="utf-8")
used = set(re.findall(r'_tr\("([\w.]+)"', src)) | set(re.findall(r'"i18n": "(tray\.[\w.]+)"', src))
used |= set(re.findall(r'"(tray\.agent_\w+)"', src))
check("every tray key the code names is in both dictionaries",
      used and all(k in i18n.dictionary("en") and k in i18n.dictionary("de") for k in used),
      sorted(k for k in used if k not in i18n.dictionary("de")))
check("the tray's language is a UI language", tray_app._windows_language() in i18n.LANGUAGES)

print("the Nodes page")
node = shutil.which("node")
if node:
    js = (ROOT / "frontend/js/nodes.js").read_text(encoding="utf-8")
    body = re.sub(r"^import .*$", "", js, flags=re.M).replace("export async function", "async function") \
        .replace("export function", "function")
    rig = i18n_js("de") + r"""
const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const escAttr = esc; const safeUrl = esc; const act = () => ''; const _errHtml = () => ''; const _errMsg = e => String(e);
const _fmtRel = () => ''; const btnBusy = () => {}; const btnDone = () => {}; const toast = () => {};
const loadUnreadMessages = () => {}; const api = () => ({});
""" + body + """
console.log(JSON.stringify({
  keyed: _buildLine({behind: 2, can_update: false, reason: 'tracked files have local changes',
                     reason_i18n: {i18n: 'update.why.dirty'}}),
  older: _buildLine({behind: 2, can_update: false, reason: 'an older agent said this'}),
}));
"""
    r = subprocess.run([node, "-"], input=rig, capture_output=True, text=True, encoding="utf-8")
    out = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    check("a node that cannot update says why in the UI's language; an older agent's text as it came",
          "versionierte Dateien haben lokale Änderungen" in out.get("keyed", "")
          and "an older agent said this" in out.get("older", ""), r.stderr[:500] or out)
else:
    print("  (node not installed - the Nodes page is not rendered)")

r = subprocess.run([sys.executable, "-c",
                    "import sys; sys.modules['fastapi'] = None; sys.path.insert(0, '.');"
                    "from src.services.i18n import t; print(t('tray.open', 'de'))"],
                   cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
check("the dictionaries read without fastapi (the tray's dependency box)",
      r.returncode == 0 and r.stdout.strip() == "Curatarr öffnen", r.stderr[-300:])

check.done()
