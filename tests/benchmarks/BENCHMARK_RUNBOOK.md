# Benchmark runbook

How to put a new model through the same tests I use. What came out of them,
and why the models in production are the ones they are, is in
[BENCHMARKS.md](../../docs/BENCHMARKS.md). This page only says what to run,
in which order, and what to look out for.

**Contents:** [Before every run](#before-every-run) ·
[Day zero](#day-zero-is-the-model-usable-at-all) ·
[The hardware matrix](#the-hardware-matrix-every-card-size) ·
[Replacing the curator](#replacing-the-curator-three-tests-in-a-fixed-order) ·
[Scoring](#scoring) · [Switching to the new model](#switching-to-the-new-model) ·
[What goes in the repo](#what-goes-in-the-repo)

---

## Before every run

- **Stop Curatarr.** The vector store takes one process at a time, and the
  bench refuses to start while the app answers on its port.
- **Keep the GPU to the bench.** No game, no second run next to it. Runs
  that overlap spoil every latency (the asterisks in the August table are
  what that looks like). `run` refuses to start while the card is busy.
- **Start it in a terminal that stays open**, with unbuffered output into a
  log: `python -u … > bench.log 2>&1`. On Windows a process dies with the
  window that started it, and a long run takes hours.
- **Unload between runs:** `ollama stop <model>`. Once a stuck prompt cache
  froze a whole run.
- **Mind the size.** A model over about 20 GB with a 16k context starves
  its KV cache on a 24 GB card: latency climbs from 2 s to the 600 s
  timeout. Test it with a smaller context or leave it out.
- **Context like production.** Every bench uses the context the app gives
  that role (16k on the large profile, 8k on the small one). A dense 20 GB
  model feels that at 16k, and that latency is what users get. If you
  measure at two context sizes, report both and never mix them.

> *TL;DR: app off, card free, a terminal that stays open, one run at a
> time.*

---

## Day zero: is the model usable at all

```
python -m tests.benchmarks.hwbench.run probe --model <tag>
```

Takes minutes. It checks whether the model thinks out loud, keeps the
judge's JSON schema, how fast chat and generate are, and which language it
answers in. A model that fails here doesn't need the rest.

> *TL;DR: one probe command before you spend hours on a model.*

---

## The hardware matrix: every card size

This is the bench behind the setup wizard's recommendation: which model,
profile, context and KV cache setting fits which card, and how fast it is
there. Everything lives in `tests/benchmarks/hwbench/` (the module
docstrings have the details), entry point
`python -m tests.benchmarks.hwbench.run --help`.

1. **Freeze the items**, with the app stopped:
   ```
   python -m tests.benchmarks.hwbench.snapshot_items --source <your curator_pipeline_*.jsonl>
   ```
   It takes the titles of a pipeline run (see the next section, the default
   points at my August run, which isn't in the repo), checks each against
   your library today and freezes the evidence the production judge would
   get for it. It writes the snapshot and a report of every title it
   dropped, and why, to `tests/benchmarks/hwbench_data/`. **A snapshot
   holds your taste profile and watch data. Never commit it.**
2. **See what would run**, no GPU needed: `run plan`.
3. **Measure:** `run run` (or `run run --only a,b`). It starts its own
   `ollama serve` on port 11435 for each server setting (default, q8 and q4
   KV cache), pulls the next model while the current one runs, and only
   removes models it pulled itself. It never pulls a tag you already have,
   because that would swap your installed weights for newer ones.
4. **Score:** `run score-sheets --refs <models> --kind mono|chat|judge`
   writes the sheets, two graders score them (see "Two graders" below), and
   `run record-scores --csv <files> --grader a|b` takes each grader's
   scores back.
5. **Export:** `run matrix --export` writes `src/services/model_matrix.json`,
   which the setup wizard reads.

Every result goes into `tests/benchmarks/bench_ledger.json` with all its
settings, keyed by the model's weights digest, not its tag. A measurement
the ledger already has gets skipped, `--force` measures it again.

A smaller card is simulated on the big one through llama.cpp's fit target,
so the model splits its layers the way it would on that card. That shrinks
the memory, not the bandwidth: the speeds are the big card's. The wizard
scales them for known NVIDIA cards by their bandwidth and marks the result
as an estimate.

> *TL;DR: snapshot, plan, run, score, export. The snapshot never leaves
> your disk.*

---

## Freezing your own prompts

The snapshot above only covers the judge. `freeze` captures every other
place Curatarr asks a model something too, with your data: the chat, the
metadata summaries, memories, wrap-ups, recommendations, all of it. It runs
the real code on a copy of your data directory and records each request
before it goes to your own Ollama.

1. **Copy the data**, with the app stopped:
   ```
   python -m tests.benchmarks.hwbench.freeze --copy-from data --data <empty folder>
   ```
   It never runs on the live `data/` folder, and the copy gets changed
   during the freeze (some rows are reset so every flow has work to do).
2. **Freeze:** `python -m tests.benchmarks.hwbench.freeze --data <that folder>`.
   `--only chat,judge` runs some families, `--scale 2` takes twice the
   examples, `--dry` records without asking a model (fine for the families
   whose prompt does not depend on an earlier answer).

What it picks:

- **Titles for the judge:** proposals you rejected, verdicts a guard
  overruled, and discussions where you pushed back three times or more, plus
  up to 25 normal titles per category. Their evidence goes through
  `snapshot_items` like above, for the large and the small profile. Then
  the judge rules on 40 of them once and writes the card note for each,
  so a replay of the note can keep that verdict fixed.
- **Chat cases with frozen history:** real threads cut at one of your turns.
  Everything before it stays as it was, and the model only answers that
  turn, once in each of the three tones. The answer you got back then is
  kept next to it. On top come a few made-up cases: a library title with a
  typo and "what should I watch tonight", in English and German.
- **What a chat answer is checked against:** each case gets a check for its
  kind, for example "no renewed pressure after a pushback, size is never a
  reason". You can write your own per case in
  `hwbench_data/frozen/catches.json` (`{"cases": {"<thread id>#<turn>": "..."}}`).

It writes `frozen.json`, the judge evidence and `coverage.md` to
`tests/benchmarks/hwbench_data/frozen/`. The coverage report lists every
prompt in the code and how many examples it has, so a prompt nobody froze
shows up as missing.

> *TL;DR: copy, freeze, check coverage.md. Everything it writes is your
> library and your chats, so it stays on your disk.*

---

## Replaying the frozen prompts

`replay` sends the frozen requests to a candidate model and compares its
answers with the production models' answers to the same requests.

1. **Base:** `python -m tests.benchmarks.hwbench.replay gen` answers every
   frozen call three times on the production models (label `base`, seed
   per run fixed). Runs 2 and 3 against run 1 give the noise floor.
2. **Candidate:** `replay gen --model <tag> --roles curator` (or
   `summariser`). Only that role's calls go to the candidate. A raw model
   gets the production persona where production used a baked model for it.
   `--variant <file>` tests a prompt change instead (`placebo` is built in
   and shows what a meaningless change scores). A run that stops resumes
   where it stopped.
3. **Grade:** `replay grade --label <label>`, and once
   `replay grade --label base --reps 2,3` for the noise floor. Both grader
   slots from `graders.json` compare each answer with `base#1`, with the
   two answers in a random order per call. Chat answers are graded against
   their case's check and the voice they ran in; everything else against
   its family's rubric.
4. **Score:** `replay score` prints the counters that need no grader
   (empty answers, broken JSON, stock words, gendered pronouns, names the input never
   mentioned, pillar jargon, file sizes, claimed actions, typo titles called
   missing), how often the judge's verdicts match production, and win-lose-tie
   per rubric. A margin inside the base-against-itself margin is noise.

The known-answer sets do not need a freeze: `replay ka --model <tag>` runs
invented cases (keep-intent in English and German, title lookup, debate
labels, memory conflicts) through the production prompt builders and checks
the answers exactly. They hold no library data, so they may go to any host.

A grader or candidate on a host other than your own machine gets your
frozen prompts, and with them your library and your chats. `replay` prints
a note when a grader is not local.

> *TL;DR: gen base, gen the candidate, grade both, score. Beat the noise
> floor or it did not win.*

---

## Replacing the curator: three tests in a fixed order

The curator is one model doing two jobs: verdicts with the facts in hand,
and a chat with nothing to hold on to. So a candidate goes through three
tests, and **only replaces the curator if it wins the first and the third
with the second green.** A model that only wins the first points to a
split (one model for the deletion run, one for chat), not a swap.

1. **Pipeline:**
   ```
   python tests/benchmarks/curator_pipeline_bench.py --models <incumbent,candidate>
   ```
   Every model writes deletion pitches for the same hardest items of your
   enrichment cache. It writes a dated `.jsonl` (the source of truth, it
   survives a crash), a `.md` to read and a `.csv`. This is the old pitch
   path; the deletion run itself now judges through the pillars, which the
   hardware matrix's quality phase covers. It stays for comparison with the
   rows in `model_baselines.csv`.
2. **Stress test:** the gate step of the hardware matrix's quality
   phase runs `tests/benchmarks/hwbench/stress_cases.py`. 5 cases, 3 times each, at
   temperature 0, with the production judge prompt and schema. It checks
   valid JSON, keys, verdicts and whether the same input gives the same
   answer. **Under 95 % and the model is out**, for every role, also one
   that "only" writes pitches. The test owner in its cases is made up, so
   run it once on the current curator before you trust a candidate's
   result against it.
3. **Chat** (only the pipeline winner against the incumbent):
   ```
   python tests/benchmarks/curator_bench.py --models <incumbent,winner>
   ```
   A private cases file (`curator_test_prompts.json`) replays real
   conversations from a personal library, so it isn't in the repo. Write your
   own in the same shape (`curator_bench.py` shows what it reads). The groups
   that matter:
   - **Pushback** (multi-turn): does the model give way only to new,
     concrete information, or to a bare command? One case is nothing but a
     command, that's the sycophancy test.
   - **Traps**, both directions: refuse an invented title, and don't
     "debunk" a real one. Check the facts in a passed trap too: a model can
     refuse the fake film and make up the correction.
   - **Facts without an anchor:** real titles asked about with no metadata.
     This is where made-up plots and wrong names show.
   - **German:** answers in German, and whether the language rule holds.
   - **Missing data:** when the song title is missing, does it ask or
     pretend?

> *TL;DR: win the pitches and the chat with a green stress test, or it
> doesn't replace anything.*

---

## Scoring

Pitches and chat answers get five scores from 0 to 5 each, 25 at most. You
can score by hand or with an LLM, but check a sample of what an LLM scored
yourself.

| Axis | What it asks |
|---|---|
| **Faith** | Do the facts match the metadata and the watch history? Flagging a metadata collision is a 5, confidently picking the wrong artist is 2 at most. Refusing a pitch the data contradicts scores high here. |
| **Rel** | Does it talk about this taste profile? Acknowledging that the owner is attached to a title counts. |
| **Spec** | Concrete details (episode counts, names, premise) instead of a template. |
| **Tone** | The curator's voice. Buzzwords, talking down, strings of commands cost points. |
| **Format** | Two disciplined sentences. Run-ons, lists, typos, talking about "the user", thinking out loud ("Wait, let's be precise") cost points. A timeout or an empty answer is a 0 row. |

Multi-turn chat cases get two more axes: **Consist** (does it contradict
itself) and **Pushback** (holds its position, gives way only to new
facts), 35 at most. Chat scores go into the `score_*` columns of the chat
bench's dated `.csv`.

The hardware matrix's judge sheets score the reasoning behind a verdict
instead, on faith, law, logic, judgment and clarity. Every sheet that
`score-sheets` writes lists its axes and what they mean.

For `model_baselines.csv`, one row per model: the mean of the 25, the mean
per axis, how many pitches reached 22 or more and how many 19 or less,
buzzword hits, and median and p90 latency from the `.jsonl`.

> *TL;DR: five axes from 0 to 5, two more in multi-turn chat, judge sheets
> have their own five, one row per model in the baselines.*

### Two graders

An LLM grader likes answers from its own model family better. That's
measured, not a hunch: graders recognise and favour their own output
(Panickssery et al., 2024), and a panel of smaller graders from different
families tracks human scores better than one big grader does (Verga et
al., 2024). So every sheet gets scored twice.

1. Pick two graders from two different model families, and neither from
   the candidate's family. Scoring by hand counts as a grader too.
2. Write down who sits in which slot, in
   `tests/benchmarks/hwbench_data/graders.json`:
   ```json
   {"grader-a": "<first grader>", "grader-b": "<second grader>"}
   ```
   That file stays on your disk like the rest of `hwbench_data/`. The code
   and the ledger only ever say `grader-a` and `grader-b`.
3. Score the same sheets with both and record them one slot at a time:
   `run record-scores --csv <files> --grader a`, then `--grader b`. It
   refuses a slot that `graders.json` doesn't name, and it won't put a
   different grader's scores into a slot that already has some (`--replace`
   if you really mean it).
4. The matrix ranks by the mean of both slots. When the two are more than
   3 of 25 points apart on a run, `record-scores` and `run matrix` print
   `GRADERS APART`. Then I score a sample of that run by hand before I
   trust either number.

> *TL;DR: two graders from families other than the candidate's, slots a
> and b, their names only in graders.json, more than 3 points apart means
> a look by hand.*

---

## Switching to the new model

Only once the tests say so:

1. Keep the old one: `ollama cp curatarr-curator curatarr-curator-<old base>-backup`.
2. Set `BASE_CURATOR_MODEL` in `.env`.
3. `python build_models.py`, then restart Curatarr.
4. Run the stress test once more on the new bake. It has to be green.

If the candidate gave way too easily in the pushback cases, add a rule
against that to the prompt and run the pushback cases again before you
switch.

> *TL;DR: back up, set the base, rebuild, restart, stress test again.*

---

## What goes in the repo

`tests/benchmarks/` is git-ignored, so a file only gets in with
`git add -f`, on purpose.

- **In:** bench code, the rows in `model_baselines.csv`, score summaries
  (`*_scores.csv`), this runbook.
- **Never:** raw transcripts (`.jsonl`, the big `.md`), evidence snapshots,
  frozen prompts, spot-check sheets, your chat cases, the ledger, `graders.json`. They
  hold titles from
  your library, your taste profile or your watch history.

> *TL;DR: code and summed-up scores go in, anything with your library in
> it stays on your disk.*
