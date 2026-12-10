"""Capture the README screenshots from a running Curatarr.

    pip install playwright && python -m playwright install chromium
    python scripts/capture_screenshots.py --url http://localhost:8000 --token <token>
    python scripts/capture_screenshots.py --only phone       # one viewport
    python scripts/capture_screenshots.py --only wrapup      # one view, both viewports

The token is the session your browser already holds: sign in as the admin,
open the browser console and run ``localStorage.curatarr_token``. It can also
come from the ``CURATARR_TOKEN`` environment variable, which keeps it out of
the shell history. It is only ever sent to ``--url``.

Writes ``docs/screenshots/desktop/*.png`` and ``docs/screenshots/mobile/*.png``
(the shot list is ``SHOTS`` below; docs/screenshots/README.md says which
README section embeds which file). Every run produces the same frames:

* **fixed viewports** — 1440x900 at 1x for the desktop, 390x844 at 3x for
  the phone (an iPhone 14/15 frame; <= 768 px is where the app shell with
  the glass dock takes over, <= 640 px where tables become card stacks);
* **reduced motion**, so springs and fades are captured at rest rather than
  mid-flight;
* **the account name replaced** with ``--name`` before every shot. The
  maintainer's username was scrubbed from this repo's history, and a raw
  capture would put it straight back on the front page (the same reason
  prep_screenshots.py blurs the pill on hand-made captures);
* **every household number a joke**: counts, sizes, percentages and badge
  counters on screen become meme values (69 %, 420 of 690, 80.08 GB, 9001)
  before every shot, the same original the same joke within a frame
  (scripts/demo/meme_numbers.py holds the rules and what stays: years,
  dates, times, durations, versions, episode numbers, ratings). After the
  shot the page is read again; a number the app drew in between means the
  frame is masked and taken again (three tries, then the shot fails).
  ``--real-numbers`` turns it off for a look at your own install, never for
  frames that get committed.

Read-only: the script navigates, opens menus and steps through the Wrap-Up
story; it never approves,
rejects, sends or starts anything. Run it against an instance whose library
you are happy to publish — every title on screen ends up in the README.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots"
sys.path.insert(0, str(ROOT / "scripts" / "demo"))
from meme_numbers import Masker  # noqa: E402

VIEWPORTS = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1},
    "phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3,
              "is_mobile": True, "has_touch": True},
}

# name, viewport, hash route, selector that means "rendered", optional step
# before the shot ("click:<selector>" or "js:<expression>"). Views are
# #<name>-view (nav.showView marks the shown one .active); "settle" then
# waits for the posters on screen to fade in. The bottom sheet is the
# "Add to Home Screen" steps: read-only, and on a phone every dialog is
# the same sheet.
# The Wrap-Up opens on the calendar year, with its story closed for the
# bento; the story shots step through the slides to the one named.
_YEAR = "localStorage.setItem('curatarr_wrapup', JSON.stringify({scope: 'all', period: 'year', year: 2026}));"
_CLOSE_STORY = "js:document.querySelector('.wus-close')?.click()"


# The chat opens on its landing with the last conversation folded behind
# "Continue our last conversation"; the desktop frame shows the exchange.
_OPEN_CHAT = ("js:(async () => { for (let i = 0; i < 50 && !document.getElementById('earlier-chat-btn'); i++)"
              " await new Promise(r => setTimeout(r, 100));"
              " document.getElementById('earlier-chat-btn')?.click();"
              " await new Promise(r => setTimeout(r, 400));"
              " const m = document.getElementById('messages'); if (m) m.scrollTop = 0; })()")


def _slide(cls: str) -> str:
    return ("js:(async () => { for (let i = 0; i < 40 && !document.querySelector('.wus-stage.wus-s-"
            + cls + "'); i++) { document.querySelector('.wus-next').click();"
            " await new Promise(r => setTimeout(r, 120)); } })()")


# The start page: the chat's landing with every panel loaded - the Tonight
# card with its backdrop and the last-played row with its posters.
_LANDING = "#chat-view.active #tonight-panel .tonight"
_LANDING_FULL = ("js:(async () => { for (let i = 0; i < 80 && !document.querySelector('#last-played-panel .lp-row');"
                 " i++) await new Promise(r => setTimeout(r, 100)); })()")

def _loaded(before: str = "") -> str:
    """A step: run ``before`` (JS statements), then wait until the shown view
    has no loading line or skeleton left and every picture on screen has
    arrived (20 s at most each; lazy pictures come through the proxy)."""
    return ("js:(async () => { " + before + " for (let i = 0; i < 200 && document.querySelector("
            "'.view.active .loading, .view.active .skeleton, .view.active [class*=skel]'); i++)"
            " await new Promise(r => setTimeout(r, 100));"
            " const shown = () => [...document.querySelectorAll('.view.active img')].filter(im => {"
            " const b = im.getBoundingClientRect(); return b.bottom > 0 && b.top < innerHeight; });"
            " for (let i = 0; i < 200 && shown().some(im => !im.complete); i++)"
            " await new Promise(r => setTimeout(r, 100));"
            " await new Promise(r => setTimeout(r, 300)); })()")


# Curation opens two of its sections (each loads when opened); Activity shows
# its schedule rather than an idle queue.
_CUR_OPEN = ("document.querySelectorAll('#curation-view details.section')"
             ".forEach((d, i) => { if (i === 1 || i === 3) d.open = true; });"
             " await new Promise(r => setTimeout(r, 200));")
_ACT_SCHEDULED = "document.getElementById('act-tab-scheduled')?.click(); await new Promise(r => setTimeout(r, 200));"

SHOTS = [
    ("home", "desktop", "#chat", _LANDING, _LANDING_FULL),
    ("history", "desktop", "#history", "#history-view.active", _loaded()),
    ("swipe", "desktop", "#swipe", "#swipe-view.active", _loaded()),
    ("curation", "desktop", "#curation", "#curation-view.active", _loaded(_CUR_OPEN)),
    ("activity", "desktop", "#tasks", "#tasks-view.active", _loaded(_ACT_SCHEDULED)),
    ("movies", "desktop", "#arr-radarr", "#arr-radarr-view.active", _loaded()),
    ("music", "desktop", "#arr-lidarr", "#arr-lidarr-view.active", _loaded()),
    ("home", "phone", "#chat", _LANDING, _LANDING_FULL),
    ("wrapup", "desktop", "#wrapup", "#wrapup-view .wu-hero, #wrapup-view .wu-empty", _CLOSE_STORY, _YEAR),
    ("deletions", "desktop", "#deletions", "#deletions-view.active", None),
    ("chat", "desktop", "#chat", "#chat-view.active #chat-input-area", _OPEN_CHAT),
    ("recommendations", "desktop", "#recs", "#recs-view.active",
     "click:#recs-view .cat-tab:nth-child(2)"),
    ("knowledge-base", "desktop", "#enrich", "#enrich-view.active", None),
    ("chat", "phone", "#chat", "#mobile-tabbar", None),
    ("wrapup", "phone", "#wrapup", "#wrapup-view .wu-hero, #wrapup-view .wu-empty", _CLOSE_STORY, _YEAR),
    ("story-clock", "phone", "#wrapup", ".wus .wus-stage", _slide("clock"), _YEAR),
    ("story-river", "phone", "#wrapup", ".wus .wus-stage", _slide("river"), _YEAR),
    ("story-consensus", "phone", "#wrapup", ".wus .wus-stage", _slide("consensus"), _YEAR),
    ("story-pair", "phone", "#wrapup", ".wus .wus-stage", _slide("pair"), _YEAR),
    ("swipe", "phone", "#swipe", "#swipe-view.active", None),
    ("deletions", "phone", "#deletions", "#deletions-view.active", None),
    ("history-cards", "phone", "#history", "#history-view.active", None),
    ("more-drawer", "phone", "#recs", "#mobile-tabbar", "click:#mt-more"),
    # The install button is hidden where the browser offers no install; its
    # data-action still runs on a click, and without a prompt event it opens
    # the steps dialog (mobile.installApp).
    ("bottom-sheet", "phone", "#chat", "#mobile-tabbar",
     "js:document.getElementById('pwa-install').click()"),
]

OUT_DIR = {"desktop": "desktop", "phone": "mobile"}


def _args():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", default="http://localhost:8000", help="the running Curatarr")
    p.add_argument("--token", default=os.environ.get("CURATARR_TOKEN", ""),
                   help="session token (default: $CURATARR_TOKEN)")
    p.add_argument("--name", default="Jane Doe", help="account name shown in the shots")
    p.add_argument("--only", default="", help="a shot name or a viewport (desktop / phone)")
    p.add_argument("--out", default=str(OUT), help="output root (default: docs/screenshots)")
    p.add_argument("--chromium", default="", help="Chromium binary, when not Playwright's own")
    p.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for a view")
    p.add_argument("--real-numbers", action="store_true",
                   help="keep the page's own counts and sizes (a look by hand; never for committed frames)")
    return p.parse_args()


# The README shows phone frames 200 px wide: 3x is what the phone renders,
# 1.5x is plenty to store (a quarter of the bytes).
PHONE_STORED_WIDTH = 585


def _store_at(path: Path, width: int) -> None:
    from PIL import Image
    with Image.open(path) as im:
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
            im.save(path, optimize=True)


def _pseudonymise(page, name: str) -> None:
    page.evaluate("""(name) => {
        const n = document.getElementById('user-name');
        const a = document.getElementById('user-avatar');
        if (n) n.textContent = name;
        if (a) a.textContent = (name || '?')[0].toUpperCase();
    }""", name)


# The joke numbers (scripts/demo/meme_numbers.py). The page hands over every
# text with a digit in it: text nodes (SVG labels included) and the title,
# aria-label and placeholder attributes, each with its surrounding row or
# card (so "<b>3,000</b> of 5,000" is read as one pair). A text whose own
# element holds a library title is masked as a title: "12 Film BA" keeps
# its 12. Skipped: the chart scales (the clock's 0/6/12/18) and the pill.
MEME_TITLE = (".lib-card-t, .panel-item-title, .lp-title, .swipe-title, .swipe-recent-t, "
              ".wu-tile-title, .wu-ch-title, .wu-meta, .cell-primary")
MEME_SKIP = "#user-name, #user-avatar, .wus-rd-lbl, [data-meme-skip]"
_MEME_COLLECT = r"""(sel) => {
    const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'TEMPLATE', 'title']);
    const ctx = el => {
        const b = el.closest('li, tr, p, td, button, label, h1, h2, h3, h4, div') || el;
        return String(b.innerText ?? b.textContent ?? '').slice(0, 400);
    };
    const nodes = [], items = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n; (n = walk.nextNode());) {
        const el = n.parentElement;
        if (!el || !/\d/.test(n.nodeValue) || SKIP.has(el.tagName) || el.closest(sel.skip)) continue;
        nodes.push(n);
        items.push([n.nodeValue, el.matches(sel.title) ? 1 : 0, ctx(el)]);
    }
    for (const el of document.body.querySelectorAll('[title], [aria-label], [placeholder]')) {
        if (el.closest(sel.skip)) continue;
        for (const a of ['title', 'aria-label', 'placeholder']) {
            const v = el.getAttribute(a);
            if (v && /\d/.test(v)) { nodes.push([el, a]); items.push([v, 0, '']); }
        }
    }
    window.__memeNodes = nodes;
    return items;
}"""
_MEME_APPLY = r"""(vals) => {
    const nodes = window.__memeNodes || [];
    vals.forEach((v, i) => {
        const n = nodes[i];
        if (v === null || !n) return;
        if (Array.isArray(n)) n[0].setAttribute(n[1], v);
        else n.nodeValue = v;
    });
}"""


def _meme_items(page) -> list:
    return page.evaluate(_MEME_COLLECT, {"title": MEME_TITLE, "skip": MEME_SKIP})


def _meme(page, masker: Masker) -> None:
    """Swap the frame's household numbers for jokes, in the page."""
    items = _meme_items(page)
    masker.prime(c for _, _, c in items)
    vals = []
    for text, title, _ in items:
        new = masker.mask(text, title=bool(title))
        vals.append(new if new != text else None)
    page.evaluate(_MEME_APPLY, vals)


def _meme_left(page, masker: Masker) -> int:
    """Texts on the page the masker would still change (0 = a clean frame)."""
    return sum(masker.mask(t, title=bool(ti)) != t for t, ti, _ in _meme_items(page))


def _settle(page, timeout_ms: int) -> None:
    """Posters fade in once loaded (img.poster-img.is-loaded); Swipe's card
    has its own (img.swipe-poster). Wait for the ones in the viewport, then
    one more frame for the glow to take its tint."""
    try:
        page.wait_for_function("""() => {
            const imgs = [...document.querySelectorAll('img.poster-img, img.swipe-poster')].filter(i => {
                const r = i.getBoundingClientRect();
                return r.bottom > 0 && r.top < innerHeight && r.width > 0;
            });
            return imgs.every(i => i.classList.contains('is-loaded') || (i.complete && i.naturalWidth > 0));
        }""", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - a poster that never loads still leaves a usable frame
        pass
    page.wait_for_timeout(600)


def main() -> int:
    a = _args()
    if not a.token:
        print("No token: pass --token or set CURATARR_TOKEN "
              "(browser console: localStorage.curatarr_token).", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed: pip install playwright && "
              "python -m playwright install chromium", file=sys.stderr)
        return 2

    shots = [s for s in SHOTS if not a.only or a.only in (s[0], s[1])]
    if not shots:
        print(f"No shot matches --only {a.only!r}.", file=sys.stderr)
        return 2
    base = a.url.rstrip("/")
    timeout_ms = int(a.timeout * 1000)
    failed = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**({"executable_path": a.chromium} if a.chromium else {}))
        for name, vp, route, ready, step, *init in shots:
            ctx = browser.new_context(**VIEWPORTS[vp], reduced_motion="reduce",
                                      color_scheme="dark", locale="en-US")
            # The token goes in before the app's first script runs, so the
            # first paint is the signed-in app, not the login screen.
            ctx.add_init_script(
                f"localStorage.setItem('curatarr_token', {a.token!r});" + (init[0] if init else ""))
            page = ctx.new_page()
            target = Path(a.out) / OUT_DIR[vp] / f"{name}.png"
            try:
                page.goto(base + "/" + route, wait_until="domcontentloaded")
                # auth.setUser fills the pill, then routes to the hash unless
                # the admin's library/sync onboarding takes the page instead.
                # A refused token lands on the login overlay.
                page.wait_for_function(
                    "() => document.getElementById('user-name')?.textContent !== 'Not signed in'"
                    " || !document.getElementById('auth-overlay')?.classList.contains('hidden')",
                    timeout=timeout_ms)
                page.wait_for_timeout(300)
                if page.locator("#auth-overlay:not(.hidden)").count():
                    raise RuntimeError("the login screen is showing: the token was refused")
                if not page.locator(f"#{route.lstrip('#')}-view.active").count():
                    raise RuntimeError(f"{route} did not open (is the instance still in "
                                       "first-run onboarding?)")
                page.wait_for_selector(ready, state="visible", timeout=timeout_ms)
                if step:
                    kind, _, arg = step.partition(":")
                    if kind == "click":
                        page.click(arg)
                    else:
                        page.evaluate(arg)
                    page.wait_for_timeout(500)
                _settle(page, timeout_ms)
                _pseudonymise(page, a.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                masker = None if a.real_numbers else Masker()
                for _try in range(3):
                    if masker:
                        _meme(page, masker)
                    page.screenshot(path=str(target), animations="disabled")
                    if not masker or not _meme_left(page, masker):
                        break
                else:
                    target.unlink(missing_ok=True)
                    raise RuntimeError("the page kept drawing new numbers while they were masked")
                if vp == "phone":
                    _store_at(target, PHONE_STORED_WIDTH)
                print(f"  ok  {target.relative_to(ROOT) if target.is_relative_to(ROOT) else target}")
            except Exception as e:  # noqa: BLE001 - one view failing should not cost the others
                failed += 1
                print(f"FAIL  {vp}/{name}: {type(e).__name__}: {str(e).splitlines()[0]}",
                      file=sys.stderr)
            finally:
                ctx.close()
        browser.close()
    print(f"{len(shots) - failed}/{len(shots)} captured.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
