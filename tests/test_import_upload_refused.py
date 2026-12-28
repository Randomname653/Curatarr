"""An upload of a Spotify or Netflix history that is answered without JSON: a
reverse proxy's page over its size limit, a plain-text 500, a sign-in page.
The card names what happened, not that the answer could not be parsed.

    python tests/test_import_upload_refused.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"

# The real modules, imported by node; only the page and the network are stand-ins.
RIG = r"""
import { readFile } from 'node:fs/promises';
const el = () => ({innerHTML: '', textContent: '', classList: {add() {}, remove() {}, toggle() {}},
                   style: {setProperty() {}}, addEventListener() {}});
const els = {}, store = {getItem: () => null, setItem() {}, removeItem() {}};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.matchMedia = () => ({matches: false, addEventListener() {}});
globalThis.localStorage = globalThis.sessionStorage = store;
globalThis.document = {getElementById: id => (els[id] ??= el()), querySelector: () => null,
  querySelectorAll: () => [], addEventListener() {}, documentElement: el(), body: el()};
let answer;
globalThis.fetch = async path => path.startsWith('/i18n/') ? new Response(await readFile('.' + path))
  : path.endsWith('/status') ? new Response('{"pending": []}')
  : new Response(answer[1], {status: answer[0]});
const { setLanguage } = await import('./js/i18n.js');
const { uploadSpotify } = await import('./js/spotify_import.js');
const { uploadNetflix } = await import('./js/netflix_import.js');
setLanguage(process.argv[2]);
const page = why => `<html>\n<head><title>${why}</title></head><body>${why}</body></html>`;
const CASES = {
  proxy_limit: [413, page('413 Request Entity Too Large')],
  own_limit: [413, 'Request body too large'],
  crash: [500, 'Internal Server Error'],
  gateway: [502, page('502 Bad Gateway')],
  sign_in_page: [200, page('Sign in')],
  empty: [500, ''],
  not_an_object: [500, 'null'],
  field_errors: [422, '{"detail": [{"msg": "Field required"}]}'],
  refusal: [413, '{"detail": "At most 20 files per upload"}'],
  accepted: [200, '{"saved": ["a.json"], "rejected": [{"name": "b.txt", "reason": "not an export"}]}'],
};
const out = {};
for (const [name, a] of Object.entries(CASES)) {
  answer = a;
  await uploadSpotify([new Blob(['x'])], 'sp');
  await uploadNetflix([new Blob(['x'])]);
  out[name] = [els['sp-result'].innerHTML, els['adm-nf-result'].innerHTML];
}
console.log(JSON.stringify(out));
"""

node = shutil.which("node")
if not node:
    print("  (node not installed - skipped)")
    check.done()
    raise SystemExit


tmp = Path(tempfile.mkdtemp(prefix="curatarr-upload-"))
for part in ("js", "i18n"):
    shutil.copytree(FRONTEND / part, tmp / part)
(tmp / "package.json").write_text('{"type": "module"}', encoding="utf-8")
(tmp / "rig.js").write_text(RIG, encoding="utf-8")


def run(lang: str) -> dict:
    r = subprocess.run([node, "rig.js", lang], cwd=tmp, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print(r.stderr[:1500])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


en, de = run("en"), run("de")
check("the rig ran in both languages", len(en) == len(de) == 10, (len(en), len(de)))

for i, card in enumerate(("Spotify", "Netflix")):
    def says(name, *parts, lang=en):
        got = lang.get(name, ["", ""])[i]
        return check(f"{card}, {name}: {parts[0]}", "test-status err" in got and all(p in got for p in parts), got)

    for name in ("proxy_limit", "own_limit"):
        says(name, "too large", "HTTP 413", "reverse proxy")
    for name, status in (("crash", 500), ("gateway", 502), ("sign_in_page", 200), ("empty", 500),
                         ("not_an_object", 500), ("field_errors", 422)):
        says(name, "upload failed", f"HTTP {status}")
    says("refusal", "At most 20 files per upload")
    says("proxy_limit", "zu groß", "HTTP 413", lang=de)
    got = en.get("accepted", ["", ""])[i]
    check(f"{card}: an accepted upload is counted and names what was refused",
          "test-status ok" in got and "b.txt: not an export" in got, got)

shutil.rmtree(tmp, ignore_errors=True)
check.done()
