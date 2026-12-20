"""MusicBrainz artist fields reach the curator's verified block.

The rating is MusicBrainz's 0-5 and must never print as "/10"; active
years, home area, line-up and tags print as their own lines; the
Wikidata and Discogs ids come out of the artist's links.

    python tests/test_artist_harvest.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.services import verified_data as vd  # noqa: E402
from src.services.music_metadata import active_years, link_id  # noqa: E402

check("life spans read as years",
      [active_years(s) for s in ({"begin": "1994-03", "end": "2009", "ended": True},
                                 {"begin": "1994"}, {"begin": "1994", "ended": True},
                                 {"end": "2001"}, {}, None)]
      == ["1994-2009", "since 1994", "1994-?", "until 2001", "", ""])
links = {"wikidata": ["https://www.wikidata.org/wiki/Q123"],
         "discogs": ["https://www.discogs.com/artist/4567"], "official homepage": ["https://example.invalid"]}
check("the Wikidata and Discogs ids come out of the links",
      (link_id(links, "wikidata"), link_id(links, "discogs"), link_id({}, "discogs")) == ("Q123", "4567", ""))

c = MetadataCache()
c.set_cache("raw:music:Band Q", {
    "media_type": "music", "name": "Band Q", "type": "Group", "country": "GB",
    "mb_rating": 4.2, "mb_rating_votes": 9, "active_years": "1994-2009", "area": "City C",
    "tags": ["post-rock", "instrumental"],
    "members": [{"name": "Person A", "roles": ["guitar"], "begin": "1994", "end": "", "current": True}]})
# An entry from before the harvest: the 0-5 rating sits in "rating".
c.set_cache("raw:music:Artist P", {"media_type": "music", "name": "Artist P", "rating": 3.5})

block = vd.format_verified_block(vd.build_verified_data("Band Q", "music", cache=c))
check("the rating prints on MusicBrainz's own scale with its votes",
      "MusicBrainz rating: 4.2/5 (9 votes)" in block and "/10" not in block, block)
check("active years, home, line-up and tags each get a line",
      all(s in block for s in ("Active: 1994-2009", "From: City C", "Members: Person A",
                               "Tags (MusicBrainz): post-rock, instrumental")), block)
old = vd.format_verified_block(vd.build_verified_data("Artist P", "music", cache=c))
check("an older entry's 0-5 rating is no longer read as x/10",
      "MusicBrainz rating: 3.5/5" in old and "/10" not in old, old)
c.close()
