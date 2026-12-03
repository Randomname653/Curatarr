# Keep-reasons as aspects: a design draft (2026-12-02)

Status: draft for the owner's review. Nothing here is built yet. #407 was the quick fix (function
words, hub test). This draft is the rework it announced.

## The problem in one paragraph

A keep-memory today is one English sentence ("The user values X for Y"). To decide whether it
applies to another title, the sentence is embedded and compared with the title's synopsis. That
compares two different kinds of text. The title the sentence names, the people in it and the
reason are blended into one vector. Before #407, 38 of 71 pending proposals carried a deduction
from a memory about another title. #407 brings that down to 3 by filtering. Filtering cannot make
a sentence-vs-synopsis cosine mean "this reason applies here".

## The principle

Store the reason, not the sentence, and match like with like.

1. Each keep-memory (and each principle that names something concrete) is split into
   **aspects**: one per reason, with a **kind**, a normalised **value** and a **scope**.
2. Each kind is matched against the item data of the same kind:
   - a person against the cast and crew;
   - a franchise against the collection;
   - a theme against the title's own theme phrases (phrase vs phrase);
   - the title itself against its ids.
3. Two grades of evidence:
   - **Identity grade** (title, franchise, person) is checked against ids and credits, so it may
     move the deletion score, as keep-memories do now.
   - **Topic grade** (theme, style) is evidence for the judge, not a verdict. It is a small,
     specificity-weighted nudge at most. The judge says whether it applies, and only a confirmed
     one shows under "Why?".

This is how the field does it: typed memory (Zep/Graphiti's custom entity types with provenance),
aspect-based user profiles in recommender research (MADRec, ProEx), and scrutable, editable
profiles (Ramos et al., ACL 2024). "Soft attributes" such as "funny" or "unsettling" are known to
resist formal item metadata (the critiquing literature), which is why the theme grade goes to
the judge and not into the score.

## What the prototype showed (backup copy of 2026-12-01, counts only)

- **The memories:**
  - 60 keep-leaning memories are live.
  - Every memory row stores `metadata.title`, but about half store it empty. Many of those still
    mean one specific title ("the show", "both titles"). The subject was lost at write time.
    Rule 11 of the chat extraction prompt now rejects such memories, but older ones remain.
- **Aspects:** extracted by hand for the prototype (see "What went wrong tonight"). 38 aspects
  carry beyond their title:
  - 14 franchise
  - 6 person
  - 14 theme
  - 3 style
  - 1 genre
- **Matched against the library** (about 9,200 movies and series):

  | kind | titles matched (median / max) | quality on inspection |
  |---|---|---|
  | franchise | 1 / 20 | exact: the films of a franchise, the series of a universe. 3 found nothing: not in the library, or the collection is named differently. |
  | person | 8 / 11 | exact: the actor's films in the library |
  | theme | 138 / 361 | right topic, but broad: one theme reaches hundreds of titles |
  | style | 190 / 695 | broader still |

- **On the 71 pending proposals:**
  - 8 would carry an aspect: 1 person, 5 theme, 4 style.
  - The person match is a real catch that the current method misses: a film with an actor the
    owner named as a reason to keep.
  - The theme and style matches are plausible topics, too broad to be verdicts.
- **Franchise by name is fragile.** One franchise was not found because its collection has a
  different spelling. Resolve the franchise through the **subject title's own collection id**
  (Radarr reports it for 1,438 of 5,940 movies, 317 collections with two or more films owned),
  not through the name.
- **Qualifiers matter.** A franchise aspect that prefers the original of a series must not
  protect its spin-off. An aspect needs an optional `except` / `only` note.

## LLM extraction test (2026-12-02, curator model, 100 statements)

The input was 60 keep-memories and 40 distinct delete reasons. The run took 37 minutes with no
parse errors; each call is capped at 450 output tokens, because without a cap the model ran to
the end of its context. What the owner's read of the output shows:

- **Good:**
  - Title-only reasons stay with their title: a request from someone, a personal memory,
    "already watched", "for now".
  - Franchises and people are named correctly, in both directions: a franchise to keep, and a
    franchise to drop.
  - Intensity follows the wording: swearing and "never" come out strong.
- **Generalisable delete reasons exist:**
  - About a dozen of the 40: subgenres, formats and subjects the owner does not want, worded
    the same way across several titles.
  - Most delete reasons are plain verdicts ("sounds dull") and stay with their title,
    which is right.
- **Needs a validation layer:**
  - **Empty values:** "the franchise" with no subject. Drop them.
  - **Vague quality words as general aspects** ("well made", "high quality", "story",
    "exceptional acting"): about a third of the general style aspects. They would match
    everything. A quality judgement is no aspect: rule in the prompt, and a short check list in
    code.
  - **Inverted polarity on "lacks X":** "lacks suspense" came out as a drop aspect
    "suspense". Rule: what a title lacks is a keep aspect for that quality.
  - **Persons that are not persons:** a character, a car, "lead actor" without a name. A person
    must resolve in the credits index, else it becomes a theme or is dropped. Two names in one
    value must be split.
  - **Qualifiers missed:** "likes one version, not this one" came out as a drop of the whole
    franchise.

## Owner's decisions (2026-12-02)

- **Theme and style:** a small nudge by default. An explicit, strong statement ("hates
  <a subgenre>") counts as a real statement: the aspect's **intensity** (mild / clear / strong) scales
  its weight, and a strong one may move the score like an identity-grade aspect. Its breadth
  still matters: it must match a clearly defined set (a genre, a theme the titles carry).
- **Delete reasons are used as well:** polarity `drop` aspects push matching titles up the
  deletion list.
- **A night job reads them:** a custodian MODEL task, "Keep and delete reasons". It runs only
  while the card is free, as every model task does, and does the following:
  1. it extracts aspects from new keep / delete statements;
  2. it works through the backlog: about 500 deletions that only say "deleted via in-chat
     discussion" have their reasons in the discussion thread (`deletion_proposal:<id>`). The
     existing debate-outcomes job already reads those threads, so this extends it;
  3. it consolidates: the same drop reason given nine times becomes one strong aspect, not nine
     weak ones.

## Data model

New table `keep_aspects`. Memories and principles stay as they are; aspects point to them.

| column | |
|---|---|
| id, user_id | |
| source_kind, source_id | `memory` / `principle` + its row id (provenance, "from a chat on ...") |
| kind | `title`, `franchise`, `person`, `theme`, `style`, `genre`, `format`, `social` |
| value | normalised name or 2-6 word phrase, English |
| scope | `this_title`, `franchise`, `general` |
| polarity | `keep` / `drop` |
| qualifier | optional: `only original`, `except spin-offs`, ... |
| subject_title, subject_ids | the title the statement is about: tmdb / tvdb / anilist / arr id, resolved from the library |
| ref_ids | resolved identity: collection id, person id / name key, AniList relation root |
| embedding_json | theme/style only, the phrase's vector (re-embedded on a model switch) |
| category | as now (NULL = any) |
| status | `active`, `shadow`, `superseded` (the owner said otherwise; kept with `invalid_at`) |
| created_at | |

## Write path

1. **Chat extraction:** the extracted item also carries the thread's anchored title as subject.
   The prompt asks for aspects (kind/value/scope/qualifier) next to the sentence, so one call
   does both.
2. **Deletion comment** ("Keeping: ..."): the subject is known exactly (the proposal's ids).
   The reason text goes through the same aspect extraction.
3. **Principles:** on activation, extract only identity-grade aspects (a principle that names a
   person or a franchise). Principles stay the judge's law as they are, ranked per title since
   #407.
4. **Resolution:** after extraction, resolve ids from local data only:
   - subject title → ids from the library (title + category);
   - person → the credits index (`media_credits.name_key` / `person_id`); a person the index
     does not know is downgraded to a theme;
   - franchise → the subject's collection id (Radarr) or its AniList relation root.
5. **Backfill:** a custodian task, once. It covers about 60 memories and the active principles,
   runs on the curator host when the card is free, and leaves its results in shadow until
   Phase B.

## Matching at scan time

- **title:** the candidate's ids or exact title ∈ `subject_ids`. Full weight, as now.
- **franchise:** the candidate's collection id / AniList relation root = `ref_ids`. For series
  without either, a normalised title prefix of the subject. Respects `qualifier`.
- **person:** the candidate's credits contain `ref_ids.person`.
- **theme / style:** the cosine of the aspect phrase against each of the title's theme phrases
  (the phrase index already holds them, one point per phrase). The phrase threshold is calibrated
  per embedding model, ~0.80 on nomic. Weight goes **down with breadth**: an aspect that matches
  400 titles says less than one that matches 20.
- **genre:** the arr genres, smallest weight, only from an explicit "values the genre" statement.
- **format, social:** not matched here. Format rules are principles for the judge; social maps to
  the household signal that already exists.

## Scoring and "Why?"

- **Identity grade:**
  - title up to 45, franchise up to 30, person up to 20 (cap 45 total, as now).
  - "Why?" names the aspect and its source, for example "You value this actor's work (you said
    so in a chat on 14 Oct)". Such a label carries a person or franchise name the owner gave
    themselves; it is never in public text.
- **Topic grade:**
  - at most ~10 points, breadth-weighted.
  - Passed to the judge as OWNER SIGNALS with ids. The judge answers which ones apply (one more
    field in its JSON), and only those show under "Why?".
  - The judge prompt change needs a before/after bench (tone/curator bench), as every prompt
    change does.

## Lifecycle: decay, reinforcement, contradiction

### Today

- **Weekly decay** (`scheduler.job_memory_decay`): every memory older than 90 days loses 15 % of
  its importance per week, down to 0.1. The rule is the same for every memory type and ignores
  whether a memory was confirmed since. An explicit "keep everything of this franchise" therefore
  fades after a few months, while chatter ("asked about X") stays at the floor forever.
- **Contradiction:** a new memory supersedes an older one (`resolve_memory_conflicts`); it is
  kept, not deleted. Principles have a novelty check and `times_reinforced`.
- **Retrieval:** chat retrieval gives memories a recency boost for their first 7 days.

### The 2026 state of the art

- **Type-conditioned decay instead of one global rate:**
  - FadeMem keeps two layers, slow for important memories and fast for the rest.
  - A 2026 per-memory paper makes the rate depend on the memory's type.
- **Reinforcement:** use or confirmation raises retention (MemoryBank, Oblivion).
- **Forgetting as lower accessibility, not deletion** (Oblivion).
- **Contradiction resolved at write time:** compatible, contradictory, subsumes or subsumed
  (FadeMem).
- **Validity windows instead of overwrites:** Zep/Graphiti's bi-temporal facts get an
  `invalid_at`, so the history stays.

### Proposed for aspects

- **New fields:** `strength` (0-1), `last_confirmed_at`, `confirmations`, `invalid_at`,
  `invalidated_by`.
- **Decay by kind:**
  - An explicit identity-grade keep (title, franchise, person) does **not** decay with time. It
    ends only when the owner says otherwise (owner's decision 2026-12-02: no switch).
  - Topic grade (theme, style): half-life of about 6 months, reset by each confirmation.
  - Chatter memories (asked about, verification) stop being keep sources at all.
- **Reinforcement events,** all local and already recorded:
  - The owner keeps a proposal an aspect matched: strong +.
  - The owner rates or rewatches a matched title: small +.
  - The owner deletes, or agrees to delete, a title the aspect matched: −. After the second time,
    the bell asks: "You kept X for <aspect>, but deleted two titles with it. Still true?"
- **Contradiction:** a new aspect with the same kind and value and the opposite polarity sets
  `invalid_at` on the old one. Nothing is deleted; it is kept for the history.
- **Where it shows:** only under "Why?" on the card that it touches, with its strength and when
  it was last confirmed. There is no separate list (see UI).

## UI

Owner's decision (2026-12-02): **no new list and no switch.** The GUI must not grow another long
list. Aspects show only where they act:

- **"Why?" on a card:** the aspect that moved the score, with where it came from ("you said so
  in a chat on 14 Oct"). This is enough to see what Curatarr believes about this title.
- **Correction by saying so:** in a chat, or in the comment on Keep / Delete. The extraction
  reads "that no longer matters to me" like any statement. A contradicting aspect sets
  `invalid_at` on the old one; nothing else is needed.
- **The bell question** ("You kept X for <aspect>, but deleted two titles with it. Still true?")
  is the only push. It is rare, and answered in the bell.
- **Principles** keep their existing view in Curation. Memories get none.

## Phases (each with a measured before/after on a backup copy)

- **A: Table, extraction and backfill in shadow.**
  - The existing path keeps deciding.
  - A log line per scan says what the aspects would have done.
  - Check: the extraction quality on the 60 memories, read by the owner.
- **B: Identity-grade aspects move the score.** Keep-memories that resolve to title, franchise or
  person stop going through sentence matching. Built in #411:
  - points: title 45, franchise 30, person 20, genre 8; times 0.5 / 1 / 1.5 for mild / clear /
    strong; each direction capped at 45;
  - a title-only drop moves nothing, because that title was judged by a Keep or a Delete;
  - "Why?" names the reason and where and when it was said;
  - the judge gets the same lines as OWNER SIGNALS.
- **C: Topic aspects go to the judge with confirmation.** This includes the prompt bench. Built in #418:
  - matching: a stated theme or style against each title's theme phrases, phrase against phrase
    (`facets_of_parents`), threshold `aspect_phrase` (0.80 on nomic; gemma mapped linearly, not
    measured yet);
  - points: 8, times 0.5 / 1 / 2.5 for mild / clear / strong, so a strong statement counts like a
    person; the breadth guard applies;
  - "Why?" and the judge's OWNER SIGNALS carry them.
  - a theme said once, in the discussion of one title, stays with that title unless strong or
    repeated. Dry run on the 2026-12-03 backup: such rebuttals ("this argument does not hold
    here") had come out as general drops and pushed unrelated titles; after the rule, themes and
    styles move 10 of 150 pending films, series and anime, all by chat statements, none across
    the bar.
  - Still open: the judge confirming each one before it shows under "Why?". That changes the
    judge's answer format and needs the before/after bench.
- **D: Lifecycle.** Reinforcement from keeps, ratings and deletions, the bell question, and the
  correction by chat. Then the sentence-matching path for keep-memories goes away; principles
  keep their own retrieval.

## Open questions for the owner

1. ~~Do themes move the score?~~ Decided: a small nudge, and a strong explicit statement counts
   (see "Owner's decisions").
2. ~~Delete reasons?~~ Decided: yes, as `drop` aspects, worked through by a night job.
3. ~~Where does a list live?~~ Decided 2026-12-02: no list, no switch. Aspects show under "Why?";
   corrections are made by saying so.
4. ~~Do person and franchise aspects fade?~~ Decided 2026-12-02: they stay until the owner says
   otherwise.

## What went wrong tonight (prototype)

- **The extraction did not run.** The card was busy all night with another program's model.
  105 of 108 extraction calls to the loaded model waited and timed out.
- **A CPU-only retry still evicted that program's model.** Ollama keeps one model at a time
  there. My model was unloaded at once, and no further model calls were made.
- **What that means for the draft:**
  - The aspects in the prototype were extracted by hand. The LLM's extraction quality is still
    untested; it is the first check of Phase A.
  - Theme vectors were built from the phrase index's own phrases (anchor words), with no
    embedding call.

## Sources

- [Graphiti custom entity and edge types](https://help.getzep.com/graphiti/core-concepts/custom-entity-and-edge-types)
- [Graphiti: knowledge graph memory](https://neo4j.com/blog/developer/graphiti-knowledge-graph-memory/)
- [Mem0 vs Zep (Graphiti) compared](https://vectorize.io/articles/mem0-vs-zep)
- [Ramos et al., ACL 2024: scrutable natural-language user profiles](https://aclanthology.org/2024.acl-long.753.pdf)
- [MADRec, multi-aspect profiles](https://arxiv.org/abs/2510.13371?context=cs)
- [ProEx, profile extrapolation](https://arxiv.org/html/2512.00679v1)
- [When LLM-based user profiling adds value in production streaming recommendation](https://arxiv.org/pdf/2609.27183)
- [Textual explanations and critiques in recommendation systems](https://arxiv.org/pdf/2205.07268)
- [FadeMem: biologically-inspired forgetting for agent memory](https://arxiv.org/html/2601.18642v2)
- [Oblivion: decay-driven accessibility (arXiv 2604.00131)](https://arxiv.org/html/2604.00131v1)
- [FSFM: selective forgetting framework (arXiv 2604.20300)](https://arxiv.org/pdf/2604.20300)
- [Per-memory, type-conditioned decay (arXiv 2608.04746)](https://arxiv.org/pdf/2608.04746)
- [Memory in the age of AI agents: a survey (arXiv 2512.13564)](https://arxiv.org/pdf/2512.13564)
