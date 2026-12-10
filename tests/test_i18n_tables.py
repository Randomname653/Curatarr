"""i18n chunk 6: the per-language tables come from the dictionaries.

services/i18n.table builds {lang: ...} for every language there is; the
modules that used to write {"en": ..., "de": ...} by hand read theirs from
it. Pinned here: the three shapes, a real text behind every entry (never the
key itself, which is what t() falls back to), German that differs from the
English, and the same {slots} in both languages.
"""
from _harness import check  # noqa: I001 - first: temp stores

import re

from src.services import i18n
from src.services import chat_starters, playlist_names, post_watch, season_calendar  # noqa: F401
from src.services import wrapup_cards, wrapup_claims, wrapup_story, wrapup_writer
from src.services.media_server import jellyfin_writes

print("table()")
by_keys = i18n.table("season.name", ("spring", "winter"))
check("keys: {lang: {k: text}} for every language",
      set(by_keys) == set(i18n.LANGUAGES) and set(by_keys["en"]) == {"spring", "winter"})
months = i18n.table("common.month", size=12)
check("size: a tuple of prefix.1 ... prefix.N",
      isinstance(months["en"], tuple) and len(months["de"]) == 12
      and months["en"][0] != months["de"][2] and months["de"][2] == "März")
check("neither: the one text of the prefix", i18n.table("jf.shelf_note")["en"] == i18n.t("jf.shelf_note", "en"))

_SLOT = re.compile(r"\{(\w+)\}")


def _flat(v):
    if isinstance(v, dict):
        return [x for y in v.values() for x in _flat(y)]
    if isinstance(v, (tuple, list)):
        return [x for y in v for x in _flat(y)]
    return [v]


TABLES = {
    "chat_starters._CHIPS": chat_starters._CHIPS,
    "playlist_names.NAMES": playlist_names.NAMES,
    "post_watch.LABELS": post_watch.LABELS,
    "season_calendar._SEASONS": season_calendar._SEASONS,
    "wrapup_cards._TEXT": wrapup_cards._TEXT,
    "wrapup_cards._BUTTONS": wrapup_cards._BUTTONS,
    "wrapup_cards._MONTHS": wrapup_cards._MONTHS,
    "wrapup_claims._MONTHS": wrapup_claims._MONTHS,
    "wrapup_story._FALLBACK": wrapup_story._FALLBACK,
    "wrapup_story._NO_TRAIT": wrapup_story._NO_TRAIT,
    "wrapup_writer._CLOSERS": wrapup_writer._CLOSERS,
    "jellyfin_writes.JELLYFIN_SHELF_NOTES": jellyfin_writes.JELLYFIN_SHELF_NOTES,
}
keys_en = set(i18n.dictionary("en"))
for name, tab in TABLES.items():
    en, de = _flat(tab["en"]), _flat(tab["de"])
    check(f"{name}: every language, a real text behind every entry",
          set(tab) == set(i18n.LANGUAGES) and en and len(en) == len(de)
          and not any(s in keys_en or not s for s in en + de), (name, en[:3]))
    check(f"{name}: German of its own, the same slots",
          en != de and all(sorted(_SLOT.findall(a)) == sorted(_SLOT.findall(b)) for a, b in zip(en, de)), name)

print("the rec Why? keys")
d_en, d_de = i18n.dictionary("en"), i18n.dictionary("de")
why = [k for k in d_en if k.startswith(("recs.why.", "rediscover."))
       and k not in ("recs.why.head", "recs.why.foot")]
check("every Why? key has German with the same slots", why and all(
    k in d_de and sorted(_SLOT.findall(str(d_en[k]))) == sorted(_SLOT.findall(str(d_de[k]))) for k in why),
    [k for k in why if k not in d_de])

from datetime import datetime  # noqa: E402

from src.services import rediscover_recs  # noqa: E402
now = datetime(2026, 6, 1)
line = rediscover_recs.fact_spec(datetime(2023, 5, 1), 1, "movie", now)
check("rediscover: one spec, both languages, the plural picked by the count",
      i18n.word(line, "en") == "Last watched 3 years ago · seen once"
      and i18n.word(line, "de") == "Zuletzt vor 3 Jahren · einmal gesehen"
      and rediscover_recs.fact_line(datetime(2023, 5, 1), 12, "show", "de", now)
      == "Zuletzt vor 3 Jahren · 12 Folgen gesehen")

print("Wrap-Up claims (wrapup.claim.*, wrapup.word.*)")
wc = wrapup_claims
check("every claim key has a headline and a claim in every language, from the dictionaries",
      wc.TEXTS and all(set(v) == set(i18n.LANGUAGES) and all(tup[0] and tup[1] and len(tup) == 3 for tup in v.values())
                       for v in wc.TEXTS.values())
      and wc.TEXTS["tempo_down"]["en"][2] is None and wc.TEXTS["tempo_up"]["de"][2])
check("a claim reads its numbers the language's way",
      wc.render("tempo_up", {"hours": 8.4, "prev": 2100}, "de") == i18n.t("wrapup.claim.tempo_up.text", "de")
      .replace("{hours:n}", "8,4").replace("{prev:n}", "2.100"))
fmt_de, fmt_en = wc._Formatter("de"), wc._Formatter("en")
check("the facts' words: German by key, a weekday by common.weekday, the rest as it came",
      fmt_de.format("{x:w}", x="movie") == "Filmen" and fmt_de.format("{x:w}", x="Sunday") == "Sonntag"
      and fmt_de.format("{x:wd}", x="TV") == "dem Fernseher" and fmt_de.format("{x:w}", x="rated low") == "schwach bewertet"
      and fmt_de.format("{x:w}", x="something new") == "something new"
      and fmt_en.format("{x:wA}", x="evening") == "Evening" and fmt_en.format("{x:w}", x="dropped") == "dropped")

print("Wrap-Up writer (wrapup.beat.*, wrapup.trait_*, wrapup.why.*)")
check("a slide's stand-in headline per language, English for one without its own",
      wrapup_writer.beat_headline("reveal", "de") == i18n.t("wrapup.beat.reveal", "de") != wrapup_writer.beat_headline("reveal", "en")
      and wrapup_writer.beat_headline("reveal", "fr") == wrapup_writer.beat_headline("reveal", "en")
      and list(wrapup_writer.BEAT_HEADLINES)[:2] == ["open", "reveal"])
check("an archetype's title and subhead from the dictionaries, the title the page shows",
      all(wrapup_story.trait_title(k, lang) == (i18n.t(f"wrapup.trait_title.{k}", lang), i18n.t(f"wrapup.trait_sub.{k}", lang))
          for k in wrapup_story.TRAIT_TITLES for lang in i18n.LANGUAGES))
slots = {"change": 0.42, "runner_up": "Second Title"}
check("why-notes: English keeps the miner's words, German reads its own, a runner-up appended",
      wc.why("tempo_up", slots, "en", "MINER") == "MINER"
      and wc.why("tempo_up", slots, "de", "MINER") == "42 % mehr als im Zeitraum davor"
      and wc.why("top_title_clear", slots, "de", "MINER").endswith(", klar vor Second Title")
      and wc.why("tempo_up", slots, "fr", "MINER") == "MINER" and wc.why("nope", slots, "de", "MINER") == "MINER"
      and wc.WHY_KEYS == set(wc.TEXTS))

check.done()
