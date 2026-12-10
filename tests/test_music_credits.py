"""Collaboration credits fold into their artists (services/music_credits).

Cases:

- a credit of known artists counts for each known one, first-billed first;
- a name known itself is never split ("Artist ED");
- the first-billed part must be known: "Artist HU & Artist QB" does not land
  on an unrelated "Artist QB", "Artist GM & Artist QC" not on "Artist QC";
- a band whose name reads like a credit stays itself when its first part
  is unknown ("Band NG and Artist BH");
- the taste tally moves a credit's plays, newest play and best rating onto
  the members; the Knowledge Base marks a missed credit "credit", not "not
  found", and leaves it off the open count.

    python tests/test_music_credits.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import datetime

from src.services import music_credits as mc
from src.services.enrichment_state import STATE_DEFINITIONS, STATES, attention_reasons
from src.services.kb_overview import _mark_credits

KNOWN = {n.casefold(): n for n in ("Film BI", "Artist BH", "Artist KB", "Artist HY", "Artist QB", "Artist QC",
                                   "Artist ED", "First Act", "Second Act", "Artist GS")}

check("a credit of two known artists counts for both, first-billed first",
      mc.credit_members("Film BI vs. Artist BH", KNOWN) == ["Film BI", "Artist BH"])
check("...case as the artists spell it, any separator",
      mc.credit_members("film bi x ARTIST BH", KNOWN) == ["Film BI", "Artist BH"])
check("only the known parts: Artist KB & Guest Name -> Artist KB",
      mc.credit_members("Artist KB & Guest Name", KNOWN) == ["Artist KB"])
check("three parts, two separators", mc.credit_members("First Act & Second Act feat. Person NH", KNOWN)
      == ["First Act", "Second Act"])
check("a list credit", mc.credit_members("Artist GS, Second, Third & Fourth", KNOWN) == ["Artist GS"])
check("a name known itself is never split", mc.credit_members("Artist ED", KNOWN) == [])
check("the first-billed part must be known: no 'Artist QB' for Artist HU & Artist QB",
      mc.credit_members("Artist HU & Artist QB", KNOWN) == [])
check("...no 'Artist QC' for Artist GM & Artist QC", mc.credit_members("Artist GM & Artist QC", KNOWN) == [])
check("a band that reads like a credit stays itself", mc.credit_members("Band NG and Artist BH", KNOWN) == [])
check("a single name is no credit", mc.credit_members("Artist HY", KNOWN) == [] and mc.credit_parts("Artist HY") == ["Artist HY"])

old, new = datetime(2026, 1, 1), datetime(2026, 11, 1)
tally = {"Film BI vs. Artist BH": {"plays": 18, "last": new, "ur": 8.0},
         "Film BI": {"plays": 5, "last": old, "ur": None},
         "Artist HU & Artist QB": {"plays": 8, "last": new, "ur": None}}
n = mc.fold_credits(tally, KNOWN)
check("the taste tally: the credit's plays, newest play and best rating move onto its artists",
      n == 1 and "Film BI vs. Artist BH" not in tally
      and tally["Film BI"] == {"plays": 23, "last": new, "ur": 8.0}
      and tally["Artist BH"] == {"plays": 18, "last": new, "ur": 8.0})
check("...and a credit the rule does not fold stays as it was", tally["Artist HU & Artist QB"]["plays"] == 8)


def item(title, state, mbid=None, cat="music"):
    return {"category": cat, "title": title, "state": state, "mbid": mbid, "downloaded": True}


items = [item("Film BI", "enriched"), item("Artist BH", "enriched_provisional"),
         item("Film BI vs. Artist BH", "not_found"), item("Film BI & Friends", "retry_due"),
         item("Film BI x Artist BH", "queued"), item("Film BI & Artist BH", "not_found", mbid="mb-1"),
         item("Artist HU & Artist QB", "not_found"), item("Film BI & Co", "not_found", cat="show")]
_mark_credits(items)
st = {(i["category"], i["title"]): (i["state"], i.get("credit_of")) for i in items}
check("the KB: a missed credit of known artists is 'credit', naming them",
      st[("music", "Film BI vs. Artist BH")] == ("credit", ["Film BI", "Artist BH"])
      and st[("music", "Film BI & Friends")] == ("credit", ["Film BI"]))
check("...not one still queued (a source may know it), not one with an MBID, not another category, "
      "not Artist HU & Artist QB",
      st[("music", "Film BI x Artist BH")][0] == "queued" and st[("music", "Film BI & Artist BH")][0] == "not_found"
      and st[("show", "Film BI & Co")][0] == "not_found" and st[("music", "Artist HU & Artist QB")][0] == "not_found")
check("'credit' is a state with its own definition, and on nobody's attention list",
      "credit" in STATES and STATE_DEFINITIONS["credit"]["label"]
      and attention_reasons("credit", None, 5, has_external_id=True) == [])

check.done()
