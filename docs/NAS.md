# Running on a NAS

Curatarr in a container on a NAS or server, on its own or with a PC that
lends its graphics card. Moving an install that already runs on a PC is a
separate walk-through: [NAS_MOVE.md](NAS_MOVE.md).

**Contents:** [The container](#the-container) ·
[Ollama on another machine](#ollama-on-another-machine) ·
[A PC that lends its card](#a-pc-that-lends-its-card) ·
[Two machines at work](#two-machines-at-work) ·
[Updates](#updates)

---

## The container

`ghcr.io/randomname653/curatarr:latest` is the newest release, `:main`
follows every merge for whoever wants ~~bugs~~ changes first
([RELEASING.md](RELEASING.md)). [`deploy/docker-compose.yml`](../deploy/docker-compose.yml)
runs it. On TrueNAS SCALE paste that file under Apps → Custom App →
Install via YAML. TrueNAS then shows a blank icon and no description;
[deploy/truenas/README.md](../deploy/truenas/README.md) fixes that.

- **One volume.** Mount it at `/app/data`. The database, the vector store,
  logs, caches, backups and the `.env` with every token all live there.
- **The app runs as `PUID`:`PGID`**, 568:568 by default (TrueNAS's *apps*
  user). At start the container hands the dataset to that user, then drops
  root before the app starts. On Unraid set 99 and 100, the template
  [deploy/unraid/curatarr.xml](../deploy/unraid/curatarr.xml) already does.
  Started with `--user`, nothing is handed over: that user has to own the
  dataset itself.
- **Never run two instances** against the same Plex and arrs.

To check how much RAM it actually holds, run this from the host shell. It
is read-only and changes nothing:

```bash
docker exec -i <container> python - < scripts/nas_rambench.py
```

It prints the server's resident memory, and how much of a freed batch glibc
keeps and `malloc_trim` gives back.

> *TL;DR: one container, one volume, PUID/PGID if not 568. Done. Usually under 2 GB of
> RAM.*

## Ollama on another machine

Ollama is not in the image. Point `OLLAMA_ENDPOINT` at a machine that runs
it. If that is a Windows PC, Ollama only listens on localhost by default:
set `OLLAMA_HOST=0.0.0.0:11434` there, and open port 11434 in its firewall
for the server's address only. Ollama has no login of its own.

Whatever machine that is does all the model work. A setup that works well is Ollama on
the NAS itself, with a model that fits its smaller card, plus a gaming PC
that lends its bigger card while nobody plays. That's the next two
sections.

> *TL;DR: Ollama lives somewhere else. Tell Curatarr where, and lock the
> port to the NAS.*

## A PC that lends its card

Game detection and the GPU checks only see the machine Curatarr runs on,
unless a node reports in. A node is a second machine that lends its card: a
gaming PC, a workstation. It runs a small agent from its tray.

**Setting it up**

This part is `.env` only, there is no screen for it yet. On the NAS the
`.env` sits in the volume, for example on TrueNAS:

```bash
sudo nano /mnt/<pool>/<dataset>/.env
```

On the PC it's the `.env` in the Curatarr folder. Restart both afterwards
(on TrueNAS: stop and start the app).

1. Put the same `PC_AGENT_TOKEN` (16+ characters) in both `.env` files.
2. On the node, set `PC_AGENT_NOTIFY_URL` to the NAS's Curatarr address,
   and optionally `PC_AGENT_NAME` (default: its computer name). A node that
   only lends its card sets `PC_AGENT_ONLY=true`, and its `start.bat` then
   refuses to start a second Curatarr.
3. On the server, set `PC_AGENT_URL=http://<node>:11435`.
4. On the node, open port 11435 in the firewall for the server only.

**What it does.** The agent reports the node's programs, its GPU and each
program's share of the 3D engine. The server asks every 5 seconds. A game
on the node takes it out of the rotation and the models leave its card.

**When the card is too full.** Browser, desktop and other programs share the
card's memory with the model. If it no longer fits, replies slow to a crawl
while everything still looks fine. Curatarr knows how fast the node usually
answers: a call that takes far longer moves to the server, and the node is
left alone for 15 minutes, longer each time it is still slow.

**When the node goes away.** A node that shuts down says so right away. One
that doesn't answer for two polls counts as gone. Either way, nothing is
sent to it any more.

**Taking the card back for a while.** The node's tray has **Stop working**:
for 15 or 30 minutes, 1, 2 or 4 hours, until the agent restarts, or until
you pick **Resume working** (that one survives a restart). While paused the
node gets no work, a call running on it stops and is retried on the server,
the models leave its card, and the tray icon turns grey. The node card on
the server says "paused on the PC".

**Only at certain hours.** **Working hours** on the node card limits the
node to one daily window, for example 23:00 to 08:00, in the server's time.
Outside it the node gets no work, and a call still running on it stops, as
when a game starts. **Help now (2 h)** lends the card outside the window for
two hours.

Settings → Maintenance → **Compute nodes** shows the node's state and its
update status, and lets you rename it and set its working hours.

**Same code, same models.** The node only gets work while it runs exactly
the commit the server runs, and its models match what that code would
build. A commit that only adds changelog lines counts as the same code, so
a server deployed right after a merge does not lock the node out. Otherwise
the bell says so. **Update** brings the node to the
server's version, forward or back. **Rebuild** bakes its models again, under
a minute since the weights are already there. The server's own models get
the same Rebuild when they drift. A summariser switch always switches both
machines, so one library never ends up with two summarisers.

**A game it doesn't know yet.** A program nobody has classified that
draws 30% or more of the node's card for about 10 seconds takes the node
out right away, so a new game is caught while its menu loads. The bell then
asks whether it's a game. Say yes and it's one by name from then on, say no
and that program is left alone (a full card still counts as busy).

> *TL;DR: same token on both sides, two firewall rules, and the NAS knows
> when you're gaming.*

## Two machines at work

With the agent running, `OLLAMA_PC_ENDPOINT` makes the node's card a second
host. Each card has its own queue, so both work at the same time. Without
the agent the node is never used, because nobody could tell whether it's on
or whether someone is playing.

**Who does what**

- **While the node is free**, chat, background curator work and the
  deletion run go there, with its own profile (`PC_LLM_PROFILE`, default
  large).
- **Enrichment runs on `OLLAMA_ENDPOINT`**, so that card keeps working too.
  Switch on **Help with enrichment** under Settings → Maintenance → Compute
  nodes and the free node helps: both cards take the next title from the
  same queue, the node gets through what it can while it's free, the server
  does the rest. It takes effect at once, also for a run in progress.
- **Otherwise** everything runs on `OLLAMA_ENDPOINT`.
- **Embeddings always stay on `OLLAMA_ENDPOINT`.** Every vector has to come
  from the same host.

**Deletion runs wait for the node** when its model judges better than the
server's. The benchmark scores decide that: if the server's model is at most
one point (of 25) behind, the server judges while the node is busy. If the
benchmark has no score for one of the two, the run waits. **Run analysis**
then gets queued and starts by itself once the node is free. The existing
proposals stay in the meantime, and approving or rejecting them needs no
model.

- **Not forever, though.** Once the node hasn't been free for
  `JUDGE_FALLBACK_HOURS` (default 72; -1 always waits, 0 never does), the
  server judges with its own model. Each proposal remembers which profile
  judged it. What a server on the small profile judged, a node on the large
  one judges again when it's back.
- **A pool for the days it's off.** Each category keeps up to 50 open
  proposals (`DELETION_POOL_SIZE`), so the Deletions view has something to
  show while the PC is away. A run only judges as many new titles as the
  pool lacks, at most 180.
- **Verdicts are not paid for twice** (on every install, not only here).
  Each verdict is stored with a fingerprint of everything it rests on: the
  evidence, the principles, the model and its weights, the card's profile.
  As long as none of that changes, the next run reuses it (for up to 30
  days) and walks further down the list instead. A new play, rating,
  household watch, principle or model update means a fresh verdict.

**When the PC leaves mid-work** (shutdown, power cut, a game), Curatarr
notices within a second and stops waiting for an answer that won't come:

- A verdict counts as an outage and decides nothing.
- An enrichment item stays due.
- A chat reply that hasn't started yet is answered on the NAS. One that has
  started ends with a note and isn't saved.

**Building the models on each machine.** The names are the same on both,
each is built from a base that fits its card:

| Command | What it does |
|---|---|
| `python build_models.py --host main` | Builds from `BASE_*`, with the embedder |
| `python build_models.py --host pc` | Builds from `PC_BASE_*`, with the pitcher |
| `python build_models.py --suggest 16` | Prints the bench's package for a 16 GB card: base, profile, window and the Ollama server settings |
| `python build_models.py --check` | Checks both machines over HTTP (works in the container too) |

**Moving the embedder.** The first `--check` records which embedding
weights the stored vectors were made with. Run it on the old machine before
a move. On the new one it reports a mismatch if the same model name carries
different weights, because vectors from those wouldn't compare with the
stored ones.

> *TL;DR: the PC does the thinking while it's free, the NAS keeps the
> lights on, and nobody judges twice.*

## Updates

A new version comes as a new image: pull it and redeploy (on TrueNAS, edit
the app and save it). The volume stays. The restart in the app exits the
process, and `restart: unless-stopped` brings it back.

> *TL;DR: pull, redeploy, your data stays.*
