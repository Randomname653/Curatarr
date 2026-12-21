"""The posters of Curatarr's shelves and playlists (services/shelf_poster):

- the name on the poster drops Curatarr's prefix; a long one goes on two lines;
- 1000x1500 JPEG with a white frame, four corners filled even from fewer
  pictures, the amber ring in the middle; no picture at all is an error;
- push_poster uploads only when the name or the first titles changed, keeps
  the old signature when there is no picture or the upload fails;
- the designer hands each shelf its titles and category for the poster.

Every title and name here is invented.

    python tests/test_shelf_poster.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import io

from PIL import Image

from src.services import plex_playlists as pp
from src.services import shelf_poster as sp
from src.services.collection_designer import map_designs


def pic(colour) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 450), colour).save(buf, "JPEG")
    return buf.getvalue()


RED, BLUE = pic((200, 30, 30)), pic((30, 30, 200))

# ── the name ────────────────────────────────────────────────────────────────
check.table("printed name", [
    ("a shelf", "Curatarr · Cold Comforts", "Cold Comforts"),
    ("a playlist", "Curatarr Recommended · Movies", "Movies"),
    ("no prefix", "Film QZ", "Film QZ"),
], sp.label)
font, lines = sp._lines("A VERY LONG SHELF NAME THAT CANNOT FIT ON ONE LINE", 888)
check("a long name goes on two lines", len(lines) == 2, lines)
check("a short one stays on one", len(sp._lines("COLD COMFORTS", 888)[1]) == 1)

# ── the picture ─────────────────────────────────────────────────────────────
img = Image.open(io.BytesIO(sp.render("Curatarr · Cold Comforts", [RED, BLUE])))
check("1000x1500 JPEG", img.format == "JPEG" and img.size == (1000, 1500))
check("a white frame", all(min(img.getpixel(p)) > 240 for p in ((5, 5), (995, 750), (500, 1495))))
top_left, top_right = img.getpixel((150, 200)), img.getpixel((850, 200))
bottom_left = img.getpixel((150, 700))
check("two pictures fill four corners, alternating",
      top_left[0] > 150 > top_left[2] and top_right[2] > 150 > top_right[0]
      and bottom_left[0] > 150, (top_left, top_right, bottom_left))
ring = img.getpixel((500, 750 - 105 - 4))
check("the ring in the middle is amber", ring[0] > 180 and 120 < ring[1] < 190 and ring[2] < 80, ring)
try:
    sp.render("x", [])
    check("no picture is an error", False)
except ValueError:
    check("no picture is an error", True)

# ── uploading only on change ────────────────────────────────────────────────
ups = []


async def up(token, key, jpeg):
    ups.append((token, key, len(jpeg) > 1000))


async def build(name, items):
    return sp.render(name, [RED]) if items else None

sp.build = build
items = [("Film A", "movie"), ("Film B", "movie")]
sig = asyncio.run(pp.push_poster("tok", "77", "Curatarr · X", items, None, upload=up))
check("a new shelf gets its poster", ups == [("tok", "77", True)] and sig)
again = asyncio.run(pp.push_poster("tok", "77", "Curatarr · X", items, sig, upload=up))
check("the same name and titles upload nothing", len(ups) == 1 and again == sig)
renamed = asyncio.run(pp.push_poster("tok", "77", "Curatarr · Y", items, sig, upload=up))
check("a new name uploads a new poster", len(ups) == 2 and renamed != sig)
check("no picture: nothing uploaded, the old signature stays",
      asyncio.run(pp.push_poster("tok", "77", "Curatarr · Z", [], sig, upload=up)) == sig and len(ups) == 2)


async def broken(token, key, jpeg):
    raise RuntimeError("server says no")

check("a refused upload keeps the old signature, so the next push tries again",
      asyncio.run(pp.push_poster("tok", "77", "Curatarr · Z", items, sig, upload=broken)) == sig)

# ── the designer's titles ───────────────────────────────────────────────────
pool = {f"Film {c}": {"title": f"Film {c}", "plex_rating_key": str(i)} for i, c in enumerate("ABCDE", 1)}
d = map_designs([{"title": "Cold Comforts", "items": list(pool)}], pool, {}, "10", 1, "movie")
check("a shelf carries its titles and category for the poster",
      d[0]["titles"] == list(pool) and d[0]["category"] == "movie")

check.done()
