"""An article anyone can edit must not stop the server.

A redirect onto a section makes the code look for the article's headings; a
line that opens like a heading and goes on in spaces took cubic time there,
on the event loop.

    python tests/test_wikipedia_hostile_article.py
"""
from _harness import app_db, check

app_db()

import asyncio  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402

from src.services import wikipedia_client as wc  # noqa: E402

LEAD = "Film B is a 1962 film about a lighthouse. " * 5
PLOT = "== Plot ==\nThe lamp goes out."
PAD = 1200          # about 1.7 s with the cubic pattern


class Resp:
    status_code = 200

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def served(extract):
    """Wikipedia's answers: one search hit, a redirect onto its section "Plot"."""
    async def get(client, params):
        if params.get("list") == "search":
            return Resp({"query": {"search": [{"title": "Film B"}]}})
        return Resp({"query": {"redirects": [{"from": "Film B", "to": "Films", "tofragment": "Plot"}],
                               "pages": {"1": {"extract": extract}}}})
    return get


async def blocked_while(coro):
    """(its result, the longest time the event loop stood still)."""
    worst = 0.0

    async def beat():
        nonlocal worst
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            worst, last = max(worst, now - last), now

    task = asyncio.create_task(beat())
    await asyncio.sleep(0.05)
    got = await coro
    await asyncio.sleep(0.05)
    task.cancel()
    return got, worst


# ── through the function the discussion calls ────────────────────────────────

# The first call loads the HTTP client, which is not the article's time.
wc._wiki_get = served(f"{LEAD}\n{PLOT}")
asyncio.run(wc.fetch_wikipedia_summary("Film B", "movie"))
for name, line in (("spaces", "==" + " " * PAD + "x"), ("tabs", "==" + "\t" * PAD + "x")):
    wc._wiki_get = served(f"{LEAD}\n{line}\n{PLOT}")
    got, worst = asyncio.run(blocked_while(wc.fetch_wikipedia_summary("Film B", "movie")))
    check(f"an article with a line of {name} blocks the loop for under half a second", worst < 0.5, f"{worst:.2f} s")
    check(f"... and its section is still found ({name})", bool(got) and got.endswith("The lamp goes out."), got)

# ── the headings are the same as before ──────────────────────────────────────

OLD = re.compile(r"(?m)^(={2,6})\s*(.+?)\s*\1\s*$")
ART = ("Lead.\n\n\n== Plot ==\nText.\n\n=== Part = Two ===\nMore == text ==.\n==Cast==\nA as B\n"
       "==  Wide  == \nx\n====== Deep ======\ny\n== a === \n=== b ==\n==== \n== no end\nend ==\n=One=\n"
       "== Ünïcode – 日本 ==\nz\n== Last ==")
want = [(m.start(), len(m.group(1)), m.group(2).strip()) for m in OLD.finditer(ART)]
check("the sample holds headings", len(want) >= 9, want)
check("same headings, levels and places", hasattr(wc, "_headings") and wc._headings(ART) == want,
      wc._headings(ART) if hasattr(wc, "_headings") else "no _headings")

check.done()
