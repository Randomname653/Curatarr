"""
Curatarr — one deletion comment is one memory, however many titles it covers.

A bulk delete hands the same comment in once per title. Stored once per
title, one opinion was read by the model as often as titles went, came back
in slightly different words and counted several times. Here a title joins
the memory its comment already has; the titles are listed in the metadata.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

# The same words within this time are one comment; later they are said again.
SAME_COMMENT = timedelta(hours=1)
_NAMED = 3                  # titles the memory's sentence names


def _meta(raw) -> dict:
    try:
        m = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return m if isinstance(m, dict) else {}


def titles_of(meta: dict) -> list:
    """The titles a memory's metadata names."""
    if isinstance(meta.get("titles"), list):
        return [t for t in meta["titles"] if t]
    return [meta["title"]] if meta.get("title") else []


def _reason(mem) -> Optional[str]:
    """The comment a deletion memory holds; None for any other memory and for
    a delete without words of the owner's, where the title is all it says."""
    from src.services.keep_aspects import _PLAIN_DELETE, _reason_of
    if mem.memory_type != "feedback" or _meta(mem.metadata_json).get("source") != "deletion_comment":
        return None
    reason = _reason_of(mem.content)
    if not reason or reason.lower().startswith(_PLAIN_DELETE + ("user deleted",)):
        return None
    return reason


def _set_titles(mem, titles: list, reason: str) -> None:
    """Write the title list and the sentence that goes with it. The vector
    stays: the comment is what it says, not the names."""
    meta = _meta(mem.metadata_json)
    meta.pop("title", None)
    meta.pop("titles", None)
    if len(titles) == 1:
        meta["title"] = titles[0]
    else:
        meta["titles"] = titles
    named = ", ".join(f"'{t}'" for t in titles[:_NAMED])
    more = len(titles) - _NAMED
    if more > 0:
        named += f" and {more} more title{'s' if more > 1 else ''}"
    mem.metadata_json = json.dumps(meta)
    mem.content = f"The user agreed to delete {named}. Reason: {reason}"


def join_comment(user_id: int, title: str, reason: str, category: Optional[str]) -> Optional[int]:
    """Add the title to the memory this comment already has; its id, or None
    when the comment is new. Blocking: run_write."""
    from src.database.connection import get_db_session
    from src.database.models import EpisodicMemory as E
    from src.services.clock import utc_now
    from src.services.episodic_memory import not_superseded_sql
    with get_db_session() as db:
        for mem in (db.query(E).filter(
                E.user_id == user_id, E.memory_type == "feedback", E.media_category == category,
                E.created_at >= utc_now() - SAME_COMMENT, not_superseded_sql(E.metadata_json))
                .order_by(E.id)):
            said = _reason(mem)
            if said is None or said != reason.strip():
                continue
            titles = titles_of(_meta(mem.metadata_json))
            if title not in titles:
                _set_titles(mem, titles + [title], said)
                db.commit()
            return mem.id
    return None


def drop_title(mem, title: str) -> bool:
    """The owner changed their mind about one title of a comment: only that
    title leaves the list. False when the memory is about one title alone."""
    titles = titles_of(_meta(mem.metadata_json))
    reason = _reason(mem)
    if len(titles) < 2 or reason is None or title not in titles:
        return False
    _set_titles(mem, [t for t in titles if t != title], reason)
    return True


def merge_repeated() -> dict:
    """Comments stored once per title become one memory each. The first copy
    takes the titles; the others are marked superseded by it, so their text
    stays and nothing reads them. Idempotent. Blocking: run_write."""
    from src.database.connection import get_db_session
    from src.database.models import EpisodicMemory as E
    from src.services.clock import utc_now
    from src.services.episodic_memory import _SUPERSEDED_IMPORTANCE, not_superseded_sql
    open_: dict = {}                    # (user, category, comment) -> the memories of one comment
    groups = []
    with get_db_session() as db:
        for mem in (db.query(E).filter(E.memory_type == "feedback", not_superseded_sql(E.metadata_json))
                    .order_by(E.created_at, E.id)):
            reason = _reason(mem)
            if reason is None:
                continue
            k = (mem.user_id, mem.media_category, reason)
            group = open_.get(k)
            if group is None or (mem.created_at or datetime.min) - (group[0].created_at or datetime.min) > SAME_COMMENT:
                group = open_[k] = []
                groups.append((reason, group))
            group.append(mem)
        now = utc_now().isoformat()
        merged = copies = 0
        for reason, group in groups:
            if len(group) < 2:
                continue
            first, rest = group[0], group[1:]
            titles = list(dict.fromkeys(t for m in group for t in titles_of(_meta(m.metadata_json))))
            first.importance = max(m.importance or 0.0 for m in group)
            _set_titles(first, titles, reason)
            for m in rest:
                meta = _meta(m.metadata_json)
                meta.update(superseded_by=first.id, superseded_at=now, same_comment=True)
                m.metadata_json = json.dumps(meta)
                m.importance = _SUPERSEDED_IMPORTANCE
            merged += 1
            copies += len(rest)
        db.commit()
    if merged:
        logger.info("[memories] %d comment(s) stored once per title are one memory each now, "
                    "%d copies retired", merged, copies)
    return {"comments": merged, "copies": copies}
