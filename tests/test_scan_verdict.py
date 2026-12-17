"""The Level-2 scan verdict is decided in code from quoted data lines.

The model only copies lines into fields; code checks each quote against the
facts and decides. A field left "none" is no vote, so missing acclaim can
never count against a title.
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.services import scan_verdict as sv
from src.services.chat_discuss import _LEVEL_2_REEVAL_FRAMING, level2_framing

FACTS = """TITLE: Film A (2019) - movie, Drama
OWNER: watched 2x, last Mar 2025, completed.
OTHER HOUSEHOLD USERS:
  none have watched it.
ACCLAIM & METADATA:
  Notable: Awards: 2 nominations total
  IMDb: 6.4/10 (2,345 votes)
  Community reception: Viewers call it slow and forgettable.
  Themes: courtroom, family
OWNER TASTE: favours fast heists and space opera; tires of courtroom drama."""

check.table("a quote counts only when it stands in the facts", [
    ("exact line", "Awards: 2 nominations total", True),
    ("case and spacing aside", "awards:  2 NOMINATIONS total", True),
    ("invented", "Won the top prize at a festival", False),
    ("none", "none", False),
    ("too short to mean anything", "Drama", False),
], lambda q: bool(sv.quoted(q, FACTS)))

check.table("the score band needs enough votes", [
    ("strong", "IMDb: 8.1/10 (12,000 votes)", "strong"),
    ("weak", "IMDb: 4.2/10 (480 votes)", "weak"),
    ("middling", "IMDb: 6.4/10 (2,345 votes)", ""),
    ("weak but a handful of votes", "IMDb: 3.9/10 (12 votes)", ""),
    ("strong but a handful of votes", "Rating: 9.0/10 (40 votes)", ""),
    ("no score line", "Plot: a quiet story.", ""),
], lambda f: sv.score_band(f)[0])

NONE = dict.fromkeys(("acclaim_line", "owner_record_line", "weak_reception_line",
                      "taste_line", "clashing_trait_line"), "none")
CLASH = {"taste_line": "tires of courtroom drama", "clashing_trait_line": "Themes: courtroom, family"}
THIN = """TITLE: Film B
OWNER: watched 1x, last Apr 2026, not completed
Notable: Awards: 1 nomination total
Ratings: RT: 67% | METACRITIC: 58
Genres: Musical
OWNER TASTE: tires of musicals."""
THIN_CLASH = {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}
NICHE = "TITLE: Series A\nIMDb: 6.8/10 (91 votes)\nOWNER TASTE: likes quiet slice of life."

check.table("the verdict", [
    ("all none on niche titles: the owner's call, never delete", NICHE, {}, "OWNER CALL"),
    ("a win keeps, even against a taste clash",
     FACTS.replace("2 nominations total", "3 wins & 5 nominations total"),
     {"acclaim_line": "Awards: 3 wins & 5 nominations total", **CLASH}, "KEEP"),
    ("a finished, rewatched title keeps", FACTS, {"owner_record_line": "watched 2x, last Mar 2025, completed"}, "KEEP"),
    ("a single nomination against a taste clash is the owner's call",
     THIN, {"acclaim_line": "Awards: 1 nomination total", **THIN_CLASH}, "OWNER CALL"),
    ("a single nomination with nothing against it keeps", THIN, {"acclaim_line": "Awards: 1 nomination total"}, "KEEP"),
    ("a middling critic score against a clash is the owner's call",
     THIN, {"acclaim_line": "RT: 67% | METACRITIC: 58", **THIN_CLASH}, "OWNER CALL"),
    ("an unfinished watch against a clash is the owner's call",
     THIN, {"owner_record_line": "watched 1x, last Apr 2026, not completed", **THIN_CLASH}, "OWNER CALL"),
    ("'none have watched it' is no record", FACTS, {"owner_record_line": "none have watched it."}, "OWNER CALL"),
    ("a taste clash quoted on both sides deletes", FACTS, CLASH, "DELETE"),
    ("a clash with only one side quoted is no clash", FACTS, {"taste_line": "tires of courtroom drama"}, "OWNER CALL"),
    ("weak reception text deletes", FACTS, {"weak_reception_line": "Viewers call it slow and forgettable."}, "DELETE"),
    ("an invented award does not keep", FACTS, {"acclaim_line": "Best Picture winner", **CLASH}, "DELETE"),
    ("a strong critic line keeps even when the signals call skipped it",
     "TITLE: Film C\n  Critics: Rotten Tomatoes 94%, Metacritic 72/100\nOWNER TASTE: tires of musicals.\nGenres: Musical",
     {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}, "KEEP"),
    ("a strong score alone keeps", "IMDb: 8.2/10 (5,000 votes)", {}, "KEEP"),
    ("a strong score against a clash is the owner's call",
     "IMDb: 8.2/10 (5,000 votes)\nOWNER TASTE: tires of musicals.\nGenres: Musical",
     {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}, "OWNER CALL"),
    ("a weak score with enough votes deletes", "IMDb: 4.0/10 (900 votes)", {}, "DELETE"),
], lambda facts, sig, want=None: sv.decide({**NONE, **sig}, facts)[0])

check.table("acclaim tiers", [
    ("a win", "Awards: 1 win & 2 nominations total", True),
    ("an Oscar nomination", "Nominated for 1 Oscar. 3 nominations total", True),
    ("a high critic score", "RT: 91% | METACRITIC: 71", True),
    ("a high Metacritic", "METACRITIC: 80", True),
    ("the Critics line's spelling", "Critics: Rotten Tomatoes 91%, Metacritic 70/100", True),
    ("the Critics line, Metacritic only", "Critics: Metacritic 78/100", True),
    ("a middling Critics line", "Critics: Rotten Tomatoes 62%, Metacritic 55/100", False),
    ("one nomination", "Awards: 1 nomination total", False),
    ("middling scores", "RT: 80% | METACRITIC: 58", False),
], sv.acclaim_strong)
check.table("record tiers", [
    ("completed", "watched 1x, last Jul 2023, completed.", True),
    ("seen twice", "watched 2x, last Mar 2025", True),
    ("the owner said so", "enjoyed it (you said so in a chat, 04 Dec 2026)", True),
    ("not completed", "watched 1x, last Apr 2026, not completed.", False),
    ("a few episodes", "2 episodes played, last Jun 2025.", False),
], sv.record_strong)

block = sv.result_block("OWNER CALL", [], [])
check("an empty result says the data does not decide it, naming nothing missing",
      "does not decide it" in block and "award" not in block.lower(), block)
v, keep, delete = sv.decide({**NONE, **CLASH}, FACTS)
check("the result lists the quoted lines and the VERDICT line",
      "VERDICT: DELETE" in sv.result_block(v, keep, delete)
      and "tires of courtroom drama" in sv.result_block(v, keep, delete))

check("without a result the scan weighs as before", level2_framing("") == _LEVEL_2_REEVAL_FRAMING)
framed = level2_framing(block)
check("with a result the weighing steps give way to explaining it",
      "EVIDENCE BOTH WAYS" not in framed and "4. VERDICT" not in framed
      and framed.endswith(block) and "CLAIM CHECK" in framed and "UNVERIFIED TESTIMONY" in framed)

carried = sv.carried_block(sv.result_block(v, keep, delete))
check("the carried result keeps the verdict and its lines, not the one-turn instruction",
      "VERDICT: DELETE" in carried and "tires of courtroom drama" in carried
      and "Explain this result" not in carried and "OWNER CALL when it points both ways" in carried)
check("...and nothing stored carries nothing", sv.carried_block("") == "" and sv.carried_block(None) == "")

check.done()
