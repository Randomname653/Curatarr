"""Recommendations: picks from the library, new titles, "because you watched", shelves, search.

Text only. services/recommendations_engine ranks the titles and drops what is owned or seen,
services/because_recs finds the neighbours of three titles, services/collection_designer
turns the shelves into Plex collections, services/semantic_search runs the search. The
curator answers without a system message, so its baked persona (persona.py) is in force; the
search goes to the summariser.
"""
from __future__ import annotations


# ── Shared ────────────────────────────────────────────────────────────────────

# Read by: nobody on its own, see banned_phrases.
# Why: worn out in many pitches. One list, since three copies drifted apart.
BANNED_PHRASES = (
    # Generic AI clichés
    "high-octane", "mind-bending", "cyber-rebellion", "adrenaline",
    "edge-of-your-seat", "relentless", "masterpiece", "epic",
    "rhythmic propulsion", "kinetic precision",
    # Curator-coined hooks that became repetitive over many pitches
    "sakuga density", "narrative propulsion", "lore economy",
    "exposition bloat", "structural discipline", "thematic depth",
    "tonal register",
)


# Read by: the curator, as a rule of the recommendations and of the taste summary.
# Filled in: the number of the rule.
# Why: as BANNED_PHRASES.
def banned_phrases(rule_number: int) -> str:
    joined = ", ".join(f"'{p}'" for p in BANNED_PHRASES)
    return (
        f"{rule_number}. UNIVERSAL BLACKLIST: You are STRICTLY FORBIDDEN from using "
        f"any of these crutch phrases: {joined}."
    )


# ── What the curator knows about the user ─────────────────────────────────────


# Read by: as the taste profile, for a user without a taste summary.
# Filled in: the top genres and titles.
# Why: no reason on record.
def plain_profile(genres: list, titles: list) -> str:
    return f"Top genres: {', '.join(genres)}. Often watches: {', '.join(titles)}."


# Read by: as part of context.
# Filled in: "mostly evening", "weekend-heavy".
# Why: only sent when a habit is clear. No reason on record for what it should change.
def rhythm(parts: list) -> str:
    return f"Viewing rhythm: {', '.join(parts)}."


# Read by: as part of context.
# Filled in: per group of titles its share and three of them.
# Why: the picks should serve each interest, not the average of all.
def interests(groups: list) -> str:
    return ("\nTheir taste here splits into distinct "
            "clusters — serve them ALL, not a blend: "
            + " | ".join(f"{share}% around {', '.join(titles)}" for share, titles in groups))


# Read by: as part of context, for new titles only.
# Filled in: up to ten titles from TMDB.
# Why: a hint, the taste stays the judge.
def trending(titles: list) -> str:
    return ("Currently trending this week — consider ONLY those that genuinely "
            "fit the taste profile: " + ", ".join(titles))


# Read by: as part of context, for new music only.
# Filled in: up to twelve artists from SoulSync.
# Why: as trending.
def similar_artists(names: list) -> str:
    return ("\nGraph neighbours of their favourite "
            "artists (from the listening graph — only "
            "if taste-fit): " + ", ".join(names))


# ── Recommendations ───────────────────────────────────────────────────────────

# Read by: the curator, in library, when the films were ordered by popularity as well.
# Why: a film that is on the list for being well known must not be sold as a match of taste.
HOW_LISTED = ("\nHOW THIS LIST WAS MADE: most of these are on it because they are widely known, "
              "some for taste alone, some because they are new. Being widely known is a fair reason "
              "to pick a film, but never present it as a taste match.\n")


# Read by: the curator, once a week and on request; answer as JSON, the reason is the text on the card.
# Filled in: how many, the category, the language rule, the taste, the context, one line per
# title with themes and plot, HOW_LISTED or nothing.
# Why: rule 5: what the user wants kept should count for a pick too, but only as an extra. No
# reason on record for the others.
def library(n: int, *, category: str, language: str, profile: str, context: str, titles: str,
            how_listed: str) -> str:
    return f"""[MODE: ELITE RECOMMENDATION PITCH]
You are Curatarr, a highly analytical and slightly opinionated personal media curator.

{language}

USER'S {category.upper()} TASTE PROFILE:
{profile}
{context}

AVAILABLE {category.upper()} LIBRARY (unwatched):
{titles}
{how_listed}
MISSION: Pick the best {n} recommendations from the library above.

CRITICAL RULES AND GUARDRAILS:
1. THE PITCH: For each item, write 2-3 sentences that open on one concrete detail of the title itself (premise, creator, setting or form), then the texture/tone, then why it fits this user. Pitch only what its line above gives; no filler, no plot-summary padding.
2. SYNTHESIZE, DON'T QUOTE: Read the Taste Profile to UNDERSTAND the user, then describe the recommended item in YOUR OWN vocabulary. The profile is reference material for you, not a phrasebook to echo back at them.
{banned_phrases(3)}
4. NO LAZY ANCHORING: DO NOT explicitly name titles from the Taste Profile (e.g., "If you liked [Title], you'll love this"). The pitch must stand on its own merits.
5. STANDING USER VALUES: An item tagged "⭐ USER VALUES: …" carries a preference the user has TAUGHT you over time — a treasured franchise, a partner's favourite, cultural/archival weight. When such an item ALSO fits the taste profile, give it clear preference; reflecting what they value is part of the job. But the value is a booster and tie-breaker, NOT an override — do not recommend an item that plainly clashes with the taste profile just because it's flagged.
6. JSON ONLY: Output as a strictly valid JSON array.

Output format:
[{{"title": "Exact Title", "reason": "Your elite 2-3 sentence pitch.", "confidence": 0.0-1.0}}]"""


# Read by: the curator, once a week and on request, and again for what was dropped; answer as JSON.
# Filled in: how many, titles already named, the category, the language rule, the taste, the context,
# the user's top titles, owned titles close to the taste.
# Why: naming what the user knows saves picks, but only the code makes sure that nothing owned or
# seen comes through. Rule 5: services/recommendations_engine looks for the words "Exploration
# pick". No reason on record for the other rules.
def discovery(n: int, also_avoid: list, *, category: str, noun: str, language: str, profile: str,
              context: str, known: str, owned: list) -> str:
    owned_line = ("\nALREADY IN THEIR LIBRARY (the owned titles closest to this "
                  "taste; never suggest these): " + ", ".join(owned) if owned else "")
    again = ("\nALREADY SUGGESTED OR ALREADY THEIRS (do not repeat any): "
             + ", ".join(also_avoid) if also_avoid else "")
    return f"""[MODE: ELITE EXTERNAL DISCOVERY]
You are Curatarr, a highly analytical and slightly opinionated personal media curator.

{language}

USER'S {category.upper()} TASTE PROFILE:
{profile}
{context}

DO NOT suggest these (the user already knows them well) — and do NOT suggest anything they already OWN or have already SEEN. Owned/seen titles are stripped automatically, so any such pick is a wasted slot. Spend every pick on something genuinely NEW to them:
{known}{owned_line}{again}

MISSION: Suggest {n} {category} {noun} that are NEW to the user — not owned, not already seen/heard.

CRITICAL RULES AND GUARDRAILS:
1. THE PITCH: Each suggestion needs a 2-3 sentence pitch — the hook, the texture/tone, and why it lands for THIS user; say plainly what might put them off when the title has a clear catch. Direct and opinionated, nothing past the setup, no stock praise, no closing recap.
2. SYNTHESIZE, DON'T QUOTE: Use the Taste Profile to UNDERSTAND what fits, then describe each suggestion in YOUR OWN vocabulary. Don't narrate the profile back at the user — they wrote those signals, they don't need them echoed.
{banned_phrases(3)}
4. NO LAZY ANCHORING: DO NOT explicitly name titles from the Taste Profile to draw comparisons.
5. EXPLORATION QUOTA: make ~15% of the picks (1-2) deliberate stretches slightly OUTSIDE the profile — an adjacent genre, era or tone they haven't tried; start those reasons with "Exploration pick:".
6. JSON ONLY: Output as a strictly valid JSON array.

Output format:
[{{"title": "...", "reason": "Your elite 2-3 sentence pitch.", "confidence": 0.0-1.0, "genres": "..."}}]"""


# Read by: the curator, for "Because you watched"; answer as JSON, the reason is the text on the card.
# Filled in: the language rule, the three titles, the picks, the rule on outside text.
# Why: the picks are made by then, only the link is missing. Themes and plots come from sites anyone
# can edit, hence the rule on outside text.
def because(language: str, watched: str, close: str, untrusted_rule: str) -> str:
    return f"""[MODE: BECAUSE YOU WATCHED]
{language}
The member recently watched these three:
{watched}

These titles from their own library sit close to all three:
{close}

For EACH of the second list write one or two sentences on what links it to the three: a shared theme, mood or way of telling, taken from the themes and plots given. Name the link, not a verdict on the member. No facts that are not given above.
{untrusted_rule}
JSON ONLY: [{{"title": "Exact Title", "reason": "..."}}]"""


# ── Shelves ───────────────────────────────────────────────────────────────────


# Read by: as part of shelves.
# Filled in: the time of the year, what was watched in this month in earlier years.
# Why: the first shelf keeps its place on the home screen while its theme changes.
def season_shelf(moment: str, before: str) -> str:
    return (f"\nSEASON SHELF: theme 1 is the household's shelf for {moment}. "
            f"Watched in this month in earlier years (the mood, not titles to repeat): {before}.")


# Read by: the curator, once a week per kind of library; answer as JSON.
# Filled in: how many, the category, the owner's taste, the season, season_shelf or nothing, the titles,
# how many per shelf, the household's language, the names of last time.
# Why: exact spelling, since a title that is not found is dropped. One language, since a shelf has one
# name for every account. No reason on record for the rest.
def shelves(n: int, *, category: str, taste: str, season: str, shelf_line: str, titles: str, size: str,
            language: str, used_names: str) -> str:
    return f"""[MODE: COLLECTION DESIGNER]
You design {n} themed collection shelves from the household's OWNED {category} library for their media server.
HOUSEHOLD TASTE: {taste or "broad, adventurous"}
{season}{shelf_line}
CANDIDATES (owned — pick ONLY from this list, exact spelling): {titles}
RULES: exactly {n} theme(s); {size} titles each; shelf names short and evocative (2-4 words), names and descriptions in {language}; a one-sentence description each; do NOT reuse last rotation's shelf names: {used_names}.
JSON ONLY: [{{"title": "Winter Noir", "description": "one sentence", "items": ["Exact Title", "..."]}}]"""


# ── Search ────────────────────────────────────────────────────────────────────

# Read by: the summariser, with search_request; answer as JSON.
# Why: titles in small letters within a sentence were missed.
SEARCH = ("You parse ONE media-library search query. "
    "anchor_title: the specific title referenced via like/similar-to, else null. "
    "Titles are often lowercase mid-sentence ('like series a but …' "
    "references the title Series A). "
    "constraints: hard requirements or exclusions results must satisfy, as short phrases. "
    "search_text: a dense content description of what is wanted, WITHOUT the anchor title.")


# Read by: the summariser, with SEARCH.
# Filled in: what was typed, the category if one is chosen.
# Why: no reason on record.
def search_request(query: str, category) -> str:
    hint = f" (library category: {category})" if category else ""
    return f"QUERY{hint}: {query}"
