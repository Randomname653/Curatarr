"""The README frames show joke numbers, never the owner's.

The demo runs on a real library: the Knowledge Base counts its titles,
posters carry its gigabytes, and a stored deletion reason can name the
server's size. scripts/demo/meme_numbers.py swaps every household number on
a frame for a meme value before the shot; scripts/demo/seed.py drops the
model texts the live install stored.

    python tests/test_demo_meme_numbers.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import importlib.util
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "demo"))
sys.path.insert(0, str(ROOT / "scripts"))

from meme_numbers import COUNTS, Masker, PERCENTS, SIZES  # noqa: E402


def fresh(text, title=False):
    return Masker().mask(text, title=title)


# ── what becomes a joke ─────────────────────────────────────────────────────
check.table("household numbers become jokes", [
    ("a pair keeps N <= M, the noun picks M", "1,500 of 2,000 movies", "420 of 690 movies"),
    ("all of them", "2,000 of 2,000", "690 of 690"),
    ("a percentage", "99 %", "69 %"),
    ("a size", "485 MB", "420 MB"),
    ("a fractional size", "1.4 GB", "69.0 GB"),
    ("a size in prose", "to save space on the 20 TB server", "to save space on the 4.20 TB server"),
    ("a count with a noun", "2000 titles", "420 titles"),
    ("music titles", "1,000 music titles", "6,967 music titles"),
    ("shows", "500 shows", "670 shows"),
    ("needs attention", "19 need attention", "42 need attention"),
    ("a bare count", "Vectors 5,000", "Vectors 420"),
    ("a badge", "(33)", "(420)"),
    ("a compact count", "1.2K plays", "69K plays"),
    ("a year with a count word is a count", "2,026 titles", "420 titles"),
    ("a bitrate per minute", "38 MB/min", "420 MB/min"),
], fresh)

for label, s in [
    ("a film's year", "Film AO (1980)"), ("a year and a size", "1968 · 0 GB"), ("a version", "v1.3.0"),
    ("an episode code", "S01E03 · E3"), ("season and episode words", "Season 2 · Episode 12"),
    ("a clock time", "Most at 21:00, busiest on Mondays"), ("a 12-hour time", "9:41 PM"),
    ("an ISO date", "2026-01-15"), ("a written date", "Jan 15, 2026 · 15 Jan"), ("a rating", "7.8 · 8.1/10"),
    ("tech labels", "1080p · x265 · HDR10 · 4K · 3840×2160"),
    ("durations", "45 min · every 24 hours · 30 days"), ("UI constants", "Top 10 · #12"),
    ("a band name", "Band H-7"), ("small numbers", "3 episodes, 7 left"), ("the limits", "0 % · 100%"),
    ("a bitrate ratio", "≈3.7× the typical 1080p bitrate"),
]:
    got = fresh(s)
    check(f"stays: {label}", got == s, f"got {got!r}")

# ── one frame, one mapping ──────────────────────────────────────────────────
m = Masker()
a, b = m.mask("Storage 485 MB"), m.mask("485 MB used")
check("the same number gets the same joke within a frame", a == "Storage 420 MB" and b == "420 MB used", (a, b))
check("a second number gets the next joke", m.mask("184 MB") == "69 MB")
check("the next frame starts over", Masker().mask("184 MB") == "420 MB")

m = Masker()
m.prime(["1,500 of 2,000"])
check("a pair split over two elements keeps N < M once primed",
      (m.mask("1,500"), m.mask("2,000")) == ("420", "690"))

m = Masker()
outs = [m.mask(f"{n:,} rows") for n in range(1000, 1000 + 7 * len(COUNTS), 7)]
check("more numbers than jokes: every one still masked",
      all(o.split()[0].replace(",", "").isdigit() and int(o.split()[0].replace(",", "")) in COUNTS for o in outs))

SAMPLES = ["1,500 of 2,000 movies", "99 %", "Vectors 5,000", "1,111 / 2,222 / 3,333 / 4,444",
           "Total reclaimable 100.5 GB · 40 title(s)", "128 GB", "(33)", "1.2K plays",
           "to save space on the 20 TB server", "12 of 12", "3 of 40", "1968 · 12.3 GB"]
m = Masker()
once = [m.mask(s) for s in SAMPLES]
check("a masked frame masks to itself (the capture's after-shot check)",
      [m.mask(s) for s in once] == once, once)
m2 = Masker()
check("a joke number read fresh stays a joke",
      [m2.mask(s) for s in once] == once, [m2.mask(s) for s in once])
check("the server's size in a reason is a joke size", "4.20 TB" in once[8] and "4.20" in SIZES["TB"])
check("a percentage is a joke percentage", once[1] == f"{PERCENTS[0]} %")

# ── titles keep their numbers ───────────────────────────────────────────────
check.table("a title element keeps a title's numbers, not a count's", [
    ("a title", "12 Anime BA", "12 Anime BA"),
    ("a title ending in a number", "Film BR 13", "Film BR 13"),
    ("a count in a title element", "2000 titles", "420 titles"),
    ("a badge in a title element", "Movies (33)", "Movies (420)"),
    ("a size in a title element", "Film B 33.2 GB", "Film B 69.0 GB"),
], lambda s: fresh(s, title=True))
check("outside a title element the same text is masked (known limit, the checklist covers it)",
      fresh("12 Anime BA") != "12 Anime BA")

# ── the capture script uses it ──────────────────────────────────────────────
import capture_screenshots as cs  # noqa: E402


class FakePage:
    """What _meme and _meme_left ask of a Playwright page: the collect pass
    returns [text, is-title, context] rows, the apply pass writes them."""

    def __init__(self, items):
        self.items = [list(i) for i in items]

    def evaluate(self, js, arg=None):
        if js == cs._MEME_COLLECT:
            return [list(i) for i in self.items]
        for row, v in zip(self.items, arg):
            if v is not None:
                row[0] = v


page = FakePage([["1,500", 0, "1,500 of 2,000 movies"], ["of 2,000 movies", 0, "1,500 of 2,000 movies"],
                 ["Film BA", 1, "Film BA 33.2 GB"], ["33.2 GB", 0, "Film BA 33.2 GB"]])
mk = cs.Masker()
check("a page has household numbers before the pass", cs._meme_left(page, mk) == 3)
cs._meme(page, mk)
check("the in-page pass writes the jokes back, the pair primed from its row",
      [r[0] for r in page.items] == ["420", "of 690 movies", "Film BA", "69.0 GB"], page.items)
check("after the pass nothing is left to mask (the shot is kept)", cs._meme_left(page, mk) == 0)
page.items.append(["Vectors 5,000", 0, ""])
check("a number the app drew after the pass is found (the shot is taken again)", cs._meme_left(page, mk) == 1)
argv = sys.argv
sys.argv = ["capture_screenshots.py"]
plain = cs._args().real_numbers
sys.argv = ["capture_screenshots.py", "--real-numbers"]
off = cs._args().real_numbers
sys.argv = argv
check("masking is on unless --real-numbers asks for the page's own numbers", plain is False and off is True)
check("title elements of the shot views are read as titles",
      all(c in cs.MEME_TITLE for c in (".lib-card-t", ".panel-item-title", ".lp-title", ".swipe-title")))
check("the clock's hour marks and the account pill are left alone",
      ".wus-rd-lbl" in cs.MEME_SKIP and "#user-name" in cs.MEME_SKIP)
check("the in-page pass reads attributes shown in frames too",
      all(a in cs._MEME_COLLECT for a in ("'title'", "'aria-label'", "'placeholder'")))

# ── seed.py drops stored model text ─────────────────────────────────────────
spec = importlib.util.spec_from_file_location("demo_seed", ROOT / "scripts" / "demo" / "seed.py")
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

tmp = Path(tempfile.mkdtemp(prefix="demo-seed-"))
db = sqlite3.connect(tmp / "curatarr.db")
db.executescript("""
create table app_state (key text primary key, value text);
insert into app_state values ('llm_lane', 'game'), ('llm_lane_reason', 'VRAM 20 GB'), ('tmdb_trending:movie', 'x');
create table nanogenres (id integer primary key, name text, named_at text, top_titles text);
insert into nanogenres values (1, 'slow-burn folk horror', '2026-12-01', '[]');
create table enrichment_findings (id integer primary key, title text, note text, resolved_by integer, detail text);
insert into enrichment_findings values (1, 'Film B', 'checked by hand', 1, '{}');
create table media_match_overrides (id integer primary key, title text, note text);
insert into media_match_overrides values (1, 'Film B', 'the later one');
create table session_polls (id integer primary key, items text);
insert into session_polls values (1, '[]');
create table shoko_pins (id integer primary key, series_title text, created_by integer);
insert into shoko_pins values (1, 'Anime D', 1);
""")
enrich = tmp / "enrichment.db"
e = sqlite3.connect(enrich)
e.execute("create table api_cache (cache_key text primary key, response text)")
e.executemany("insert into api_cache values (?, ?)", [
    ("v2:verdict:abc", "{}"), ("verdict:old", "{}"), ("v2:pitch:abc:1", "{}"), ("v2:wrapup:plan:[1]", "{}"),
    ("v2:enriched:movie:1", "{}"), ("v2:director_note:x", "{}"), ("raw:movie:1", "{}")])
e.commit()
e.close()
seed.drop_model_text(db, enrich)
db.commit()
check("live sessions and the owner's pins are gone",
      db.execute("select (select count(*) from session_polls) + (select count(*) from shoko_pins)").fetchone()[0] == 0)
check("nanogenre names go (the generate stage names them again), the clusters stay",
      db.execute("select name, named_at, top_titles from nanogenres").fetchone() == (None, None, "[]"))
check("notes and who resolved a finding go, the finding stays",
      db.execute("select title, note, resolved_by, detail from enrichment_findings").fetchone() == ("Film B", None, None, "{}")
      and db.execute("select note from media_match_overrides").fetchone() == (None,))
check("the lane card forgets the install's game and VRAM",
      dict(db.execute("select key, value from app_state")) ==
      {"llm_lane": "free", "llm_lane_reason": "", "tmdb_trending:movie": "x"})
e = sqlite3.connect(enrich)
left = sorted(k for (k,) in e.execute("select cache_key from api_cache"))
e.close()
db.close()
check("stored verdicts, pitches and Wrap-Up answers go, with or without the version prefix",
      left == ["raw:movie:1", "v2:director_note:x", "v2:enriched:movie:1"], left)
check("a missing enrichment cache is fine", seed.drop_model_text(sqlite3.connect(":memory:"), tmp / "none.db") is None)

check.done()
