"""A learned rule is stored with the owner's own words it rests on.

The model names the words, the code looks them up in the owner's messages; a
rule whose words are not there is not stored.

    python tests/test_principle_quote.py
"""
from _harness import app_db, check

conn = app_db()

import asyncio  # noqa: E402

import src.services.curator_principles as cp  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import ConversationMessage, CuratorPrinciple, User  # noqa: E402
from src.routers import chat  # noqa: E402
from src.routers.recommendations import list_principles  # noqa: E402

SAID = ["I don’t like sitcoms,\nthey repeat   themselves. The jokes are old and I am bored after ten minutes.",
        "ok, we delete it"]

# ── the lookup ───────────────────────────────────────────────────────────────

own = cp.own_words
check("the words come back as they were written", own("i don't like sitcoms, they repeat themselves", SAID)
      == "I don’t like sitcoms,\nthey repeat   themselves", own("i don't like sitcoms, they repeat themselves", SAID))
check("a quote with a gap is found part by part", own("I don't like sitcoms ... I am bored", SAID)
      == "I don’t like sitcoms … I am bored", own("I don't like sitcoms ... I am bored", SAID))
check("pieces in another order, or from two messages, are no quote",
      own("I am bored ... I don't like sitcoms", SAID) is None and own("bored ... we delete it", SAID) is None)
check("whole words only", own("like sit", SAID) is None)
check("words the owner never wrote are no quote", own("sitcoms lack depth", SAID) is None)
check("nothing is no quote", own("", SAID) is None and own(" ... ", SAID) is None and own(None, SAID) is None
      and own("sitcoms", []) is None)
long = own("word " * 200, ["word " * 200])
check("a long one is cut", len(long) <= 402 and long.endswith(" …"), len(long))

# ── storing ──────────────────────────────────────────────────────────────────

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True))
    db.flush()
    for role, text in (("user", SAID[0]), ("assistant", "It lacks depth and ambition."), ("user", SAID[1]),
                       ("assistant", "Gone.")):
        db.add(ConversationMessage(user_id=1, role=role, content=text, thread_id="t1"))
    db.commit()

settings.PRINCIPLES_ENABLED = True
settings.PRINCIPLE_AUTO_ACTIVATE = False
RULES = [("Sitcoms that repeat themselves are not kept.", "I don't like sitcoms"),
         ("A work needs depth.", "It lacks depth and ambition."),
         ("A work needs ambition.", None)]
compared: list = []


async def curator(system, user, schema, num_predict=800, host=None):
    if system == cp.prompts.EXTRACT:
        need = schema["properties"]["principles"]["items"]
        check("the model has to name the words, before the rule",
              "quote" in need["required"] and list(need["properties"])[0] == "quote")
        return {"principles": [{"principle": p, "basis": "converged", **({"quote": q} if q else {})}
                               for p, q in RULES]}
    compared.append(user)
    return {"results": [{"n": n, "verdict": "NEW", "related": "-"} for n in (1, 2, 3)]}


async def no_embed(text, kind="document"):
    return None


cp._curator_json, cp._embed = curator, no_embed
stored = asyncio.run(cp.capture_principles_from_thread(1, "t1", "show"))
check("only the rule with the owner's words is stored", [s["text"] for s in stored] == [RULES[0][0]], stored)
check("... and only it is compared", len(compared) == 1 and "ambition" not in compared[0], compared)


class Admin:
    id = 1


def listed():
    with conn.get_db_session() as db:
        return list_principles(Admin, db)["principles"]


check("the page gets the words", [p["quote"] for p in listed()] == ["I don’t like sitcoms"], listed())

RULES[:] = RULES[1:]
compared.clear()
check("without any, nothing is compared or stored",
      asyncio.run(cp.capture_principles_from_thread(1, "t1", "show")) == [] and not compared and len(listed()) == 1)

# ── an older database ────────────────────────────────────────────────────────

with conn.engine.connect() as c:
    c.exec_driver_sql("ALTER TABLE curator_principles DROP COLUMN quote")
    c.commit()
conn._migrate_columns()
check("an older database gets the column, its rules have no words", [p["quote"] for p in listed()] == [None])
with conn.get_db_session() as db:
    db.query(CuratorPrinciple).update({"quote": "I don't like sitcoms"})
    db.commit()

# ── clearing the chat ────────────────────────────────────────────────────────

asyncio.run(chat.clear_chat_history(thread_id="", force=True, user=Admin))
check("another thread's clearing leaves the words", listed()[0]["quote"] is not None)
asyncio.run(chat.clear_chat_history(thread_id=None, force=False, user=Admin))
check("clearing the whole chat takes the words, the rule stays",
      listed()[0]["quote"] is None and listed()[0]["text"].startswith("Sitcoms"), listed())

check.done()
