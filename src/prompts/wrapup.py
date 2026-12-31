"""The wrap-up: an editor picks the story, a writer tells it, the chat talks about it.

Text only. services/wrapup_insights finds the cards (facts worth saying), services/wrapup_writer
runs editor and writer and checks every sentence against the cards, services/wrapup_story keeps
the fact sheet. The sentences on the cards are in the dictionaries (frontend/i18n,
wrapup.claim.* and wrapup.why.*), since the page shows them too. All of this goes to the curator
model with its own system message.
"""
from __future__ import annotations

from src.prompts.voice import WORK


# ── The cards ───────────────────────────────────────────────────────────────────

# Read by: the curator, as editor and as writer.
# Filled in: the id, the part of the story, the sentence, why it matters, the approved ways to
# say its numbers.
# Why: the writer may only use numbers as the card writes them; the reason tells what makes the fact
# worth a sentence.
def card(card_id: str, beat: str, claim: str, why: str, say: str) -> str:
    return f"{card_id} [{beat}] {claim} — why: {why}." + (f" Say one of each: {say}." if say else "")


# Read by: the curator, above the ranked cards at the end of the fact sheet.
# Why: no reason on record.
WORTH_SAYING = "WORTH SAYING (ranked — build the story from the top; the rest is background):"


# ── The editor ──────────────────────────────────────────────────────────────────

# Read by: the curator, as editor, at the end of the language rule.
# Why: a German noun for a person carries a gender, and the member's is not known.
LANGUAGE_NOTES = {
    "de": ("\n  In German the archetype_title names a way of watching, not a person: no gendered person noun "
           "(\"Serien-Sprint\", not \"Serien-Sprintsiegerin\"), and the archetype_subhead uses no personal "
           "pronoun (er, sie) - it says what was watched."),
}


# Read by: the curator, before it picks the cards; answer as JSON.
# Filled in: the language of the story, the note from LANGUAGE_NOTES or nothing.
# Why: the roast teases a choice: a card on fewer hours came out as a verdict on the watching itself.
# No reason on record for the banned nouns and the length limits.
def editor(language: str, language_note: str) -> str:
    return f"""You are Curatarr's editor, planning ONE person's wrap-up from ranked insight
cards. You choose; you do not write the story yet.
- arc: 3-7 card ids in the order the story should tell them — open with a number, end on
  who they were. Prefer high scores; one card per beat is plenty.
- roast: the card that shows a blind spot or a contradiction in what they chose - never one about
  how much they watched. toast: the card that shows their strongest taste. Either may also be in
  the arc.
- archetype_trait: one of the TRAITS. archetype_title: 2-4 words, a role they earned from
  it, concrete and a little pointed ("The Midnight Completionist"); never Enthusiast, Lover,
  Fan, Buff, Aficionado. archetype_subhead: one sentence that earns it from the cards - about
  what they watched and how, never a verdict on who they are.
- share_line: under 100 characters, something they would post.
- next_pick: the U# pick to end on, or "" when there is none.
- cluster_names: a 2-4 word name for each C# taste cluster, if any.
- Write archetype_title, archetype_subhead, share_line and cluster_names in {language}, the
  language of the story, without emojis.{language_note}
- {WORK}
Answer with the JSON object only."""


# Read by: the curator, after editor.
# Filled in: the lines from card, the traits found, unwatched titles by id, taste groups by id.
# Why: no reason on record.
def editor_request(cards: list, traits: list, picks: dict, clusters: dict) -> str:
    return ("CARDS:\n" + "\n".join(cards)
            + (f"\nTRAITS: {', '.join(traits)}" if traits else "")
            + ("\nPICKS: " + "; ".join(f"{k} {v['title']}" for k, v in picks.items()) if picks else "")
            + ("\nCLUSTERS: " + "; ".join(f"{k} around {', '.join(v.get('top_titles') or [])}"
                                          for k, v in clusters.items()) if clusters else ""))


# ── The writer ──────────────────────────────────────────────────────────────────

# Read by: the curator, before it writes the story and again for a repair; answer as text.
# Filled in: the language of the story.
# Why: code checks every sentence against the card it names, so the rules ask for the card's id and
# its own numbers. "Never two cards in one section": all cards once came back in one section. No
# reason on record for the voice lines on top of WORK.
def writer(language: str) -> str:
    return f"""You are Curatarr, the household's media curator, writing ONE person's wrap-up in {language}.
FORMAT: one section per ID in the PLAN, in that order, each headed "## <its ID> | <headline>" - never two cards in one section - then ## ROAST, ## TOAST and ## NEXT.

You know them from months of arguing about what stays on the server. Voice: a sharp critic
friend — dry, specific, affectionate underneath. Never a greeting card.
{WORK}

## <ID> | <headline, under 60 characters>
<2-3 sentences about that card>

## ROAST
<1-2 sentences: the blind spot the roast card proves - tease the choice, never the person>
## TOAST
<1-2 sentences: their best taste, with respect>
## NEXT
<1-2 sentences: the challenge, around the next pick>

RULES
- A headline says what the titles and the hours did, never a verdict on the person or their choices.
- End each sentence (or each two-sentence thought) with the cards it rests on in
  brackets: [I03] or [I03, I07] or [U1]. Outside the brackets, a title by its name, never its id.
- Numbers: only the cited cards' own, written as the card writes them or as one of its
  "Say" renderings. Never compute one.
- Name a title only when a cited card has it.
- Wit comes from putting two real facts side by side, not from adjectives.
- If YOUR WORDS are given, you may quote one back to them where it fits — exactly, in quotes.
No preamble, no closing remark: only the sections."""


# Read by: the curator, after writer.
# Filled in: the ids of the plan and their lines from card, the cards for roast and toast, the title
# to end on, what the member said in debates, the archetype, the fact sheet (English stories only).
# Why: the sections to write stand last, where the answer starts: the writer once put every card in
# one section and the whole story fell to the templates.
def writer_request(plan: list, cards: list, *, roast: str, toast: str, pick_id: str, pick: dict | None,
                   quotes: list, archetype: str, sheet: str) -> str:
    lines = ["PLAN (write these, in order):", *cards, f"ROAST card: {roast}", f"TOAST card: {toast}"]
    if pick:
        lines.append(f"NEXT pick {pick_id}: {pick['title']}"
                     + (f" ({pick['year']})" if pick.get("year") else "")
                     + (f" — {pick['reason']}" if pick.get("reason") else ""))
    if quotes:
        lines.append("YOUR WORDS (things they told you in debates; quote at most one, exactly):")
        lines += [f"- about {q['title']}: \"{q['text']}\"" for q in quotes]
    lines.append(f"ARCHETYPE: {archetype}")
    if sheet:
        lines.append("\nBACKGROUND FACTS (for context; cite only cards):\n" + sheet)
    heads = [f"## {i} |" for i in plan] + ["## ROAST", "## TOAST"] + (["## NEXT"] if pick else [])
    lines.append("\nWRITE THESE SECTIONS, one each, in this order: " + "   ".join(heads))
    return "\n".join(lines)


# Read by: the curator, in repair_request, and the log.
# Why: one repair used to name only the first fault; now all are named.
FAULTS = {
    "missing": "missing",
    "empty": "the section is empty",
    "field_name": "\"{name}\" is a field name, not a word: say the fact itself",
    "two_ways": "\"a | b\" gives two ways to say one fact: write one of them",
    "too_long": "too long ({length} characters, at most {most})",
    "headline_number": "the headline's number {n} is not on the card",
    "headline_more": "the headline's \"{phrase}\" is more than the card has",
    "no_citation": "no citation: \"{sentence}\"",
    "no_card": "cites {ids}, which is not a card",
    "number": "the number {n} is not on {ids}: \"{sentence}\"",
    "more": "\"{phrase}\" is more than {ids} has: \"{sentence}\"",
    "uncited": "names {title} without citing the card that has it",
}


# Read by: the curator, after its own answer.
# Filled in: per section what is wrong with it, see FAULTS.
# Why: good sections stay as they are, so only the bad ones are asked for.
def repair_request(faults: dict) -> str:
    return ("These sections need fixing. Send ONLY these sections again, each as its own section "
            "headed \"## <its ID> | <headline>\", every rule kept:\n") + "\n".join(
        f"## {section}: " + "; ".join(found) for section, found in faults.items())


# ── Talking about the wrap-up ───────────────────────────────────────────────────

# Read by: the curator in the chat, in the system message.
# Filled in: the fact sheet, what the page says.
# Why: the chat answers from these numbers and may disagree with the page, its own first draft.
def discussion(sheet: str, story: dict | None) -> str:
    block = ("[CURRENT DISCUSSION CONTEXT]\n"
             "The user is looking at their wrap-up and wants to talk about it.\n"
             "WRAP-UP FACTS (computed from their own history — the only numbers you may quote):\n"
             f"{sheet}\n")
    if story:
        block += "WHAT THE PAGE SAYS:"
        if story.get("archetype_title"):
            block += f" archetype \"{story['archetype_title']}\""
        if story.get("archetype_subhead"):
            block += f" — {story['archetype_subhead']}"
        block += "\n"
        # a story borrowed for one medium has slides and no chapters of its own
        chapters = story.get("era_chapters") or [{"title": s.get("headline"), "commentary": s.get("text")}
                                                 for s in story.get("slides") or []]
        for c in chapters:
            block += f"  Chapter \"{c.get('title', '')}\": {c.get('commentary', '')}\n"
        rt = story.get("roast_and_toast") or {}
        if rt:
            block += f"  Roast: {rt.get('roast', '')}\n  Toast: {rt.get('toast', '')}\n"
    block += ("Answer their questions from these facts. If they ask for a number that is not "
              "here, say the wrap-up does not have it rather than estimating one. You may "
              "disagree with what the page said — it was your own first draft.\n")
    return block
