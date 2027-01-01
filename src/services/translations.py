"""Stored translations of texts the curator reads again.

A text that goes back into prompts or comparisons (the taste text) stays in
English in its own table. A member with another language reads a translation
from ``text_translations``, made once per text and language by the custodian
job ``text_translations``; until it is there they read the English one. Another
language needs nothing here.
"""
import hashlib
import logging
import re

from src.database.connection import get_db_session
from src.database.models import CuratorPrinciple, ProtectedMedia, TasteVectorEntry, TextTranslation, User
from src.database.runner import run_write
from src.prompts.translate import TRANSLATE
from src.services.season_calendar import language_name
from src.services.stored_text import on_read
from src.services.taste_text import is_stats_line, join_parts, read_stats_line, split_parts
from src.services.user_language import user_language

logger = logging.getLogger(__name__)

_BUDGET = 60         # texts a run; the rest waits for the next tick
_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _taste_texts(db) -> list:
    """[(user id, text)] of the written taste texts; a line of counts has its own words."""
    return [(uid, text) for uid, stored in db.query(TasteVectorEntry.user_id, TasteVectorEntry.summary_text)
            for _, text in split_parts(stored) if text and not is_stats_line(text)]


_RULE_ID = re.compile(r"#\d+(?:: |$)")


def _split_related(related) -> tuple:
    """("#12: ", the words to translate) of the rule another one was compared
    with; no words for a bare number, a dash or a fixed note ("merged into #3")."""
    text = (related or "").strip()
    m = _RULE_ID.match(text)
    words = text[m.end():] if m else text
    return m.group() if m else "", "" if words in ("", "-", "—") or on_read(words) != words else words


def related_shown(related, done: dict):
    """``related`` with its words from ``done``; a fixed note as its key."""
    number, words = _split_related(related)
    if words:
        return number + done.get(words, words)
    text = (related or "").strip()
    return None if text in ("", "-", "—") else on_read(text)


def rules_shown(db, user_id: int, rows: list, lang: str) -> dict:
    """{English words: translated} for ``rows`` of rules. Blocking."""
    return shown(db, user_id, [t for p in rows for t in (p.text, _split_related(p.related)[1]) if t], lang)


def _rules(db) -> list:
    """The learned rules and the rule each was compared with, newest first."""
    rows = db.query(CuratorPrinciple.user_id, CuratorPrinciple.text, CuratorPrinciple.related).order_by(
        CuratorPrinciple.created_at.desc())
    return [(uid, t) for uid, text, related in rows for t in (text, _split_related(related)[1]) if t and t.strip()]


# A protection's reason is one line per pillar; the names stay out of the
# translation, the page has its own words for them (curation.js PILLAR_LINE).
_PILLAR = re.compile(r"\s*(?:(?:III|II|I|0)\s+)?(?:Household|Custodian|Resonance|Ego|Bitrate)\s+[—-]\s+")


def _split_reason(reason: str) -> tuple:
    """([pillar prefix per line], the text to translate); one empty prefix for prose."""
    lines = [ln for ln in reason.splitlines() if ln.strip()]
    found = [_PILLAR.match(ln) for ln in lines]
    if not lines or not all(found):
        return [""], reason
    return [m.group() for m in found], "\n".join(ln[m.end():] for ln, m in zip(lines, found))


def _protection_reasons(db) -> list:
    """The reasons of protected titles, newest first; a fixed sentence has its own words."""
    rows = db.query(ProtectedMedia.user_id, ProtectedMedia.reason).order_by(ProtectedMedia.created_at.desc())
    return [(uid, _split_reason(r)[1]) for uid, r in rows if r and r.strip() and on_read(r) == r]


# Every place that holds English texts a member reads: fn(db) -> [(user id, text)].
SOURCES = (_taste_texts, _rules, _protection_reasons)


def shown(db, user_id: int, texts: list, lang: str) -> dict:
    """{text: its stored translation}, for the texts that have one. Blocking."""
    if lang == "en" or not texts:
        return {}
    by_hash = {_hash(t): t for t in texts}
    rows = db.query(TextTranslation.source_hash, TextTranslation.text).filter(
        TextTranslation.user_id == user_id, TextTranslation.lang == lang).all()
    return {by_hash[h]: text for h, text in rows if h in by_hash}


def taste_shown(db, user_id: int, stored: str, lang: str) -> str:
    """The stored taste text as ``user_id`` reads it. Blocking."""
    parts = split_parts(stored)
    done = shown(db, user_id, [text for _, text in parts], lang)
    return join_parts([(tag, done.get(text) or read_stats_line(text, lang)) for tag, text in parts])


def reasons_shown(db, user_id: int, reasons: list, lang: str) -> dict:
    """{stored reason: as ``user_id`` reads it}, for those translated. A
    translation with another number of lines is left out. Blocking."""
    parts = {r: _split_reason(r) for r in reasons if r}
    done = shown(db, user_id, [text for _, text in parts.values()], lang)
    out = {}
    for r, (names, text) in parts.items():
        lines = [ln for ln in done.get(text, "").splitlines() if ln.strip()]
        if names == [""] and lines:
            out[r] = done[text]
        elif lines and len(lines) == len(names):
            out[r] = "\n".join(n + ln.strip() for n, ln in zip(names, lines))
    return out


def _pending() -> list:
    """[(user id, language, text)] still to translate; translations whose
    English text is gone are deleted. Blocking, writes."""
    with get_db_session() as db:
        texts = {(uid, _hash(text)): text for source in SOURCES for uid, text in source(db)}
        have = set()
        for row in db.query(TextTranslation.id, TextTranslation.user_id, TextTranslation.source_hash,
                            TextTranslation.lang).all():
            if (row.user_id, row.source_hash) in texts:
                have.add((row.user_id, row.source_hash, row.lang))
            else:
                db.query(TextTranslation).filter(TextTranslation.id == row.id).delete()
        db.commit()
        active = {uid for (uid,) in db.query(User.id).filter(User.is_active.is_(True))}
    langs = {uid: user_language(uid) for uid in {uid for uid, _ in texts} & active}
    return [(uid, langs[uid], text) for (uid, h), text in texts.items()
            if langs.get(uid, "en") != "en" and (uid, h, langs[uid]) not in have]


def _store(user_id: int, lang: str, source: str, text: str) -> None:
    with get_db_session() as db:
        db.add(TextTranslation(user_id=user_id, lang=lang, source_hash=_hash(source), text=text))
        db.commit()


async def run_translations(ask, on_text=None) -> bool:
    """The custodian job. ``ask(system, text, schema, num_predict)`` is the
    model call, ``on_text(i, total)`` the progress. True when nothing is left."""
    todo = await run_write(_pending)
    done = 0
    for i, (user_id, lang, text) in enumerate(todo[:_BUDGET]):
        if on_text is not None:
            on_text(i, len(todo))
        try:
            got = await ask(TRANSLATE.format(language=language_name(lang)), text, _SCHEMA, 1200)
            said = str(got["text"]).strip()
        except Exception as e:  # noqa: BLE001 - the English text stays, the next run asks again
            logger.warning("[translations] one text to %s failed (%s): %s", lang, type(e).__name__, e)
            continue
        if said:
            await run_write(_store, user_id, lang, text, said)
            done += 1
    if todo:
        logger.info("[translations] %d of %d text(s) translated", done, len(todo))
    return done == len(todo)
