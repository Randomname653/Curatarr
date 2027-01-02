"""Which prizes a data line speaks of: a big one won, an Oscar nomination, or
only a count of small ones. Read by the Reconsider verdict (scan_verdict) and
the stature floor of a deletion run (pillars)."""
from __future__ import annotations

import re

# Awards worth naming to a judge weighing objective stature. Wikidata lists
# everything from the Palme d'Or to local festival prizes; an unfiltered dump
# would drown the signal it exists to provide.
MAJOR_AWARDS = (
    "academy award", "palme d'or", "golden globe", "bafta", "emmy",
    "cannes", "golden bear", "golden lion", "grammy",
    "peabody", "hugo award", "nebula award", "césar", "goya",
    "critics' choice", "screen actors guild", "directors guild",
    "writers guild", "national board of review", "sundance",
    "silver bear", "silver lion", "golden leopard", "european film award", "annie award",
    "annecy", "japan academy film prize", "tokyo anime award", "japan media arts festival",
    "mainichi film", "seiun award", "crunchyroll anime award",
    "german film award", "david di donatello", "golden horse", "blue dragon film award",
    "hong kong film award", "national film award", "grimme", "animation division grand prize",
)

# Prizes juries or peers award, the ones that speak to a musician's or a
# record's stature. Sales, chart and fan-vote awards (MTV, Billboard, American
# Music Awards, Echo) and local prizes count, unnamed.
MAJOR_MUSIC = (
    "grammy", "latin grammy", "mercury prize", "brit award", "juno award",
    "rock and roll hall of fame", "songwriters hall of fame", "polar music prize",
    "ivor novello", "choice music prize", "nordic music prize", "australian music prize",
    "aria music award", "japan record award", "kennedy center honor", "pulitzer prize for music",
    "academy award for best original song", "golden globe award for best original song",
    "country music association award", "academy of country music award", "blues music award",
)

BIG = "(?:" + "|".join(map(re.escape, (*MAJOR_AWARDS, *MAJOR_MUSIC, "oscar"))) + ")"
BIG_WIN = re.compile(rf"\b(?:won|wins?|winner|winning|received|awarded)\b(?:(?!nominat)[^.|\n]){{0,160}}?{BIG}"
                     rf"|{BIG}s?[\s-]+(?:winning|winner)\b", re.I)
OSCAR_NOM = re.compile(r"nominated for (?:\d+|an?|the|two|three|four|five|six|seven|eight|nine|ten)"
                       r"(?: [\w-]+){0,2} (?:oscars?|academy awards?)\b"
                       r"|\b(?:oscar|academy award)[- ]nominated\b"
                       r"|(?<!\bno )\b(?:oscar|academy award) nominations?\b", re.I)


OSCAR, NOMINATED = "Academy Award", "Academy Award nomination"


def big_prizes(line: str) -> list[str]:
    """The big prizes ``line`` says were won, each once by one name; an Oscar
    nomination counts too, called one, when no Oscar was won."""
    won = [name.group(0).title() for m in BIG_WIN.finditer(line)
           if (name := re.search(BIG, m.group(0), re.I))]
    found = list(dict.fromkeys(OSCAR if p == "Oscar" else p for p in won))
    return [*found, NOMINATED] if OSCAR not in found and OSCAR_NOM.search(line) else found
