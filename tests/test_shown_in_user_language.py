"""What the curation pages and cards show in the member's language: plots from
TMDB per language, genres from the dictionary, rules and protection reasons
as stored translations.

    python tests/test_shown_in_user_language.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import time
from types import SimpleNamespace

app_db()

import src.services.media_enricher as me  # noqa: E402
import src.services.rec_art as art  # noqa: E402
import src.services.translations as tr  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import CuratorPrinciple, ProtectedMedia, User  # noqa: E402
from src.routers import recommendations as recs  # noqa: E402
from src.services.i18n import genre, word  # noqa: E402
from src.services.stored_text import english  # noqa: E402
from src.services.taste_text import read_stats_line, stats_line  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402

# ── plots ────────────────────────────────────────────────────────────────────
settings.TMDB_API_KEY = "test-key"
PLOTS = {("/movie/11", "de"): "Ein Plot.", ("/movie/11", None): "A plot.", ("/movie/12", "de"): ""}
calls = []


async def tmdb(client, path, params=None):
    lang = (params or {}).get("language")
    calls.append((path, lang))
    if path == "/movie/13":
        await asyncio.sleep(0.3)
        return {"id": 13, "poster_path": "/p.jpg", "overview": "Spaet."}
    return {"id": 1, "poster_path": "/p.jpg", "overview": PLOTS.get((path, lang), "")}


me._tmdb_get = tmdb


def card(i, **kw):
    return {"title": f"Film {i}", "category": "movie", "tmdb_id": i, "poster_url": "x", "synopsis": f"English {i}", **kw}


def localised(cards, lang, wait=2.0):
    asyncio.run(art.localise_synopses(cards, lang, wait=wait))
    return [c["synopsis"] for c in cards]


check("an English reader asks nothing", localised([card(11)], "en") == ["English 11"] and not calls)
check("the plot comes in the reader's language", localised([card(11)], "de") == ["Ein Plot."], calls)
check("TMDB has none in that language: the English one stays", localised([card(12)], "de") == ["English 12"])
n = len(calls)
check("both are kept", localised([card(11), card(12)], "de") == ["Ein Plot.", "English 12"] and len(calls) == n)
check("the English answer has an entry of its own",
      asyncio.run(art.fetch_tmdb("Film 11", "movie", tmdb_id=11))[1] == "A plot."
      and asyncio.run(art.fetch_tmdb("Film 11", "movie", tmdb_id=11, lang="de"))[1] == "Ein Plot.")
# No id on the card: a search by name can name another work, so the entry has
# to carry the card's own English plot.
FOUND = [{"id": 31, "overview": "A newer film of the name."}, {"id": 32, "overview": "English 32"}]


async def search(client, path, params=None):
    calls.append((path, (params or {}).get("language")))
    if path == "/search/movie":
        return {"results": FOUND}
    return {"id": 32, "poster_path": "/p.jpg", "overview": {"/movie/32": "Der richtige Plot."}.get(path, "Falsch.")}


me._tmdb_get = search
check("without an id the entry with the card's own plot is taken, not the first hit",
      localised([card(32, tmdb_id=None)], "de") == ["Der richtige Plot."], calls[-3:])
n = len(calls)
check("... and asked once", localised([card(32, tmdb_id=None)], "de") == ["Der richtige Plot."] and len(calls) == n)
check("none with that plot: the English one stays", localised([card(33, tmdb_id=None)], "de") == ["English 33"])
me._tmdb_get = tmdb
n = len(calls)
check("music, a card without a plot and a refused entry are left alone",
      localised([card(21, category="music"), card(22, synopsis=None), card(23, poster_url=None)], "de")
      == ["English 21", None, "English 23"] and len(calls) == n)


async def slow():
    c = card(13)
    t0 = time.monotonic()
    await art.localise_synopses([c], "de", wait=0.05)
    first, took = c["synopsis"], time.monotonic() - t0
    await asyncio.sleep(0.6)
    await art.localise_synopses([c], "de", wait=0.05)
    return first, took, c["synopsis"]


first, took, second = asyncio.run(slow())
check("a slow TMDB does not hold the page", first == "English 13" and took < 0.28, (first, took))
check("... and its answer is there on the next view", second == "Spaet.", second)

# ── genres ───────────────────────────────────────────────────────────────────
check("a known genre has its German name", word(genre("Science Fiction"), "de") == "Science-Fiction"
      and word(genre("adventure"), "de") == "Abenteuer")
check("... and its English one", word(genre("Adventure"), "en") == "Adventure")
check("an unknown one stays as it came", genre("Hardstyle") == "Hardstyle")
line = stats_line(4, 0.5, "Comedy, Hardstyle", "", "Film A")
check("the line of counts names them too", "Komödie, Hardstyle" in read_stats_line(line, "de"), read_stats_line(line, "de"))

# ── rules and protection reasons ─────────────────────────────────────────────
REASON = "III Household — Nobody watched it.\nBitrate — The file is large."
ODD = "I Resonance — One line.\n0 Ego — Another line."
KEPT = english("stored.kept_from_chat")
with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="u1", is_active=True, is_admin=True))
    db.flush()
    db.add(CuratorPrinciple(user_id=1, text="Keep the first of its kind.", related="Drop weak sequels.",
                            basis="converged", category="movie", status="shadow"))
    for rel in ("-", "merged into #50", "superseded by #7", "#12", "#12: Drop weak sequels."):
        db.add(CuratorPrinciple(user_id=1, text=f"Old rule {rel}", related=rel, basis="converged", status="merged"))
    for i, r in enumerate((REASON, ODD, KEPT)):
        db.add(ProtectedMedia(user_id=1, identifier=f"Film {i}", title=f"Film {i}", category="movie",
                              reason=r, source="judge", verdict="KEEP_WITH_FLAG" if i == 0 else "HARD_KEEP"))
    db.commit()
set_setting(1, "de")
SAID = {**{f"Old rule {r}": f"Alte Regel {r}" for r in ("-", "merged into #50", "superseded by #7", "#12", "#12: Drop weak sequels.")},
        "Keep the first of its kind.": "Behalte das Erste seiner Art.", "Drop weak sequels.": "Streiche schwache Fortsetzungen.",
        "Nobody watched it.\nThe file is large.": "Niemand hat es gesehen.\nDie Datei ist groß.",
        "One line.\nAnother line.": "Alles in einer Zeile."}
asked = []


async def ask(system, text, schema, num_predict):
    asked.append(text)
    return json.loads(json.dumps({"text": SAID[text]}))


check("everything is translated in one run", asyncio.run(tr.run_translations(ask)) is True, asked)
check("a reason goes out without its pillar names, a fixed sentence not at all", sorted(asked) == sorted(SAID), asked)
admin = SimpleNamespace(id=1, is_admin=True)
with get_db_session() as db:
    listed = {p["text"]: p for p in recs.list_principles(user=admin, db=db)["principles"]}
    rule = listed["Behalte das Erste seiner Art."]
    prot = {p["title"]: p["reason"] for p in recs.list_judge_protections(user=admin, db=db)["protections"]}
    down = recs.list_downscale_candidates(user=admin, db=db)["candidates"][0]
check("a rule is shown translated", (rule["text"], rule["related"])
      == ("Behalte das Erste seiner Art.", "Streiche schwache Fortsetzungen."), rule)
rel = {k.removeprefix("Alte Regel "): word(p["related"], "de") for k, p in listed.items() if k.startswith("Alte")}
check("a reference to another rule never goes to the model and reads in German", rel == {
    "-": None, "merged into #50": "zusammengeführt mit #50", "superseded by #7": "ersetzt durch #7", "#12": "#12",
    "#12: Drop weak sequels.": "#12: Streiche schwache Fortsetzungen."}, rel)
check("a reason keeps its pillars in place",
      prot["Film 0"] == "III Household — Niemand hat es gesehen.\nBitrate — Die Datei ist groß.", prot)
check("a translation that lost a line is not shown", prot["Film 1"] == ODD, prot)
check("a fixed sentence keeps its key", prot["Film 2"] == {"i18n": "stored.kept_from_chat"}, prot)
check("the downscale list reads the same text", down["bitrate_note"] == "Bitrate — Die Datei ist groß."
      and down["reason"] == prot["Film 0"], down)
check("a second run asks nothing", asyncio.run(tr.run_translations(ask)) is True and len(asked) == len(SAID))
with get_db_session() as db:
    check("the stored texts stay English", db.query(CuratorPrinciple).filter_by(status="shadow").one().text == "Keep the first of its kind."
          and db.query(ProtectedMedia).filter_by(title="Film 0").one().reason == REASON)
set_setting(1, "en")
with get_db_session() as db:
    check("an English reader reads them", "Keep the first of its kind."
          in {p["text"] for p in recs.list_principles(user=admin, db=db)["principles"]})
