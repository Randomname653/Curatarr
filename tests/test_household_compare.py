"""The household in a wrap-up: opt-in, only among those who said yes.

Owner decision: anything that reaches other people needs consent. A member
who turns the comparison on is compared with the other members who turned
it on, and with nobody else: a rank by hours, the household median on the
taste radar (two others at least, so the line is never one person's
shape), and a top title no other of them ever played. Nothing is stored,
so turning it off takes a member out of every comparison at once.

    python tests/test_household_compare.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import json
import re
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


from sqlalchemy.orm import sessionmaker  # noqa: E402

import src.services.household_compare as hc  # noqa: E402
import src.services.app_state as app_state  # noqa: E402
import src.services.wrapup_store as store  # noqa: E402
from src.database.models import Base, User, WatchHistoryEntry as W  # noqa: E402
from src.services.wrapup_facts import FACTS_VERSION  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


from _checks import memory_engine  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def fake_db_session():
    s = Session()
    try:
        yield s
        s.commit()
    finally:
        s.close()


hc.get_db_session = fake_db_session
from _checks import real_state  # noqa: E402
state = real_state()          # the real app_state table, not a dict

with fake_db_session() as db:
    for i, name in enumerate(("me", "guest", "person pb", "cleo", "dan"), 1):
        db.add(User(id=i, plex_user_id=str(i), plex_username=name, is_active=(name != "dan")))


def facts(hours, top, acclaim, novelty):
    return {"facts_version": FACTS_VERSION, "eligible": True,
            "tempo": {"hours": hours}, "top": [{"title": t, "hours": hours / 4} for t in top],
            "highbrow_comfort": {"highbrow": acclaim}, "discovery": {"new_share": novelty},
            "completion": {"completion_rate": 0.8}, "eras": {"split": {"catalogue": 0.4}}}


STORED = {2: facts(80, ["Film A", "Artist DA"], 0.2, 0.3), 3: facts(10, ["Film A"], 0.6, 0.7),
          4: facts(30, ["Film B"], 0.4, 0.5), 5: facts(99, ["Artist DA"], 0.9, 0.9)}
store.load = lambda uid, scope, period: {"facts": STORED.get(uid)}
with fake_db_session() as db:
    for uid, title in ((2, "Film A"), (3, "Artist DA"), (4, "Film B"), (5, "Series A")):
        db.add(W(user_id=uid, plex_user_id=str(uid), plex_item_id=f"k{uid}", title=title,
                 media_type="movie", viewed_at=datetime(2026, 3, 1)))
ME = facts(50, ["Artist DA", "Series A", "Film A"], 0.5, 0.4)

# ── 1. consent ───────────────────────────────────────────────────────────────
print("\n-- nobody is compared without saying yes --")
check("off until the member turns it on", hc.consented(1) is False
      and hc.compare(1, "all", "2026", ME) == {"consented": False})
hc.set_consent(1, True)
check("on, but nobody else said yes: nothing to compare", hc.compare(1, "all", "2026", ME)
      == {"consented": True, "members": 1})
hc.set_consent(2, True)
one = hc.compare(1, "all", "2026", ME)
check("one other: a rank, but no median (it would be that person's shape)",
      one["members"] == 2 and one["rank_hours"] == 2 and "radar_median" not in one)
hc.set_consent(3, True)
hc.set_consent(5, True)               # an inactive member is never compared
two = hc.compare(1, "all", "2026", ME)
check("only active members who said yes are compared", two["members"] == 3)
check("rank by hours among them", two["rank_hours"] == 2)
check("the median of the others on each axis",
      two["radar_median"]["Acclaim"] == 0.4 and two["radar_median"]["Novelty"] == 0.5)
check("'only you': the first top title none of them ever played",
      two["only_you"] == "Series A")
check("no other member's name or title leaves the block",
      not any(x in json.dumps(two) for x in ("guest", "person pb", "Film A", "Film B")))
hc.set_consent(3, False)
check("turning it off takes a member out at once",
      hc.compare(1, "all", "2026", ME)["members"] == 2)
STORED[2] = {**STORED[2], "facts_version": FACTS_VERSION - 1}
check("a member's wrap-up built on older facts is not compared",
      hc.compare(1, "all", "2026", ME) == {"consented": True, "members": 1})
# a series is played by its name, not by its episodes' titles; a plain item by its own title
from sqlalchemy import event  # noqa: E402
with fake_db_session() as db:
    db.add(W(user_id=2, plex_user_id="2", plex_item_id="e1", title="Pilot", series_title="Lost",
             media_type="show", viewed_at=datetime(2026, 3, 2)))
    db.add(W(user_id=4, plex_user_id="4", plex_item_id="e2", title="Episode 2", series_title="Artist BI",
             media_type="show", viewed_at=datetime(2026, 3, 2)))
    db.add(W(user_id=5, plex_user_id="5", plex_item_id="e3", title="Artist AV",
             media_type="movie", viewed_at=datetime(2026, 3, 2)))
with fake_db_session() as db:
    seen_sql = []
    def _note(conn, cur, statement, *rest):
        seen_sql.append(statement)
    event.listen(engine, "before_cursor_execute", _note)
    got = hc._played_by(db, [2, 4], ["Lost", "Pilot", "Film A", "Artist BI", "Artist AV", "Nope"])
    event.remove(engine, "before_cursor_execute", _note)
check("_played_by: series by name, items by title, an episode's own title is not a play of it",
      got == {"Lost", "Film A", "Artist BI"})
check("_played_by: one member's list only ('Artist AV' belongs to member 5)", "Artist AV" not in got)
check("_played_by: no coalesce() over the members' plays (it reads every row of theirs)",
      seen_sql and not any("coalesce" in q.lower() for q in seen_sql))
check("_played_by: at most two probes per title, however many plays there are",
      len([q for q in seen_sql if "watch_history" in q]) <= 2 * 6)
check("radar axes as the story draws them",
      hc.radar_axes({"tempo": {"hours": 10}, "top": [{"hours": 4}], "contrarian": {"gap": 1.5}})
      == {"Contrarian": 0.5, "Focus": 0.8})

# ── 2. nothing is stored, the story never sees it ────────────────────────────
print("\n-- worked out on open, never stored --")
router = (ROOT / "src/routers/wrapup.py").read_text(encoding="utf-8")
story = (ROOT / "src/services/wrapup_story.py").read_text(encoding="utf-8")
check("the page gets it next to the facts, not inside them",
      '"household": await run_read(compare, user.id, scope, period, facts)' in router
      and 'facts["household"]' not in router)
check("the curator's story is not given it", "household_compare" not in story)
check("the prefs read and set the consent",
      '"household" in body' in router and "set_consent" in router)

# ── 3. the page ─────────────────────────────────────────────────────────────
print("\n-- the page --")
JS = (ROOT / "frontend/js/wrapup_story.js").read_text(encoding="utf-8")
WRAPUP = (ROOT / "frontend/js/wrapup.js").read_text(encoding="utf-8")
APP = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "frontend/css/app.css").read_text(encoding="utf-8")
check("the toggle is a registered action", "toggleWrapupHousehold," in APP
      and "act('toggleWrapupHousehold')" in WRAPUP)
check("the median line is styled by class, dashed", ".wus-rd-median" in CSS and "dasharray" in CSS)
check("the identity slide passes the household median", "radar(f, d.household?.radar_median)" in JS)
node = shutil.which("node")
if node:
    body = re.sub(r"^import .*$", "", JS, flags=re.M).replace("export function", "function")
    harness = i18n_js() + r"""
const window = {matchMedia: () => ({matches: true})}; const document = {};
const esc = s => String(s ?? ''); const act = () => ''; const _posterImg = () => '';
const countTo = () => {}; const haptic = () => {}; const loc = () => undefined;
""" + body + """
const f = {tempo: {hours: 10}, top: [{hours: 4}], highbrow_comfort: {highbrow: 0.5},
  discovery: {new_share: 0.4}, completion: {completion_rate: 0.8}, eras: {split: {catalogue: 0.3}}};
const all = {Acclaim: 0.4, Novelty: 0.5, Commitment: 0.7, Catalogue: 0.2, Contrarian: 0.1, Focus: 0.6};
const part = {Acclaim: 0.4};
console.log(JSON.stringify({with: radar(f, all), without: radar(f), partial: radar(f, part)}));
"""
    r = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8")
    res = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    if r.returncode:
        print(r.stderr[:800])
    check("the radar draws the household median as a second, dashed shape",
          "wus-rd-median" in res.get("with", ""))
    check("...not without one, and not when it lacks an axis the shape has",
          "wus-rd-median" not in res.get("without", "x wus-rd-median")
          and "wus-rd-median" not in res.get("partial", "x wus-rd-median"))
else:
    print("  SKIP  node not installed: radar rendering not checked")

check.done()
