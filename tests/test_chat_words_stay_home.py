"""docs/PRIVACY.md: what anyone typed to the curator is never sent.

The chat looks a title up on the metadata services by name. When the model
finds no title in a message, a pattern takes what follows "what's a" or "do
you know", which is often the rest of a personal sentence. Here the detector,
the choice and the lookup are real; the model's answer is fake and every
request is caught before it leaves.

    python tests/test_chat_words_stay_home.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from urllib.parse import unquote_plus

import httpx

import src.services.chat_context as cx
import src.services.chat_title_choice as choice
import src.services.chat_title_detect as td
from _checks import with_users
from src.config import settings
from src.database.models import ConversationMessage

conn = app_db()
with_users(conn.engine, 1)
settings.TMDB_API_KEY = "k" * 32

SENT: list = []


async def caught(self, request, **kw):
    SENT.append(unquote_plus(str(request.url)) + " " + request.content.decode("utf-8", "replace"))
    return httpx.Response(200, json={}, request=request)


httpx.AsyncClient.send = caught


def say(key, **values):
    return key


def turn(text, model='{"title": ""}'):
    """Every request one free-chat turn without a thread title makes."""
    async def answer(query):
        return model

    async def run():
        status = []
        picked = await choice.choose_title(text, 1, "general", anchored=False, say=say, status=status)
        return await cx.title_context(text, "general", picked, None, say=say, status=status)
    td._extract_entity_llm = answer
    SENT.clear()
    return asyncio.run(run()), " ".join(SENT).lower()


for text, words in (
        ("What's a good film when i cannot sleep because my mother is ill?", "my mother is ill"),
        ("do you know how sad i was last week", "how sad"),
        ("do you know I was sad for weeks", "sad for weeks"),
        ("What about the film I saw after the funeral?", "funeral"),
        ("kennst du das wenn man nach der trennung nur noch heult", "trennung")):
    for name, model in (("names no title", '{"title": ""}'), ("gave no answer", "")):
        about, sent = turn(text, model)
        check(f"the model {name}, {text!r}: the words stay here", words not in sent, sent[:300])
        check("...and the thread gets no such title", about.title == "" and about.remember is None, about)

# a title the curator's last reply seems to name is no better than the message's
with conn.get_db_session() as db:
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="general",
                               content="I do not know how hard the week after the funeral was."))
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="general",
                               content="So what is that week after the funeral like for you"))
    db.commit()
_, sent = turn("tell me more about that show")
check("the last reply's words stay here too", "funeral" not in sent, sent[:300])

for text, model, title in (
        ("tell me about copper tide", '{"title": "copper tide"}', "copper tide"),
        ("Tell me about Copper Tide", '{"title": ""}', "copper tide"),
        ('what about "copper tide"?', '{"title": ""}', "copper tide")):
    about, sent = turn(text, model)
    check(f"a title is still looked up: {text!r}, model {model}", title in sent and about.title, sent[:300])

check.done()
