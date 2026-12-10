"""The bell's words come from the dictionaries.

Providers name their text by key ({"i18n": {"title", "text", "vars"}});
notifications.localise fills it in the member's UI language. A value may be
a key itself ({"i18n": key, "vars"}): a sentence built from parts, each part
translated on its own (the model-update test's recommendation and its hard
rule).

    python tests/test_bell_i18n.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.routers import model_updates as mu_router  # noqa: E402
from src.services import model_updates as mu  # noqa: E402
from src.services import notifications as nf  # noqa: E402

check("a value that is a key is translated, with its own values",
      nf._word({"i18n": "bell.mu_rec_guard", "vars": {"rec": {"i18n": "bell.mu_rec_stay"}, "guard": "x"}}, "de")
      == "Das aktuelle Modell empfiehlt, zu bleiben. (Feste Regel: x.)")
check("...a plain value stays as it is", nf._word(7, "de") == 7 and nf._word({"a": 1}, "de") == {"a": 1})

rows = []
real = (mu.public_view, mu.load_state, dict(mu_router._running))
try:
    mu.load_state = lambda: {}
    mu.public_view = lambda state: rows
    mu_router._running.clear()
    rows[:] = [{"role": "curator", "base": "base-x:9b", "remote": "sha256:0123456789abcdef", "status": "update",
                "comparison": {"summary": {"verdicts_same": 8, "verdicts_compared": 10,
                                           "wording_similarity_pct": 71},
                               "evaluation": {"recommendation": "update", "guards": ["kept every verdict"]}}}]
    en = nf.localise(nf._model_update_items()[0], "en")
    de = nf.localise(nf._model_update_items()[0], "de")
    check("a finished test reads whole in English",
          en["title"] == "Test result ready: base-x:9b"
          and en["text"] == ("8 of 10 verdicts unchanged, wording 71 % alike. The current model recommends "
                             "the update. (Hard rule: kept every verdict.)")
          and en["action"]["label"] == "See the result", en)
    check("...and in German, every part translated",
          de["title"] == "Testergebnis fertig: base-x:9b" and "8 von 10 Urteilen" in de["text"]
          and "empfiehlt das Update. (Feste Regel:" in de["text"] and de["action"]["label"] == "Ergebnis ansehen", de)
    rows[0] = {"role": "summarizer", "base": "base-y:4b", "remote": "sha256:0123456789abcdef", "status": "update",
               "comparable": False}
    de = nf.localise(nf._model_update_items()[0], "de")
    check("new weights without a test: the hint and the button in German",
          de["title"] == "Neue Gewichte für base-y:4b (summarizer)" and "noch keinen Test" in de["text"]
          and de["action"]["label"] == "Details", de)
    mu_router._running.update(role="summarizer", kind="review")
    en = nf.localise(nf._model_update_items()[0], "en")
    check("a review that runs: its own words, no button",
          en["title"] == "The current model reviews the base-y:4b test" and en["action"] is None, en)
finally:
    mu.public_view, mu.load_state = real[0], real[1]
    mu_router._running.clear()
    mu_router._running.update(real[2])

# ── a refused key, an outage ────────────────────────────────────────────────
from datetime import datetime, timedelta  # noqa: E402

from src.services import key_health as kh  # noqa: E402
from src.services import sync_health as sh  # noqa: E402

real_kh = (kh._load, kh._fingerprint)
try:
    kh._load = lambda: {"omdb": {"fp": "f", "since": "s", "why": "plan", "detail": "HTTP 402"}}
    kh._fingerprint = lambda service: "f"
    de = kh.notice_items(lang="de")[0]
    check("a key that needs a paid plan, in German, with what it costs and what the service said",
          de["title"] == "OMDb braucht für diesen Schlüssel ein bezahltes Abo"
          and "Kritikerwertungen" in de["text"] and de["text"].endswith(" OMDb meldet: HTTP 402"), de)
    kh._load = lambda: {"tmdb": {"fp": "f", "since": "s"}}
    en = kh.notice_items(lang="en")[0]
    check("...a refused key in English, nothing dangling without a detail",
          en["title"] == "TMDB refuses Curatarr's key" and en["text"].endswith("the first answer TMDB accepts."), en)
finally:
    kh._load, kh._fingerprint = real_kh

real_down = sh.down
try:
    t0 = datetime(2026, 1, 5, 12, 0)
    sh.down = lambda now: [{"service": "sonarr", "since": t0, "at": t0, "n": 1, "error": ""}]
    de = sh.notice_items(now=t0 + timedelta(hours=7), lang="de")[0]
    check("an outage in German: hours, one attempt in the singular, Retry in German",
          de["title"] == "Curatarr erreicht Sonarr nicht" and "(7 h, 1 Versuch)" in de["text"]
          and "Serien auf deinen Bibliotheksseiten" in de["text"]
          and de["action"]["label"] == "Jetzt erneut versuchen", de)
finally:
    sh.down = real_down

# ── the notification switches and the badge ────────────────────────────────
from src.services import proactive_messages as pm  # noqa: E402
from src.services.i18n import dictionary  # noqa: E402

de = {x["type"]: x for x in pm.trigger_catalogue("de")}
check("every switch has a German label and description in the dictionary",
      len(de) == len(pm.TRIGGER_TYPES) and all(
          f"bell.trigger.{k}" in dictionary("de") and f"bell.trigger_desc.{k}" in dictionary("de") for k in de))
check("...drawn in German", de["night_owl"]["label"] == "Spät am Abend"
      and de["night_owl"]["description"].startswith("Ein Wort dazu"))
check("the badge of a message no switch governs reads from the dictionary too",
      pm.trigger_label("protection_intent", "de") == "Behalten-Wunsch"
      and pm.trigger_label("protection_intent") == "Keep request")
check("...an unknown type reads as its words", pm.trigger_label("some_new_type", "de") == "Some new type")

check.done()
