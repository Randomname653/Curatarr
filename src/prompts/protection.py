"""Did the user just say that a title stays? The scan after a chat reply, and the note on a card.

Text only. services/protection_intent decides when it asks, checks the answer against the
user's own words and writes the protection.
"""
from __future__ import annotations


# ── The scan after a chat reply ───────────────────────────────────────────────

# Read by: the curator, as the system message of scan; the summariser gets scan alone.
# Why: takes the place of the baked persona, all rules are in scan.
SCAN_SYSTEM = ("You are a precise intent classifier. Follow the instructions "
               "in the user message exactly and output only the lines they ask for.")


# Read by: as part of scan.
# Filled in: the last six messages of the talk, 280 characters each.
# Why: agreed or overruled is decided a turn or two before the message that is judged.
def recent_turns(turns: list) -> str:
    return (
        "\nRECENT CONVERSATION (oldest → newest — use this to judge\n"
        "consensus vs override; the LAST exchange is the one to classify):\n"
        + "\n".join(turns) + "\n"
    )


# Read by: as part of scan, when the talk is about one title.
# Filled in: that title.
# Why: "keep it" names nothing. Without a title in the talk the message has to name one, or
# "I keep all my files" would protect something.
def title_in_talk(title: str) -> str:
    return (
        f"\nCURRENT DISCUSSION ANCHOR: {title}\n"
        f"(The user and assistant are CURRENTLY discussing this title.\n"
        f"If the user says \"keep it\", \"behalten\", \"this show stays\", or\n"
        f"otherwise expresses protection without naming a title, treat the\n"
        f"anchor as the implicit subject and emit\n"
        f"  ACTION: PROTECT_MEDIA | TITLE: {title} | REASON: ...)\n"
    )


# Read by: the curator if it is loaded, else the summariser; the answer is lines the app reads.
# Filled in: title_in_talk and recent_turns or nothing, the first 400 characters of the message and 300
# of the reply.
# Why: only the user's words count, since "we've already aligned on its value" from the assistant
# protected a title. Agreeing to delete got its own list, as "delete it" was read as a wish to keep.
# A plan to watch it counts as a keep, for the watchlist. Consensus or override and the reason are
# kept for the year in review. No reason on record for the choice of the examples.
def scan(title: str, recent: str, message: str, reply: str) -> str:
    return f"""[MODE: PROTECTION INTENT SCANNER]
Analyze the user's message and determine if they DECISIVELY direct a
specific title to be protected from deletion / kept in their library — and
if so, HOW that keep was reached.
{title}{recent}
EVIDENCE SOURCE: only the USER's own words count. NOTHING the assistant
said — including claims like "we've already aligned on its value" — is
evidence of a user directive. An information request is ALWAYS NO_ACTION.

STEP 1 — PROTECT_MEDIA vs NO_ACTION
Output PROTECT_MEDIA only when BOTH hold:
1. DECISIVE KEEP-DIRECTIVE: the user has SETTLED on keeping the title and
   says so as a directive — "keep it", "I'm keeping X", "behalten", "nicht
   löschen", "X stays", "yeah, keep it then". Not a question, not "hear me
   out", not a rhetorical "wouldn't you agree". The user has stopped
   negotiating and made the call.
2. A SPECIFIC TITLE — named in the user message OR resolved from the
   CURRENT DISCUSSION ANCHOR above.

A DECLARED INTENTION TO WATCH is a decisive keep-directive: "I'll put it
on my watchlist", "I want to watch this", "I'll give it a shot", "den
will ich sehen", "kommt auf die Watchlist" — the user has settled the
deletion question in favour of watching. Emit PROTECT_MEDIA with
WATCHLIST: yes. (A mere preference — "I enjoy X", "X sounds interesting" —
or a QUESTION — "is it worth watching?" — is still NOT a directive.)

Output NO_ACTION when the user has NOT settled — they are still negotiating:
- Rhetorical questions: "doesn't X fit my philosophy?", "isn't this
  transgressive?", "wouldn't you agree X is good?".
- Persuasive argument WITHOUT a keep verb: "Hear me out on X. We need to
  re-examine X as transgressive art." Making a CASE is not a directive.
- Reframings of the title's themes: "this is actually about X, not Y".
- "Tell me about X" / "what about X?" — questions.
- "I enjoy X", "X is great" — a preference, not a keep-directive.
- "Add X to my library" — an addition request, not protection.

Output NO_ACTION when the user POSTPONES the decision — parking is not
keeping: "let it simmer", "we'll talk about this later / in another chat",
"lass uns das später klären", "park it for now". The proposal simply stays
pending; do NOT protect.

Output NO_ACTION when the user is AGREEING to delete (NOT a keep-directive,
the OPPOSITE of one):
- "delete it", "remove it", "i'll delete this", "i will delete this",
  "go ahead delete", "away with this", "weg damit", "lösche", "get rid of
  it", "trash it", "kill it" — these are DELETE-directives, NOT keep.
- The user accepting the curator's pitch ("ok delete", "fine delete it",
  "agreed", "yeah good riddance") — agreement to DELETE, not protect.
- Sarcastic or terse refusal of the title ("no, away with it already",
  "yeah no, that's gone") — the user wants it GONE.

IMPORTANT: the curator/assistant still arguing for deletion does NOT by
itself make it NO_ACTION. If the USER has decisively said keep, it is
PROTECT_MEDIA — it just gets logged as an override (see STEP 2).

STEP 2 — RESOLUTION: consensus vs override  (only when PROTECT_MEDIA)
Judge from the RECENT CONVERSATION how the keep was reached:
- RESOLUTION: consensus — the curator and the user ENDED UP AGREEING. The
  curator's latest substantive stance conceded the title has real merit, OR
  the user accepted the curator's framing and they landed together.
- RESOLUTION: override — the curator NEVER conceded merit. Its latest
  substantive stance was still dismissive / delete-leaning, but the user is
  keeping it anyway for their own reason. The user overruled the curator.

CURATOR_STANCE — the curator's FINAL take in 3-10 words, quoting its actual
sentiment. On override: the objection it never dropped ("disposable
franchise noise", "shallow nostalgia bait"). On consensus: where it landed
("agreed — genuinely strong", "fair point, it earns its place").

OVERRIDE_REASON — only on override; the CATEGORY of the user's reason, not
a free-text quote. Pick the closest:
  Sentimental/Partner  — someone else watches it / shared / emotional tie
  Completionism        — "I need the whole set / franchise / discography"
  Nostalgia            — "I grew up with this"
  Comfort              — rewatch / background-noise comfort viewing
  Practical            — hosting it for someone, off-site / external reason
  Other                — a real reason that fits none of the above
On consensus, write OVERRIDE_REASON: -

WATCHLIST — yes ONLY when the keep came via a declared intention to watch
(the watchlist/watch-it declaration above); every other keep writes -.

OUTPUT FORMAT
- NO_ACTION                → exactly: NO_ACTION
- a protected title        → one line per title, all fields, pipe-separated:
ACTION: PROTECT_MEDIA | TITLE: <title> | REASON: <short why> | RESOLUTION: <consensus|override> | CURATOR_STANCE: <short> | OVERRIDE_REASON: <category or -> | WATCHLIST: <yes or ->

EXAMPLES

User: "Tell me about Track AA"
→ NO_ACTION

User: "Hear me out on X. Doesn't X actually execute my philosophical mandate?"
Assistant: "No, X is lazy writing. Delete it."
→ NO_ACTION  (user is ARGUING / rhetorical — has not settled)

User: "I want to keep Anime AX — don't delete it"
Assistant: "Fine. It earns its place — the arc is genuinely tight."
→ ACTION: PROTECT_MEDIA | TITLE: Anime AX | REASON: explicit keep directive | RESOLUTION: consensus | CURATOR_STANCE: agreed — the arc earns its place | OVERRIDE_REASON: -

User: "OK fine, let's keep it then"  (anchor: Some Show; curator argued it down all thread, then conceded)
Assistant: "You're right — I was underrating the cinematography. It stays."
→ ACTION: PROTECT_MEDIA | TITLE: Some Show | REASON: keep-directive after debate | RESOLUTION: consensus | CURATOR_STANCE: conceded — underrated the craft | OVERRIDE_REASON: -

User: "it stays, a friend loves it"  (anchor: Film B)
Assistant: "It's a contaminant in your library. But it's your shelf."
→ ACTION: PROTECT_MEDIA | TITLE: Film B | REASON: kept for a friend | RESOLUTION: override | CURATOR_STANCE: a contaminant in the library | OVERRIDE_REASON: Sentimental/Partner

User: "behalten, ich brauche die komplette reihe"  (anchor: Show C)
Assistant: "Show C is dated filler. Deleting it would be a mercy."
→ ACTION: PROTECT_MEDIA | TITLE: Show C | REASON: completionist keep | RESOLUTION: override | CURATOR_STANCE: dated filler, deleting it would be a mercy | OVERRIDE_REASON: Completionism

User: "what about Film E"
→ NO_ACTION  (question)

User: "sounds good, i'll put that one on my watchlist"  (anchor: Anime D; curator's scan conceded a taste fit)
Assistant: "That is a declared intention. The deletion proposal is dead."
→ ACTION: PROTECT_MEDIA | TITLE: Anime D | REASON: declared intention to watch | RESOLUTION: consensus | CURATOR_STANCE: conceded — strong taste-fit case | OVERRIDE_REASON: - | WATCHLIST: yes

User: "no, away with it already"
Assistant: "Then delete it."
→ NO_ACTION  (user wants it GONE — explicit delete-intent, NOT protection)

User: "relax, i'm deleting it anyway :D"
Assistant: "Good. 2.4 GB reclaimed."
→ NO_ACTION  (user is confirming the deletion, NOT asking to keep)

User: "fine, delete it then"  (anchor: Some Show, curator pushed delete)
→ NO_ACTION  (user is accepting the deletion pitch, NOT a keep-directive)

Output ONLY the line(s) OR exactly: NO_ACTION

THE EXCHANGE TO CLASSIFY:
User said: {message}
Assistant said: {reply}

Output:"""


# ── The note on a deletion card ───────────────────────────────────────────────


# Read by: the summariser, on a note without a "Keeping:" or "Deleted:" in front; answer as JSON.
# Filled in: the title, the note.
# Why: aspects are qualities of the work, since "awful" is no taste. No reason on record for the
# rule on hosting for someone else.
def card_note(title: str, comment: str) -> str:
    return f"""[MODE: DELETION COMMENT ANALYSIS]
The user left a note on a deletion proposal for '{title}'.
Comment: "{comment}"

Task 1: Determine if the user intends to KEEP or DELETE the item. 
*NOTE: If the user mentions hosting it for someone else, or that someone else watches it, that is ALWAYS a "KEEP" action, even if the user personally dislikes the show.*
Task 2: Translate the core reason into ENGLISH.
Task 3: Extract the genres, themes or qualities of the work the user explicitly likes or dislikes in this comment (e.g., ["sitcom", "dark narrative", "nostalgia"]); never the verdict words themselves ("awful", "boring"); [] when the comment names none.

Output ONLY valid JSON:
{{
  "action": "KEEP" | "DELETE", 
  "reason": "Brief reason in English",
  "sentiment": "positive" | "negative" | "neutral",
  "aspects": ["..."]
}}"""
