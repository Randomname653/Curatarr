"""The admin's principles list (GET /api/recommendations/principles).

Each stored principle also carries its embedding as JSON, the biggest
column by far; the list shows text, basis, category, status, novelty, the
rule it relates to, how often it was reinforced and when it was made, and
reads only those. Newest first, the member's own only.

    python tests/test_principles_list.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import json
from datetime import datetime, timedelta

conn = app_db()

from src.database.models import CuratorPrinciple, User  # noqa: E402
from src.routers.recommendations import list_principles  # noqa: E402

now = datetime(2026, 11, 14, 20, 0)
with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True),
                User(id=2, plex_user_id="p2", plex_username="u2")])
    db.flush()
    db.add_all([
        CuratorPrinciple(user_id=1, text="Older rule.", basis="converged", category="movie",
                         status="active", novelty="new", related=None, times_reinforced=3,
                         embedding_json=json.dumps([0.1] * 8), created_at=now - timedelta(days=2)),
        CuratorPrinciple(user_id=1, text="Newer rule.", basis="user_established", category=None,
                         status="shadow", novelty="refinement", related="Older rule.", quote="my words",
                         times_reinforced=None, embedding_json=json.dumps([0.2] * 8), created_at=now),
        CuratorPrinciple(user_id=2, text="Someone else's.", status="active", created_at=now),
    ])
    db.commit()


class Admin:
    id = 1


statements: list = []


def spy(conn_, cursor, statement, *a):
    statements.append(statement)


from sqlalchemy import event  # noqa: E402

engine = conn.engine
event.listen(engine, "before_cursor_execute", spy)
with conn.get_db_session() as db:
    out = list_principles(Admin, db)["principles"]
event.remove(engine, "before_cursor_execute", spy)

check("the member's own, newest first", [p["text"] for p in out] == ["Newer rule.", "Older rule."], out)
check("every field the page shows", out[0] == {
    "id": out[0]["id"], "text": "Newer rule.", "basis": "user_established", "category": None,
    "status": "shadow", "novelty": "refinement", "related": "Older rule.", "quote": "my words", "times_reinforced": 0,
    "created_at": now.isoformat()}, out[0])
check("reinforcement counts come through", out[1]["times_reinforced"] == 3, out[1])
read = [s for s in statements if "curator_principles" in s]
check("the embedding column is not read", read and not any("embedding_json" in s for s in read), read)

check.done()
