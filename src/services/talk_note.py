"""The note in front of the owner's message in a talk about a deletion.

Far up in the system prompt the curator passed over who else watches the title,
and it made up a reason where the owner gave none. Both are read here and said
right at the message (``note_for``), never stored with it.
"""
import logging
import re

from sqlalchemy.orm import Session

from src.database.models import DeletionProposal
from src.database.runner import in_session, run_read
from src.prompts import deletion as prompts
from src.services.chat_title_knowledge import proposal_others

logger = logging.getLogger(__name__)

# A message of these words alone decides and says nothing about why.
_DECIDES = frozenset("delete remove purge keep lösch lösche löschen weg entferne entfernen behalte behalten bleibt "
                     "bleib".split())
_AROUND = frozenset((
    "ok okay alright right fine good well yes yeah yep sure so then now just please lets let us".split()
    + "we i ill will can it this that one the film movie show series anime go ahead and away".split()
    + "gut ja jo na klar dann also jetzt bitte mal halt und einfach kann soll damit".split()
    + "wir ich ihn sie es den das die der".split()))


async def note_for(user_id: int, thread_id: str, text: str, *, reconsider: bool = False) -> str:
    """What the curator has to know at this message, "" for nothing.

    ``reconsider``: that turn answers with a scan result, which has the household in it."""
    number = thread_id.removeprefix("deletion_proposal:")
    if reconsider or number == thread_id or not number.isdigit():
        return ""
    notes = []
    try:
        others = await run_read(in_session, _watched_by_others, user_id, int(number))
        if others:
            notes.append(prompts.household_note("; ".join(others)))
    except Exception as e:  # noqa: BLE001 - the talk goes on without the note
        logger.warning("[chat] household note unreadable: %s", e)
    if decides_without_reason(text):
        notes.append(prompts.NO_REASON_GIVEN)
    return "\n".join(notes)


def _watched_by_others(user_id: int, proposal_id: int, db: Session) -> list:
    p = (db.query(DeletionProposal)
         .filter(DeletionProposal.id == proposal_id, DeletionProposal.user_id == user_id).first())
    return proposal_others(user_id, p.title, p.category or "movie", p.tmdb_id, db, really=True) if p else []


def decides_without_reason(text: str) -> bool:
    words = re.findall(r"\w+", (text or "").lower().replace("'", "").replace("’", ""))
    return "?" not in (text or "") and bool(_DECIDES & set(words)) and set(words) <= _DECIDES | _AROUND
