"""Settings → Users → Delete data.

Removing a member only switched the account off and kept everything. Now
an admin can delete what Curatarr stored about a member: every row in every
table with a foreign key to users.id, the legacy chat table, the member's
app_state rows and server id mapping. The account stays as a switched-off
row, so the syncs skip it and sign-in is refused until it's switched on.

The seeding below is generic: one row per member in EVERY table that points
at users.id, so a table added later is covered without touching this test.

    python tests/test_member_wipe.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import Boolean, DateTime, Float, Integer, Numeric, text  # noqa: E402

connection = app_db()
from src.database.models import Base, User  # noqa: E402
from src.routers import users as users_router  # noqa: E402
from src.services import member_wipe  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

get_db_session = connection.get_db_session

with get_db_session() as db:
    admin = User(plex_user_id="p-admin", plex_username="Admin", is_admin=True, is_active=True)
    guest = User(plex_user_id="p-guest", plex_username="Guest", is_active=True, plex_token="tok-a",
               timezone="America/New_York", ui_language="de", token_version=2)
    ben = User(plex_user_id="p-person-pb", plex_username="Person PB", is_active=True, plex_token="tok-b")
    db.add_all([admin, guest, ben])
    db.commit()
    ADMIN, GUEST, BEN = admin.id, guest.id, ben.id

user_cols = member_wipe._user_columns()


def value(col, uid, n):
    t = col.type
    if isinstance(t, Boolean):
        return False
    if isinstance(t, (Integer, Numeric)):
        return n
    if isinstance(t, Float):
        return 0.0
    if isinstance(t, DateTime):
        return datetime(2026, 1, 1)
    return f"v-{uid}-{n}"


def seed(uid):
    """One row per member in every table that points at users.id; returns
    the tables it could not seed (with the reason)."""
    failed = {}
    with get_db_session() as db:
        for table in Base.metadata.sorted_tables:   # parents first
            mine = [c for c in table.columns
                    if any(fk.column.table.name == "users" for fk in c.foreign_keys)]
            if not mine or table.name == "users":
                continue
            row, n = {}, uid * 1000
            for c in table.columns:
                n += 1
                if c.primary_key and isinstance(c.type, Integer):
                    continue
                if c in mine:
                    row[c.name] = uid
                elif c.foreign_keys:
                    parent = next(iter(c.foreign_keys)).column.table.name
                    got = db.execute(text(f'SELECT id FROM "{parent}" ORDER BY id DESC LIMIT 1')).first()  # nosec B608 - test
                    row[c.name] = got[0] if got else None
                elif not c.nullable and c.default is None and c.server_default is None:
                    row[c.name] = value(c, uid, n)
            try:
                db.execute(table.insert().values(**row))
                db.commit()
            except Exception as e:  # noqa: BLE001 - reported below
                db.rollback()
                failed[table.name] = str(e).splitlines()[0][:120]
    return failed


failed = seed(GUEST) | seed(BEN)
check("every per-user table could be seeded", not failed, failed)
with get_db_session() as db:
    db.execute(text("CREATE TABLE IF NOT EXISTS chat_interactions (id INTEGER PRIMARY KEY, user_id INTEGER, msg TEXT)"))
    db.execute(text("INSERT INTO chat_interactions (user_id, msg) VALUES (:a, 'x'), (:b, 'y')"), {"a": GUEST, "b": BEN})
    db.execute(text("INSERT INTO server_id_map (entity_type, canonical_key, plex_id, match_method, last_verified_at) "
                    "VALUES ('user', :k, 'x', 'server', '2026-01-01'), ('user', :k2, 'y', 'server', '2026-01-01')"),
               {"k": f"user:{GUEST}", "k2": f"user:{BEN}"})
    db.commit()
for uid in (GUEST, BEN):
    set_state(f"curator_voice:user_id={uid}", "elite")
    set_state(f"swipe_since_rebuild:{uid}:movie", "3")
    set_state(f"mem_extract_cursor:{uid}:7", "9")
set_state(f"swipe_since_rebuild:{GUEST}0:movie", "kept")   # user 10x, not user x
set_state("lib_default:sonarr:quality_profile_id", "1")
# Per-member keys of the "<prefix>:<id>" style outside the first list: the
# Jellyfin history cursors (the plays come back only if they go) and two
# Wrap-Up choices (the household comparison is opt-in).
_PREFIXED = ("jellyfin_report_done", "jellyfin_report_upto", "jellyfin_poll_seeded",
             "jellyfin_last_poll", "wrapup_household", "wrapup_quotes_off")
for uid in (GUEST, BEN):
    for p in _PREFIXED:
        set_state(f"{p}:{uid}", "2026-01-01T00:00:00" if p in ("jellyfin_report_upto", "jellyfin_last_poll") else "1")


def rows(uid):
    out = {}
    with get_db_session() as db:
        for table, col, _ in user_cols:
            n = db.execute(text(f'SELECT COUNT(*) FROM "{table.name}" WHERE "{col.name}" = :u'),  # nosec B608 - test
                           {"u": uid}).scalar()
            if n:
                out[f"{table.name}.{col.name}"] = n
        n = db.execute(text("SELECT COUNT(*) FROM chat_interactions WHERE user_id = :u"), {"u": uid}).scalar()
        if n:
            out["chat_interactions"] = n
    return out


before_ben = rows(BEN)
check("seeded: Guest has rows in every per-user table", len(rows(GUEST)) == len(user_cols) + 1, rows(GUEST))

# ── the refusals ─────────────────────────────────────────────────────────────
with get_db_session() as db:
    admin_obj = db.get(User, ADMIN)
    for target, code, label in ((ADMIN, 400, "yourself"), (999, 404, "a user that isn't there")):
        try:
            users_router.delete_user_data(target, admin_obj, db)
            check(f"refused: {label}", False)
        except HTTPException as e:
            check(f"refused: {label}", e.status_code == code, e.status_code)
with get_db_session() as db:
    db.query(User).filter(User.id == BEN).update({"is_admin": True})
    db.commit()
    try:
        users_router.delete_user_data(BEN, db.get(User, ADMIN), db)
        check("refused: another admin", False)
    except HTTPException as e:
        check("refused: another admin", e.status_code == 400, e.status_code)
    db.query(User).filter(User.id == BEN).update({"is_admin": False})
    db.commit()
check("a refusal deleted nothing", rows(BEN) == before_ben)

# ── the wipe ─────────────────────────────────────────────────────────────────
with get_db_session() as db:
    res = users_router.delete_user_data(GUEST, db.get(User, ADMIN), db)
check("answers with what went", res["ok"] and res["deleted"].get("watch_history") == 1, res)
check("nothing of Guest is left in any per-user table", rows(GUEST) == {}, rows(GUEST))
check("Person PB is untouched", rows(BEN) == before_ben, (rows(BEN), before_ben))
check("Guest's app_state rows are gone, both key styles",
      get_state(f"curator_voice:user_id={GUEST}") is None and get_state(f"swipe_since_rebuild:{GUEST}:movie") is None
      and get_state(f"mem_extract_cursor:{GUEST}:7") is None)
check("Person PB's app_state rows and a look-alike key stay",
      get_state(f"curator_voice:user_id={BEN}") == "elite" and get_state(f"swipe_since_rebuild:{GUEST}0:movie") == "kept"
      and get_state("lib_default:sonarr:quality_profile_id") == "1")
with get_db_session() as db:
    left = db.execute(text("SELECT canonical_key FROM server_id_map WHERE entity_type='user'")).scalars().all()
    a = db.get(User, GUEST)
    check("Guest's server id mapping is gone, Person PB's stays", left == [f"user:{BEN}"], left)
    check("the account stays, switched off, only its server id and name kept",
          a is not None and a.is_active is False and a.plex_token is None and a.timezone is None
          and a.ui_language is None and a.plex_user_id == "p-guest" and a.plex_username == "Guest")
    check("Guest's sessions die: the token version moved on", a.token_version == 3, a.token_version)
    check("a household row Guest made stays, without Guest's name on it",
          all(db.execute(text(f'SELECT COUNT(*) FROM "{t.name}"')).scalar() >= 1  # nosec B608 - test
              for t, c, nullable in user_cols if nullable))

check("Guest's Jellyfin cursors and Wrap-Up choices are gone, Person PB's stay",
      all(get_state(f"{p}:{GUEST}") is None for p in _PREFIXED)
      and all(get_state(f"{p}:{BEN}") for p in _PREFIXED),
      {p: (get_state(f"{p}:{GUEST}"), get_state(f"{p}:{BEN}")) for p in _PREFIXED})


with get_db_session() as db:
    res = users_router.delete_user_data(GUEST, db.get(User, ADMIN), db)
check("running it twice is harmless", res["ok"] and res["deleted"] == {}, res)


class _Jellyfin:
    """Records what the history sync asks Jellyfin for."""
    def __init__(self):
        self.calls = []

    async def user_states(self, user, since=None):
        self.calls.append(("states", since))
        return []

    async def plays(self, user, since=None):
        self.calls.append(("plays", since))
        return []


from src.services.media_server import jellyfin_history  # noqa: E402
jf = _Jellyfin()
poll = asyncio.run(jellyfin_history.poll_user(jf, GUEST, "p-guest"))
report = asyncio.run(jellyfin_history.import_report(jf, GUEST, "p-guest"))
check("switched on again, Jellyfin's history is read from the start",
      poll.get("first") is True and ("states", None) in jf.calls and ("plays", None) in jf.calls,
      (poll, report, jf.calls))
from src.services import household_compare  # noqa: E402
check("switched on again, Guest is out of the household comparison until a new yes",
      not household_compare.consented(GUEST) and household_compare.consented(BEN))

check.done()
