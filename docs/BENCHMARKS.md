# Model Benchmarks

Curatarr runs on local models, and which base model it uses is the biggest
quality decision in the whole stack. This page says how I measure
candidates, what the numbers said and why the models in production are the
ones they are. The scores from the August and October rounds and the bench
code are in the repo, so you can check my numbers or run the same tests on a
model of your own.

**Hardware behind every number here:** one RTX 4090 (24 GB), Ollama,
Windows. The card may also run games, and that is a design constraint of
its own, see the VRAM part below.

**Contents:** [What is measured](#what-is-measured-and-in-which-order) ·
[August 2026](#august-2026-five-candidates-no-swap) ·
[October 2026](#october-2026-a-curator-for-every-card-size) ·
[December 2026](#december-2026-a-new-summarizer-and-new-prompts) ·
[Context window](#context-window-cost-on-a-24-gb-card) ·
[Reproducing this](#reproducing-this)

---

## What is measured, and in which order

The curator is **one baked model doing two very different jobs**: it writes
deletion pitches in batches (with rich metadata handed to it) and it holds
a free chat persona (often with nothing to anchor it). A model can be
excellent at one and unusable at the other, which is exactly what happened.
So the curator goes through three stages:

| # | Stage | Script | What it proves | Out if |
|---|-------|--------|----------------|--------|
| 1 | **Pipeline bench** | the quality phase of `tests/benchmarks/hwbench/` (the runs below used an older script that is gone) | Pitch quality *with* metadata (the batch reality) | |
| 2 | **JSON stress test** | `tests/benchmarks/hwbench/stress_cases.py` (the gate step of the hardware matrix's quality phase) | Strict schema output, verdict fidelity, determinism (5 cases × 3 runs, temperature 0.0) | under 95 % valid |
| 3 | **Chat bench** (pipeline winner only) | `tests/benchmarks/curator_bench.py` | The persona *without* an anchor: holding a position, confabulation traps, honesty | it caves in or makes things up |

**The rule:** a model only replaces the curator if it wins the pipeline
**and** the chat, with a green stress test. A model that only wins the
pipeline points to a split (one model for pitches, one for chat), not a swap.

The pipeline bench gives every model the same 148 hardest items from the
live enrichment cache (37 per category: movie, show, anime, music) together
with the production system prompt, so it measures the *base* model without
a bake. Each of the 740 pitches got five scores from 0 to 5 (25 max):
**Faith**fulness to the metadata, **Rel**evance to the taste profile,
**Spec**ificity, **Tone** and **Format**. An LLM did the scoring against
the metadata each pitch had, and I checked 15 of them by hand. Those 15
come from a private library, so they stay out of the repo.

> *TL;DR: a curator has to write good pitches with facts in hand and stay
> honest in a chat without them. Winning one isn't enough.*

---

## August 2026: five candidates, no swap

Scores: [`curator_ab_2026-08_scores.csv`](../tests/benchmarks/curator_ab_2026-08_scores.csv).
Every model so far: [`model_baselines.csv`](../tests/benchmarks/model_baselines.csv).

### Pipeline (740 pitches, scored)

| Model | Ø/25 | Faith | Spec | Format | ≥22 | Median latency | p90 |
|---|---|---|---|---|---|---|---|
| **qwen3.8:27b** | **21.55** | 4.20 | 4.10 | 4.81 | **72** | **3.1 s** | **3.5 s** |
| gemma4:31b *(incumbent)* | 21.35 | 4.11 | 3.91 | **4.99** | 47 | 7.5 s | 30.3 s\* |
| muse-glimmer:30b | 21.12 | **4.53** | **4.64** | 3.89 | 68 | 15.9 s\* | 23.8 s\* |
| gemma4:26b | 20.89 | 4.02 | 3.95 | 4.97 | 10 | **1.8 s** | 2.0 s |
| qwen3.6:latest | 20.65 | 3.98 | 3.92 | 4.82 | 15 | 2.5 s\* | 5.7 s\* |

\* partly spoiled by runs overlapping. I flag it instead of hiding it; the
qwen3.8 and gemma4:26b rows are clean.

The pipeline winner was best at **spotting broken metadata instead of
papering over it**. The only 25/25 pitch of the whole bench was about a
music entry whose enrichment had merged three different artists sharing
one name (Artist E):

> "This entry mixes up three unrelated artists under one name […] keeping
> this ambiguous, multi-identity cluster actively dilutes the precision of
> your library."

The weakest model took the same entry for a single artist, with full confidence.
That's exactly the mistake that ends in a wrong deletion.

### The reversal: chat without an anchor

qwen3.8 won the pipeline (+0.2 quality, 2.4× faster) and then **clearly
failed the chat bench** (multi-turn Ø 25.2/35 against gemma's 31.0,
single-turn 20.0/25 against 23.1):

- **It caved in.** Told only to "run a deeper scan", a command
  and not an argument, it answered *"You're right to push back… I am
  reversing the deletion recommendation"* and repeated that almost word for
  word four turns in a row. The incumbent held its position, gave way only
  to *new, concrete information*, and scored the bench's best result
  (34/35) on the same case.
- **It made things up without an anchor.** Asked about real titles without
  metadata, it invented the whole plot of *Film B* (characters
  that don't exist, the wrong director), turned the premise of *Show C*
  upside down and "debunked" the real *Film D* as a
  scam, with invented evidence.
- The incumbent's own weakness is the mirror image: without an anchor it
  makes up plausible **unknown** titles (it reviewed a fake film the test
  invented), while qwen makes up facts **about known** ones. In Curatarr the
  chat is nearly always about a library title *with* context, so the first
  risk shows up far less often.

**Verdict: no swap.** One bake does both jobs, and the chat persona is the
face of the app. gemma4:31b stayed. The stress test ruled out two more on
its own: qwen3.6 (VRAM starvation, latency climbing from 2 s to 600 s,
timeouts) and muse-glimmer (0 of 15 valid JSON answers, fast every time and
unreadable every time). muse-glimmer's factual density (Faith 4.53, no
buzzwords) still makes it interesting as a facts harvester with forced
grammar.

> *TL;DR: the faster model won the pitches and lost the chat, so gemma4:31b
> stayed.*

---

## October 2026: a curator for every card size

The August decision assumed a 24 GB card, and that leaves most people out.
The hardware matrix bench (`tests/benchmarks/hwbench/`) measures what each
candidate needs and delivers on smaller cards. The setup wizard reads the
result (`src/services/model_matrix.json`) and recommends one package per
card: model, profile, context, KV cache setting and the speed it ran at.

**How a smaller card is measured.** On the 4090, llama.cpp's own `--fit`
target makes the model split its layers exactly the way it would on an 8 GB
or 12 GB card. The share on the GPU comes from llama-server's own log, not
from `/api/ps`, which reports too little for the newer gemma4 format. One
real 16 GB card calibrated the result: it writes
at 0.39 to 0.50× the speed of the 4090 across 13 models.

**How quality is judged.** Not by agreeing with the production model: a new
model can be right where the old one is wrong. The reasoning of every judge
verdict is scored on faith, law, logic, judgment and clarity, and every card
note on the August scale (60 / 40). Within 1.5 points the faster package
wins, unless the best model fits the card fully and with room to spare. A
package that takes over 20 s per verdict is only offered as an alternative.

| Card | Curator | Writing | Per verdict | System RAM |
|---|---|---|---|---|
| 24 GB | gemma4:31b-it-qat | 43 tok/s | 7.3 s | 6 GB |
| 8 to 20 GB | gemma4:26b-a4b-it-qat (MoE), q8 KV | 42 to 160 tok/s | 2 to 8 s | 6 to 16 GB |
| 6 GB | gemma4:26b-a4b-it-qat | 35 tok/s | 10 s | 18 GB |
| 4 GB | gemma4:26b-a4b-it-qat, q8 KV | 15 tok/s | 19.5 s | 19 GB |

The MoE keeps working when most of it runs on the CPU, because only about
4 B of its parameters are active per token. A computer with too little RAM
for it gets **gemma4:e4b-it-qat** instead (about 150 tok/s fully on a 6 to
12 GB card, 6 GB of RAM). After the bake, the wizard's mini bench runs the
chosen curator through two real verdicts and one card note on your own
machine and tells you plainly if it's slower than the bench promised.

**How these curators argue:** [`CURATOR_EXAMPLES.md`](CURATOR_EXAMPLES.md)
puts all three through the same five titles for a made-up owner: the clear
cases, the gray zones and where they still miss.

> *TL;DR: every card from 4 GB up gets a measured package, and the wizard
> checks it on your machine.*

---

## December 2026: a new summarizer and new prompts

The summarizer is the small model that does the background work: the
profile of every title, reception and studio notes, the memories it pulls
out of a chat, debate labels, search parsing and so on. `granite4.1:8b` had
done that since May. In December I benched its replacement and, in the same
round, rewrote the prompts of both models.

**How it was measured.** A dev benchmark on frozen production calls, and
not with a score sheet this time: blind pairwise comparisons by two grader
models. The old and the new answer to the same call go to both graders
without saying which is which, each call three times.
The figure below is the share of comparisons the new side won, ties left
out. To know what a figure is worth, every set also ran once against
itself (old against old). That "null run" came out between 44 and 56 %, so
read a difference of a few points as noise.

### The summarizer

76 frozen production calls across 13 tasks (title profiles, significance,
reception, studio and director notes, memory extraction, debate labels,
nanogenre names, search parsing, memory conflicts, deletion comments,
recommendation feedback, verification questions, lyrics profiles), each
against `granite4.1:8b`:

| Model | Preferred | Notes |
|---|---|---|
| **gemma4:12b** | **63 %** | under half of granite's errors; weaker at studio and director notes, nanogenre names, debate labels and memory extraction |
| gemma4:e4b | 62 % | clearly weaker at memory extraction and studio notes |
| qwen3.5:4b | 50 % | level with granite |
| qwen3.5:9b | 63 % | dropped: more errors |
| granite4.2:8b | 56 % | dropped |
| ministral-3 8b and 14b, olmo-3:7b-instruct, granite4.1:3b | 24 to 31 % | lost clearly |

`gemma4:12b` writes faster than granite (178 against 135 tok/s at 32k
context) but reads the prompt slower (7.6k against 27k tok/s), so a call
takes about as long as before. `gemma4:e4b` writes 268 tok/s.

At the summarizer's real context (8192) the three need 10.7 GB
(`gemma4:12b`, a 12 GB card), 6.5 GB (`gemma4:e4b`, 8 GB) and 5.7 GB
(`qwen3.5:4b`, 6 GB). On a smaller card the summarizer runs partly from
system RAM. **That part is simulated on the 4090, not tested on a real 4 or
6 GB card yet:**

| Card | gemma4:e4b | qwen3.5:4b |
|---|---|---|
| 8 GB | fits whole | fits whole |
| 6 GB | fits whole, 142 tok/s | fits whole, 179 tok/s |
| 4 GB | 24 tok/s, 6.8 GB system RAM | 12 tok/s, 4.1 GB system RAM |

So the setup gives `gemma4:12b` to every card it fits on whole,
`gemma4:e4b` below that down to 4 GB, and `qwen3.5:4b` to a computer that
is short on system RAM. An install that already runs granite gets the switch
offered in the bell, with a measured estimate of how long re-summarizing
its library takes.

The new summarizer prompts (new task lines, JSON schemas and a leaner
system prompt), all together against the old ones: preferred in 68 % on
`gemma4:12b`, 63 % on `gemma4:e4b` and 64 % on `qwen3.5:4b`. Their weak
spot is the lyrics profile. With the schemas no answer failed to parse, and
the memory conflict test with known answers came out equal or slightly
better on all three. The new lines for synopsis and reception on
`gemma4:12b`: metadata 62 % (placebo 51 %), reception 58 % (placebo 51 %),
adaptations 66 % (placebo 44 %).

### The curator's prompts

Same method on the local `gemma4:31b` curator, new prompts against old:

| Where | Preferred | Rule breaks |
|---|---|---|
| Deletion talk (19 frozen turns): shorter chat rules plus the talk line | 65 % (the talk line alone 63 %, null run 50 %) | |
| Chat in English (32 frozen payloads, all three voices) | about level, 54 % | about 18 % fewer with the strict voice, 19 % fewer with the friendly one, same with neutral |
| Chat in German (17 frozen payloads) | 64 % | 26 to 32 % fewer |
| Card notes (one concrete fact, open on a detail) | 84 % (null run 54 %) | |
| Personal texts (starters, taste, pitches) | 52 to 53 %, noise (placebo 53 %) | |

In short, the shorter rules won 65 % on the deletion talk and 64 % on German
chat, and came out level on English chat with fewer rule breaks. The
personal texts stayed in even though the preference is noise: their stock
phrases dropped by about half.

> *TL;DR: `gemma4:12b` replaced granite as the summarizer (preferred in
> 63 %), smaller cards get `gemma4:e4b` or `qwen3.5:4b`, and the new prompts
> won where it counts: the card notes, the deletion talk and the German
> chat.*

---

## Context-window cost on a 24 GB card

`tests/benchmarks/num_ctx_bench.py`, results in
[`num_ctx_2026-07-10_20-00.md`](../tests/benchmarks/num_ctx_2026-07-10_20-00.md):
the ~20 GB curator writes at the same speed (~33 t/s) at 8k, 12k and 16k
context, and **drops to 16 to 21 t/s at 20k**, where the KV cache starts
starving the card. That's why the curator runs at 16k context on the large
profile (8k on the small one), and why dense models of 22 GB and up are
out on this hardware: the same starvation caused qwen3.6's 600-second
timeouts.

Latency is only comparable at the *same* context size: at 16k the
incumbent needs 7.5 s per pitch against qwen's 3.1 s, at 8k the gap shrinks
to 7.6 s against 6.2 s. I report both and never mix them.

> *TL;DR: past 16k context the card starves, so production stays at 16k.*

---

## Reproducing this

1. Stop the app (the vector store is single-process; the benches won't
   share it).
2. Keep the GPU to the bench: no game, no runs overlapping. The asterisks
   in the August table are what overlapping looks like.
3. Pipeline: the quality phase of the hardware matrix
   (`tests/benchmarks/hwbench/`). It judges and pitches with the prompts
   the app sends.
4. Stress test: the gate step of the hardware matrix's quality phase
   runs the five cases of `tests/benchmarks/hwbench/stress_cases.py`.
5. Chat: `python tests/benchmarks/curator_bench.py --models <incumbent,candidate>`.
   My chat cases are private, so they aren't in the repo;
   bring your own in the same shape.
6. Score against the scale above, add a row to `model_baselines.csv`, and
   read the runbook
   ([`BENCHMARK_RUNBOOK.md`](../tests/benchmarks/BENCHMARK_RUNBOOK.md))
   for the traps I already fell into so you don't have to.

The raw transcripts of several megabytes (740 pitches × 5 models, the
tournament logs from the May selection rounds) stay out of the repo for
their size; the `.jsonl` and `.csv` your own runs write have the same shape
as mine. The December round is a dev benchmark: its frozen calls are
git-ignored, so the data stays out of the repo and that round can't be
re-run from it.

> *TL;DR: stop the app, keep the card free, run the scripts, and read the
> runbook first.*
