"""App help on demand (services/app_help): every chat turn carries the short
app map; a page's details join only when the message is about that page,
by name or by meaning. The cut-offs come from
tests/benchmarks/app_help/calibrate.py.
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from src.services import app_context, app_help, chat_prompt
from src.services.app_context import APP_HELP_TEMPLATES, render

# ── the map and the sections ─────────────────────────────────────────────────
short = render(app_context.APP_MAP_TEMPLATE)
manual = app_context.APP_MANUAL_BLOCK
check("the short map is a fraction of the whole manual",
      len(short) * 4 < len(manual))
check("the short map still names every page the user can open",
      all(render(f"⟦{k}⟧") in short for k in (
          "nav.history", "nav.recs", "nav.swipe", "nav.deletions", "nav.curation", "nav.kb",
          "nav.activity", "nav.reclassify", "nav.shows", "nav.movies", "nav.music", "nav.settings"))
      and "'Report'" in short and "Curatarr Recommended" in short)
check("the short map tells the curator not to guess what it was not told",
      "do not guess the details" in short)
check("the Knowledge Base section carries the healing states that used to ride every turn",
      app_context.KB_HEALING_TEMPLATE in APP_HELP_TEMPLATES["kb"])
check("every UI key a section names is in the drift registry",
      all(k in app_context.REFERENCED_UI_KEYS
          for t in APP_HELP_TEMPLATES.values() for k in app_context.keys_in(t)))

# ── the prompt ───────────────────────────────────────────────────────────────
plain = chat_prompt.build_system_prompt(voice="neutral", user_lang="en")
check("a turn without app help carries the short map and none of the details",
      short in plain and "APP HELP —" not in plain and "KNOWLEDGE BASE (enrichment health)" not in plain)
helped = chat_prompt.build_system_prompt(voice="neutral", user_lang="en", app_help="APP HELP — X\n")
check("app help sits right after the map, so the start of the prompt stays the same",
      helped.index(short) < helped.index("APP HELP — X")
      and helped[:helped.index("APP HELP — X")] == plain[:helped.index("APP HELP — X")])

# ── by name ──────────────────────────────────────────────────────────────────
check("a page named in English finds its section",
      app_help.by_name("Where are my Deletions?")[:1] == ["deletions"])
check("...and in German, by the German UI name",
      "deletions" in app_help.by_name("Was steht bei den Löschvorschlägen?")
      or "deletions" in app_help.by_name("Was ist ein Löschvorschlag?"))
check("a distinctive button names its page",
      "deletions" in app_help.by_name("What does Fix match do?"))
check("everyday words that are also UI labels name nothing",
      app_help.by_name("I loved Film A, keep it, the music was great, any movies like it?") == [])

# ── pick ─────────────────────────────────────────────────────────────────────
check("named sections come first, then the ones above the cut-off, at most two",
      app_help.pick(["kb"], [("swipe", 0.9), ("recs", 0.8), ("kb", 0.7)], 0.5) == ["kb", "swipe"])
check("nothing above the cut-off and nothing named: no help",
      app_help.pick([], [("swipe", 0.2)], 0.5) == [])
check("a model without a cut-off answers by name only",
      app_help.pick([], [("swipe", 0.99)], None) == [])


# ── help_for, embedder stubbed ───────────────────────────────────────────────
async def _fake_docs(texts, profile=None, gpu=False):
    return [[1.0, 0.0] if t.startswith("'Swipe'") else [0.0, 1.0] for t in texts]


async def _fake_query(text, profile=None):
    return [1.0, 0.0] if "rate" in text else None


from src.services import embed_service  # noqa: E402

_real_by_model = app_help.by_model
embed_service.embed_documents, embed_service.embed_query = _fake_docs, _fake_query


async def _model_unavailable(message):
    return None

app_help.by_model = _model_unavailable  # the curator call cannot run: the vector match answers
embed_service.get_profile = lambda: {"model": "embeddinggemma"}
app_help._VECS.clear()
out = asyncio.run(app_help.help_for("how do I rate things I saw at a friend's place", "de"))
check("a message close to a section's meaning gets that section, in the UI's language",
      out == render(APP_HELP_TEMPLATES["swipe"], "de"))
check("...a film question gets none",
      asyncio.run(app_help.help_for("what did you think of Film A?", "en")) == "")
check("a failed embedding still answers by name",
      "Activity" in asyncio.run(app_help.help_for("what is the Activity page?", "en")))



# ── the curator names the page ───────────────────────────────────────────────
def _model_says(page):
    async def _f(message):
        return page
    return _f


app_help.by_model = _model_says("report")
check("the page the curator names comes first, even when no word names it",
      asyncio.run(app_help.help_for("how much space did we win back", "en"))
      == render(APP_HELP_TEMPLATES["report"], "en"))
app_help.by_model = _model_says("")
check("the curator saying 'not about the app' keeps the vector out",
      asyncio.run(app_help.help_for("how do I rate things I saw at a friend's place", "en")) == "")
check("...and overrules a page name used as an everyday word",
      asyncio.run(app_help.help_for("you keep saying the setting is generic, and the plot makes progress", "en")) == ""
      and app_help.by_name("you keep saying the setting is generic, and the plot makes progress") != [])
app_help.by_model = _model_says(None)
check("...while a curator that cannot answer leaves the name match standing",
      "'Activity'" in asyncio.run(app_help.help_for("what is the Activity page?", "en")))
app_help.by_model = _model_says("kb")
out = asyncio.run(app_help.help_for("what does the Activity page show while the Knowledge Base fills?", "en"))
check("the curator's page and a named one, at most two, no repeats",
      out.startswith("APP HELP — 'Knowledge Base'") and "APP HELP — 'Activity'" in out and out.count("APP HELP —") == 2)

check("the page question lists every section and allows 'none'",
      set(app_help.PAGE_PURPOSE) == set(APP_HELP_TEMPLATES)
      and app_help._PAGE_SCHEMA["properties"]["app_page"]["enum"][0] == "")

# ── the page question gives up after its deadline ───────────────────────────
import contextlib  # noqa: E402
import logging  # noqa: E402
import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import httpx  # noqa: E402

from src.services import llm_priority, llm_utils, ollama_hosts, pc_guard  # noqa: E402


async def _hangs(request):
    await asyncio.sleep(5)
    return httpx.Response(200, json={"message": {"content": '{"app_page": "kb"}'}})


async def _answers(request):
    return httpx.Response(200, json={"message": {"content": '{"app_page": "kb"}'}})


@contextlib.asynccontextmanager
async def _no_gate(*a, **kw):
    yield


lines: list = []


class _Lines(logging.Handler):
    def emit(self, r):
        lines.append(r.getMessage())


logging.getLogger("src.services.app_help").addHandler(_Lines())
logging.getLogger("src.services.app_help").setLevel(logging.INFO)
saved = (llm_priority.curator_busy, llm_priority.curator_priority, ollama_hosts.host_for,
         pc_guard.ollama_client, app_help._PAGE_TIMEOUT_S, llm_utils.curator_payload)
llm_utils.curator_payload = lambda messages, **kw: {"model": "m", "messages": messages}
llm_priority.curator_busy = lambda: False
llm_priority.curator_priority = _no_gate
ollama_hosts.host_for = lambda role: SimpleNamespace(url="http://ollama.invalid")
handler = {"fn": _hangs}
pc_guard.ollama_client = lambda timeout, **kw: httpx.AsyncClient(
    timeout=60, transport=httpx.MockTransport(lambda r: handler["fn"](r)))
app_help._PAGE_TIMEOUT_S = 0.3
try:
    t0 = time.monotonic()
    got = asyncio.run(_real_by_model("where do I fix a wrong year"))
    took = time.monotonic() - t0
    check("a page question that hangs gives up at its deadline, not the client's timeout",
          got is None and took < 2, (got, round(took, 2)))
    check("...and its log line names the failure", any("TimeoutError" in x for x in lines), lines)
    handler["fn"] = _answers
    check("an answer inside the deadline is used",
          asyncio.run(_real_by_model("where do I fix a wrong year")) == "kb")
finally:
    (llm_priority.curator_busy, llm_priority.curator_priority, ollama_hosts.host_for,
     pc_guard.ollama_client, app_help._PAGE_TIMEOUT_S, llm_utils.curator_payload) = saved
check("the deadline stays short: answers took 1-5 s, the chat waits for it", app_help._PAGE_TIMEOUT_S <= 10)

check.done()
