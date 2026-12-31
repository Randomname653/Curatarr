"""The bell writes in the member's language (services/user_language), for its
own messages and for the check questions; both are written with no
conversation to read a language from.

    python tests/test_bell_language.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

app_db()

import src.services.llm_priority as lp  # noqa: E402
import src.services.proactive_messages as pm  # noqa: E402
import src.services.verification_session as vs  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services.user_language import set_setting  # noqa: E402

with get_db_session() as db:
    for uid, lang in ((1, "de"), (2, "en")):
        db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"u{uid}", is_active=True))
        db.add(WatchHistoryEntry(user_id=uid, plex_user_id=str(uid), plex_item_id="1", title="Film A",
                                 media_type="movie", viewed_at=datetime.utcnow() - timedelta(hours=3)))
for uid, lang in ((1, "de"), (2, "en")):
    set_setting(uid, lang)

asked: dict = {}


async def nothing(*a, **k):
    return None


async def write(trigger, taste, lang_directive="", voice=None):
    asked["bell"] = lang_directive


class Client:
    def __init__(self, *a, **k): ...
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json=None, **k):
        asked["question"] = json["messages"][-1]["content"]
        raise ValueError("offline")


async def questions(uid):
    return [{"type": "abandoned", "title": "Show A", "question": "Why did you stop Show A?"}]


pm._run_all_triggers = lambda *a, **k: {"type": "attention_deficit", "titles": ["Film A", "Film B"]}
pm._get_sonarr_index = nothing
pm.generate_proactive_message = write
vs.generate_verification_questions, vs.write_memory, vs.ollama_client = questions, nothing, Client
lp.make_room_for_summarizer = nothing

for uid, name in ((1, "German"), (2, "English")):
    asked.clear()
    asyncio.run(pm._generate_messages(uid))
    check(f"a bell message is asked for in {name}", f"Respond in {name}" in asked.get("bell", ""), asked)
    asyncio.run(vs.start_verification_session(uid))
    check(f"a check question is asked for in {name}", f"Respond in {name}" in asked.get("question", ""), asked)

check.done()
