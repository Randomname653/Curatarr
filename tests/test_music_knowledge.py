"""Deeper music knowledge: awards from Wikidata, critics' lists and related
artists from the MusicBrainz dump, in the curator's verified block.

Only major prizes are named and only wins count; a list an album was only
nominated for is left out; Reconsider reads a quoted won major prize as
strong acclaim, a count of minor prizes as none.

    python tests/test_music_knowledge.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.services import mb_offline, scan_verdict  # noqa: E402
from src.services import verified_data as vd  # noqa: E402
from src.services import wikidata_music_facts as wmf  # noqa: E402
from src.services.album_dossier import mb_album_line  # noqa: E402
from src.services.music_metadata import related_artists  # noqa: E402

# ── the dump: related artists and the lists an album is on
doc = {"id": "a", "name": "Band B", "type": "Group", "relations": [
    {"type": "founder", "direction": "backward", "target-type": "artist", "artist": {"name": "Person F"}},
    {"type": "collaboration", "direction": "forward", "target-type": "artist", "artist": {"name": "Project P"}},
    {"type": "married", "direction": "forward", "target-type": "artist", "artist": {"name": "Person M"}},
    {"type": "member of band", "direction": "backward", "target-type": "artist", "artist": {"name": "Person A"}}]}
slim = mb_offline.slim(doc)
check("the dump keeps who founded it and what it worked on, not private ties",
      related_artists(slim["relations"]) == ["founded by Person F", "collaborated on Project P"],
      related_artists(slim["relations"]))

rg = mb_offline.slim_album({"id": "r", "title": "Album T", "primary-type": "Album", "relations": [
    {"type": "part of", "target-type": "series", "series": {"name": "List L: 500 Greatest Albums"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Prize P: Album of the Year nominees"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Prize Q Shortlist"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Label K: The Essential"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Chart C: Year-End Albums 1999"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Body B Certified Gold Albums"}},
    {"type": "part of", "target-type": "series", "series": {"name": "Prize R: Album of the Year"}},
    {"url": {"resource": "https://www.wikidata.org/wiki/Q77"}, "type": "wikidata", "target-type": "url"}]})
check("an album keeps the lists and prizes it is on; not nominations, compilation lines, "
      "charts or certifications",
      rg.get("lists") == ["List L: 500 Greatest Albums", "Prize R: Album of the Year"]
      and rg.get("wikidata") == "Q77", rg)
check("a worst-of list is still a list", mb_offline.is_list("Critic W: 10 Worst Albums of 2001"))

# ── Wikidata: the answer parsed, the prizes filtered
rows = [
    {"item": {"value": "http://www.wikidata.org/entity/Q11"}, "kind": {"value": "award"},
     "valLabel": {"value": "Grammy Award for Best New Artist"}, "year": {"value": "1999"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q11"}, "kind": {"value": "award"},
     "valLabel": {"value": "Town Prize T"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q11"}, "kind": {"value": "award"},
     "valLabel": {"value": "Grammy Award for Best New Artist"}, "year": {"value": "1999"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q11"}, "kind": {"value": "work"},
     "valLabel": {"value": "Song S"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q11"}, "kind": {"value": "influence"},
     "valLabel": {"value": "Q999"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q77"}, "kind": {"value": "award"},
     "valLabel": {"value": "Mercury Prize"}, "year": {"value": "2001"}}]
facts = wmf.parse(rows, ["Q11", "Q77", "Q12"])
check("one entry per prize; an item without an English label is dropped; every asked id answers",
      len(facts["Q11"]["awards"]) == 2 and facts["Q11"]["works"] == ["Song S"]
      and facts["Q11"]["influences"] == [] and facts["Q12"]["awards"] == [], facts)
check("major prizes are named, minor ones only counted",
      wmf.awards_line(facts["Q11"], [("Album T", facts["Q77"])])
      == "won Grammy Award for Best New Artist (1999); album Album T won Mercury Prize (2001)"
      and wmf.awards_line({"awards": [{"name": "Town Prize T", "year": ""}]}, [])
      == "1 recorded awards (none major)")

# ── the verified block
c = MetadataCache()
c.set_cache("raw:music:Band B", {"media_type": "music", "name": "Band B", "type": "Group",
                                 "mbid": "a", "wd_qid": "Q11"})
c.set_cache("wikidata:music_facts:Q11", facts["Q11"], days=30)
c.set_cache("wikidata:music_facts:Q77", facts["Q77"], days=30)
real = (mb_offline.by_mbid, mb_offline.albums_of)
mb_offline.by_mbid = lambda m: slim if m == "a" else None
mb_offline.albums_of = lambda m, title="": [dict(rg, **{"first-release-date": "2001-01-01"})] if m == "a" else []
block = vd.format_verified_block(vd.build_verified_data("Band B", "music", cache=c))
check("the artist's block: prizes on record, lists, works, related artists",
      all(s in block for s in (
          "On record: won Grammy Award for Best New Artist (1999); album Album T won Mercury Prize (2001)",
          "Critics' lists (MusicBrainz): List L: 500 Greatest Albums (Album T)",
          "Notable works (Wikidata): Song S",
          "Related artists (MusicBrainz): founded by Person F, collaborated on Project P")), block)
check("the album dossier names its lists and its prize",
      "on the lists List L: 500 Greatest Albums" in mb_album_line(rg)
      and "album Album T won Mercury Prize (2001)" in mb_album_line(rg), mb_album_line(rg))

# ── Reconsider: a won major prize keeps, a count of minor ones does not
none = {k: "none" for k in ("acclaim_line", "owner_record_line", "weak_reception_line",
                            "taste_line", "clashing_trait_line")}
quoted = dict(none, acclaim_line="On record: won Grammy Award for Best New Artist (1999)")
check("Reconsider reads a quoted won major prize as strong acclaim, as for films",
      scan_verdict.decide(quoted, block)[0] == "KEEP", scan_verdict.decide(quoted, block))
minor = vd.format_verified_block({"title": "Artist M", "media_type": "music",
                                  "wd_music": {"on_record": "3 recorded awards (none major)"}})
quoted_minor = dict(none, acclaim_line="On record: 3 recorded awards (none major)")
check("a count of minor prizes is no strong reason to keep",
      scan_verdict.decide(quoted_minor, minor)[0] != "KEEP" or not scan_verdict.acclaim_strong(
          "On record: 3 recorded awards (none major)"), scan_verdict.decide(quoted_minor, minor))

# ── the custodian task asks only for what is due, and stores the answer
asked = []


async def fake_fetch(qids):
    asked.extend(qids)
    return {q: {"awards": [], "works": [], "influences": [], "labels": []} for q in qids}
real_fetch, wmf.fetch = wmf.fetch, fake_fetch
c.set_cache("raw:music:Artist N", {"media_type": "music", "name": "Artist N", "wd_qid": "Q13"})
dump_ids, mb_offline.wikidata_ids = mb_offline.wikidata_ids, lambda mbids: dict.fromkeys(
    mbids, {"artist": "Q14", "albums": ["Q77", "Q15"]})
c.set_cache("raw:music:Artist O", {"media_type": "music", "name": "Artist O", "mbid": "m-o"})
c.set_cache("raw:music:Artist P", {"media_type": "music", "name": "Artist P", "mbid": "m-p", "wd_qid": "Q16"})
got = asyncio.run(wmf.refresh())
mb_offline.wikidata_ids = dump_ids
check("only ids not stored yet are asked, the dump's artist id only without an own one; the answer is stored",
      set(asked) >= {"Q13", "Q14", "Q15", "Q16"} and "Q77" not in asked and "Q11" not in asked
      and got["stored"] == len(asked) and wmf.facts_for("Q13") is not None, (asked, got))
wmf.fetch = real_fetch
mb_offline.by_mbid, mb_offline.albums_of = real
c.close()

# ── chat: the thin music block leaves out what the full block repeats
from src.services.chat_context import _build_hidden_context  # noqa: E402
thin = {"artist": "Band B", "members": [], "active_years": "1990-2000"}
check("the thin block keeps members and years on its own",
      "Active years: 1990-2000" in _build_hidden_context("Band B", thin, domain="music")
      and "Band members" in _build_hidden_context("Band B", thin, domain="music"))
lean = _build_hidden_context("Band B", thin, domain="music", full_follows=True)
check("with the full block after it, they are not said twice",
      "Active years" not in lean and "Band members" not in lean and "\n\n-" not in lean, lean)

# ── sales and fan-vote prizes are counted, never named
check("an MTV or Billboard award counts as a minor prize",
      wmf.awards_line({"awards": [{"name": "MTV Video Music Award for Video V", "year": "2005"},
                                  {"name": "Billboard Music Award for Artist A", "year": "2006"}]}, [])
      == "2 recorded awards (none major)")
