"""Labels the server writes for both the model and the screen: English in
the prompt, the reader's language on screen.

    python tests/test_labels_in_user_language.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

app_db()

import src.services.model_update_eval as ev  # noqa: E402
import src.services.semantic_search as ss  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User  # noqa: E402
from src.routers import library  # noqa: E402
from src.services.i18n import read, word  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402
from src.services.watch_status import was_seen, watch_tag  # noqa: E402

LAST = datetime(2026, 3, 5)
SHOW = {"count": 12, "episodes": 12, "completed": True, "last": LAST, "media_type": "video"}
MUSIC = {"count": 4, "tracks": 3, "last": LAST, "media_type": "music"}
for status, en, de in (
        (None, "NOT watched", "nicht gesehen"),
        (MUSIC, "4 plays across 3 distinct tracks, last Mar 2026", "4 Wiedergaben von 3 Titeln, zuletzt März 2026"),
        ({**MUSIC, "count": 1, "tracks": 1}, "1 play across 1 distinct track, last Mar 2026",
         "1 Wiedergabe von 1 Titel, zuletzt März 2026"),
        ({**SHOW, "count": 14}, "12 episodes played (14 plays), last Mar 2026",
         "12 Folgen gesehen (14 Wiedergaben), zuletzt März 2026"),
        ({**SHOW, "sonarr": {"total_episodes": 12, "status": "ended"}}, "all 12 episodes played, series ended, last Mar 2026",
         "alle 12 Folgen gesehen, Serie beendet, zuletzt März 2026"),
        ({**SHOW, "episodes": 0, "count": 2}, "watched 2×, last Mar 2026", "2× gesehen, zuletzt März 2026"),
        ({**SHOW, "episodes": 0, "count": 1, "completed": False, "last": None}, "started, not finished",
         "angefangen, nicht beendet")):
    tag = watch_tag(status)
    check(f"watched tag: {en}", tag == en and read(tag, "de") == de, (tag, read(tag, "de")))

found_hits = ss._hits_from_results({"documents": [["", ""]], "metadatas": [[{"title": "Film A"}, {"title": "Film B"}]]})
check("a hit says whether it was seen", [h["seen"] for h in found_hits] == [False, False]
      and was_seen(SHOW) and was_seen(MUSIC) and not was_seen({**SHOW, "episodes": 0, "completed": False}), found_hits)

sn.tech_profile_for = lambda **k: {"mb_per_min": 9, "media_type": "movie", "resolution": "4k", "codec": "hevc", "versions": 2}
sn.size_outlier = lambda *a, **k: {"verdict": "bloated", "ratio": 2.4}
size = sn.short_size_tag(title="Film A")
check("size tag", size == "[size: 4K, bloated 2.4× ·dup×2]" and read(size, "de") == "[Größe: 4K, zu groß 2.4× ·doppelt×2]",
      (size, read(size, "de")))

ss._best_constraint_match = lambda text, neg, tags, used: (0.1, "Heist") if text == "calm" else (0.99, "Gore")
note = ss._evidence_scores(["calm", "no gore"], [["Heist"]], [{"title": "x", "score": 0.5}])[0][1]
check("fit note in English has no German word", "calm: no evidence (best: Heist 0.10)" in note and "violates" in note, note)
check("...and in German no English one", "calm: unbelegt (am nächsten: Heist 0.10)" in read(note, "de")
      and "widerspricht" in read(note, "de"), read(note, "de"))
check("a text without a key stays as it is", read("plain", "de") == "plain")

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="u1", is_active=True))


async def found(*a, **k):
    return {"results": [{"title": "Film A", "watch_tag": watch_tag(None), "size_tag": size, "fit_note": note},
                        {"title": "Film B", "watch_tag": watch_tag(SHOW), "size_tag": ""}], "mode": "evidence"}


ss.curated_search = found
for lang, first in (("de", "nicht gesehen"), ("en", "NOT watched")):
    set_setting(1, lang)
    hits = asyncio.run(library.semantic_library_search("calm", user=SimpleNamespace(id=1)))["results"]
    check(f"the search page gets its labels in {lang}", hits[0]["watch_tag"] == first
          and hits[0]["size_tag"] == read(size, lang) and hits[0]["fit_note"] == read(note, lang), hits[0])

hard = ev.guards({"gpu_share_pct": {"new": 70}, "failures": {"old": 0, "new": 2}, "gen_tok_s": {"old": 40, "new": 20}})
check("the update test's hard rules are named by key", len(hard) == 3
      and word(hard[1], "en") == "the new weights run only 70 % on the GPU (CPU spill)"
      and all(word(h, "de") != word(h, "en") for h in hard), [word(h, "de") for h in hard])

asked = []


async def ask(endpoint, model, system, user, schema):
    asked.append(system)
    return {"better": "tie", "recommendation": "either", "reason": "x"}


ev._ask = ask
side = {"titles": [{"title": "Film A", "monologue": "m", "verdict": {}}], "chat": [{"prompt": "p", "text": "t"}]}
asyncio.run(ev.evaluate({"old": side, "new": side, "summary": {}}, "e", "m", "\nRespond in German."))
check("every review question names the language", len(asked) == 5 and all("Respond in German" in s for s in asked), asked)

page = "".join((Path("frontend/js") / f"{name}.js").read_text(encoding="utf-8") for name in ("curation", "recs", "settings"))
for raw in ("esc(p.novelty)", "[p.basis, p.category].filter", "category_label", "esc(h.recommendation)", "esc(r.winner)",
            "unwatched|not"):
    check(f"no raw server word on the page: {raw}", raw not in page)

check.done()
