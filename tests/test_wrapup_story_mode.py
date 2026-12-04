"""Wrap-up v2, step 3: the story mode — one idea per screen, the identity last.

v1 put everything on one scroll: the archetype first (the conclusion before
the evidence), fifteen tiles of equal weight, the story under them. The
story mode (frontend/js/wrapup_story.js) tells the period as a paced
sequence and draws its charts as SVG with attributes and classes only.

The slide and chart builders run in node with the UI helpers stubbed (like
tests/test_rec_why.py); the wiring is checked in the source.

    python tests/test_wrapup_story_mode.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/wrapup_story.js").read_text(encoding="utf-8")
WRAPUP = (ROOT / "frontend/js/wrapup.js").read_text(encoding="utf-8")
APP = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "frontend/css/app.css").read_text(encoding="utf-8")


DATA = {
    "facts": {
        # a closed year's real window: it ends where the next year begins, in UTC
        "period": {"label": "2026 in review", "start": "2026-01-01T00:00:00", "end": "2027-01-01T00:00:00",
                   "first_day": "2026-01-01", "last_day": "2026-12-31"},
        "tempo": {"hours": 58.3, "plays": 90, "active_days": 40, "longest_streak_days": 9,
                  "biggest_day": {"date": "2026-03-14", "hours": 8.0},
                  "by_day_h": {"2026-03-14": 8.0, "2026-03-15": 1.0, "2026-03-16": 2.0,
                               "2026-06-01": 0.5, "2026-12-30": 3.0}},
        "top": [{"title": "Severance", "media_type": "show", "hours": 20.0},
                {"title": "Heat", "media_type": "movie", "hours": 5.6},
                {"title": "Dune", "media_type": "movie", "hours": 4.0}],
        "posters": {"Severance": "https://image.tmdb.org/t/p/w500/sev.jpg"},
        "court": {"decided": 9, "kept": 5, "deleted": 4, "overrides": 2, "won": 4, "lost": 1},
        "velocity": {"gb_in": 900, "gb_out": 300, "by_month": {"2026-02": {"in": 80, "out": 10},
                                                                 "2026-03": {"in": 20, "out": 290}}},
        "highbrow_comfort": {"highbrow": 0.34}, "discovery": {"new_share": 0.6},
        "completion": {"completion_rate": 0.9}, "eras": {"split": {"catalogue": 0.5}},
        "contrarian": {"gap": 2.6},
    },
    "story": {
        "version": 2, "archetype_title": "The Loyal Contrarian", "archetype_subhead": "Nine for The Bear.",
        "share_line": "A year of rituals",
        "slides": [{"id": "I01", "beat": "court", "headline": "Overruled", "text": "It stayed.", "item_refs": ["T9"]},
                   {"id": "I02", "beat": "balance", "headline": "In and out", "text": "A hoarder.", "item_refs": []},
                   {"id": "I03", "beat": "twist", "headline": "<b>The twist</b>", "text": "9 vs 6.4", "item_refs": []}],
        "roast_and_toast": {"roast": "A 9 for a 6.4.", "toast": "When it lands, it lands."},
        "look_ahead_hook": {"challenge": "Stalker is waiting.", "item_ref": "U1"},
        "refs": {"T9": {"title": "Grown Ups 2", "media_type": "movie", "poster": None},
                 "U1": {"title": "Stalker", "media_type": "movie", "poster": "https://x/stalker.jpg"}},
    },
    "insights": [],
}

node = shutil.which("node")
if node:
    body = re.sub(r"^import .*$", "", JS, flags=re.M).replace("export function", "function")
    harness = i18n_js() + r"""
const window = {matchMedia: () => ({matches: true})};
const document = {};
const esc = s => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const act = (name, ...args) => `data-action="${name}"` + (args.length ? ` data-args='${JSON.stringify(args)}'` : '');
const _posterImg = (url) => `<img src="${url}">`;
const countTo = () => {}; const haptic = () => {}; const loc = () => undefined; const proxyImg = u => u;
""" + body + """
const data = %s;
function fill(rgb, n, a = 255) { const o = []; for (let i = 0; i < n; i++) o.push(...rgb, a); return new Uint8ClampedArray(o); }
const slides = build(data);
const quiet = build({facts: {period: {label: 'x', start: '2026-10-01', end: '2026-10-31'},
  tempo: {hours: 3, plays: 5, active_days: 2}, top: [{title: 'A', hours: 3}]}, story: null, insights: [
  {id: 'I01', slide: 'open', claim: 'Three hours.'}]});
console.log(JSON.stringify({
  cls: slides.map(s => s.cls), html: slides.map(s => s.html),
  quiet: quiet.map(s => s.cls), quietHtml: quiet.map(s => s.html),
  heat: heatmap(data.facts.tempo.by_day_h, data.facts.period.start, data.facts.period.end,
                {first: data.facts.period.first_day, last: data.facts.period.last_day}),
  heatMonth: heatmap({'2026-11-01': 1, '2026-11-30': 2}, '2026-10-31T23:00:00', '2026-11-30T23:00:00',
                     {first: '2026-11-01', last: '2026-11-30'}),
  heatAll: heatmap({'2020-01-01': 1, '2026-12-01': 2}, '2015-01-01T00:00:00', '2026-12-31T00:00:00'),
  axes: radarAxes(data.facts), axesThin: radarAxes({tempo: {}}), radarThin: radar({tempo: {}}),
  dwellShort: dwellMs('<b>10h</b>'), dwellLong: dwellMs('<p>' + 'word '.repeat(30) + '</p>'),
  dwellHuge: dwellMs('word '.repeat(500)),
  red: pickColors(fill([220, 30, 40], 1024)), pale: pickColors(fill([250, 236, 150], 1024)),
  grey: pickColors(fill([128, 128, 128], 1024)), clear: pickColors(fill([220, 30, 40], 1024, 0)),
  dark: pickColors(new Uint8ClampedArray([...fill([18, 16, 20], 1000), ...fill([180, 40, 30], 24)])),
  mixed: pickColors(new Uint8ClampedArray([...fill([20, 60, 200], 700), ...fill([240, 200, 30], 324)])),
  arts: slides.map(s => !!s.art),
}));
""" % json.dumps(DATA)
    # under two clocks: the calendar of a period must not depend on where the browser stands
    import os
    by_zone = {}
    for tz in ("UTC", "Europe/Berlin"):
        r = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8",
                           env={**os.environ, "TZ": tz})
        if r.returncode:
            print(r.stderr[:1500])
        by_zone[tz] = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    res = by_zone["Europe/Berlin"]
    days = {tz: re.findall(r"<title>(\d{4}-\d\d-\d\d)", v.get("heat", "")) for tz, v in by_zone.items()}
    check("a closed year's heatmap runs from 1 January to 31 December, wherever the browser stands",
          all(d and d[0] == "2026-01-01" and d[-1] == "2026-12-31" and len(d) == 365 for d in days.values()),
          {tz: (d[:1], d[-1:], len(d)) for tz, d in days.items()})
    months = {tz: re.findall(r"<title>(\d{4}-\d\d-\d\d)", v.get("heatMonth", "")) for tz, v in by_zone.items()}
    check("...a member's month its own thirty days, though its window begins the evening before in UTC",
          all(d and d[0] == "2026-11-01" and d[-1] == "2026-11-30" and len(d) == 30 for d in months.values()),
          {tz: (d[:1], d[-1:], len(d)) for tz, d in months.items()})
    cls = res.get("cls") or []
    check("the period is told in order: number, prediction, reveal, the top five, rhythm, the curator's slides, "
          "roast and toast, who you were, the send-off",
          cls == ["open", "quiz", "reveal", "top5", "rhythm", "beat beat-court", "beat beat-balance",
                  "beat beat-twist", "pair", "identity", "end"], cls)
    html = res.get("html") or []
    check("the identity comes last of the story, after the evidence",
          "The Loyal Contrarian" in html[9] and "The Loyal Contrarian" not in "".join(html[:9]))
    check("the court slide draws the debate bars, the balance slide the GB bars",
          "wus-ct-you" in html[5] and "wus-bal-in" in html[6])
    check("a slide's text is escaped", "&lt;b&gt;The twist&lt;/b&gt;" in html[7] and "<b>The twist" not in html[7])
    check("no artwork, no empty frame: a poster only when there is a picture",
          "<img" not in html[5] and '<img src="https://image.tmdb.org/t/p/w500/sev.jpg">' in html[2]
          and '<img src="https://x/stalker.jpg">' in html[10])
    check("the quiz offers the top titles; the end offers sharing and the details",
          all(t in html[1] for t in ("Severance", "Heat", "Dune")) and 'data-action="shareWrapup"' in html[10]
          and 'data-action="closeWrapupStory"' in html[10])
    check("the top five follow the number one, in order, with their hours",
          html[3].index("Severance") < html[3].index("Heat") < html[3].index("Dune") and "20 hours" in html[3], html[3][:300])
    check("a quiet period without a written story is short, told from the insight cards",
          res.get("quiet") == ["open", "reveal", "beat beat-open", "end"]
          and "Three hours." in res["quietHtml"][2])
    heat = res.get("heat", "")
    check("the heatmap is one cell per day with its hours, coloured by level classes",
          heat.count("<rect") == 365 and 'class="wus-hm l4"' in heat and "2026-03-14 · 8 h" in heat
          and "style=" not in heat)
    check("...a longer period shows its last 365 days", res.get("heatAll", "").count("<rect") == 365)
    check("the radar has six axes from the facts", [a[0] for a in res.get("axes", [])] == [
        "Acclaim", "Novelty", "Commitment", "Catalogue", "Contrarian", "Focus"])
    check("a slide stays as long as its text takes to read (seen live: 7 s cut slides off)",
          res.get("dwellShort") == 6000 and res.get("dwellLong") == 3000 + 30 * 330
          and res.get("dwellHuge") == 20000)
    red, pale = res.get("red") or {}, res.get("pale") or {}

    def okl(v):     # "oklch(57.3% 0.190 26)" -> (57.3, 0.19, 26)
        m = re.fullmatch(r"oklch\(([0-9.]+)% ([0-9.]+) ([0-9]+)\)", v or "")
        return tuple(float(x) for x in m.groups()) if m else None
    rb, ra, pb = okl(red.get("bg")), okl(red.get("accent")), okl(pale.get("bg"))
    check("a red cover paints its slide red (OKLCH), bold and mid-light, with light ink; the accent "
          "another hue, far lighter so it reads",
          rb and 18 <= rb[2] <= 34 and 36 <= rb[0] <= 62 and rb[1] >= 0.09
          and ra and abs(ra[2] - rb[2]) > 40 and ra[0] - rb[0] >= 20, red)
    check("...a pale yellow cover is held at a bold lightness, never washed out",
          pb and pb[0] <= 62 and pb[1] >= 0.09, pale)
    check("...light ink on the red, dark ink on a pale yellow cover",
          red.get("ink") == "var(--wus-ink-light)" and pale.get("ink") == "var(--wus-ink-dark)", (red, pale))
    grey, dark = res.get("grey") or {}, res.get("dark") or {}
    db = okl(dark.get("bg"))
    check("a dark cover without a bold colour paints a dark slide in its own hue, its red the accent, "
          "light ink - not a bright palette by position",
          db and db[0] <= 27 and dark.get("ink") == "var(--wus-ink-light)"
          and (okl(dark.get("accent")) or (0, 0, 0))[2] < 45, dark)
    check("...a grey cover a calm light one with dark ink and amber; a transparent one none",
          (okl(grey.get("bg")) or (0,))[0] >= 86 and grey.get("ink") == "var(--wus-ink-dark)"
          # an amber of its own, dark enough for the light ground - never
          # "var(--amber)", which a slide points at its own accent (the bars
          # and the big number came out empty, 2026-12-04)
          and (okl(grey.get("accent")) or (99, 0, 0))[0] <= 50 and (okl(grey.get("accent")) or (0, 0, 0))[2] == 70
          and res.get("clear") is None, (grey, res.get("clear")))
    mixed = res.get("mixed") or {}
    mb, ma = okl(mixed.get("bg")), okl(mixed.get("accent"))
    check("two colours: the bigger one (blue) is the background, the other (yellow) the accent",
          mb and 250 <= mb[2] <= 280 and ma and 80 <= ma[2] <= 110, mixed)
    check("the slides about a title (the reveal, who you were, the pick to end on) carry its cover",
          res.get("arts") == [False, False, True, False, False, False, False, False, False, True, True], res.get("arts"))
    check("...and is left out under four known axes", res.get("radarThin") == "" and len(res.get("axesThin", [])) < 4)
else:
    print("  (node not installed - render checked statically)")

check("charts are SVG coloured by class — no inline style anywhere in the story mode",
      'style="' not in JS and "data-style" not in JS)
check("the page offers the story and opens a curator-written one the first time it is seen",
      "export function playWrapupStory()" in WRAPUP and "if (story) { _markSeen(); playStory(wu.data); }" in WRAPUP
      and "wu.data?.story?.version !== 2" in WRAPUP and "act('playWrapupStory')" in WRAPUP)
check("the bento stays behind it as Explore", '<h2 class="wu-explore">${th(\'wrapup.explore\')}</h2>' in WRAPUP)
for name in ("playWrapupStory", "answerWrapupStory", "closeWrapupStory", "nextWrapupSlide", "prevWrapupSlide"):
    check(f"action {name} is registered", re.search(rf"^\s+{name},$", APP, re.M) is not None)
check("Escape closes it, the arrows move, holding pauses, a hold is not a tap",
      "e.key === 'Escape'" in JS and "ArrowRight" in JS and "_hold(true)" in JS and "_wasHold()" in JS)
check("auto-advance waits the slide's reading time; a hold keeps the time it had left",
      "setTimeout(nextWrapupSlide, st.left)" in JS and "ADVANCE_MS" not in JS)
check("reduced motion: no slide animation and no auto-advance",
      "@media (prefers-reduced-motion: reduce) {\n  .wus-stage.is-in > *, " in CSS
      and "!REDUCED.matches) _arm(" in JS)
src = (ROOT / "src/services/wrapup_facts.py").read_text(encoding="utf-8")
check("the facts carry the hours of every active day for the heatmap", '"by_day_h":' in src)

check.done()
