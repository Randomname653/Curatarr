"""The deletion card's "Why?" — the score taken apart, and that it adds up.

A UI audit found: each card showed "87%" with the tooltip "How sure the
judge is that this can go". It was neither a probability nor the judge's:
it is the shortlist score (taste mismatch × 80 + size − ratings + feedback
+ similarity to dropped titles − listening protection − learned keep
rules) divided by 100 and clamped. The card now says Cut / Your call, and
"Why?" lists the strongest terms of that score. This suite pins that the
terms are labelled honestly, add up to the score they explain, survive the
trip through the database, and that existing databases gain the column.

    python tests/test_score_factors.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from src.services.i18n import word  # noqa: E402

import json
import re
from pathlib import Path


from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import src.database.connection as conn_mod
import src.routers.recommendations as recs
import src.services.recommendations_engine as eng
from src.database.models import Base, DeletionProposal
from tests.frontend_files import everything

ROOT = Path(__file__).resolve().parents[1]


TERMS = dict(mismatch=0.82, taste_src="embedding", size_pts=9.4, size_gb=45.0,
             size_ratio=2.1, rating=8.0, rating_swing=12.0, user_rating=None,
             user_rating_swing=0.0, feedback_swing=15.0, drop_penalty=6.5,
             play_prot=0.0, plays=0)
KEEP = 18.0


def score_of(t, keep=0.0):
    """The engine's own formula (generate_deletion_proposals), restated."""
    return (t["mismatch"] * 80 + t["size_pts"] - t["rating_swing"] - t["user_rating_swing"]
            + t["feedback_swing"] + t["drop_penalty"] - t["play_prot"] - keep)


f = eng.deletion_score_factors(**TERMS, keep_value_pts=KEEP,
                               considerations=[{"content": "Keep anything that gets rewatched", "strength": .6}])
by = {x["key"]: x for x in f}

# ── labels and signs ─────────────────────────────────────────────────────────
check("the factors add up to the score they explain",
      abs(sum(x["points"] for x in f) - score_of(TERMS, KEEP)) < 0.5)
check("taste far from the history pushes toward deleting",
      by["taste"]["points"] > 60 and word(by["taste"]["label"], "en") == "Far from your watch history")
check("an oversized file names its size and ratio",
      word(by["size"]["label"], "en") == "45 GB, 2.1× typical for its format" and by["size"]["points"] > 0)
check("a good community rating pulls toward keeping",
      by["rating"]["points"] == -12.0 and word(by["rating"]["label"], "en") == "Community rating 8.0/10")
check("recorded dislike is said in plain words", word(by["feedback"]["label"], "en") == "You said you didn't like it")
check("similarity to dropped titles is named", "stopped watching" in word(by["dropped"]["label"], "en"))
check("a learned keep rule pulls toward keeping and quotes the rule",
      by["keep_rules"]["points"] == -18.0 and "gets rewatched" in word(by["keep_rules"]["label"], "en"))
check("terms that contributed nothing are left out", "your_rating" not in by and "plays" not in by)
check("no label leaks internal vocabulary",
      not any(re.search(r"judge|pillar|cosine|mismatch|embedding|_", word(x["label"], "en")) for x in f))

g = eng.deletion_score_factors(**{**TERMS, "mismatch": 0.2, "taste_src": "genre", "size_ratio": None,
                                  "user_rating": 9.0, "user_rating_swing": 24.0,
                                  "feedback_swing": -15.0, "play_prot": 12.0, "plays": 140})
gb = {x["key"]: x for x in g}
check("a close genre match says so", word(gb["taste"]["label"], "en") == "Close to the genres you watch")
check("plain size without a format norm", word(gb["size"]["label"], "en") == "45 GB on disk")
check("the owner's own rating pulls toward keeping", gb["your_rating"]["points"] == -24.0
      and word(gb["your_rating"]["label"], "en") == "You rated it 9/10")
check("praise pulls toward keeping", gb["feedback"]["points"] < 0 and word(gb["feedback"]["label"], "en") == "You said you liked it")
check("listening depth pulls toward keeping", gb["plays"]["points"] == -12.0 and "140 times" in word(gb["plays"]["label"], "en"))
n = eng.deletion_score_factors(**{**TERMS, "taste_src": "none", "mismatch": 0.5})
check("no taste data is called neutral, not a mismatch", "neutral" in word({x["key"]: x for x in n}["taste"]["label"], "en"))

# ── the payload a proposal carries ───────────────────────────────────────────
sf = eng._score_factors({"score": score_of(TERMS, KEEP), "score_terms": TERMS, "keep_value_pts": KEEP})
check("a shortlisted candidate carries total + factors", sf and sf["total"] == round(score_of(TERMS, KEEP), 1) and sf["factors"])
check("no recorded terms → no breakdown", eng._score_factors({"score": 50}) is None)
check("broken terms never cost the proposal", eng._score_factors({"score": 50, "score_terms": {"bogus": 1}}) is None)

src = (ROOT / "src/services/recommendations_engine.py").read_text(encoding="utf-8")
formula = re.search(r"del_score = (.+)", src).group(1)
recorded = src.split('"score_terms": dict(')[1].split('\n                ),')[0]
for term in ("mismatch", "size_pts", "rating_swing", "user_rating_swing", "feedback_swing", "drop_penalty", "play_prot"):
    check(f"score term {term} is in the formula AND recorded for Why?", term in formula and f"{term}=" in recorded)
check("both proposal builders (pillar + legacy) attach the breakdown",
      # legacy: the guard is the household floor of a member's keep
      src.count('"score_factors": _with_guard(_score_factors(cand), cand, _floor),') == 1
      and src.count('"score_factors": _with_guard(_score_factors(cand), cand, verdict),') == 1)

# ── through the database ─────────────────────────────────────────────────────
from _checks import memory_engine, with_users  # noqa: E402
db = sessionmaker(bind=memory_engine())()
Base.metadata.create_all(db.get_bind())
with_users(db.get_bind(), 1)
db.add(DeletionProposal(id=1, user_id=1, title="A", service="radarr", media_id="1",
                        score_factors=recs._dump_score_factors(sf)))
db.add(DeletionProposal(id=2, user_id=1, title="B", service="radarr", media_id="2"))
db.add(DeletionProposal(id=3, user_id=1, title="C", service="radarr", media_id="3", score_factors="{not json"))
db.commit()
d1, d2, d3 = (recs._proposal_dict(db.get(DeletionProposal, i)) for i in (1, 2, 3))
check("the API returns the stored breakdown", d1["score_factors"] == json.loads(json.dumps(sf)))
check("a row from before the column has no breakdown", d2["score_factors"] is None)
check("an unreadable breakdown is dropped, not a 500", d3["score_factors"] is None)
sched = (ROOT / "src/services/scheduler.py").read_text(encoding="utf-8")
check("the nightly scan stores the breakdown too", "score_factors=(json.dumps(p[\"score_factors\"])" in sched)
check("the manual analysis stores it", 'score_factors=_dump_score_factors(p.get("score_factors"))' in
      (ROOT / "src/routers/recommendations.py").read_text(encoding="utf-8"))

# ── existing databases gain the column ───────────────────────────────────────
mem = memory_engine()
conn_mod.engine = mem
with mem.begin() as c:
    c.execute(text("CREATE TABLE deletion_proposals (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT)"))
conn_mod._migrate_columns()
with mem.connect() as c:
    cols = {r[1] for r in c.execute(text("PRAGMA table_info(deletion_proposals)"))}
check("_migrate_columns adds score_factors to an existing table", "score_factors" in cols)
upd = (ROOT / "update_db.py").read_text(encoding="utf-8")
check("update_db.py runs the column migrations, not create_all alone",
      "init_db()" in upd and "create_all(bind=engine)" not in upd)

# ── the card ─────────────────────────────────────────────────────────────────
ui = everything()
card = ui.split("export function _renderDeletionProposals")[1][:6000]
check("the card no longer shows the score as a percentage", "(p.confidence||0)*100" not in card)
check("the card says Cut or Your call", "${th('del.cut')}</span>" in card and "${th('del.your_call')}</span>" in card)
check("Why? is a disclosure: aria-expanded + aria-controls", 'aria-expanded="false" aria-controls="why-${p.id}"' in ui)
check("toggleWhy is a registered action", re.search(r"\n  toggleWhy,\n", ui) is not None)
check("Recommendations never invents a 70% fit", "rec.confidence||0.7" not in ui)

# ── the shortlist cut: one number for the engine and the card ────────────────
eng_src = Path(eng.__file__).read_text(encoding="utf-8")
check("the engine cuts the shortlist on SHORTLIST_SCORE, never a bare 30",
      "if del_score > SHORTLIST_SCORE or _owner_low:" in eng_src
      and 'if c["score"] > SHORTLIST_SCORE or c.get("owner_low")]' in eng_src
      and '["score"] > 30' not in eng_src and "del_score > 30" not in eng_src)
m = re.search(r"const _SHORTLIST_SCORE = (\d+);", ui)
check(f"the card's Why? names the engine's cut ({eng.SHORTLIST_SCORE})",
      m is not None and int(m.group(1)) == eng.SHORTLIST_SCORE
      and "th('del.why_shortlist', {min: _SHORTLIST_SCORE})" in ui)

# ── the labels in the reader's language (del.factor.*) ─────────────────────
from src.services.i18n import dictionary  # noqa: E402

check("a German reader gets the size and rating with decimal commas",
      word(by["size"]["label"], "de") == "45 GB, das 2,1-Fache des Üblichen für sein Format"
      and word(by["rating"]["label"], "de") == "Community-Bewertung 8,0/10",
      (word(by["size"]["label"], "de"), word(by["rating"]["label"], "de")))
_keys = {f"del.factor.taste_{a}_{b}" for a in ("far", "off", "close") for b in ("history", "genres")}
check("every taste key the engine can put together is in both dictionaries",
      all(k in dictionary(lang) for k in _keys for lang in ("en", "de")))
one = eng.deletion_score_factors(**{**TERMS, "play_prot": 5.0, "plays": 1})
check("one play is one play, not '1 times'",
      word({x["key"]: x for x in one}["plays"]["label"], "en") == "You've played it 1 time")

check.done()
