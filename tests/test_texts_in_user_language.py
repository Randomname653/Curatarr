"""What the curator writes ahead is in the member's language: the openers
on the chat page, the questions that need no model, and the first short
words of a chat. The taste text stays English for the prompts.

    python tests/test_texts_in_user_language.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

app_db()

import src.services.chat_starters as cs  # noqa: E402
import src.services.embed_service as embed_service  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.taste_context as tc  # noqa: E402
import src.services.verification_session as vs  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import ChatStarter, User  # noqa: E402
from src.services.llm_utils import detect_user_language  # noqa: E402
from src.services.taste_text import is_stats_line, read_stats_line  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402

NAMES = {1: "German", 2: "English"}
with get_db_session() as db:
    for uid in NAMES:
        db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"u{uid}", is_active=True))
set_setting(1, "de")
set_setting(2, "en")
sent: list = []


class Client:
    def __init__(self, *a, **k): ...
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json=None, **k):
        sent.append(json["messages"][-1]["content"])
        raise ValueError("offline")


async def nothing(*a, **k):
    return []


async def call(owner, fn, **k):
    return await fn()


tc.ollama_client = cs.ollama_client = Client
tc.retrieve_memories = embed_service.evict_embedder = lp.make_room_for_summarizer = nothing
lp.background_curator_call = call
cs.collect_facts = lambda uid, **k: [{"kind": "now"}, {"kind": "last_watched", "title": "Film A"}]

# ── the taste text ──────────────────────────────────────────────────────────
for uid in NAMES:
    sent.clear()
    line = asyncio.run(tc._generate_taste_summary(uid, {"Drama": 1.0}, ["Film A"], 40, 0.9, themes=["loss"]))
    check(f"member {uid}: stored in English, other prompts read it", "Respond in English" in sent[0]
          and line.startswith("You've watched 40 items") and is_stats_line(line), line)
check("the line of counts reads in German without a model", read_stats_line(line, "de")
      == "Du hast 40 Titel gesehen oder gehört (im Schnitt 90% davon). Häufigste Genres: Drama. "
         "Wiederkehrende Themen: loss. Oft dabei: Film A.", read_stats_line(line, "de"))
check("a written text stays as it is", read_stats_line("You've watched how trust breaks.", "de") == "You've watched how trust breaks.")

# ── the openers ─────────────────────────────────────────────────────────────
for uid, name in NAMES.items():
    sent.clear()
    asyncio.run(cs.generate_starters(uid))
    check(f"the openers are asked for in {name}", f'"text" in {name}' in sent[0], sent[0][-900:])
FACTS = [{"title": "Series A", "pause": "normal: 1 day"}, {"title": "Series B", "pause": "longer than usual: 60 days"}]
for said in ("Zwei Folgen Series A, und schon liegt sie auf Eis?", "Hast du Series A aufgegeben?",
             "Series A kommt bei dir ins Stocken.", "Hast du das Interesse an Series A verloren?",
             "Series A hast du abgebrochen.", "Hast du Series A bewusst ruhen lassen?",
             "Hast du Series A schleifen lassen?", "Series A ist zu gut, um sie liegen zu lassen.",
             "Bist du bei Series A gestrandet?", "Sollen wir Series A wiederbeleben?"):
    check(f"scolding over a normal pace is dropped in German: {said}", not cs._pace_ok(said, "Series A", FACTS))
check("a real break may be named", cs._pace_ok("Hast du Series B aufgegeben?", "Series B", FACTS))
check("a plain question stays", cs._pace_ok("Wie fandest du die Satire in Series A?", "Series A", FACTS))


def open_texts(uid):
    return [s["text"] for s in cs.pick_starters(uid)]


with get_db_session() as db:
    for uid in NAMES:
        db.add(ChatStarter(user_id=uid, text="An old opener.", form="question", daypart="any", fact_used="x",
                           created_at=datetime.utcnow(), expires_at=datetime.utcnow() + timedelta(hours=9)))
set_setting(1, "de")
check("saving the same language keeps the openers", open_texts(1) == ["An old opener."])
set_setting(1, "en")
check("another language retires the openers in the old one", open_texts(1) == [])
check("...of this member only", open_texts(2) == ["An old opener."])
set_setting(1, "de")

# ── the questions without a model ───────────────────────────────────────────
KINDS = [{"kind": "dropped", "title": "Film A", "pct": 12, "episodes": 0},
         {"kind": "dropped", "title": "Series A", "pct": 12, "episodes": 1},
         {"kind": "dropped", "title": "Series A", "pct": 12, "episodes": 3},
         {"kind": "high_replay_episode", "title": "Series A", "ep_ref": "S1E1", "plays": 6},
         {"kind": "high_replay_track", "title": "Song A", "artist": "Artist A", "plays": 12},
         {"kind": "high_replay_track", "title": "Song A", "artist": None, "plays": 12},
         {"kind": "binge", "title": "Series A", "eps": 5},
         {"kind": "completed_series", "title": "Series A"},
         {"kind": "repeat_movie", "title": "Film A", "plays": 4},
         {"kind": "conflicted_genre", "genre": "Horror", "media_type": "movie"}]
for k in KINDS:
    en, de = vs.plain_question(k, "en"), vs.plain_question(k, "de")
    check(f"{k['kind']}: written in both languages, every slot filled",
          en != de and "{" not in en + de and "None" not in en + de and ("Du" in de or "du" in de), (en, de))
check("the English one is the known sentence", vs.plain_question(KINDS[2], "en")
      == "You bailed on 'Series A' at 12%, after 3 finished episodes — what killed it for you? "
         "Pacing, characters, or something else?", vs.plain_question(KINDS[2], "en"))


async def questions(uid):
    return [{"type": "dropped", "title": "Film A", "trigger": KINDS[0], "question": vs.plain_question(KINDS[0], "en")}]


vs.generate_verification_questions, vs.write_memory, vs.ollama_client = questions, nothing, Client
check("no model: the member still reads the question in their language",
      asyncio.run(vs.start_verification_session(1)) == vs.plain_question(KINDS[0], "de"))

# ── the first short words of a chat ─────────────────────────────────────────
with get_db_session() as db:
    check("too short to tell: the default decides", detect_user_language(1, db, current_message="ok?", default="de") == "de")
    check("a written message still outranks it", detect_user_language(
        1, db, current_message="please tell me what this is about", default="de") == "en")

check.done()
