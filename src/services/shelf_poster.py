"""
Curatarr — posters for Curatarr's shelves (collections) and playlists in Plex
and Jellyfin, which otherwise show the server's plain 2x2 composite.

The look follows the Kometa-style posters they usually sit next to: four of
the titles in the four corners, the Curatarr mark in an amber ring where they
meet, a dark gradient at the bottom with "CURATARR" and the shelf's name in
Barlow Condensed (OFL, assets/fonts), and a 16 px white frame. 1000x1500 JPEG.

The pictures are the titles' posters without words where TMDB or fanart.tv
has one, else their usual TMDB posters (rec_art, through the image proxy's
cache); never the server's own thumbs, which may carry overlays. A poster
is uploaded only when its name or its first four titles changed (signature).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from pathlib import Path
from typing import Optional, Sequence

logger = logging.getLogger(__name__)

_ASSETS = Path(__file__).resolve().parents[2] / "assets"
_FONT = _ASSETS / "fonts" / "BarlowCondensed-Medium.ttf"
_MARK = _ASSETS / "brand" / "curatarr-mark.png"

W, H, BORDER = 1000, 1500, 16
AMBER = (0xE5, 0xA0, 0x0D)          # the app's --amber
_PREFIXES = ("Curatarr Recommended · ", "Curatarr · ")
_TILES = 4


def label(title: str) -> str:
    """The name printed on the poster: the title without Curatarr's prefix."""
    t = str(title or "").strip()
    for p in _PREFIXES:
        if t.startswith(p):
            return t[len(p):].strip()
    return t


def signature(title: str, titles: Sequence[str]) -> str:
    """Changes when the poster would look different: its name or its first titles."""
    raw = "\n".join([str(title or ""), *[str(t) for t in list(titles)[:_TILES * 2]]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ── rendering (pure) ─────────────────────────────────────────────────────────

def _cover(im, w: int, h: int):
    from PIL import Image
    im = im.convert("RGB")
    s = max(w / im.width, h / im.height)
    im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def _font(cap: int):
    """Barlow at the size whose capitals stand ``cap`` px tall."""
    from PIL import ImageFont
    size = cap
    while True:
        f = ImageFont.truetype(str(_FONT), size)
        top, bottom = f.getbbox("SEASON2024")[1::2]
        if bottom - top >= cap:
            return f
        size += 2


def _fit(text: str, cap: int, max_w: int, min_cap: int):
    """The largest font from ``cap`` down to ``min_cap`` that fits one line, or None."""
    from PIL import Image, ImageDraw
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    while cap >= min_cap:
        f = _font(cap)
        if d.textlength(text, font=f) <= max_w:
            return f
        cap -= 6
    return None


def _lines(text: str, max_w: int) -> tuple:
    """(font, lines): one line at 112 px caps down to 80, else two lines."""
    one = _fit(text, 112, max_w, 80)
    if one is not None:
        return one, [text]
    words = text.split()
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if best is None or max(len(a), len(b)) < max(len(best[0]), len(best[1])):
            best = (a, b)
    if best is None:
        return _fit(text, 80, max_w, 20) or _font(20), [text]
    longer = max(best, key=len)
    return _fit(longer, 96, max_w, 20) or _font(20), list(best)


def _text(canvas, xy, s: str, f, anchor: str, stroke: int) -> None:
    from PIL import Image, ImageDraw, ImageFilter
    shadow = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(shadow).text(xy, s, font=f, fill=170, anchor=anchor, stroke_width=stroke)
    canvas.paste((0, 0, 0), (0, 0), shadow.filter(ImageFilter.GaussianBlur(10)))
    ImageDraw.Draw(canvas).text(xy, s, font=f, fill="white", anchor=anchor,
                                stroke_width=stroke, stroke_fill="black")


def _gradient(canvas, top: int) -> None:
    from PIL import Image
    g = Image.new("L", (1, H), 0)
    for y in range(top, H):
        t = (y - top) / (H - top)
        g.putpixel((0, y), int(min(250, 255 * min(1.0, t ** 0.6 * 1.4))))
    canvas.paste((0, 0, 0), (0, 0), g.resize((W, H)))


def _badge(canvas, cx: int, cy: int, d: int) -> None:
    from PIL import Image, ImageDraw
    for pad, colour in ((9, AMBER), (0, (18, 18, 20))):
        m = Image.new("L", canvas.size, 0)
        r = d // 2 + pad
        ImageDraw.Draw(m).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
        canvas.paste(colour, (0, 0), m)
    mark = Image.open(_MARK).convert("RGBA")
    mark.thumbnail((int(d * 0.66), int(d * 0.66)), Image.LANCZOS)
    canvas.paste(mark, (cx - mark.width // 2, cy - mark.height // 2), mark)


def render(name: str, images: Sequence[bytes]) -> bytes:
    """The poster as JPEG bytes. ``images``: up to four encoded pictures,
    one per corner; fewer than four are repeated to fill the corners."""
    from PIL import Image
    pics = []
    for raw in images:
        try:
            pics.append(Image.open(io.BytesIO(raw)))
        except Exception as e:  # noqa: BLE001 - an unreadable picture is left out; logged
            logger.debug("[poster] picture unreadable: %s", e)
    if not pics:
        raise ValueError("no picture to build a poster from")
    gap = 8
    tw, th = (W - gap) // 2, (H - gap) // 2
    canvas = Image.new("RGB", (W, H), (12, 12, 14))
    for k in range(_TILES):
        canvas.paste(_cover(pics[k % len(pics)], tw, th), ((k % 2) * (tw + gap), (k // 2) * (th + gap)))
    max_w = W - 2 * BORDER - 80
    big, lines = _lines(label(name).upper(), max_w)
    line_h = big.getbbox("SEASON2024")[3] - big.getbbox("SEASON2024")[1]
    bottom = H - BORDER - 95
    first_top = bottom - line_h * len(lines) - 24 * (len(lines) - 1)
    # a two-line name gets a taller gradient
    _gradient(canvas, min(820, first_top - 280))
    _badge(canvas, W // 2, th + gap // 2, 210)
    _text(canvas, (W // 2, first_top - 30), "CURATARR", _font(44), "md", 3)
    for i, line in enumerate(lines):
        _text(canvas, (W // 2, first_top + i * (line_h + 24)), line, big, "mt", 4)

    out = Image.new("RGB", (W, H), "white")
    out.paste(canvas.resize((W - 2 * BORDER, H - 2 * BORDER), Image.LANCZOS), (BORDER, BORDER))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=92)
    return buf.getvalue()


# ── pictures ─────────────────────────────────────────────────────────────────

async def _picture(title: str, category: str) -> Optional[tuple]:
    """(url, bytes) of one title's poster through the image proxy's cache: a
    wordless one when TMDB or fanart.tv has it, else the usual TMDB poster;
    None when there is none."""
    from src.routers.image_proxy import proxy_image
    from src.services.rec_art import fetch_rec_art, textless_poster
    try:
        url = await textless_poster(title, category) or (await fetch_rec_art(title, category))[0]
        if not url:
            return None
        resp = await proxy_image(src=url)
        path = getattr(resp, "path", None)
        body = await asyncio.to_thread(Path(path).read_bytes) if path else getattr(resp, "body", None)
        return (url, bytes(body)) if body else None
    except Exception as e:  # noqa: BLE001 - a title without a picture is skipped; logged
        logger.debug("[poster] no picture for %r: %s", title, e)
        return None


async def build(name: str, items: Sequence[tuple]) -> Optional[bytes]:
    """The poster for a shelf or playlist named ``name`` from ``items``
    ((title, category), in order): the first four titles with a picture,
    distinct. None when no title has one (the server's composite stays)."""
    found, seen = [], set()
    for start in range(0, min(len(items), 12), _TILES):
        batch = items[start:start + _TILES]
        for got in await asyncio.gather(*[_picture(t, c) for t, c in batch]):
            if got and got[0] not in seen:
                seen.add(got[0])
                found.append(got[1])
        if len(found) >= _TILES:
            break
    if not found:
        return None
    return await asyncio.to_thread(render, name, found[:_TILES])
