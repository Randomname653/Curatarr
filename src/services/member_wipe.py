"""Delete everything Curatarr stored about one household member.

Removing a member only switched the account off: their history, taste,
chats, memories and picks stayed, so the account could come back. This is
the other way out, for a member who wants their data gone.

What it does, in one transaction:

* every table with a foreign key to ``users.id``: the member's rows are
  deleted (a nullable "who did this" column such as ``created_by`` is set
  to NULL instead, the row belongs to the household). The tables come from
  the ORM's metadata, so a new per-user table is covered without a change
  here; rows of other tables that point at a deleted row go first;
* the legacy ``chat_interactions`` table, where an old install still has it;
* ``protection_history.by_user_id`` (no foreign key) is set to NULL;
* the member's media-server id mapping and their ``app_state`` rows (the two
  key styles in use: ``…:user_id=<id>`` and ``<prefix>:<id>[:…]``);
* after the commit, the uploaded Spotify and Netflix files imported for
  the member (``data/imports/*/imported/<user id>/``, remove_member_files).
  Files imported before those per-member folders existed sit directly in
  ``imported/`` and say no owner, so they stay;
* the account itself stays as a switched-off row with only its server id
  and name: the syncs skip it, sign-in answers "Account deactivated", and
  the admin can switch it on again, which starts from nothing.

Media servers keep their own history: a member who is switched on again
gets their Plex or Jellyfin plays back with the next sync. Playlists in the
member's own Plex or Jellyfin account are theirs and stay there.
"""
import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from src.database.models import Base, User
from src.services import keep_aspects

logger = logging.getLogger(__name__)

# app_state keys of the "<prefix>:<user id>[:...]" style. The "user_id=<id>"
# style is caught by its pattern and needs no entry.
_STATE_PREFIXES = (
    "swipe_since_rebuild",
    "soulsync_neighbors",
    "principle_columns",
    "consideration_columns",
    "aspect_breadth",
    "music_match_cursor",
    "taste_play_marks",
    "mem_extract_cursor",
    # Jellyfin history cursors: left behind, the next poll of an account
    # switched on again reads only the last day, and the plugin backfill
    # counts as done, so its plays would not come back.
    "jellyfin_report_done",
    "jellyfin_report_upto",
    "jellyfin_poll_seeded",
    "jellyfin_last_poll",
    # Wrap-Up choices: the household comparison is opt-in, a fresh start
    # is not a yes.
    "wrapup_household",
    "wrapup_quotes_off",
)
_LEGACY_TABLES = ("chat_interactions",)


def _user_columns():
    """[(table, column, nullable)] for every column with a foreign key to
    users.id, children before parents."""
    out = []
    for table in reversed(Base.metadata.sorted_tables):
        if table.name == User.__tablename__:
            continue
        for col in table.columns:
            if any(fk.column.table.name == User.__tablename__ for fk in col.foreign_keys):
                out.append((table, col, bool(col.nullable)))
    return out


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def wipe_member(db: Session, user_id: int) -> dict:
    """Delete the member's data and switch the account off. Returns
    {table: rows touched}; the caller commits."""
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise LookupError("user not found")
    if user.is_admin:
        raise PermissionError("an admin's data is the household's: demote them first")

    counts: dict = {}
    cols = _user_columns()
    owned = {t.name: c.name for t, c, nullable in cols if not nullable}

    def note(name, n):
        if n:
            counts[name] = counts.get(name, 0) + n

    for table, col, nullable in cols:
        # rows elsewhere that point at a row about to go (e.g. a Shoko sync
        # entry for one of the member's plays)
        for fk_col in table.columns:
            for fk in fk_col.foreign_keys:
                parent = fk.column.table.name
                if parent in owned and parent != table.name and fk_col is not col:
                    n = db.execute(text(
                        f"DELETE FROM {_q(table.name)} WHERE {_q(fk_col.name)} IN "  # nosec B608 - names from the ORM
                        f"(SELECT {_q(fk.column.name)} FROM {_q(parent)} WHERE {_q(owned[parent])} = :u)"),
                        {"u": user_id}).rowcount
                    note(table.name, n)
        if nullable:
            n = db.execute(text(f"UPDATE {_q(table.name)} SET {_q(col.name)} = NULL "  # nosec B608 - names from the ORM
                                f"WHERE {_q(col.name)} = :u"), {"u": user_id}).rowcount
        else:
            n = db.execute(text(f"DELETE FROM {_q(table.name)} WHERE {_q(col.name)} = :u"),  # nosec B608 - names from the ORM
                           {"u": user_id}).rowcount
        note(table.name, n)

    present = {r[0] for r in db.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    for name in _LEGACY_TABLES:
        if name in present:
            note(name, db.execute(text(f"DELETE FROM {_q(name)} WHERE user_id = :u"),  # nosec B608 - literal above
                                  {"u": user_id}).rowcount)
    if "protection_history" in present:
        note("protection_history", db.execute(text(
            "UPDATE protection_history SET by_user_id = NULL WHERE by_user_id = :u"), {"u": user_id}).rowcount)
    if "server_id_map" in present:
        note("server_id_map", db.execute(text(
            "DELETE FROM server_id_map WHERE entity_type = 'user' AND canonical_key = :k"),
            {"k": f"user:{user_id}"}).rowcount)

    keys = [f"%user_id={user_id}", f"%user_id={user_id}:%"]
    for p in _STATE_PREFIXES:
        keys += [f"{p}:{user_id}", f"{p}:{user_id}:%"]
    note("app_state", sum(db.execute(text("DELETE FROM app_state WHERE key LIKE :k ESCAPE '\\'"),
                                     {"k": k.replace("_", "\\_")}).rowcount for k in keys))

    keep_aspects.forget(user_id)

    user.is_active = False
    user.token_version = (user.token_version or 0) + 1
    user.plex_token = None
    user.timezone = None
    user.ui_language = None
    user.last_login = None
    logger.info("[users] data of user %s deleted: %s", user_id,
                ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing stored")
    return counts


def remove_member_files(user_id: int) -> int:
    """Delete the uploads imported for the member. Files are not part of
    the transaction, so this runs after the commit: a wipe that rolls back
    keeps them. Returns how many files went."""
    import shutil

    from src.services import netflix_import, score_log, spotify_import
    removed = 0
    for base in (spotify_import.IMPORT_DIR, netflix_import.IMPORT_DIR):
        folder = base / "imported" / str(int(user_id))
        if folder.is_dir():
            removed += sum(1 for f in folder.rglob("*") if f.is_file())
            shutil.rmtree(folder)
    # Last: an unreadable log raises, and the files must be gone by then.
    score_log.forget(user_id)
    return removed
