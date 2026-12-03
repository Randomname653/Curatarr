"""Genre families: the broad kind a fine-grained tag belongs to.

Music tags come as Last.fm-style leaves ("techno (peak time / driving)",
"jazz rap", "j-rock"). Compared by name, every new artist brought a "new
genre" and a loved one went "silent" while its neighbours played on (the
curator's messages, 2026-12-03: techno all month, "Electronic silent for
thirty days"). A tag maps to the families its words name; a tag no family
knows ("horrorcore", film genres like "Drama") stands for itself.

First built for the Discogs matcher's same-name guard (discogs_offline).
"""
import re

FAMILIES = {
    "electronic": {"electronic", "electro", "techno", "house", "trance", "edm",
                   "hardcore", "gabber", "frenchcore", "speedcore", "uptempo",
                   "hardstyle", "rave", "tekno", "freetekno", "dubstep", "dnb",
                   "drum", "bass", "industrial", "idm", "ambient", "synthwave",
                   "eurodance", "dance"},
    "rock": {"rock", "metal", "punk", "grunge", "metalcore", "hardrock",
             "alternative", "indie", "emo", "post-rock"},
    "hip hop": {"hip", "hop", "rap", "trap", "grime", "drill"},
    "funk / soul": {"funk", "soul", "disco", "motown", "rnb", "r&b"},
    "pop": {"pop", "schlager", "kpop", "jpop"},
    "jazz": {"jazz", "swing", "bebop", "fusion"},
    "classical": {"classical", "orchestral", "opera", "baroque", "symphony"},
    "reggae": {"reggae", "dancehall", "dub", "ska"},
    "folk, world, & country": {"folk", "country", "world", "celtic", "acoustic",
                               "singer-songwriter"},
    "blues": {"blues"},
    "latin": {"latin", "salsa", "bossa", "cumbia", "reggaeton"},
}


def _tokens(tag) -> set[str]:
    return set(re.split(r"[^a-z&]+", str(tag).lower())) - {""}


def families_for_tags(tags) -> set[str]:
    """The families any of ``tags`` belongs to; empty when none is known."""
    toks: set[str] = set()
    for t in tags or []:
        toks |= _tokens(t)
    return {fam for fam, keys in FAMILIES.items() if toks & keys}


def genre_keys(genres) -> set[str]:
    """The keys a row's comma-separated genres count under: each tag's
    families, or the tag itself (lower-cased) when no family knows it."""
    keys: set[str] = set()
    for g in (genres or "").split(","):
        g = g.strip().lower()
        if not g:
            continue
        keys |= families_for_tags([g]) or {g}
    return keys
