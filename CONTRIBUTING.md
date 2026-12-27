# Contributing

Curatarr started as my own project and went public later. Issues and pull
requests are welcome. I go through every change myself before it gets in,
so it can take a bit.

**Contents:** [Dev setup](#dev-setup) ·
[Tests](#tests) ·
[Dependencies](#dependencies) ·
[Pull request titles](#pull-request-titles) ·
[Style](#style) ·
[AI help](#ai-help) ·
[License](#license)

## Dev setup

You need Python 3.12, Git and a running [Ollama](https://ollama.com) with
enough VRAM for the base models. The LLM features need it. Without the
optional metadata keys the app still runs, it just knows less.

```bash
git clone https://github.com/Randomname653/Curatarr.git curatarr
cd curatarr
python -m venv venv                  # Windows: py -3.12 -m venv venv
source venv/bin/activate             # Windows: venv\Scripts\activate
pip install -r requirements.txt
python build_models.py               # pulls the base models, builds the curatarr-* tags
python -m uvicorn src.main:app --reload --reload-dir src
```

Open `http://localhost:8000` and the setup wizard writes `.env` for you. If
you'd rather do it by hand, copy `.env.example` to `.env` and fill in the
Plex and Ollama sections before the first start. On Windows, `start.bat`
does all of this in one go.

That command only listens on `127.0.0.1`. On a headless machine, a VM or
WSL2, add `--host 0.0.0.0` so another browser can reach it, and type the
setup code from its console when the wizard asks for it.

Backend changes reload the server. The frontend is plain static files, so a
browser refresh picks up anything you change in `frontend/`.

> *TL;DR: Python 3.12, Git and Ollama. Clone, make a venv, install, build
> the models, start uvicorn with `--reload`. The setup wizard does the rest.*

## Tests

Every suite is a plain script. Run them with the venv's Python:

```bash
python tests/run_all.py          # the whole battery, one suite per CPU (CI runs exactly this)
python tests/run_all.py --serial # one at a time (-j4 / CURATARR_TEST_JOBS=4 to choose)
python tests/test_<name>.py      # one suite
python tests/run_all.py --for wrapup_facts          # every suite that exercises a module
python tests/run_all.py --for wrapup_facts --list   # ...or just name them
```

Some suites carry the name of the 2026 audit they came from
(`loop_free_g3`, `fail_closed_s2_g1`, `silent_failures_r3_*`), because the
audit docs point to them as evidence. `--for` tells you where a module is
tested, whatever the suite is called.

No suite touches your `data/` or `.env`. Each one gets its own temp
database, vector store and caches, and the run fails if a suite still
writes to `data/` (`--serial` tells you which one). So you can run the
battery while the app is running.

How new tests look:

- `from _harness import app_db, check` is the first import. It sets up the
  temp stores. `app_db()` gives you the app's own migrated database.
- Check with `check(name, cond)` or `check.table(...)` and end with
  `check.done()`. `tests/test_vector_reconcile_live.py` is a good example.
- Call the code instead of grepping its source.
  `tests/test_source_grep_ratchet.py` only lets the number of source-text
  checks go down.
- No function over 300 lines. `tests/test_function_length_ratchet.py`
  lists the ones that still are; they may only shrink. Cut a long one into
  named steps, with a characterisation test first.
- A helper lives in one place. `tests/test_copied_helpers_ratchet.py` stops
  new copies of a function and new patterns that keep only a-z and 0-9
  (they turn a Japanese or Cyrillic title into nothing).
- A background task starts with `bg_tasks.track_task`, blocking work goes
  through `run_read`, `run_write` or `run_chroma`.
  `tests/test_background_work_rules.py` checks both.
- In-memory databases come from `_checks.memory_engine()` (foreign keys on,
  loop guard installed), never a bare `create_engine("sqlite://")`.
- Wait for a condition with `wait_until`, not a guessed sleep.
- A bug that showed up on a real install becomes a fixture, with made-up
  data.

Two more helpers:

| Command | What it does |
|---|---|
| `python benchmark.py` | Measures how fast a candidate Ollama model runs (the full harness is in `tests/benchmarks/`) |
| `python scripts/make_icon.py` | Renders the app icons again from `assets/brand/` |

> *TL;DR: no pytest. `python tests/run_all.py` runs everything, the same
> thing CI runs. New code comes with tests, a bug fix with the test that
> would have caught it.*

## Dependencies

Two files describe the install:

- `requirements.txt` holds the direct dependencies, each pinned to one
  version. This is the file you edit.
- `lock/requirements.txt` is the tested install and it's generated: every
  package the pins pull in, with platform markers and the sha256 of every
  file (`uv pip compile --universal --generate-hashes`). CI installs it
  with `--require-hashes`, and the security scanners and Dependabot read
  it.

The launchers keep an install in step with both files at every start. They
install missing or outdated pins, raise any package that fell below the
lock (through the same hash check) and let the lock follow a newer version.
They never lower anything. The server itself never installs anything, it
only shows the comparison in Settings → Maintenance.

To get the exact tested set in a fresh environment:

```bash
pip install --require-hashes -r lock/requirements.txt
```

To change a dependency, bump its version in `requirements.txt` (or a tool
version in `lock/requirements-*.in`) and regenerate the lock. You need `uv`
for that once (`pip install uv`):

```bash
python -m src.deps_lock --compile
```

That keeps every version the lock already has and only changes what has to
change. To move everything to the newest versions the pins allow, add
`--upgrade`.

> *TL;DR: change versions in `requirements.txt`, then regenerate the lock
> with `python -m src.deps_lock --compile`. Never edit
> `lock/requirements.txt` by hand.*

## Pull request titles

The title is the changelog line. A title that starts with `New:`, `Fixed:`
or `Security:` shows up under **Update available** in every install running
an older build, and in the next release notes:

- `New: the bell lists what changed since this build`
- `Fixed: one song played is one play`
- `Security: backups carry no tokens`

Write it for a user: what they notice, not how you built it. Titles without
one of the three (CI, dependency bumps, tests, internals) stay out of both
lists. The merge commit keeps the title as it was when it got merged, so
fix it before that.

The description carries the changelog line, under a `## Changelog`
heading (the template has it): `**Fixed:** what a user notices`, or
`**New:**` / `**Security:**`. An internal change gets plain text. Don't
edit `CHANGELOG.md` in the pull request. After the merge,
`.github/workflows/changelog.yml` adds the line under `## Unreleased` with
the PR number, in merge order. Without a `## Changelog` section the title
is the line. The workflow reads it once, so fix it before merging.

> *TL;DR: start the title with `New:`, `Fixed:` or `Security:` and write it
> for users. The line goes in the description, the merge writes the
> changelog.*

## Style

- `ruff check .` must pass (CI runs it before the battery). The rule set
  in `ruff.toml` is small on purpose: undefined names, unused imports and
  variables. An import that is there for a side effect or a test says so:
  `# noqa: F401 - <why>`.
- `npm run lint` (ESLint over `frontend/`) must pass too. Node is only a
  dev tool: `npm ci` once, the app itself needs no Node.
- `mypy` (no arguments, it reads `mypy.ini`) must pass for the modules
  listed there, the deletion path first. Annotations there are checked, so
  they have to be true: `Optional[...]` where `None` can come.
- Comments explain **why** (limits, traps, history), not what the next line
  does. Match how much is commented around your change.
- Knowledge about the UI and the app lives in blocks in
  `src/services/app_context.py`, never inline in routers.
  `tests/test_app_context_drift.py` checks that.
- Every text the UI shows goes into `frontend/i18n/en.json` and `de.json`
  with the same key. `tests/test_i18n.py` checks that both have the same
  keys, and `tests/test_i18n_ratchet.py` only lets the number of English
  words hard-coded in the frontend go down.
- Frontend: design tokens and classes only, amber is the accent. The rules
  are in the header of `frontend/css/app.css`.
- Public text (docs, UI, comments, test data) uses they/them, never
  he/she.
- A new module gets its line in the Files list of its chapter in
  `ARCHITECTURE.md`, and a change to how a subsystem works updates that
  chapter.

> *TL;DR: comments say why, not what. App knowledge goes into
> `app_context.py`. Every UI text goes through the en/de dictionaries.
> Amber is the accent. A new module gets its line in `ARCHITECTURE.md`.*

## AI help

Curatarr is built with a lot of AI help, and the README says so
([How it's built](README.md#how-its-built)). I expect the same from a pull
request: if you used AI, say which tool and what for (wrote the code, the
tests, only a review). That's fine. What I ask for is that you understand
the code you send, because I might ask about it, and it's the bar I hold
myself to.

> *TL;DR: AI is fine in this project. Hiding it isn't.*

## License

Contributions are accepted under the project license (AGPL-3.0). Code
ported from other projects keeps its origin, see `THIRD_PARTY_LICENSES.md`.

The Curatarr name, logo and wordmark (everything in `assets/brand/` and the
icons made from it) are not under the AGPL-3.0, all rights reserved. Please
don't send pull requests that change them. A fork is welcome to the code,
under its own name and logo.

> *TL;DR: AGPL-3.0, except the logo. Code ported from elsewhere keeps its
> license.*
