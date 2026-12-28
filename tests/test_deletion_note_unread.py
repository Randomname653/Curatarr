"""A note on a deletion card the model could not read: no answer in time, an
error, an answer that is no verdict. The card says so and the note can be sent
again; it does not say "Note saved" over a proposal that stays open.

    python tests/test_deletion_note_unread.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

import src.services.episodic_memory as em
import src.services.protection_intent as pi
from src.database.models import DeletionProposal, EpisodicMemory, ProtectedMedia, User
from src.routers.recommendations import update_comment

NOTE = "my sister still watches this"
conn = app_db()
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.commit()
    db.add(DeletionProposal(id=1, user_id=1, media_id="m1", title="Show A", category="show",
                            service="sonarr", reason="Pitch", status="pending"))
    db.add(DeletionProposal(id=2, user_id=1, media_id="m2", title="Show B", category="show",
                            service="sonarr", reason="Pitch", status="deleted"))
    db.commit()


async def no_vector(*a, **k):
    return None

em._embed = no_vector
answer = {}


def model(request):
    if answer["body"] is None:
        raise httpx.ReadTimeout("", request=request)
    return httpx.Response(answer["status"], json={"message": {"content": answer["body"]}})


pi.ollama_client = lambda timeout=None: httpx.AsyncClient(transport=httpx.MockTransport(model))


def send(body, status=200, pid=1, comment=NOTE):
    """The route's answer, the proposal's status, and what was learned."""
    answer.update(body=body, status=status)
    r = asyncio.run(update_comment(pid, comment, User(id=1, is_admin=True)))
    with conn.get_db_session() as s:
        return r, s.get(DeletionProposal, pid).status, (
            s.query(EpisodicMemory).count(), s.query(ProtectedMedia).count())


def verdict(action):
    return json.dumps({"action": action, "reason": "R", "sentiment": "neutral", "aspects": []})


for name, body, status in (("no answer in time", None, 200), ("a 500", "", 500),
                           ("an empty answer", "", 200), ("cut-off JSON", '{"action": "KE', 200),
                           ("a list", "[]", 200)):
    r, row, learned = send(body, status)
    check(f"{name}: the route says the note was not read",
          r.get("unread") is True and r["is_kept"] is False, r)
    check(f"{name}: the proposal stays open and nothing is learned",
          row == "pending" and learned == (0, 0), (row, learned))

r, row, _ = send(None, comment="")
check("a cleared note is no unread note", r.get("unread") is False, r)
r, row, _ = send(None, pid=2)
check("a note on a closed proposal is not read, and not reported", r.get("unread") is False, r)
r, row, learned = send(verdict("DELETE"))
check("a note read as delete is read", r == {"ok": True, "is_kept": False, "unread": False}
      and row == "pending" and learned == (1, 0), (r, row, learned))
r, row, learned = send(verdict("KEEP"))
check("sent again and read as keep, it closes the proposal",
      r == {"ok": True, "is_kept": True, "unread": False}
      and row == "rejected" and learned == (2, 1), (r, row, learned))

# ── the card ────────────────────────────────────────────────────────────────
# The real chat.js in node; only the page and the network are stand-ins.
FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
RIG = r"""
import { readFile } from 'node:fs/promises';
const el = () => ({innerHTML: '', textContent: '', value: '', dataset: {}, closest: () => null,
                   classList: {add() {}, remove() {}, toggle() {}}, style: {setProperty() {}},
                   addEventListener() {}, setAttribute() {}, appendChild() {}});
const els = {}, store = {getItem: () => null, setItem() {}, removeItem() {}};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.matchMedia = () => ({matches: false, addEventListener() {}});
globalThis.localStorage = globalThis.sessionStorage = store;
globalThis.document = {getElementById: id => (els[id] ??= el()), querySelector: () => null,
  querySelectorAll: () => [], addEventListener() {}, createElement: el, documentElement: el(), body: el()};
let answer; const sent = [];
globalThis.fetch = async path => {
  if (path.startsWith('/i18n/')) return new Response(await readFile('.' + path));
  sent.push(new URL(path, 'http://x').searchParams.get('comment'));
  return new Response(JSON.stringify(answer), {status: 200, headers: {'content-type': 'application/json'}});
};
const { setLanguage, t } = await import('./js/i18n.js');
const { saveComment } = await import('./js/chat.js');
setLanguage(process.argv[2]);
const note = document.getElementById('del-comment-1'), hint = document.getElementById('del-note-hint-1');
const out = [];
async function leave(text, a) {
  note.value = text; answer = a; sent.length = 0;
  await saveComment(1);
  out.push({sent: [...sent], hint: hint.textContent});
}
const unread = {ok: true, is_kept: false, unread: true}, read = {ok: true, is_kept: false, unread: false};
await leave('keep it', unread);
await leave('keep it', read);
await leave('keep it', read);
await leave('other', unread);
await leave('', read);
console.log(JSON.stringify({out, saved: t('del.note_saved'), cleared: t('del.note_cleared'),
                            unread: t('del.note_unread')}));
process.exit(0);
"""
node = shutil.which("node")
if not node:
    print("  (node not installed - card skipped)")
    check.done()
    raise SystemExit
with tempfile.TemporaryDirectory(prefix="curatarr-note-") as d:
    tmp = Path(d)
    for part in ("js", "i18n"):
        shutil.copytree(FRONTEND / part, tmp / part)
    (tmp / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp / "rig.js").write_text(RIG, encoding="utf-8")
    for lang in ("en", "de"):
        p = subprocess.run([node, "rig.js", lang], cwd=tmp, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        if not check(f"{lang}: the card's rig ran", p.returncode == 0, p.stderr[:1500]):
            continue
        got = json.loads(p.stdout.strip().splitlines()[-1])
        first, again, same, other, cleared = got["out"]
        check(f"{lang}: an unread note is not reported as merely saved",
              first["hint"] == got["unread"] != got["saved"], first)
        check(f"{lang}: leaving the field again sends the unread note again",
              again == {"sent": ["keep it"], "hint": got["saved"]}, again)
        check(f"{lang}: a note that was read is not sent twice", same["sent"] == [], same)
        check(f"{lang}: an unread note can be cleared",
              cleared == {"sent": [""], "hint": got["cleared"]}, cleared)
check.done()
