"""Curatarr — the language a user's Curatarr speaks.

Two sources, the setting first (UX design record, stage 3.8):

* ``users.ui_language`` - "Language: Automatic / English / Deutsch" under
  Settings → Account, for every user, the owner too;
* "Automatic" (NULL): the language the user writes to the curator in most
  (``main_language``, stopwords, no model), English without
  messages.

It decides the UI (``frontend/i18n/<lang>.json``), every text the server
writes (cards, chips, Tonight, the Wrap-Up, playlist names) and how numbers
and dates read (``ui.loc``). It never decides the language of a chat
answer: that follows each message (``chat._detect_user_language``).
"""
import re
import time
from collections import Counter
from typing import Optional

from src.database.connection import get_db_session
from src.services.app_state import set_state
from src.services.clock import utc_now

_TTL_S = 3600
_cache: dict = {}            # user id -> (language, when)
_changes: dict = {}          # user id -> saves so far: a read older than the last save stores nothing
# The languages the UI is written in; "auto" (stored as NULL) detects.
UI_LANGUAGES = ("en", "de")
SETTINGS = ("auto",) + UI_LANGUAGES
# BCP 47 tags for Intl: the language -> a locale.
LOCALES = {"en": "en-US", "de": "de-DE", "fr": "fr-FR", "es": "es-ES", "it": "it-IT", "nl": "nl-NL"}


def stored_setting(user_id: int) -> str:
    """"auto", "en" or "de" - what the user picked. Blocking."""
    from src.database.models import User
    with get_db_session() as db:
        row = db.query(User.ui_language).filter(User.id == user_id).first()
    value = row[0] if row else None
    return value if value in UI_LANGUAGES else "auto"


def set_setting(user_id: int, value: str) -> str:
    """Store the user's pick ("auto" clears it); the next read uses it.
    ValueError for anything else. Blocking."""
    if value not in SETTINGS:
        raise ValueError(value)
    from src.database.models import ChatStarter, User
    before = user_language(user_id)
    with get_db_session() as db:
        row = db.get(User, user_id)
        if row is None:
            raise ValueError("no such user")
        row.ui_language = None if value == "auto" else value
        db.commit()
    _changes[user_id] = _changes.get(user_id, 0) + 1
    _cache.pop(user_id, None)
    if user_language(user_id) != before:
        # Stored texts are translated by a custodian job: due at its next tick.
        set_state("job_last_run:text_translations", "")
        # Openers are written ahead: the ones in the old language go.
        with get_db_session() as db:
            db.query(ChatStarter).filter(ChatStarter.user_id == user_id, ChatStarter.used_at.is_(None)).update(
                {"expires_at": utc_now()})
            db.commit()
    return value


_STOPWORDS = {
    "en": "the and is it that you to of this was not but have what with for".split(),
    "de": "der die das und ist nicht ich ein eine es mit auf zu den sich auch".split(),
    "fr": "le la les et est pas je une un que des du pour avec ce".split(),
    "es": "el la los las y es no que un una de por con para lo".split(),
    "it": "il la e è non che un una di per con lo gli sono".split(),
    "nl": "de het een en is niet ik dat van met op voor maar ook".split(),
}


def detect_language(texts: list) -> str:
    """The language most of these messages are written in, by stopwords —
    no model. English when nothing tips it."""
    score = Counter()
    for t in texts:
        words = re.findall(r"[a-zà-ÿäöüß]+", (t or "").lower())
        if not words:
            continue
        per = {lang: sum(1 for w in words if w in set(sw)) for lang, sw in _STOPWORDS.items()}
        best = max(per, key=per.get)
        if per[best]:
            score[best] += 1
    return score.most_common(1)[0][0] if score else "en"


def main_language(db, user_id: int) -> str:
    """The language the user writes to the curator in most (their last 300
    messages). Blocking."""
    from src.database.models import ConversationMessage as M
    rows = (db.query(M.content).filter(M.user_id == user_id, M.role == "user")
            .order_by(M.id.desc()).limit(300).all())
    return detect_language([c for (c,) in rows])


def detected_language(user_id: int) -> str:
    """The language the user writes to the curator in ("Automatic"). Blocking."""
    try:
        with get_db_session() as db:
            return main_language(db, user_id)
    except Exception:  # noqa: BLE001 - English is the safe default
        return "en"


def user_language(user_id: int) -> str:
    """'en', 'de', … for this user: the setting, else the detected
    language; read at most once an hour (a change clears it). Blocking."""
    hit = _cache.get(user_id)
    if hit and time.monotonic() - hit[1] < _TTL_S:
        return hit[0]
    gen = _changes.get(user_id, 0)
    setting: Optional[str]
    try:
        setting = stored_setting(user_id)
    except Exception:  # noqa: BLE001 - an unreadable setting is "Automatic"
        setting = "auto"
    lang = setting if setting != "auto" else detected_language(user_id)
    if _changes.get(user_id, 0) == gen:
        _cache[user_id] = (lang, time.monotonic())
    return lang


def ui_language(user_id: int) -> str:
    """The language the UI is drawn in: ``user_language`` where the UI is
    written in it, else English. Blocking."""
    lang = user_language(user_id)
    return lang if lang in UI_LANGUAGES else "en"


def user_locale(user_id: int) -> str:
    """The Intl locale for this user's numbers and dates. Blocking."""
    return LOCALES.get(user_language(user_id), "en-US")
