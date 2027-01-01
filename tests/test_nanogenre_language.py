"""The film and series nanogenres in the member's language: translated once for
the household, shown in the Wrap-Up; the music ones keep their English names.

    python tests/test_nanogenre_language.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

app_db()

import src.services.translations as tr  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import Nanogenre, TextTranslation, User  # noqa: E402
from src.routers import wrapup  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402


def add_user(db, uid):
    db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"u{uid}", is_active=True, is_admin=uid == 1))
    db.flush()


def add_name(db, idx, grp, name):
    db.add(Nanogenre(grp=grp, idx=idx, name=name, version=1, centroid=b"", top_genres=json.dumps(["Drama"]),
                     top_phrases=json.dumps(["quiet towns"])))


with get_db_session() as db:
    for uid in (1, 2, 3):
        add_user(db, uid)
    for i, (grp, name) in enumerate((("video", "quiet town drama"), ("video", "small town drama"),
                                     ("video", "space heist"), ("music", "dark synth pop"), ("video", None))):
        add_name(db, i, grp, name)
    db.commit()
for uid, lang in ((1, "de"), (2, "de"), (3, "en")):
    set_setting(uid, lang)

SAID = {"quiet town drama": "Kleinstadtdrama", "small town drama": "Kleinstadtdrama", "space heist": "Weltraum-Coup"}
asked = []


async def ask(system, text, schema, num_predict):
    asked.append((system, text))
    return {"text": SAID[text.split("\n")[0]]}


def run():
    return asyncio.run(tr.run_translations(ask))


def rows():
    with get_db_session() as db:
        return sorted((r.user_id, r.text) for r in db.query(TextTranslation))


check("the job runs through", run() is True)
check("two German members, each film name asked once, music never",
      sorted(t.split("\n")[0] for _, t in asked) == sorted(SAID), [t for _, t in asked])
check("the model sees what the name stands for", all("Drama" in t and "quiet towns" in t for _, t in asked), asked[0])
check("a name has its own prompt", all("German" in s and s != tr.TRANSLATE.format(language="German") for s, _ in asked))
check("both have the names, the English member none", len(rows()) == 6 and {u for u, _ in rows()} == {1, 2}, rows())

with get_db_session() as db:
    add_user(db, 4)
    db.commit()
set_setting(4, "de")
n = len(asked)
check("a member who comes later gets them without the model", run() is True and len(asked) == n
      and [u for u, _ in rows()].count(4) == 3, rows())

FACTS = {"nanogenres": {
    "top": [{"name": "quiet town drama", "hours": 5}, {"name": "dark synth pop", "hours": 2}],
    "new_to_you": ["space heist"], "count": 3,
    "by_month": {"2026-01": {"quiet town drama": 1.5, "small town drama": 2.0, "dark synth pop": 1.0}}}}
before = json.dumps(FACTS)
shown = wrapup._in_language(FACTS, "de", 1)["nanogenres"]
check("the Wrap-Up names them in German, music as it was",
      [x["name"] for x in shown["top"]] == ["Kleinstadtdrama", "dark synth pop"]
      and shown["new_to_you"] == ["Weltraum-Coup"] and shown["top"][0]["hours"] == 5, shown)
check("two names that read the same share one band of the river",
      shown["by_month"] == {"2026-01": {"Kleinstadtdrama": 3.5, "dark synth pop": 1.0}}, shown["by_month"])
check("... and one line under new to you", tr.names_shown(
    {"new_to_you": ["quiet town drama", "small town drama"]}, SAID)["new_to_you"] == ["Kleinstadtdrama"])
check("the stored facts stay English", json.dumps(FACTS) == before)
check("an English reader gets the facts as stored", wrapup._in_language(FACTS, "en", 3) is FACTS)
check("facts without nanogenres pass", wrapup._in_language({"top": []}, "de", 1) == {"top": []})

with get_db_session() as db:
    db.query(TextTranslation).delete()
    db.commit()
tried = []


async def away(system, text, schema, num_predict):
    tried.append(text)
    raise RuntimeError("the card is taken")


check("a model that is away ends the run at once, the job stays due",
      asyncio.run(tr.run_translations(away)) is False and len(tried) == 1, len(tried))
check("the next run goes on", run() is True and len(rows()) == 9, rows())

with get_db_session() as db:
    db.query(Nanogenre).filter(Nanogenre.name == "space heist").delete()
    db.commit()
run()
check("a name that is gone takes its translations along", "Weltraum-Coup" not in {t for _, t in rows()}, rows())
