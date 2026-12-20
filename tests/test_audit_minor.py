"""Second batch of small fixes from an outside code audit, each with the
case it missed.

    python tests/test_audit_minor.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import types

from src.services.i18n import UserError

# ── Ollama model names: name and tag, not a substring ─────────────────────
from src.services.llm_priority import _is_model  # noqa: E402

check("another size of the same family is another model",
      not _is_model("gemma4:31b", "gemma4:12b") and not _is_model("gemma4", "gemma4:12b"))
check("a missing tag is :latest; a namespace stays part of the name",
      _is_model("curator-a", "curator-a:latest") and _is_model("hf.co/x/y:Q4", "hf.co/x/y:Q4")
      and not _is_model("", "anything:latest"))

# ── title matching keeps other scripts and drops accents ──────────────────
from src.services.chat_entity import _norm_for_match  # noqa: E402

check("accents are dropped, punctuation is a space",
      _norm_for_match("Fïlm Ç — Dérnier!") == "film c dernier")
check("a Cyrillic or Japanese title is not wiped out",
      _norm_for_match("Сериал Б") == "сериал б" and _norm_for_match("映画A") == "映画a")

# ── the SPA catch-all: only /api/... is an unknown API path ───────────────
from src.main import catch_all  # noqa: E402


def _api_404(path):
    try:
        asyncio.run(catch_all(path))
    except UserError as e:
        return e.key == "err.api.unknown_path"
    except Exception:  # noqa: BLE001 - any other answer is not the API 404
        return False
    return False


check("/api/x and /api are API paths; api-docs is a page",
      _api_404("api/nope") and _api_404("api") and not _api_404("api-docs"))

# ── self-update: a detached HEAD is named as such ─────────────────────────
from src import self_update as su  # noqa: E402


def _git(cmd, **kw):
    a = cmd[1:]
    out = {"--abbrev-ref": "HEAD", "--left-right": "0 0"}
    text = next((v for k, v in out.items() if k in a), "" if a[0] == "status" else "a" * 40)
    return types.SimpleNamespace(returncode=0, stdout=text, stderr="")


st = su.check(fetch=False, run=_git)
check("a detached HEAD gives no branch and the detached reason",
      st["branch"] is None and st["reason_i18n"]["i18n"] == "update.why.detached", st)

# ── the PC agent: an empty target is a target, refused downstream ─────────
from src.pc_agent import Agent  # noqa: E402

seen = []
ag = Agent("t" * 20, apply_update=lambda **kw: seen.append(kw) or {"ok": False})
ag.update("")
check("an empty target reaches self_update (which refuses it), not a plain update",
      seen == [{"target": ""}], seen)

# ── endpoint policy: an unreadable resolved address is refused ────────────
from src.services import endpoint_policy as ep  # noqa: E402


async def _resolve():
    loop = asyncio.get_running_loop()

    async def bad(host, port, *a, **k):
        return [(2, 1, 6, "", ("not-an-ip", 0))]
    loop.getaddrinfo = bad
    return await ep.resolved_refusal("http://svc.example:8080")

check("a name resolving to an unreadable address is refused", bool(asyncio.run(_resolve())))

# ── Netflix files stay while an import reads them ──────────────────────────
from src.routers import imports as im  # noqa: E402

im._nf_running["task"] = True
try:
    im.netflix_clear(None)
    refused = False
except UserError as e:
    refused = e.status_code == 409
finally:
    im._nf_running.clear()
check("clearing the uploads during an import is refused", refused)

# ── MusicBrainz album cache: the artist is part of a name-only key ────────
from src.services import music_metadata as mm  # noqa: E402

keys = []


def _get(k):
    keys.append(k)
    return {"response": {"ok": 1}}


real_get = mm._cache_get
mm._cache_get = _get
try:
    asyncio.run(mm.fetch_musicbrainz_album("", "Live", "Artist A"))
    asyncio.run(mm.fetch_musicbrainz_album("", "Live", "Artist B"))
finally:
    mm._cache_get = real_get
check("two artists' albums of the same name have two cache rows",
      len(set(keys)) == 2 and all("live" in k for k in keys), keys)

# ── artist ids: MusicBrainz down is "genres unknown", not "no genres" ─────
from src.services import artist_ids as ai  # noqa: E402


async def _transient(name, mbid=None):
    return mm.TRANSIENT


real_fetch = mm.fetch_musicbrainz_artist
mm.fetch_musicbrainz_artist = _transient
try:
    g = asyncio.run(ai._genres("Artist A", "mb-1"))
finally:
    mm.fetch_musicbrainz_artist = real_fetch
check("an unanswered genre lookup is None, so a rewrite keeps the plays' genres", g is None)

# ── corpus repair: facets go before the merge mark ────────────────────────
import src.vector_store.chromadb_wrapper as cw  # noqa: E402
from src.services import corpus_repair as cr  # noqa: E402

order = []


class _Chroma:
    def get_by_id(self, d):
        return {"metadata": {}}

    def update_metadata(self, d, m):
        order.append("mark")
        raise RuntimeError("disk full")

    def facets_delete_by_parent(self, d):
        order.append("facets")


async def _run(fn, *a):
    return fn(*a)


real = cw.get_chroma_db, cw.run_chroma
cw.get_chroma_db, cw.run_chroma = (lambda: _Chroma()), _run
try:
    ok = asyncio.run(cr.merge_into_live("doc-b", "doc-a"))
finally:
    cw.get_chroma_db, cw.run_chroma = real
check("a failed merge mark leaves no hidden doc with live facets",
      order == ["facets", "mark"] and ok is False, order)

check.done()
