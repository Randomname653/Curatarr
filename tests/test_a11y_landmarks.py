"""Page landmarks and heading order of index.html.

  * the app content sits in one <main> and the top bar in a <header>, so
    nothing but the skip-less chrome (the beta tag) is outside a landmark
  * every <nav> landmark carry distinct accessible names, from i18n keys
    that exist in every locale
  * no heading skips a level inside the app shell: a view's sub-panel
    headings (.section-head) are <h2> under the view's <h1>

The markup is parsed, not grepped.

    python tests/test_a11y_landmarks.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
from html.parser import HTMLParser
from pathlib import Path

from tests.frontend_files import markup

ROOT = Path(__file__).resolve().parents[1]


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.headings: list[tuple[int, str]] = []
        self._in_content = False
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if tag == "main" and a.get("id") == "content":
            self._in_content = True
        if self._in_content and len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            self.headings.append((int(tag[1]), a.get("data-i18n", "")))

    def handle_endtag(self, tag):
        if tag == "main":
            self._in_content = False


page = _Page()
page.feed(markup())
count = lambda t: sum(1 for x, _ in page.tags if x == t)  # noqa: E731

check("one <main> holds the app content", count("main") == 1)
check("the top bar is the page <header>",
      any(t == "header" and a.get("id") == "topbar" for t, a in page.tags))

navs = [a for t, a in page.tags if t == "nav"]
keys = [a.get("data-i18n-aria-label", "") for a in navs]
check("every <nav> landmark is named, by distinct keys",
      len(navs) == 3 and len(set(keys)) == 3 and all(a.get("aria-label") for a in navs))
for lang in ("en", "de"):
    words = json.loads((ROOT / "frontend" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
    check(f"nav names exist in {lang}", all(words.get(k) for k in keys))
    check(f"nav names differ in {lang}", len({words[k] for k in keys}) == len(keys))

skips = []
prev = 0
for level, key in page.headings:
    if prev and level > prev + 1:
        skips.append((prev, level, key))
    prev = level
check("no heading skips a level inside <main>", not skips)
if skips:
    print("  skips:", skips[:5])

check.done()
