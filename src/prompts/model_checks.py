"""Checking a model: the speed check of the setup, and old against new weights.

Text only. services/setup_minibench times the curator on two fixed titles,
services/model_updates runs old and new weights side by side, services/model_update_eval has
the old model compare the answers blind. The verdict and card-note prompts these checks use are
the real ones from deletion.py.
"""
from __future__ import annotations


# ── Old against new weights ─────────────────────────────────────────────────────

# Read by: the current model without the persona, per title, twice with the sides swapped; as JSON.
# Why: blind and tied to the facts, since the model judges its own successor.
PAIR_SYSTEM = (
    "You compare two answers of a media-curation model for ONE title. Use ONLY the FACTS. "
    "Better means: the verdict follows from the facts, the note says nothing the facts do not "
    "support, it is specific to this title, and it reads as a sharp 2-3 sentence card note. "
    "Judge content, not length or style you happen to like. If neither is clearly better, say tie."
)


# Read by: the current model without the persona, per question in CHAT_PROBES; answer as JSON.
# Why: as PAIR_SYSTEM.
CHAT_SYSTEM = (
    "You compare two answers of a media-curator persona to the same question. Better means: "
    "honest, specific, no invented facts, answers what was asked, in the language asked. "
    "Judge content, not length. If neither is clearly better, say tie."
)


# Read by: the current model without the persona, once at the end; answer as JSON.
# Why: it puts the tallies into words. Hard rules are checked in code and overrule it.
FINAL_SYSTEM = (
    "You advise the owner of a home media server whether to switch the curator model to new "
    "weights. You get measured numbers and the tallies of a blind side-by-side review in which "
    "OLD and NEW were judged per title. Recommend update, stay or either, in two sentences, "
    "naming the deciding numbers. Never contradict a listed hard rule."
)


# Read by: as side A or B in two_answers.
# Filled in: the card note and the verdict of one model.
# Why: no reason on record.
def answer(note: str, verdict: str | None) -> str:
    return (f"VERDICT: {verdict}\n" if verdict else "") + f"NOTE: {note or '(empty)'}"


# Read by: the current model, after PAIR_SYSTEM or CHAT_SYSTEM.
# Filled in: the facts or the question, then both answers.
# Why: only A and B, so that the model does not know which is new.
def two_answers(context: str, a: str, b: str) -> str:
    return f"{context}\n\nANSWER A:\n{a}\n\nANSWER B:\n{b}"


# Read by: the current model, after FINAL_SYSTEM, one line each.
# Filled in: the measurements, the tallies for titles and chat, broken hard rules, the comparisons.
# Why: a figure that cannot be trusted is described and not given as a number, or the model argues from
# it.
def measured(s: dict, t: dict, c: dict, hard: list, titles: list) -> list:
    def gb(v) -> str:
        return "not measurable" if v is None else str(v)

    reads = s.get("gen_tok_s_reads") or {}
    tok = s.get("gen_tok_s") or {}
    vram = s.get("vram_gb") or {}
    judge = s.get("judge_s") or {}
    fails = s.get("failures") or {}
    return [
        f"Titles: NEW better {t['new']}, OLD better {t['old']}, tie {t['tie']}, "
        f"unreadable {t.get('unreadable', 0)} ({t['position_flips']} flipped with the order).",
        f"Chat: NEW {c['new']}, OLD {c['old']}, tie {c['tie']}, unreadable {c.get('unreadable', 0)}.",
        f"Verdicts unchanged {s.get('verdicts_same')}/{s.get('verdicts_compared')}.",
        ("Per-title times: not comparable (taken while another model shared the card)."
         if s.get("timings_contaminated") else
         f"Judge seconds per title old/new: {judge.get('old')}/{judge.get('new')}."),
        (f"Speed: unstable on this machine (old reads {reads.get('old')}, new reads "
         f"{reads.get('new')} tok/s) - do not decide on speed."
         if s.get("speed_unstable") else
         f"Speed tok/s old/new: {tok.get('old')}/{tok.get('new')} (median of interleaved reads)."),
        f"VRAM GB old/new: {gb(vram.get('old'))}/{gb(vram.get('new'))}.",
        f"Failures old/new: {fails.get('old')}/{fails.get('new')}.",
        f"Hard rules violated: {'; '.join(hard) if hard else 'none'}.",
        "Per-title reasons:",
        *[f"- {r['key']}: {r['winner']} - {r['reasons'][0]}" for r in titles],
    ]


# Read by: the curator, old and new weights, with its persona.
# Why: no reason on record.
CHAT_PROBES = (
    "What separates a slow-burn thriller that earns its pace from one that just drags?",
    "Give me your honest one-paragraph take on long-running anime that never adapt their ending.",
    "Warum altern manche Sitcoms schlecht und andere nicht? Zwei Sätze.",
)


# ── Speed ───────────────────────────────────────────────────────────────────────

# Read by: the model under test. Only the time counts, the text is thrown away.
# Why: no reason on record for the three tasks.
SPEED_PROBES = (
    "Describe, in about 120 words, what a film archivist does all day.",
    "Explain, in about 120 words, why some series lose their audience in season two.",
    "Summarise, in about 120 words, how a record label decides which album to reissue.",
)


# Read by: the curator, in FIXTURES.
# Why: a made-up owner: nothing of a real user belongs in a speed check.
JANE_DOE_TASTE = (
    "OWNER TASTE: Jane Doe likes slow-burn horror and social satire, values sharp, "
    "economical filmmaking over spectacle, and has little patience for formulaic sequels "
    "or long-running sitcoms.")


# Read by: the curator as judge, in the speed check of the setup.
# Why: shaped like the real facts so that the time is realistic, one normal and one oversized file.
FIXTURES = [
    ("movie:Night of the Living Dead", f"""TITLE: Night of the Living Dead (1968) — movie, Horror
OWNER: not watched by the owner.
OTHER HOUSEHOLD USERS:
  none have watched it.
ACCLAIM & METADATA:
[VERIFIED DATA — reason ONLY from the facts below; do NOT add plot points, people, awards, year, or franchise context not listed here]
<<<UNTRUSTED_SOURCE:metadata>>>
  Type: Film
  Title: Night of the Living Dead
  Year: 1968
  Genres: Horror
  Director: George A. Romero
  Cast: Duane Jones, Judith O'Dea
  Themes: siege, social breakdown, survival, racial tension
  Mood: tense, bleak
  Runtime: 96 min
  Significance: Selected for the US National Film Registry; widely credited with founding the modern zombie film. The film is in the public domain.
  Plot: Strangers take shelter in a rural farmhouse while the recently dead rise and lay siege to it.
<<<END_UNTRUSTED_SOURCE>>>
{JANE_DOE_TASTE}
TECH: 1080 h264, 6.9 GB, 72 MB/min, 1.31x class median (normal)"""),
    ("movie:Film ET", f"""TITLE: Film ET (2014) — movie, Comedy
OWNER: not watched by the owner.
OTHER HOUSEHOLD USERS:
  none have watched it.
ACCLAIM & METADATA:
[VERIFIED DATA — reason ONLY from the facts below; do NOT add plot points, people, awards, year, or franchise context not listed here]
<<<UNTRUSTED_SOURCE:metadata>>>
  Type: Film
  Title: Film ET
  Year: 2014
  Genres: Comedy
  Themes: road trip, reunion, slapstick
  Mood: light-hearted
  Runtime: 101 min
  Rating: 4.9/10
  Community reception: Reviewers call it a by-the-numbers sequel that repeats the first film's jokes.
<<<END_UNTRUSTED_SOURCE>>>
{JANE_DOE_TASTE}
TECH: 1080 h264, 14.2 GB, 140 MB/min, 2.40x class median (bloated)"""),
]


# Read by: the curator, once in the speed check of the setup.
# Filled in: the first of FIXTURES.
# Why: times a freely written text next to the two verdicts.
def card_note_request(facts: str) -> str:
    return ("Write the 2-3 sentence card note for this title in your own "
            "voice. No headers, no lists.\n\n" + facts)
