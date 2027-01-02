"""One rule for what keeps a title: the deletion scan and Reconsider read the
same prizes and the same score bands, and give the same label on the same data.
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import date

from src.services import title_rank as tr
from src.services.prizes import big_prizes

TODAY = date(2027, 1, 2)


def film(**kw):
    return {"media_type": "movie", "year": 2001, "genres": ["Drama"], **kw}


def imdb(rating, votes=20000):
    return {"imdb_score": {"rating": rating, "votes": votes}}


def std(vd, category="movie"):
    return tr.standing(vd, category, today=TODAY)


# ── the words for a score, always tied to its source ───────────────────────
check.table("a score's word comes from its own source's public distribution", [
    ("film, bottom tenth", film(genres=[], **imdb(4.7)), "movie", "bad"),
    ("film, bottom quarter", film(genres=[], **imdb(5.6)), "movie", "weak"),
    ("film, at the median", film(genres=[], **imdb(6.4)), "movie", "middling"),
    ("film, above it", film(genres=[], **imdb(6.5)), "movie", "good"),
    ("film, top tenth", film(genres=[], **imdb(7.5)), "movie", "strong"),
    ("film, top twentieth", film(genres=[], **imdb(7.8)), "movie", "outstanding"),
    ("the same score is middling for a series", {"media_type": "show", "year": 2001, **imdb(7.3)}, "show", "middling"),
    ("an anime series on the anime sites",
     {"media_type": "anime", "year": 2001, "anime_score": 8.2, "anime_format": "TV"}, "anime", "outstanding"),
    ("an anime film has its own limits",
     {"media_type": "anime", "year": 2001, "anime_score": 8.0, "anime_format": "MOVIE"}, "anime", "outstanding"),
], lambda vd, cat: std(vd, cat).scores[0].word)

check("too few IMDb votes are no score, and no minus",
      std(film(**imdb(3.0, 999))).scores == () and not std(film(**imdb(3.0, 999))).bad)
check("TMDB's rating is never read", std(film(rating=2.0, vote_count=90000)).scores == ())
check("critics count for films only",
      [s.source for s in std(film(metacritic="70", rt_score="80%")).scores]
      == ["Metacritic", "Rotten Tomatoes"]
      and std({"media_type": "show", "year": 2001, "metacritic": "20", "rt_score": "10%"}, "show").scores == ())
check("odd values are no score", std(film(metacritic="N/A", rt_score="", imdb_score={"rating": None, "votes": 5})).scores == ())
check("an anime of unknown format has no anime band",
      std({"media_type": "anime", "anime_score": 2.0, "anime_format": "UNKNOWN"}, "anime").scores == ())

check.table("a film is measured against its genres", [
    ("5.5 is above the horror median", ["Horror"], True),
    ("and below the drama median", ["Drama"], False),
    ("two genres: their average counts", ["Horror", "Drama"], False),
    ("TMDB's name for science fiction is IMDb's", ["Science Fiction"], False),
], lambda g: std(film(genres=g, **imdb(5.5))).scores[0].above)
check("IMDb's own genres come first", std(film(genres=["Drama"], imdb_genres=["Horror"], **imdb(5.5))).scores[0].above)
check("bad takes the mildest genre", not std(film(genres=["Horror", "Drama"], **imdb(4.5))).bad
      and std(film(genres=["Horror", "Drama"], **imdb(3.6))).bad)
check("and must be bad among all films too: a documentary at 6.0 is not",
      not std(film(genres=["Documentary"], **imdb(6.0))).bad)

# ── outstanding, bad ───────────────────────────────────────────────────────
check.table("outstanding takes two independent sources", [
    ("audience and critics", film(genres=[], metacritic="90", **imdb(8.0)), True),
    ("audience alone", film(genres=[], **imdb(8.9)), False),
    ("both critics' sites are one source", film(genres=[], metacritic="90", rt_score="99%"), False),
    ("another score below its median", film(genres=[], metacritic="90", rt_score="60%", **imdb(8.0)), False),
    ("not in the year it came out", film(genres=[], year=2026, metacritic="90", **imdb(8.0)), False),
    ("nor without a year", film(genres=[], year=None, metacritic="90", **imdb(8.0)), False),
], lambda vd: std(vd).outstanding)
check("IMDb and the anime sites are two sources",
      std({"media_type": "anime", "year": 2001, "anime_score": 8.5, "anime_format": "TV", **imdb(8.8)}, "anime").outstanding)
check.table("bad takes one bottom tenth and nothing above its median", [
    ("critics pan it, the audience is average", film(genres=[], metacritic="20", **imdb(6.0)), True),
    ("the audience likes it", film(genres=[], metacritic="20", **imdb(7.0)), False),
    ("only weak", film(genres=[], **imdb(5.2)), False),
    ("in its first year", film(genres=[], year=2026, **imdb(3.0)), False),
], lambda vd: std(vd).bad)

# ── prizes ─────────────────────────────────────────────────────────────────
TOP = ["Academy Award for Best Picture", "Academy Award for Best International Feature Film",
       "Academy Award for Best Animated Feature", "Academy Award for Best Documentary Feature Film",
       "Palme d'Or", "Golden Bear", "Golden Lion", "BAFTA Award for Best Film", "César Award for Best Film",
       "Goya Award for Best Film", "European Film Award for Best Film", "Annecy Cristal for a Feature Film"]
LESSER = ["Academy Award for Best Film Editing", "Golden Globe Award for Best Animated Feature Film",
          "Goya Award for Best Actress", "Goya Award for Best European Film", "Cannes Film Festival Grand Prix",
          "BAFTA Award for Best Animated Film", "National Board of Review Award for Best Film",
          "César Award for Best Film from the European Union", "Academy Award for Best Animated Short Film",
          "Honorary Golden Bear", "Japan Media Arts Festival Animation Division Excellence Award",
          "European Film Award for Best Documentary"]
check.table("the highest prize of its kind", [(a, a, True) for a in TOP] + [(a, a, False) for a in LESSER],
            lambda a: bool(std(film(wikidata={"awards": [a]})).prize))
check.table("for a series", [
    ("the drama Emmy", "Emmy Award for Outstanding Drama Series", True),
    ("an International Emmy", "International Emmy Award for best drama series", True),
    ("the Grimme-Preis", "Grimme-Preis", True),
    ("a drama Emmy of the evening awards", "Evening Emmy Award for Outstanding Drama Series", True),
    ("one of the daytime awards", "Daytime Emmy Award for Outstanding Drama Series", False),
    ("a casting Emmy", "Emmy Award for Outstanding Casting for a Drama Series", False),
    ("the directing Emmy", "Emmy Award for Outstanding Directing for a Drama Series", False),
    ("a Daytime Emmy", "Daytime Emmy Award for Outstanding Drama Series", False),
    ("the best drama of the actors' guild", "Screen Actors Guild Award for Outstanding Performance", False),
], lambda a: bool(std({"media_type": "show", "wikidata": {"awards": [a]}}, "show").prize))
check.table("for an artist", [
    ("the Rock Hall", "Rock and Roll Hall of Fame", True),
    ("album of the year", "Grammy Award for Album of the Year", True),
    ("a Grammy without its category", "Grammy Awards", False),
    ("a genre Grammy", "Grammy Award for Best Rap Album", False),
    ("a fan vote", "American Music Award for Artist of the Year", False),
], lambda a: bool(std({"media_type": "music", "wd_music": {"prizes": [a]}}, "music").prize))
check("a prize in prose is no highest prize: it may be another work's",
      not std(film(significance="The director won the Palme d'Or for an earlier film.")).prize)
check("a place on the National Film Registry is the film's own, also in prose",
      std(film(significance="Selected for preservation in the US National Film Registry.")).prize
      == "National Film Registry")
check("prizes count at once, also for a new film",
      bool(std(film(year=2027, wikidata={"awards": ["Golden Lion"]})).prize))

# ── the label ──────────────────────────────────────────────────────────────
LOW = std(film(genres=[], **imdb(5.9)))
HIGH = std(film(genres=[], **imdb(7.0)))
BAD = std(film(genres=[], **imdb(4.0)))
NONE = std(film())
PRIZE = std(film(genres=[], wikidata={"awards": ["Golden Bear"]}, **imdb(5.9)))
GREAT = std(film(genres=[], metacritic="92", **imdb(8.4)))


def lab(verdict, standing, **flags):
    d = tr.label(verdict, {"standing": standing, **flags})
    return d.label, d.guard


check.table("one table decides", [
    ("the judge cuts, no score above its median", ("CUT", LOW), {}, ("DELETE", "")),
    ("the judge cuts, a score speaks for it", ("CUT", HIGH), {}, ("OWNER CALL", "score_above")),
    ("the judge cuts, no usable score", ("CUT", NONE), {}, ("OWNER CALL", "no_scores")),
    ("nothing known at all is no reason either", ("CUT", None), {}, ("OWNER CALL", "no_scores")),
    ("merely fine stays the owner's call", ("STAGNANT", LOW), {}, ("OWNER CALL", "")),
    ("really bad deletes, also when merely fine", ("STAGNANT", BAD), {}, ("DELETE", "bad_scores")),
    ("the highest prize keeps", ("CUT", PRIZE), {}, ("KEEP", "top_prize")),
    ("outstanding keeps", ("STAGNANT", GREAT), {}, ("KEEP", "outstanding")),
    ("another member really watched it", ("CUT", BAD), {"household_claim": "Member A"}, ("KEEP", "household_floor")),
    ("the household comes first", ("CUT", PRIZE), {"household_claim": "Member A"}, ("KEEP", "household_floor")),
    ("a lesser big prize stops a DELETE", ("CUT", LOW), {"major_honours": ["Oscar"]}, ("OWNER CALL", "stature_floor")),
    ("so does the owner's own finished viewing", ("CUT", BAD), {"owner_for": "watched"}, ("OWNER CALL", "owner_finished")),
    ("an artist the owner rated down is not kept by a prize", ("CUT", PRIZE), {"owner_low": True},
     ("OWNER CALL", "owner_rating")),
    ("...but by the household", ("CUT", PRIZE), {"owner_low": True, "household_claim": "Member A"},
     ("KEEP", "household_floor")),
], lambda args, flags: lab(*args, **flags))
check("the label names the score that speaks for the title",
      "IMDb 7" in tr.label("CUT", {"standing": HIGH}).detail, tr.label("CUT", {"standing": HIGH}))

# ── the lines Reconsider tells ─────────────────────────────────────────────
keep, against = tr.lines({"standing": std(film(genres=[], metacritic="20", **imdb(7.0)))})
check("each score stands on its side, with its word and its yardstick",
      len(keep) == len(against) == 1 and keep[0].startswith("IMDb 7/10") and "good" in keep[0]
      and "films" in keep[0] and against[0].startswith("Metacritic 20/100") and "bad" in against[0], (keep, against))
keep, against = tr.lines({"standing": PRIZE, "household_claim": "Member A", "major_honours": ["Oscar"]})
check("prizes and the household stand for keeping",
      any("Golden Bear" in k for k in keep) and any("Member A" in k for k in keep), keep)

# ── whether the owner finished it ──────────────────────────────────────────
check.table("the owner really finished it", [
    ("a finished film", {"completed": True, "episodes": 0}, "movie", None, True),
    ("an unfinished one", {"completed": False, "episodes": 0}, "movie", None, False),
    ("one finished episode is no finished series", {"completed": True, "episodes": 1}, "show", 10, False),
    ("nearly all episodes", {"completed": True, "episodes": 9}, "show", 10, True),
    ("a series of unknown length", {"completed": True, "episodes": 9}, "show", None, False),
    ("nothing watched", None, "movie", None, False),
], tr.owner_finished)

check("the limits carry their date", tr.LIMITS_AS_OF.count("-") >= 1)
# ── what the evidence hands over ────────────────────────────────────────────
def handed(category, watch, vd):
    flags = {"owner_for": ""}
    tr.add_flags(flags, {"year": 2010, **vd}, category, watch)
    return flags["standing"] == tr.standing({"year": 2010, **vd}, category), flags["owner_for"]


check.table("the evidence flags", [
    ("a finished film", "movie", {"completed": True}, {}, (True, "watched it to the end")),
    ("an unfinished film", "movie", {"completed": False}, {}, (True, "")),
    ("a whole series", "show", {"episodes": 10}, {"episodes_total": 10}, (True, "watched it to the end")),
    ("one episode of it", "show", {"episodes": 1, "completed": True}, {"episodes_total": 10}, (True, "")),
    ("an artist whose song played to its end", "music", {"completed": True}, {}, (True, "")),
    ("nothing watched", "movie", None, {}, (True, "")),
], handed)
check("no verified data at all leaves an empty standing", tr.standing(None, "movie") == tr.Standing())
check("only kind words speak for a title", (tr.liked({"sentiment": "Positive"}), tr.liked({"sentiment": "negative"}),
                                            tr.liked({})) == ("said they liked it", "", ""))

# ── the lesser big prizes, by name ─────────────────────────────────────────
check.table("one prize, one name, and a nomination is called one", [
    ("both names of one prize", "won Academy Award for Best Sound | Won 1 Oscar. 3 wins", ["Academy Award"]),
    ("a nomination", "Awards: Nominated for 2 Oscars. 3 wins", ["Academy Award nomination"]),
    ("a win beside a nomination", "Won 1 Oscar | Nominated for 2 Oscars", ["Academy Award"]),
    ("another prize", "Won 1 BAFTA Award. 3 wins", ["Bafta"]),
    ("none", "no Oscar nominations", []),
], big_prizes)

check.done()
