"""Deezer's terms bar local copies: its pictures are a short cache.

The image proxy keeps a picture from api.deezer.com / *.dzcdn.net a month on
disk (then deletes it, so it is fetched again) and tells the browser to keep
it a day; every other host keeps the long life.

    python tests/test_image_proxy_short_lived.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import os
import pathlib
import tempfile
import time

import src.routers.image_proxy as ip  # noqa: E402

ip._CACHE_DIR = pathlib.Path(tempfile.mkdtemp())

DEEZER = "https://e-cdns-images.dzcdn.net/images/artist/x/500x500.jpg"
DEEZER_API = "https://api.deezer.com/artist/1/image?size=big"
TMDB = "https://image.tmdb.org/t/p/w92/a.jpg"


def stored(url, age_days):
    import hashlib
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    p = ip._CACHE_DIR / f"{h}.jpg"
    p.write_bytes(b"\xff\xd8\xff\xe0")
    old = time.time() - age_days * 86400
    os.utime(p, (old, old))
    return p


check("which hosts are short-lived: Deezer's API and CDN, nobody else",
      ip._short_lived("api.deezer.com") and ip._short_lived("e-cdns-images.dzcdn.net")
      and not ip._short_lived("image.tmdb.org") and not ip._short_lived("notdzcdn.net.evil.example"))
fresh = stored(DEEZER, 7)
check("...a week old is still served", ip._find_existing(DEEZER) == fresh)
old = stored(DEEZER_API, 31)
check("...past a month it is deleted and counts as a miss: fetched again",
      ip._find_existing(DEEZER_API) is None and not old.exists())
poster = stored(TMDB, 400)
check("a poster from any other host keeps the long life", ip._find_existing(TMDB) == poster)
check("the browser keeps a Deezer picture a day, a poster a year",
      "max-age=86400" in ip._headers_for("api.deezer.com")["Cache-Control"]
      and "max-age=31536000" in ip._headers_for("image.tmdb.org")["Cache-Control"])
check.done()
