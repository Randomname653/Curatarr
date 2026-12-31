"""What the app keeps of a talk, how it asks about a habit, and the taste summary.

Text only. services/memory_extraction and services/episodic_memory write and compare
memories, services/verification_session asks the check questions, services/taste_context
has the summary written. The summary and the memory lines go to the curator,
the rest to the summariser.
"""
from __future__ import annotations


# ── Memories out of a talk ────────────────────────────────────────────────────


# Read by: the summariser, first lines of extract, for an answer to a bell message.
# Filled in: the first 300 characters of that message.
# Why: a short answer means nothing without what it answers; "extract nothing" keeps the
# curator's own words out of the memory.
def opening_subject(opening: str) -> str:
    return ("CONVERSATION SUBJECT (the assistant's opening that the "
            "user is replying to — context ONLY, extract nothing "
            f"from it): {opening}\n\n")


# Read by: as opening_subject, for a chat begun with a starter.
# Filled in: the title, its type, the first 300 characters of the starter.
# Why: without the title, "I liked it" became a memory about nothing.
def starter_subject(title: str, kind: str, opening: str) -> str:
    return (f"CONVERSATION SUBJECT: '{title}' "
            f"({kind}). The "
            "assistant's opening, context ONLY, extract "
            f"nothing from it: {opening}\n\n")


# Read by: as opening_subject, for a talk about a deletion.
# Filled in: the title, its type, whether the user deleted it afterwards.
# Why: a title talked about and then deleted was remembered as one to keep.
def deletion_subject(title: str, kind: str, deleted: bool) -> str:
    return (f"CONVERSATION SUBJECT: the deletion of "
            f"'{title}' ({kind})."
            + (" The user deleted it after these messages: that is the "
               "final position.\n\n" if deleted else "\n\n"))


# Read by: the summariser, some minutes after a talk went quiet; answer as JSON, at most two are kept.
# Filled in: one of the three subjects above or nothing, the user's messages with numbers.
# Why: the assistant's replies stay out, since it makes facts up. The final position counts,
# or a defence given up later stays as a wish. Rule 11: a memory that says "the series" and names
# none helps nobody; services/memory_extraction checks that too. No reason on record for the
# other rules.
def extract(subject: str, messages: str) -> str:
    return f"""[MODE: LONG-TERM MEMORY EXTRACTION]
{subject}Below is the sequence of the USER's messages from one conversation, oldest first.
The assistant's replies are intentionally NOT shown — the assistant sometimes
hallucinates facts (wrong director, wrong year, invented plots) and we don't
want those polluting long-term memory.

IMPORTANT — the user may DEVELOP or REVISE their position across the
conversation: they might start by defending a title, then realise they only
ever watched clips of it, then agree it should go. Extract the user's FINAL,
SETTLED preference — the position they land on by the LAST message — NOT the
intermediate stances they moved through on the way there.

Output ONLY a valid JSON list. If there is no timeless memory to extract, output: []

Each item must be exactly: {{"content": "...", "type": "...", "title": "..."}}

CRITICAL RULES FOR EXTRACTION:
1. ATOMIC & CONSOLIDATED: Condense the core preference into a single punchy sentence.
   Do NOT split related thoughts into multiple list items. Combine them.
2. NO TRANSIENT ACTIONS: Never extract current actions, chat requests, or arguments
   with the AI ("you are wrong", "stop saying", etc.).
3. NO PLOT SUMMARIES: Do not explain the plot or premise of titles.
4. USER WORDS ONLY: Only extract what the user explicitly typed. Tolerate typos and
   informal grammar — extract the INTENT, not a verbatim quote.
5. NO 'WHY' = NO MEMORY: If the user names titles without saying *why* they like or
   dislike them, output [].
6. NO FACTUAL CORRECTIONS: A correcting frame ("actually it's from 2019 not 2001",
   "that's wrong, X is actually Y") is a fact-check on something previously
   discussed, NOT a taste signal. Skip it unless the user ALSO explicitly
   expresses a stable like/dislike about the title in the same conversation.
7. THIRD PERSON & ENGLISH: Write 'content' in English ("The user values...").
8. TITLE USAGE: General preference → 'title' EMPTY ("").
9. MAX ITEMS: Never output more than 2 items.
10. WHEN IN DOUBT: prefer [] over a vague memory. Memories are forever; bad
    memories accumulate and pollute future recommendations.
11. NO PRONOUN MEMORIES: If the content uses a vague reference like "the
    series", "the show", "the movie", "the artist", "the album", "the
    track", "this title", "it", "this", then the 'title' field MUST be
    non-empty AND must name the specific title the reference points to.
    If you cannot identify the specific title (e.g. the user only said
    "keep it" without naming the show), output []. A memory like "The
    user wants to keep the series" with title="" is USELESS — it tells
    future recommendations nothing actionable. Better no memory than a
    pronoun-only one.

USER MESSAGES (oldest → newest):
{messages}

JSON:"""


# Read by: the summariser, once per older memory a new one may touch; answer as JSON.
# Filled in: the title both are about (or empty) and the two memories.
# Why: REAFFIRMATION: a repeated preference used to count as a change and weaken the old one.
# The line on moods: "not tonight" is no change of taste. An empty title used to read "the title ''".
def conflict(title: str, old: str, new: str) -> str:
    subject = f"the title '{title}'" if title else "the user's general preferences"
    return f"""[MODE: MEMORY CONFLICT RESOLUTION]
Analyze how the NEW memory relates to the OLD memory regarding {subject}.

OLD MEMORY: "{old}"
NEW MEMORY: "{new}"

Evaluate the relationship:
- "CONTRADICTION": They are exact opposites (e.g., hating vs. loving). One must be false.
- "REAFFIRMATION": The NEW repeats, restates, or strengthens the SAME point or sentiment as the OLD — the user is reinforcing a standing preference, not changing it.
- "NUANCE": A DIFFERENT but compatible aspect, or a genuine partial shift in opinion that doesn't completely invalidate the old one.
- "UNRELATED": They talk about completely different things — OR either memory is situational or momentary (tonight, right now, this week, "in the mood for"). A passing mood never contradicts a standing taste.

Output ONLY a JSON block:
{{"status": "CONTRADICTION" | "REAFFIRMATION" | "NUANCE" | "UNRELATED", "reason": "brief explanation"}}"""


# ── Memories in other prompts ─────────────────────────────────────────────────

# Read by: the curator, first line of the memories in the chat and in the taste summary.
# Why: no reason on record.
MEMORIES_HEAD = "[MEMORIES — retrieved from episodic store]"

# Read by: as MEMORIES_HEAD, in front of each memory; one of another type gets a dot.
# Why: no reason on record.
MEMORY_KINDS = {
    "explicit_statement": "📌 Stated preference",
    "feedback":           "👍/👎 Feedback",
    "taste_observation":  "🔍 Observed",
    "preference_shift":   "📈 Trend",
    "viewing_pattern":    "🕐 Pattern",
    "conversation":       "💬 Discussed",
}


# ── The verdict on a recommendation ───────────────────────────────────────────


# Read by: the summariser, after a talk about something the curator recommended; answer as JSON.
# Filled in: the title, its type, the user's last six messages.
# Why: no reason on record.
def recommendation_feedback(title: str, kind: str, messages: str) -> str:
    return f"""[MODE: RECOMMENDATION FEEDBACK ANALYSIS]
The curator recommended '{title}' ({kind}) and the user watched it.
Below are the user's messages from the follow-up conversation.

Task 1: Their overall verdict on THIS title: positive / negative / neutral.
Task 2: The core reason, in ENGLISH, one sentence.
Task 3: Aspects they explicitly liked or disliked (genres, themes, qualities).

Output ONLY valid JSON:
{{"sentiment": "positive" | "negative" | "neutral", "reason": "...", "aspects": ["..."]}}

USER MESSAGES:
{messages}"""


# ── Check questions ───────────────────────────────────────────────────────────

# Read by: the summariser, as PATTERN of check_question.
# Filled in: what the detector counted (str.format).
# Why: they say what the question is for, not how it is worded; the model writes it in the user's
# language.
PATTERN_HINTS = {
    "dropped": (
        "User dropped this {media_type} at {pct}%{so_far}. Ask what killed it — "
        "pacing, characters, vibe, or something else."
    ),
    "high_replay_episode": (
        "User rewatched a specific episode ({ep_ref}) of this series "
        "{plays} times. Ask what about THAT episode specifically keeps "
        "pulling them back."
    ),
    "high_replay_track": (
        "User played this song {plays} times{artist_clause}. Ask what "
        "it's giving them — mood, memory, or just a banger they can't "
        "get enough of."
    ),
    "binge": (
        "User binged {eps} episodes of this {media_type} in a single "
        "day. Ask if it was unputdownable, or just default-fill because "
        "nothing else was going on."
    ),
    "completed_series": (
        "User just finished this {media_type}. Ask whether the ending "
        "landed or fell flat, and whether they'd rewatch."
    ),
    "repeat_movie": (
        "User watched this movie {plays} times. Ask what it gives them "
        "that keeps pulling them back."
    ),
    "conflicted_genre": (
        "User has conflicted signals about {genre} {media_type} — "
        "sometimes loves it, sometimes drops early. Ask what the "
        "deciding factor is for them."
    ),
}


# Read by: the summariser; its answer is the message in the bell.
# Filled in: the language rule, a line of PATTERN_HINTS, the title or genre.
# Why: as PATTERN_HINTS. No reason on record for the tone.
def check_question(language: str, pattern: str, subject: str) -> str:
    return f"""[MODE: VERIFICATION QUESTION]
{language}

You noticed a pattern in the user's watch history. Compose a SHORT (1-2
sentence) question to ask them about it. Speak directly to the user (du/you).
Be direct and a little playful — like a friend who actually pays attention.
Don't start with "Hey" or "Hi". Don't preface with meta-commentary.
Keep proper nouns (titles, artist names) in their original form.

PATTERN: {pattern}
SUBJECT: {subject}

Output ONLY the question text — no quotes, no labels, no explanation."""


# Read by: the summariser, on the reply to a check question; answer as JSON.
# Filled in: the question and the reply.
# Why: point 1: "which show?" or "lol" was stored as taste, and the real answer after it was lost.
# No reason on record for update_type.
def check_answer(question, answer: str) -> str:
    return f"""The user was asked: "{question}"
They responded: "{answer}"

Extract:
[MODE: SENTIMENT EXTRACTION]
1. answers_question: true if the response actually answers the question; false for a clarifying question back ("which show?"), filler ("lol", "ok"), or something off-topic
2. sentiment: positive/negative/neutral/mixed
3. key_insight: one sentence summary of what this tells us about their taste
4. update_type: affinity_boost/aversion_boost/ambivalent/context_dependent

Output as JSON only: {{"answers_question": true, "sentiment": "...", "key_insight": "...", "update_type": "..."}}"""


# ── The taste summary ─────────────────────────────────────────────────────────

# Read by: nobody; the search text that finds memories for the summary.
# Filled in: the category (str.format).
# Why: no reason on record.
TASTE_MEMORIES = "general taste rules exceptions for {kind}"


# Read by: the curator, when a taste profile is computed anew. The summary then goes into the
# chat and other prompts, so its wording comes back there.
# Filled in: the language rule, the category, what was counted, the memories, rule 2 with the banned
# phrases.
# Why: in English for every user, since other prompts read it again; the page shows a translation.
# Those prompts name their own language. Rule 2 is the list the recommendations use, a copy here fell behind it. No reason on
# record for the other rules.
def taste_summary(*, language: str, category: str, volume: str, titles: str, genres: str, moods: str,
                  themes: str, aversions: str, dropped: str, binges: str, memories: str, blacklist: str) -> str:
    return f"""[MODE: USER TASTE PROFILE GENERATION]
{language}

You are Curatarr, an analytical media curator. Write a 4-6 sentence summary (one tight paragraph, no essay) of the user's taste in the '{category}' category.

DATA:
- Volume: {volume}
- Top Watched / Favorite Titles: {titles}
- Top Genres: {genres}
- Top Moods/Themes: {moods} | {themes}
- Abandoned / Dropped Genres: {aversions}
- Dropped Titles (abandoned early): {dropped}
{binges}- User Memories: {memories or "None"}

CRITICAL RULES (YOU MUST OBEY):
1. ABSTRACTION OVER ANCHORING: DO NOT explicitly name the 'Top Watched' titles in your text. Instead, synthesize the *aesthetic, thematic, and structural qualities* those titles share.
{blacklist}
3. LEXICAL DIVERSITY: Use precise, sophisticated cinematic or literary vocabulary.
4. EMBRACE CONTRADICTIONS: If the data shows conflicting patterns (e.g., heavy drama vs. light sitcoms), highlight this contrast playfully without forcing a unifying theory.
5. NEGATIVE SPACE: One sentence on what the user rejects or abandons, from the Abandoned/Dropped data only; when that data says none, leave the sentence out.
6. TONE: Perceptive and precise. Describe what they watch and how, never their character, mood or a decline. Speak directly to the user in the second person.
7. DOMAIN LOCK: This profile covers {category} ONLY — never mention other media domains or rules from them (an anime rule does not belong in a music profile).
"""
