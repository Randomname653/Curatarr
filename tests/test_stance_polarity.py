"""The curator's stance after a Level-2 scan, read from its closing verdict line.

The scan's verdicts are KEEP / DELETE / OWNER CALL; the resolution log
records whether the curator flipped (REVERSED), held (CONFIRMED) or handed
over (None). The old parser looked for "REVERSED" / "CONFIRMED" only, words
the scan no longer asks for, so nearly every scan logged no stance.
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.services.deletion_stance import stance_polarity
from src.prompts.deletion import reconsider_frame
from src.services.scan_verdict import result_block

check.table("the closing verdict line decides the polarity", [
    ("keep", "Evidence...\n\nVERDICT: KEEP", "REVERSED"),
    ("delete", "Evidence...\n\nVERDICT: DELETE", "CONFIRMED"),
    ("owner call is no stance", "Evidence...\n\nVERDICT: OWNER CALL", None),
    ("bold markdown", "**Verdict: KEEP**", "REVERSED"),
    ("'the verdict is'", "So the verdict is DELETE.", "CONFIRMED"),
    ("confirm delete wording", "**Verdict: CONFIRM DELETE**\nThe verdict holds.", "CONFIRMED"),
    ("owner call over two spaces", "VERDICT:  OWNER  CALL", None),
], stance_polarity)

check.table("the LAST verdict line counts", [
    ("flip to keep", "My first verdict: DELETE.\n...\nVERDICT: KEEP", "REVERSED"),
    ("flip to owner call", "Initial verdict: DELETE\n...\nVERDICT: OWNER CALL", None),
], stance_polarity)

check.table("without a verdict line the old tokens still read", [
    ("reversed", "Fair. REVERSED: keep it.", "REVERSED"),
    ("confirmed", "CONFIRMED, it goes.", "CONFIRMED"),
    ("reversed beats confirmed", "I CONFIRMED it first, then REVERSED.", "REVERSED"),
    ("nothing", "Let's talk about it.", None),
    ("the delete button is not a verdict", "Use the **Delete & exit** button.", None),
    ("empty", "", None),
], stance_polarity)

check.table("a negated legacy token is no stance (outside review 2026-12-18)", [
    ("not reversed", "The verdict stands, NOT REVERSED.", None),
    ("not reversed, then confirmed", "Not reversed: CONFIRMED, it goes.", "CONFIRMED"),
    ("never reversed", "I never reversed that.", None),
    ("nicht reversed", "Das wird nicht reversed.", None),
    ("not confirmed", "This is not confirmed yet.", None),
    ("negation two words back", "It was not really REVERSED.", None),
    ("negation far away does not count", "Not a fan at first, but after all this I REVERSED it.", "REVERSED"),
    ("one plain mention is enough", "Not reversed at first; in the end REVERSED.", "REVERSED"),
    ("a word that only contains it", "IRREVERSED is not a word.", None),
], stance_polarity)

check("the scan asks for the closing line the parser reads",
      all("close with its VERDICT line" in reconsider_frame(v, result_block(v, [], []))
          and stance_polarity(result_block(v, [], []).splitlines()[2]) == p
          for v, p in (("KEEP", "REVERSED"), ("DELETE", "CONFIRMED"), ("OWNER CALL", None))))

check.done()
