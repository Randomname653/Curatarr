# Troubleshooting

Something's off. Find the symptom, read the fix. If it isn't here, see
[Still stuck?](#still-stuck) at the bottom.

**First look:** Settings → **Health** lists what Curatarr already knows is
wrong (a service refusing its key, an update, plays it can't place), and
Activity → **History** shows the runs that failed. The log is
`data/logs/curatarr.log`, in a container also `docker logs curatarr`.

**Contents:** [Starting and signing in](#starting-and-signing-in) ·
[The models and the GPU](#the-models-and-the-gpu) ·
[Library data](#library-data) ·
[Python and dependencies](#python-and-dependencies) ·
[Still stuck?](#still-stuck)

---

## Starting and signing in

**Other devices on the network can't open Curatarr**

Check, in this order:

1. **The address.** Other devices use the Curatarr machine's LAN address,
   for example `http://192.168.1.50:8000`, not `localhost`.
2. **The firewall.** On the first start Windows asks whether Python may
   accept connections. Allow it on **private** networks. If you clicked the
   prompt away, allow Python under Windows Security → Firewall & network
   protection → **Allow an app through firewall**.
3. **Setup isn't finished.** Until an admin account exists, other devices
   have to enter the one-time setup code that Curatarr prints in its
   console and log at every start.

**After approving the Plex sign-in, the plex.tv tab tries to open `localhost`**

The sign-in worked. Close that tab, and the Curatarr tab you started from
signs you in within a few seconds. The plex.tv tab goes to
`PLEX_REDIRECT_URI`, which defaults to `http://localhost:8000` and only
works on the Curatarr machine itself. To send it to Curatarr instead, set
it in `.env` to the address the household uses, for example
`PLEX_REDIRECT_URI=http://192.168.1.50:8000`, and restart Curatarr.

**"Ollama is not answering" when Curatarr starts**

Start Ollama, then start Curatarr again. Curatarr checks again by itself,
so the warning alone does no harm, but nothing that needs a model works
until Ollama answers. If Ollama runs on another machine, set
`OLLAMA_ENDPOINT` in `.env`.

**The console shows `[ERROR] Curatarr exited with an error`**

Read the lines above the error. Most of the time another program already
uses port 8000: `start.bat` always serves on 8000, so stop the other
program and start again. On Windows, `netstat -ano | findstr :8000` shows
the process id that holds the port.

> *TL;DR: LAN address, firewall, setup code. In that order.*

## The models and the GPU

**The curator answers very slowly**

The curator probably doesn't fit in your card's memory, so part of it runs
on the processor. `ollama ps` shows the split in its PROCESSOR column
(`100% GPU` is how it should look). Free some GPU memory (close games or
other AI tools), or switch to a smaller curator as described in
[Changing the models](USAGE.md#changing-the-models). Curatarr keeps working
in the meantime, just slowly.

**"The GPU is busy with another program right now" in the chat**

Something else (an image generator, a benchmark, a game, a video wallpaper
program, a single browser tab) holds the card,
and the curator is too big to load next to it. Background work moves to
the processor, so enrichment and lyrics keep going. Only the conversation
waits. End whatever holds the card, or come back when it's done. The badge
in the top bar shows the same: green **Game mode**, amber **GPU busy · CPU
lane** while background work continues, amber **GPU busy · paused** when it
doesn't. Its tooltip says what holds the card.

Settings → Integrations → **Sharing the graphics card** changes how that
works, no restart needed: whether a busy card is noticed at all, whether
background work moves to the processor, how many threads it may take (six
by default), and how much free RAM it needs
before it starts. That last one matters. An enrichment run can take several GB
of RAM, so below 12 GB free the background work waits rather than push the
machine into swap, and the chat notice then says it's waiting instead of
promising progress. The setup wizard asks the same questions on its Ollama
step. In `.env` the keys are `GPU_PRESSURE_GATE`, `LLM_CPU_LANE`,
`LLM_CPU_THREADS` and `LLM_CPU_MIN_FREE_MB`.

**A game stutters while Curatarr runs**

Curatarr knows the common launchers, but not every game. When a big
program it doesn't know shows up, the bell asks whether it's a game: answer
it, and that answer sticks. For one it still misses, add the `.exe` names to
`EXTRA_GAME_PROCESSES` in `.env` (comma-separated). Either way the models
leave the VRAM while it runs.

> *TL;DR: `ollama ps`. If it doesn't say `100% GPU`, that's your answer.*

## Library data

**A title is enriched as the wrong work**

Two works with the same name (remakes, unrelated films sharing a title) can
get mixed up. Use **Fix match** on that title's proposal card (under
**More**) or **Search & pin** in Knowledge Base → **Needs attention**. The
pin beats every automatic source and survives rescans and re-enrichment.

**Recommendations feel generic**

Usually not enough profiles yet. Check how far each library is in
Knowledge Base → **Overview**. Titles without a profile are ranked by genre
only, and that's a lot weaker than the real thing.

**Deletion proposals feel wrong**

Argue with them. **Discuss** on the card opens a thread with the curator,
and your keeps and the reasons you give are learned and used on the next
proposals. That's how it's meant to get calibrated.

**A whole service looks "gone" after downtime**

It isn't deleted. Curatarr refuses to believe that half a library vanished
at once and skips that service in the audit. Bring the service back and run
the audit again.

**`database is locked` over and over (Windows + Syncthing)**

If `data/` sits inside a synced folder, the sync client hashing a live
database causes lock storms. Curatarr writes an exclusion into the folder's
`.stignore` at startup and leaves it there, because a live database is
never safe to sync, running or not. If the locks don't stop, check that
`data/` really is excluded in your sync client.

**A pipeline flag is stuck (`enrichment_running`, `music_pipeline_running`)**

That happens when the process was killed mid-run. Restarting Curatarr
clears it: the start resets `enrichment_running`, `deletion_run` and
`plex_sync_running`, and `music_pipeline_running` unless the process that
holds it (`scripts/music_enricher.py`) is still running. If a flag is still
stuck after a restart, the log has a `stale flag … could not be cleared`
error. To clear it yourself, run this from the Curatarr folder with the
venv active (put in the stuck flag's name):

```bash
python -c "from src.services.app_state import force_set_state; force_set_state('enrichment_running', '0')"
```

> *TL;DR: wrong match? Pin it. Generic picks? Give it time. Bad proposal?
> Argue.*

## Python and dependencies

**Which Python runs Curatarr**

`start.bat` and `start_tray.bat` pick one interpreter the same way: a
`venv` (or `.venv`) in the Curatarr folder first, else Python 3.12 through
the Python launcher (`py -3.12`), else whatever `python` is on PATH.
`start.bat` prints it in its console; the tray has no console, so look for
the `[python]` line the log gets at every start. A
shared Python works, but the launcher raises packages to the tested
versions in it, which can push other tools in the same environment past
their own pins. A venv keeps Curatarr apart. Create it once, and the next
start fills it with the tested versions (a few minutes the first time):

```bash
py -3.12 -m venv venv
```

**Settings → Maintenance says "… pinned packages differ" or "… differ from
the tested install"**

An update changed Curatarr's dependencies and this Python still has the old
ones. `start.bat` and `start_tray.bat` fix that by themselves at the next
start. If you start uvicorn by hand, run both commands with the same
Python, then restart Curatarr:

```bash
pip install -r requirements.txt
python -m src.deps_lock --apply
```

`python -m src.deps_check` prints the comparison without installing
anything. How the pinned versions and the lock work, and how to change
them, is in [CONTRIBUTING.md](../CONTRIBUTING.md#dependencies).

> *TL;DR: make a venv. Future you says thanks.*

## Still stuck?

Open an [issue](https://github.com/Randomname653/Curatarr/issues) with what
you did, what happened, and the lines from `data/logs/curatarr.log` around
it. Read them over before you paste: the log can name titles from your
library and members of your household. Security problems don't go in a
public issue, see [SECURITY.md](../SECURITY.md).

> *TL;DR: issue, log lines, and leave your library out of it. And if this
> page was already too long for you, arguing with the curator is going to be
> hell.*
