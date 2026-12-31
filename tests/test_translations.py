"""Texts the curator reads again are stored in English; a member reads a
stored translation, made ahead by a job (services/translations).

    python tests/test_translations.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from types import SimpleNamespace

app_db()

import src.services.translations as tr  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import TasteVectorEntry, TextTranslation, User  # noqa: E402
from src.routers import history  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402
from src.services.member_wipe import wipe_member  # noqa: E402
from src.services.taste_text import stats_line  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402

STATS = stats_line(40, 0.9, "Drama", "", "Film A")
STORED = f"[MOVIE] You like quiet films.\n\n[SHOW] {STATS}\n\n[ANIME] You like loud shows."
with get_db_session() as db:
    for uid in (1, 2):
        db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"u{uid}", is_active=True, is_admin=uid == 1))
        db.flush()
        db.add(TasteVectorEntry(user_id=uid, summary_text=STORED, genre_affinity="{}", watch_count=40, avg_completion=0.9))
set_state("job_last_run:text_translations", "2026-01-01T00:00:00")
set_setting(1, "de")
set_setting(2, "en")
check("a new language brings the job forward", not get_state("job_last_run:text_translations"))

asked, answers = [], {}


async def ask(system, text, schema, num_predict):
    asked.append((system, text))
    return json.loads(answers[text])


def run():
    return asyncio.run(tr.run_translations(ask))


def summary(uid):
    with get_db_session() as db:
        return history.sync_status.__wrapped__(user=SimpleNamespace(id=uid), db=db)["taste_vector"]["summary"]


def rows():
    with get_db_session() as db:
        return sorted((r.user_id, r.lang, r.text) for r in db.query(TextTranslation))


before = summary(1)
check("until it is translated the English text shows", "[MOVIE] You like quiet films." in before, before)
check("the line of counts needs no model", "[SHOW] Du hast 40 Titel" in before, before)

answers["You like quiet films."] = json.dumps({"text": "Du magst stille Filme."})
answers["You like loud shows."] = "not json"
check("a failed text leaves the job due", run() is False)
check("only the German member's own texts are asked for, never the counts", len(asked) == 2, asked)
check("the request names the language", all("German" in system for system, _ in asked))
check("what worked is shown, the rest stays English", "[MOVIE] Du magst stille Filme." in summary(1)
      and "[ANIME] You like loud shows." in summary(1), summary(1))
check("an English reader reads the stored text", summary(2) == STORED, summary(2))
with get_db_session() as db:
    check("the stored text stays English for the curator",
          db.query(TasteVectorEntry).filter_by(user_id=1).one().summary_text == STORED)

answers["You like loud shows."] = json.dumps({"text": "Du magst laute Serien."})
asked.clear()
check("the next run does the rest and is done", run() is True and len(asked) == 1, asked)
asked.clear()
set_setting(1, "en")
check("back to English: the stored text at once", summary(1) == STORED)
run()
set_setting(1, "de")
check("...and back to German: no second translation", "Du magst laute Serien." in summary(1)
      and run() is True and not asked, asked)

with get_db_session() as db:
    db.query(TasteVectorEntry).filter_by(user_id=1).one().summary_text = "[MOVIE] You like quiet films."
run()
check("the translation of a text that is gone goes too", rows() == [(1, "de", "Du magst stille Filme.")], rows())
set_setting(2, "de")
run()
with get_db_session() as db:
    wipe_member(db, 2)
    db.commit()
check("deleting a member's data takes their translations", {r[0] for r in rows()} == {1}, rows())

check.done()
