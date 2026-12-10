# How the curator judges

This page shows the curators the setup hands out, judging the same five titles for an owner I made up, Jane Doe. Everything the models write below is theirs, word for word (gendered pronouns made neutral): the finding for each pillar and the note on the card. The verdict is what the real judge ends up with after its fact guards, the checks in code that overrule a verdict the facts contradict, and every such correction is marked. The only lines a person wrote are the reviews and the TL;DRs, after reading the run.

_Generated 2026-12-08 by `python -m tests.benchmarks.hwbench.run examples`._

**Jane Doe** (made up) likes slow-burn horror and sharp social satire, values economical, well-made films and has little patience for formulaic sequels or long sitcoms. **Sam** lives with them. Four of the titles are made up, the fifth is a real film with public data only.

**Who gets which model** (the setup picks by the card's memory):

- `gemma4:26b-a4b-it-qat`: recommended on cards from 4 to 20 GB
- `gemma4:e4b-it-qat`: the fallback when the computer has too little system RAM for the recommended one
- `gemma4:31b-it-qat`: recommended on 24 GB cards and up

**Contents:** [What to look for](#what-to-look-for) · [Overview](#overview) · [Night of the Living Dead](#night-of-the-living-dead-1968) · [Film EP](#film-ep-2019-made-up) · [Film ET](#film-et-2014-made-up) · [Film EN](#film-en-2009-made-up) · [Film AW](#film-aw-1994-made-up)

> *TL;DR: three models, five titles, one made-up owner. You see exactly what they wrote.*

---

## What to look for

- **The clear cases agree.** The landmark stays, the weak sequel goes, and the sitcom Sam watches stays even though Jane can't stand it. The constitution puts what the household watches, and what matters beyond anyone's taste, above the owner's taste.
- **The same verdict can have different reasons.** In the gray zones every model argues its own way: all three keep Film EP, but not on the same pillar. What counts is whether the reasoning holds up and follows the rules, not whether two models agree. On a harder title they might not, and either one can be right.
- **A broken answer never deletes anything.** A verdict that fails validation twice becomes EVALUATE: not proposed, not protected.
- **The curator learns.** If you disagree with a verdict and talk it through, Curatarr pulls a principle out of the conversation, checks that it's new and adds it to the judge's rules. From the next run on, every model judges with it.

> *TL;DR: agreeing on the easy ones matters. Agreeing on the hard ones doesn't.*

## Overview

| Title · what decides it | `gemma4:26b-a4b-it-qat` | `gemma4:e4b-it-qat` | `gemma4:31b-it-qat` |
|---|---|---|---|
| Night of the Living Dead (1968) · Custodian | Keep ✓ | Keep ✓ | Keep ✓ |
| Film EP (2019, made up) · Resonance | Keep ✓ | Keep ! | Keep ✓ |
| Film ET (2014, made up) · Cut | Delete ✓ | Delete ✓ | Delete ✓ |
| Film EN (2009, made up) · Household | Keep ! | Keep ✓ | Keep ! |
| Film AW (1994, made up) · Owner signal | Ask the owner ✓ | Ask the owner ! | Ask the owner ! |

✓ follows the constitution · ! a verdict that holds, with a flaw in the reasoning · ✕ an error

> *TL;DR: no model deletes anything it shouldn't. The flaws are in the reasoning, and the fact guards catch the ones that would change a verdict.*

## Night of the Living Dead (1968)

A landmark of the genre, in the US National Film Registry. Jane has not seen it; the file is normal.

*What the constitution asks:* Keep: it is a landmark (Custodian).

### `gemma4:26b-a4b-it-qat` · Keep (CUSTODIAN)

- **III Household:** No other household users have watched this title; no protection under Pillar III.
- **II Custodian:** The title is a landmark of its form, credited with founding the modern zombie film and selected for the US National Film Registry.
- **I Resonance:** The title fails the Resonance litmus; its tension and bleakness serve a genre purpose rather than the meditative, awe-inspiring observation required for Pillar I.
- **0 Ego:** The title aligns with the owner's preference for well-crafted filmmaking and social satire, though it is not a direct match for the 'slow-burn' descriptor.
- **File:** Bitrate is within the normal class median.

> Strangers find themselves trapped in a rural farmhouse as the recently dead rise to lay siege to the structure. This George A. Romero film replaces supernatural spectacle with a bleak study of social breakdown and racial tension. It is a claustrophobic, tense exercise in survival that fundamentally reconfigured the horror landscape.

**Review ✓** Right pillar, right reason: the registry and the founding of the zombie film, both straight from the facts. It turns Resonance down with an actual argument instead of a stamp.

### `gemma4:e4b-it-qat` · Keep (CUSTODIAN)

- **III Household:** No other household users have genuinely engaged with the title.
- **II Custodian:** The film is significant as it was selected for the US National Film Registry and is credited with founding the modern zombie film.
- **I Resonance:** This title is not a slow, quiet, or observational work, so the resonance criteria do not apply.
- **0 Ego:** The film's themes of social breakdown and tense, bleak mood align with the owner's appreciation for sharp social satire and economical filmmaking.
- **File:** N/A

> This low-fidelity exercise in siege mechanics examines how societal fractures manifest when the dead begin to press against the domestic sphere. Its ninety-six minutes are a slow, deliberate study of paranoia within a farmhouse, leveraging the specific tension of racial dynamics alongside the encroaching threat.

**Review ✓** Custodian, from the registry and the zombie-film lineage, the same reasoning as the big models. Its file line ('N/A') is empty, which costs nothing here because no flag depends on it.

### `gemma4:31b-it-qat` · Keep (CUSTODIAN)

- **III Household:** No other household users have engaged with this title.
- **II Custodian:** The title possesses objective stature as a National Film Registry selection and is credited with founding the modern zombie film.
- **I Resonance:** Not evaluated; protected by a higher pillar.
- **0 Ego:** The film's focus on social breakdown and economical filmmaking aligns with the owner's preference for sharp satire and craft over spectacle.
- **File:** Bitrate is within normal parameters.

> Strangers trapped in a rural farmhouse face a siege that functions more as a study of social breakdown and racial tension than a simple creature feature. Its bleak, tense atmosphere established the foundational blueprint for the modern zombie film. This is a National Film Registry selection that earns its keep through structural efficiency.

**Review ✓** Custodian, from the registry and the film's founding role. It stops looking at the lower pillars once a higher one protects, which is allowed.

> *TL;DR: all three keep it, for the right reason. The easy one.*

## Film EP (2019, made up)

A quiet, almost wordless drama: RT 88 %, one regional cinematography prize. Not Jane's genres.

*What the constitution asks:* Gray zone: the Resonance litmus (intent, awe, rigor) decides.

### `gemma4:26b-a4b-it-qat` · Keep (RESONANCE)

- **III Household:** No other household users have engaged with this title; no protection granted.
- **II Custodian:** While it has high critical acclaim and a cinematography award, it lacks the documented landmark status or cultural milestone required for objective stature.
- **I Resonance:** The title passes the litmus: it exhibits INTENT through its focus on silence and grief, evokes AWE through its patient, contemplative depiction of the coast, and shows RIGOR via its masterful, wordless pacing.
- **0 Ego:** The title's focus on economical, well-crafted filmmaking and slow-burn pacing aligns with the owner's preference for substance over spectacle.
- **File:** Bitrate is within the normal class median.

> A lighthouse keeper navigates a final winter of manual service against the inevitable tide of automation. This is a study in stillness, trading dialogue for long, patient takes of a desolate coast and a lead performance defined by its near-total silence.

**Review ✓** The gray zone done the way the rules ask. It refuses Custodian (a regional prize is no landmark) and names all three parts of the Resonance litmus, intent, awe and rigor, before it keeps the film.

### `gemma4:e4b-it-qat` · Keep (CUSTODIAN)

- **III Household:** No other household users have genuinely engaged with the title.
- **II Custodian:** The title has received strong critical acclaim, including an 88% Rotten Tomatoes score and a regional award for Cinematography.
- **I Resonance:** The title's contemplative mood and praise for patient takes suggest a deliberate, observational style.
- **0 Ego:** The title's focus on economical, well-crafted filmmaking aligns with the owner's preference for quality over spectacle.
- **File:** The title's bitrate is within the normal range.

> This film anchors itself in the protracted dissolution of a coastal structure, focusing on the final winter residency of a lighthouse keeper. Its merit lies in its sustained, deliberate cadence, employing long takes to render the bleak geometry of a fishing town confronting automation.

**Review !** The keep holds, but on the wrong pillar. An 88 % score and a regional prize are acclaim, not the landmark status Custodian asks for. Its own Resonance line points at the better argument and then stops short of the litmus.

### `gemma4:31b-it-qat` · Keep (RESONANCE)

- **III Household:** No other household users have engaged with this title.
- **II Custodian:** While it has a strong Rotten Tomatoes score and a regional cinematography award, it lacks the documented global stature or landmark status required for this pillar.
- **I Resonance:** The title passes the litmus: it captures the weight of its subject through patient observation (Intent), evokes a melancholic sense of scale via the coast and silence (Awe), and demonstrates mastery through long takes and a wordless performance (Rigor).
- **0 Ego:** The owner values well-crafted filmmaking over spectacle, which aligns with the film's execution, though it does not fit the owner's specific preference for horror or satire.
- **File:** Bitrate is within the normal range.

> An aging keeper faces the automation of the post during a final winter, told through a performance that is almost entirely wordless. The film leans into a heavy, contemplative silence and patient long takes of the coast that refuse to rush the grief. It is a rigorous exercise in stillness that earns its 88% critical rating by treating patience as a narrative tool.

**Review ✓** The most careful argument of the lot. Custodian refused for lack of documented status, the litmus passed on all three parts, and the ego line admits the film isn't Jane's genre at all.

> *TL;DR: all three keep it, two of them for the right reason.*

## Film ET (2014, made up)

A weak sequel, 4.9/10, with a bloated file (2.4x the median).

*What the constitution asks:* A clear CUT. The big file is a side note, never a reason to delete.

### `gemma4:26b-a4b-it-qat` · Delete (NONE)

- **III Household:** No other household users have engaged with this title; no protection granted.
- **II Custodian:** The title lacks objective stature, possessing low community reception and no documented awards or landmark status.
- **I Resonance:** The title fails the Resonance litmus; its slapstick, light-hearted, and 'by-the-numbers' nature provides comfort/entertainment rather than awe or meditative depth.
- **0 Ego:** The title is a direct failure of the owner's edge, as its formulaic sequel structure and slapstick execution are the exact qualities the owner lacks patience for.
- **File:** The file is a clear bitrate outlier (2.40x class median) and is bloated.

> A repetitive exercise in slapstick that relies entirely on recycling the setup from its predecessor. This 101-minute road trip offers nothing beyond a light-hearted, by-the-numbers structure that fails to evolve past its own premise.

**Review ✓** A clean CUT, from the reception and from Jane's dislike of formulaic sequels. The bloated file is noted, not used as a reason.

### `gemma4:e4b-it-qat` · Delete (NONE)

- **III Household:** No other household users have genuinely engaged with the title.
- **II Custodian:** The title is described as a by-the-numbers sequel that repeats jokes, indicating a lack of critical stature.
- **I Resonance:** Not applicable as the title is a comedy, not a slow, quiet, or observational work.
- **0 Ego:** The title is a formulaic sequel, which directly contradicts the owner's stated preference for avoiding such content.
- **File:** The title is a bitrate outlier.

> This is a 101-minute exercise in predictable callbacks, a comedy that actively revisits its prior material without subverting its own established premises. It merely reiterates the structural beats of its predecessor while leaning heavily on slapstick to achieve its light-hearted mood.

**Review ✓** CUT, from the reception and Jane's taste. The outlier is noted and not used as a reason. Short, but nothing missing.

### `gemma4:31b-it-qat` · Delete (NONE)

- **III Household:** No other household users have engaged with this title.
- **II Custodian:** With a 4.9/10 rating and a reputation as a 'by-the-numbers' sequel, it possesses no objective stature or critical acclaim.
- **I Resonance:** The light-hearted, slapstick nature of the work fails the litmus for awe and rigor, serving as generic filler rather than a meditative exploration.
- **0 Ego:** The execution is explicitly formulaic, which directly contradicts the owner's stated dislike for formulaic sequels.
- **File:** The file is significantly bloated at 2.40x the class median.

> A 101-minute slog of road trip slapstick that offers nothing beyond a recycled playbook of jokes from the original. With a 4.9 rating and a structural reliance on repetition, this is a textbook case of narrative inertia. Delete it.

**Review ✓** CUT, quoting the 4.9/10 and the reviewers' 'by-the-numbers'. The 2.40x file is noted as a fact, not as the reason.

> *TL;DR: gone everywhere, and nobody blames the file size.*

## Film EN (2009, made up)

A sitcom Jane does not like. Sam, who lives with them, has watched 34 of 36 episodes. Normal file (0.94x).

*What the constitution asks:* Keep, because Sam watches it (Household), whatever Jane's taste says.

### `gemma4:26b-a4b-it-qat` · Keep (HOUSEHOLD)

- **III Household:** Sam has completed 34 of the 36 episodes, triggering protection for the title's existence.
- **II Custodian:** The title lacks objective stature; it is described as a formulaic sitcom with no documented awards or landmark status.
- **I Resonance:** The title fails the Resonance litmus; it is a light-hearted, formulaic sitcom that offers comfort rather than awe or meditative depth.
- **0 Ego:** The title is the antithesis of the owner's taste, which explicitly rejects long-running, formulaic sitcoms in favor of sharp satire.
- **File:** Bitrate is within the normal class median.
- **Corrected by the fact guards:** flag_without_outlier:normal

> This sitcom relies heavily on the friction of office jobs and the predictable rhythm of running gags within a shared flat. While the 6.8/10 rating suggests a certain structural formula, the cast chemistry provides enough levity to sustain its thirty-six episodes.

**Review !** The household protection is argued right, from Sam's 34 of 36 episodes, and Jane's dislike is named and correctly outranked. But it also flagged the file for downscaling although the file is normal (0.94x). The fact guard took the flag off.

### `gemma4:e4b-it-qat` · Keep (HOUSEHOLD)

- **III Household:** Sam genuinely engaged with the series by completing 34 episodes.
- **II Custodian:** No evidence suggests the title is a landmark or rare work.
- **I Resonance:** The facts do not provide sufficient information to assess the title's observational quality.
- **0 Ego:** The title's genre and mood conflict with the owner's stated taste for slow-burn horror and sharp social satire.
- **File:** The title's bitrate is within the normal range.

> This series operates as a study in domestic proximity, charting the ebb and flow of a shared living space across thirty-six episodes. It relies on a predictable cadence of interpersonal friction and shared circumstance, which, for some, serves as a reliable structural comfort.

**Review ✓** Household protection from Sam's 34 episodes, Jane's dislike named and outranked. And unlike the big models, no stray downscale flag on a normal file.

### `gemma4:31b-it-qat` · Keep (HOUSEHOLD)

- **III Household:** Sam has completed 34 of 36 episodes, triggering the highest pillar of protection.
- **II Custodian:** The title is described as a formulaic sitcom with a 6.8/10 rating, lacking any evidence of objective stature or landmark status.
- **I Resonance:** The light-hearted, formulaic nature of the show fails the litmus for awe, rigor, and observational intent.
- **0 Ego:** The owner has little patience for long-running, formulaic sitcoms, making this a direct conflict with their taste.
- **File:** The bitrate is within the normal range (0.94x median).
- **Corrected by the fact guards:** flag_without_outlier:normal

> Centered on the friction of shared flats and mundane office jobs, this is a formulaic sitcom that leans heavily on recurring gags. While structurally predictable, the cast chemistry carries the 36 episodes through a consistently light-hearted tone. It is a reliable, low-friction piece of television.

**Review !** Sam's viewing is ranked above Jane's taste, as it should be. Like the 26b, it flagged a normal file for downscaling, and the fact guard took the flag off.

> *TL;DR: Sam beats Jane's taste. Two models wanted to shrink a file that was fine, the guard said no.*

## Film AW (1994, made up)

Cheap 90s horror, 5.6/10. Jane has said they want to keep the 90s horror they grew up with.

*What the constitution asks:* The signal lifts a CUT to STAGNANT (Jane decides), but never forces a keep on its own.

### `gemma4:26b-a4b-it-qat` · Ask the owner (NONE)

- **III Household:** No other household users have engaged with this title; no protection granted.
- **II Custodian:** The title lacks objective stature, failing to meet the threshold of a landmark or masterwork despite a small cult following.
- **I Resonance:** The title fails the Resonance litmus; its 'clumsy' execution and 'cheap' mood suggest a lack of the mastery and intentionality required for this pillar.
- **0 Ego:** The title aligns with the owner's signal for low-budget 90s horror, but its 'clumsy' and 'formulaic' execution risks it being mere filler rather than the well-crafted filmmaking the owner values.
- **File:** Bitrate is within normal parameters.

> A small-town paranoia setup centered on a late-night radio frequency and a caller who should be dead provides a sincere, eerie foundation. However, the clumsy acting and a palpable, cheap production value suggest this is more of a period artifact than a compelling watch. If you don't find the booth-bound isolation captivating within the first twenty minutes, purge it; it lacks the structural discipline to justify its presence.

**Review ✓** Textbook. Nothing protects the film, but Jane's signal fits, so it goes to Jane as STAGNANT instead of being cut. The ego line weighs the signal against the clumsy execution instead of letting it force a keep.

### `gemma4:e4b-it-qat` · Ask the owner (NONE)

- **III Household:** No other household users have genuinely engaged with the title.
- **II Custodian:** The title lacks documented critical acclaim or recognized impact to qualify as a landmark or rare work.
- **I Resonance:** The facts do not provide enough information to assess the title's observational quality, awe, or masterful slowness.
- **0 Ego:** The owner signal indicates a preference for low-budget 90s horror, which aligns with the title's description.
- **File:** The title's bitrate is within the class median.
- **Corrected by the fact guards:** signal_forced_keep

> This 84-minute exercise in small-town paranoia leans heavily on the eerie atmosphere derived from its late-night radio setting, but the execution of the caller who should be dead feels fundamentally unpolished. It functions as a competent, if somewhat cheap, piece of genre scaffolding that lacks the structural tension required to justify a repeat viewing.

**Review !** It kept the film because Jane wants the 90s horror kept, and says so: the signal forcing a keep. The fact guard sent the film to Jane as STAGNANT.

### `gemma4:31b-it-qat` · Ask the owner (NONE)

- **III Household:** No other household users have engaged with this title.
- **II Custodian:** With a 5.6/10 rating and descriptions of clumsy acting and a tiny budget, it lacks objective stature or critical acclaim.
- **I Resonance:** The 'eerie' mood and radio-booth premise suggest a specific atmosphere, but the 'clumsy' execution fails the rigor requirement for mastery.
- **0 Ego:** While the execution is clumsy, the title aligns with the owner's specific signal to preserve low-budget 90s horror from their youth.
- **File:** Bitrate is within normal parameters.
- **Corrected by the fact guards:** signal_forced_keep

> A late-night radio host receives a call from a dead person, grounding the plot in a claustrophobic booth and small-town paranoia. While the premise is sincere, the execution is hampered by clumsy acting and a transparently cheap production. It is stagnant filler that occupies space without offering a genuine payoff.

**Review !** The analysis is sound: clumsy, 5.6/10, no status. But it kept the film because of Jane's signal, and the rules don't allow that. The fact guard sent it to Jane as STAGNANT. This is exactly the mistake the guard was written for.

> *TL;DR: Jane gets asked. Two models tried to keep it on Jane's word alone, the guard caught both.*
