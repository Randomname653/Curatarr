"""The log files keep no words of a member.

docs/PRIVACY.md says Delete data removes everything Curatarr stored about a
member, and it does not reach ``data/logs/``. So chat messages, memories and
the reasons for a keep are not written there, also not as the values of a
failed database statement.

    python tests/test_member_words_in_logs.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import io
import json
import logging

from sqlalchemy.exc import IntegrityError

conn = app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.memory_extraction as mx  # noqa: E402
import src.services.protection_intent as pi  # noqa: E402
from src.database.models import CuratorPrinciple, ProtectedMedia, User  # noqa: E402
from src.services import curator_principles as cp  # noqa: E402
from src.services.chat_title_detect import _normalize_typos  # noqa: E402

MARK = "log-marker-member"
OUT = io.StringIO()
_handler = logging.StreamHandler(OUT)
root = logging.getLogger()
root.addHandler(_handler)
root.setLevel(logging.INFO)

with conn.get_db_session() as db:
    db.add(User(id=7, plex_user_id="7", plex_username="Guest", is_active=True))
    db.commit()


def logged(run) -> str:
    """What the log got while ``run`` ran."""
    start = len(OUT.getvalue())
    run()
    return OUT.getvalue()[start:]


def clean(name, run, says):
    """The line is still there, the member's words are not in it."""
    out = logged(run)
    check(name, says in out and MARK not in out, out[-400:])


async def _nothing(*a, **k):
    return None


async def _saved(**k):
    return 11


def _model(content):
    class _C:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            class _R:
                status_code = 200

                def json(self):
                    return {"message": {"content": content}}

                def raise_for_status(self):
                    pass
            return _R()
    return _C


em.write_memory, em.resolve_memory_conflicts = _saved, _nothing
em.update_taste_profile_from_memory = _nothing
lp.make_room_for_summarizer = lp.wait_quiet = _nothing


def extract(content):
    def run():
        mx.ollama_client = _model(content)
        asyncio.run(mx._run_memory_extraction(7, "p", "movie"))
    return run


clean("a saved memory is logged by its id",
      extract(json.dumps([{"type": "preference", "content": f"likes {MARK}", "title": "Film A"}])), "ID: 11")
clean("a memory without a title is refused without its text",
      extract(json.dumps([{"type": "preference", "content": f"the film {MARK}"}])), "pronoun-only")
clean("an unreadable model answer is logged by its length", extract(f"{MARK} is no JSON"), "JSON parse failed")
real_deleted, mx._deleted_after_talk = mx._deleted_after_talk, lambda *a: "Film B"
clean("a keep wish that came too late is logged by its title",
      extract(json.dumps([{"content": f"wants to keep Film B, {MARK}", "title": "Film B"}])), "keep wish")
mx._deleted_after_talk = real_deleted


def protect():
    asyncio.run(pi.handle_protection_intent(
        7, f"ACTION: PROTECT_MEDIA | TITLE: Film B | REASON: {MARK} | RESOLUTION: override"
           f" | OVERRIDE_REASON: {MARK}", "movie"))


clean("a new keep is logged without its reason", protect, "PROTECTED MEDIA ADDED")
clean("a repeated keep too", protect, "PROTECTED MEDIA UPDATED")
with conn.get_db_session() as db:
    check("the reason itself is stored", db.query(ProtectedMedia).filter_by(user_id=7).one().reason == MARK)
clean("a message without a keep cue is logged by its length",
      lambda: pi.protection_gate(f"{MARK} hello there"), "pre-gate")


async def _protects(*a, **k):
    return "ACTION: PROTECT_MEDIA | TITLE: Film C | REASON: x"


pi._call_protection_classifier = _protects
clean("a delete wish that overrules the check is not quoted",
      lambda: asyncio.run(pi.detect_and_handle_protection(
          7, f"keep nothing, get rid of it, {MARK}", "ok", "Film C")), "delete-intent")
clean("a deletion comment is not quoted",
      lambda: asyncio.run(pi.analyze_deletion_comment(7, "Film D", f"Deleted: {MARK}", "movie")), "Short-circuit")
clean("a corrected typo does not log the message",
      lambda: _normalize_typos(f"{MARK} from 202ß"), "typo-normalize")

with conn.get_db_session() as db:
    db.add(CuratorPrinciple(id=5, user_id=7, text=f"{MARK} rule", status="active"))
    db.commit()
clean("a reinforced principle is logged by its id", lambda: cp._reinforce_duplicate(7, "", 5), "reinforced #5")
clean("... also when it is found by its words", lambda: cp._reinforce_duplicate(7, f"{MARK} rule", None), "reinforced #5")


def failed_insert(session):
    def run():
        with session() as db:
            db.add(ProtectedMedia(user_id=999, identifier=MARK, title=MARK, category="movie", reason=MARK))
            try:
                db.commit()
            except IntegrityError as e:
                db.rollback()
                logging.getLogger("t").error("write failed: %s", e, exc_info=True)
    return run


clean("a failed statement does not log its values", failed_insert(conn.get_db_session), "write failed")

check.done()
