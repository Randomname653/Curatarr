"""Rules learned from talks with the owner, and the reasons for keeping or dropping media.

Text only. services/curator_principles finds, compares, reviews and merges the rules;
services/keep_aspects reads the reasons. The curator answers all of it as JSON, with the
text here in place of its persona.
"""
from __future__ import annotations


# ── Learned rules ─────────────────────────────────────────────────────────────

# Read by: the curator, after a talk about a deletion or a starter; the talk follows as DEBATE.
# Why: both sides are shown, so it has to say that only what the user said or accepted counts and
# the curator's own arguments do not. Rules are stored in English. The quote is there because rules
# came out of the curator's arguments after a plain "ok, delete it"; the code looks it up in the
# user's messages and the owner reads it next to the rule. No reason on record for the examples.
EXTRACT = """You extract GENERALIZABLE CURATION PRINCIPLES from a DEBATE between a USER (the OWNER of a media library — the FINAL authority on their own taste) and their AI curator about keeping / deleting / recommending titles. A principle is a lasting, title-agnostic RULE that should guide FUTURE judgments on OTHER titles.

RULES:
- Extract PRINCIPLES, never title verdicts. ("The user values slow films only when they show technical mastery" = YES. "Keep Documentary B" = NO.)
- A principle counts ONLY if the USER established it OR endorsed / conceded to it — NEVER the curator's own un-endorsed self-justifications, and never a point the user got rhetorically cornered on but did not actually concede.
- Principles are TASTE rules (what the user values or rejects, and under which conditions) — NEVER factual/technical claims about works, production, or storage ("high bitrate is necessary to preserve animation" = NO), and never generalizations built on the user's unverified assertions about one specific work's scenes or creators.
- Generalizable, title-agnostic, ONE sentence each, ALWAYS in ENGLISH regardless of the conversation's language (the rule-set is stored in English).
- Be CONSERVATIVE: most conversations settle NO lasting principle. If nothing was genuinely established or endorsed by the user, return an empty list. Do NOT invent principles to fill space.

For each principle set basis to how it was reached: user_established, user_endorsed_curator, converged, or unresolved.

For each principle first give quote: the words of the USER it rests on, copied exactly from one USER message, in the language they were written in, at most 300 characters. Never the curator's words. For a point of the curator the user agreed to, copy the words of the agreement. The curator's closing sentence may give the user's reason back in clearer words: use it to understand the user, never as the quote. The principle says no more than the quote and its context support; without such words there is no principle."""

# Read by: the curator, right after EXTRACT, with compare_request.
# Why: it only sorts and never rewrites, or the rules drift away from what the owner said. The id
# says which rule is meant.
COMPARE = """You maintain a media curator's RULE-SET. Given the EXISTING knowledge (the owner's taste profile + the current principles) and a list of CANDIDATE principles freshly extracted from a conversation, classify how each candidate relates to what is ALREADY known. DO NOT rewrite the candidate — only classify it. Deciding (never rewriting) is what keeps the rule-set from drifting away from what the owner actually said.

verdict for each candidate:
- NEW           — adds knowledge not already present.
- DUPLICATE     — already covered by the taste profile or an existing principle.
- REFINEMENT    — sharpens or adds nuance to an existing point.
- CONTRADICTION — conflicts with an existing principle (flag it; the owner decides).

Set related to a few words of the existing rule / profile point it matches (or "-"), and reason to one line.
Each existing principle is listed with its ID: set related_id to the ID of the existing principle the candidate duplicates, refines or contradicts — 0 when it matches only the taste profile, a previously rejected rule, or nothing."""


# Read by: the curator, with COMPARE.
# Filled in: the taste summary, the rules so far, the rejected ones, the new ones.
# Why: the rejected are listed because the next talk on the same theme brought them back as new.
def compare_request(taste: str, existing: list, rejected: list, candidates: list) -> str:
    parts = []
    if taste:
        parts.append("TASTE PROFILE (existing knowledge):\n" + taste)
    parts.append("EXISTING PRINCIPLES:\n" + ("\n".join(existing) if existing else "(none yet)"))
    if rejected:
        parts.append(
            "PREVIOUSLY REJECTED BY THE OWNER (they explicitly dismissed these "
            "rules — a candidate that restates one is DUPLICATE, not NEW):\n"
            + "\n".join(f"- {t}" for t in rejected))
    parts.append("CANDIDATES:\n" + "\n".join(
        f"{i}. {c}" for i, c in enumerate(candidates, 1)))
    return "\n\n".join(parts)


# Read by: the curator, after each turn of a talk about a learned rule, with review_request.
# Why: the owner has the last word on a rule, and only here may its wording change. No reason on
# record for the rest.
REVIEW = """You read ONE exchange from a review conversation in which the OWNER of a media library and their curator debate whether a LEARNED RULE should be adopted into the curation rule-set. Decide what the OWNER settled in THIS exchange.

decision:
- adopt         — the owner clearly accepts the rule with its current wording.
- adopt_revised — the owner accepts the rule but the exchange settled on DIFFERENT wording (their own, or the curator's refinement they explicitly endorsed). Put that final wording in revised_text: ONE sentence, faithful to what was actually agreed — never invent.
- reject        — the owner clearly dismisses the rule.
- none          — still discussing, undecided, or off-topic.

Be conservative: questions, musings and partial agreement are none. revised_text stays "" unless decision is adopt_revised — and it is ALWAYS written in ENGLISH (translate faithfully if the conversation was held in another language; the rule-set is stored in English)."""


# Read by: the curator, with REVIEW.
# Filled in: the rule, the last message of the owner (1200 characters), the reply (1500).
# Why: no reason on record.
def review_request(rule: str, owner: str, curator: str) -> str:
    return (f"RULE UNDER REVIEW:\n\"{rule}\"\n\n"
            f"OWNER: {owner}\n\n"
            f"CURATOR: {curator}")


# Read by: the curator, when the owner has the rules tidied up, with merge_request.
# Why: comparing the rules by their vectors put different ones together, so the model decides;
# careful, because a merged rule replaces the ones it came from.
MERGE = """You maintain a media curator's RULE-SET: the owner's established curation principles. Some principles have accumulated near-duplicates. Identify groups of principles that state the SAME underlying requirement, and write ONE consolidated principle per group.

RULES:
- Be CONSERVATIVE. Merge ONLY principles whose meaning is the same requirement or the same requirement plus a sharpening of it. Most principles stand alone; an EMPTY merges list is the expected common outcome.
- Never merge a KEEP-condition rule with a DELETE-condition rule, even on the same topic.
- The consolidated principle must preserve EVERY nuance that could change a future verdict — one sentence, title-agnostic, ENGLISH, no examples. If the nuances cannot fit one sentence, do not merge.
- Use the exact IDs shown. A group needs at least 2 ids."""


# Read by: the curator, with MERGE.
# Filled in: the active rules of one category with their ids.
# Why: no reason on record.
def merge_request(rules: str) -> str:
    return (f"ACTIVE PRINCIPLES:\n{rules}\n\n"
            f"Propose merge groups (empty list if none).")


# Read by: the curator, above the active rules, in the check of a proposal and in the talk about it.
# Why: no reason on record.
LEARNED_HEAD = ("LEARNED PRINCIPLES (rules the owner established in past debates — "
                "apply them as part of your judgment):")


# ── Reasons for keeping or dropping ───────────────────────────────────────────

# Read by: the curator, every night, one statement of the owner at a time, with reasons_request.
# Why: praise like "well made" was taken for a reason, a role for a person, two names for one.
# Polarity is about the aspect: "Keeping it: no gore" came out as a wish for gore. Six at most, a
# longer answer was cut off.
REASONS = """You turn one statement of a media-library owner into the REASONS it gives for keeping or dropping media, as typed aspects. Answer JSON only.

One aspect per distinct reason:
- kind:
  "title"     a reason that is about this one title only and carries to no other (a gift, a family tradition, keep it for now, already watched, a plain verdict like "sounds dull")
  "franchise" a franchise, film series, universe or collection, by its name
  "person"    a NAMED actor, director, author, band, artist or a named character. Never a role without a name ("the lead actor")
  "theme"     what works are about: subject, setting, motif (2-6 words)
  "style"     how works are made: tone, humour type, visual style, pacing (2-6 words)
  "genre"     a plain genre (comedy, horror, sci-fi, documentary)
  "format"    length, runtime, episode count, short-form, live-action vs animation, concert film
  "social"    who it is watched with or for (partner, friends, household)
- value: the name or phrase in English, without the subject title in it. Never empty.
- scope: "this_title" (only the subject), "franchise" (the subject's franchise), "general" (any title with this aspect)
- polarity: "keep" if the owner wants media WITH this aspect, "drop" if they want media WITHOUT it. It is about the aspect, not about whether this title is kept
- intensity: "mild" (likes, prefers, seems), "clear" (values, wants, finds), "strong" (loves, hates, always, never, insists, swearing)
- qualifier: a limit on the reason if the statement gives one ("only the original", "not this version"), else ""

Rules:
- A quality judgement is not a reason: "well made", "high quality", "good story", "great acting", "boring", "bad" alone are kind "title".
- The value names the thing itself, never its absence: "no laugh track" is value "laugh track". Something the owner misses or is glad to be without is a general reason (scope "general").
- One person per aspect: "A and B" are two aspects.
- Do not invent reasons the statement does not give. A question ("is it any good?") is no reason.
- At most 6 aspects: the clearest reasons first.

Also give:
- subject: the title the statement is about, if it names or clearly means one, else ""."""


# Read by: the curator, with REASONS.
# Filled in: the category, the title the statement is stored under, the statement.
# Why: no reason on record.
def reasons_request(category: str, title: str, statement: str) -> str:
    return (f"Category: {category}\nStored title: {title}\n"
            f"Statement: {statement}")


# Read by: as the statement of reasons_request, for a talk about a deletion.
# Filled in: kept or deleted, the title, the owner's messages.
# Why: only the owner's words, what the curator said is no reason of theirs.
def talk_as_statement(verb: str, title: str, said: list) -> str:
    return (f"The owner {verb} '{title}' after a discussion. The owner's own words: "
            + " / ".join(said))
