"""The fixed reasons Curatarr stores in English are shown in the UI language
on read (services/stored_text): the writers keep the exact
English of the rows already in the database, ``on_read`` turns those back
into keys, and anything else (the curator's own words) passes through.

    python tests/test_stored_text.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.services.i18n import LANGUAGES, dictionary, word
from src.services.stored_text import KEYS, english, on_read

# The sentences rows before this change hold, verbatim.
OLD = {
    "Back in the library after it was deleted on 2026-02-13.": "stored.back_on",
    "Back in the library after it was deleted on earlier.": "stored.back_earlier",
    "Kept after it came back to the library.": "stored.kept_after_return",
    "Kept after it came back": "stored.kept_after_return_note",
    "Kept from the chat": "stored.kept_from_chat",
    "Kept and protected from the Deletions view": "stored.kept_from_deletions",
}

check("every key is in every dictionary",
      all(k in dictionary(lang) for k in KEYS for lang in LANGUAGES))
check("the writers store the same English as before (prompts and old rows unchanged)",
      english("stored.back_on", date="2026-02-13") == "Back in the library after it was deleted on 2026-02-13."
      and english("stored.kept_from_chat") == "Kept from the chat"
      and english("stored.kept_after_return") == "Kept after it came back to the library.")

read = {s: on_read(s) for s in OLD}
check("each old sentence is read back as its key",
      all(isinstance(v, dict) and v.get("i18n") == OLD[s] for s, v in read.items()), read)
check("an old row without a date reads as 'earlier', not as a date",
      word(read["Back in the library after it was deleted on earlier."], "en")
      == "Back in the library after it was deleted earlier.")
de = word(read["Back in the library after it was deleted on 2026-02-13."], "de")
check("German: the sentence and the date in German", de.startswith("Wieder in der Bibliothek")
      and "13." in de and "2026" in de and "2026-02-13" not in de, de)
check("a newly written sentence round-trips",
      word(on_read(english("stored.kept_from_deletions")), "de") == dictionary("de")["stored.kept_from_deletions"])
check("surrounding spaces still match", isinstance(on_read("  Kept from the chat \n"), dict))

curator = "Bitrate: well above its peers\nTaste: far from your history"
check("the curator's own words pass through untouched",
      on_read(curator) == curator and on_read("Kept from the chat, says the owner") ==
      "Kept from the chat, says the owner")
check("no text, no change", on_read(None) is None and on_read("") == "")

check.done()
