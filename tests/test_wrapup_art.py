"""Wrap-Up artwork.

- Chapters about a number (hours, a streak, a day) named no title and kept an
  empty 200 px picture column; now each shows the next of the period's top
  titles no other chapter shows, and with none left the column goes.
- An artist's picture was Deezer's most popular artist of that NAME; it is
  looked up by the MusicBrainz id of the plays (or the raw profile) first.

    python tests/test_wrapup_art.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import json
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


JS = (ROOT / "frontend/js/wrapup.js").read_text(encoding="utf-8")
CSS = (ROOT / "frontend/css/app.css").read_text(encoding="utf-8")

# ── the chapters' pictures, rendered in node ────────────────────────────────
node = shutil.which("node")
start = JS.index("function _story(f, d) {")
end = JS.index("\n}\n", start) + 3
story_fn = JS[start:end]
# the story's language note asks these two
story_fn += "\n".join(line for line in JS.splitlines() if line.startswith(("const _langChanged", "const _langName"))) + "\n"
if node:
    harness = i18n_js() + r"""
const esc = s => String(s ?? '');
const act = (name, ...a) => `data-action="${name}"`;
const _poster = (f, t) => (f.posters || {})[t] || null;
const _posterImg = (url) => `<img src="${url}">`;
const _isMusic = t => t === 'music';
""" + story_fn + """
const f = {top: [{title: 'Artist A', media_type: 'music'}, {title: 'Anime E', media_type: 'anime'},
                 {title: 'No Art', media_type: 'anime'}, {title: 'Anime D', media_type: 'anime'}],
           posters: {'Artist A': 'artist-a.jpg', 'Anime E': 'anime-e.jpg', 'Anime D': 'anime-d.jpg'}};
const d = {story: {refs: {I04: {title: 'Artist A', media_type: 'music'}}, era_chapters: [
  {title: 'Hours'}, {title: 'Streak'}, {title: 'Top', item_refs: ['I04']}, {title: 'Spike'}]}};
const html = _story(f, d);
console.log(JSON.stringify(html.split('<article').slice(1)));
"""
    r = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print(r.stderr[:1200])
    cards = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else []
    check("a chapter with its own titles shows them",
          len(cards) == 4 and "artist-a.jpg" in cards[2])
    # A chapter about a number must not borrow the next top title's
    # picture: it would read as the wrong artwork for the chapter.
    check("a chapter about a number shows no borrowed picture: one bare column",
          all("<img" not in cards[k] and "wu-chapter-bare" in cards[k] and 'class="wu-fan"' not in cards[k]
              for k in (0, 1, 3)))
else:
    print("  (node not installed - checked statically)")
check("a bare chapter is one column", ".wu-chapter.wu-chapter-bare { grid-template-columns: 1fr; }" in CSS)

# ── an artist's picture by its id ───────────────────────────────────────────
from sqlalchemy.orm import sessionmaker  # noqa: E402

import src.database.connection as conn_mod  # noqa: E402
from src.database.models import Base, WatchHistoryEntry as W  # noqa: E402
from src.routers import wrapup as wr  # noqa: E402
import src.cache.metadata_cache as mcm  # noqa: E402
from datetime import datetime  # noqa: E402

from _checks import memory_engine, with_users  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
with_users(engine, 1)
S = sessionmaker(bind=engine)


@contextmanager
def fake_session():
    db = S()
    try:
        yield db
        db.commit()          # the contract of get_db_session: commit on a clean exit
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


conn_mod.get_db_session = fake_session
db = S()
for i, mbid in enumerate(["artist-a-mbid", "artist-a-mbid", "other"]):
    db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"t{i}", title="Song", media_type="music",
             series_title="Artist A", viewed_at=datetime(2026, 10, i + 1), artist_mbid=mbid, completed=True))
db.commit()
db.close()


class FakeCache:
    def get_cache(self, key):
        return {"response": {"mbid": "artist-zp-mbid"}} if key == "raw:music:Artist ZP" else None

    def close(self):
        pass


mcm.MetadataCache = FakeCache
got = wr.artist_mbids(["Artist A", "Artist ZP", "Nobody"])
check("an artist's id is the one its plays carry most, else its raw profile's; none is none",
      got == {"Artist A": "artist-a-mbid", "Artist ZP": "artist-zp-mbid"})
src = (ROOT / "src/routers/wrapup.py").read_text(encoding="utf-8")
check("the posters pass the id to the picture lookup",
      "mbid=mbids.get(title)" in src and "await run_read(artist_mbids" in src)

from src.services import wrapup_facts as wf  # noqa: E402

check("stored wrap-ups are rebuilt with the new pictures", wf.FACTS_VERSION >= 8)
check("no inline style in the chapters", not re.search(r'style="', story_fn))

from src.routers.recommendations import _deezer_pic  # noqa: E402
check("Deezer's blank (an empty-string MD5 as the picture) and its silhouette count as no picture",
      _deezer_pic("https://cdn-images.dzcdn.net/images/artist/d41d8cd98f00b204e9800998ecf8427e/250x250-000000-80-0-0.jpg") is None
      and _deezer_pic("https://e-cdns-images.dzcdn.net/images/artist//250x250.jpg") is None
      and _deezer_pic("https://cdn-images.dzcdn.net/images/default_artist.jpg") is None
      and _deezer_pic("https://cdn-images.dzcdn.net/images/artist/0123456789abcdef0123456789abcdef/250x250.jpg"))

check.done()
