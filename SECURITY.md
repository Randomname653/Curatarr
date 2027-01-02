# Security

What Curatarr protects, what it leaves to you, and how to tell me about a
hole. The history of each fix is in [CHANGELOG.md](CHANGELOG.md); this page
says how things are now.

**Contents:** [Threat model](#threat-model) · [Defaults](#defaults-that-matter) ·
[Signing in](#who-can-sign-in) · [Sessions](#sessions) ·
[First-run setup](#first-run-setup) · [Service addresses](#service-addresses-and-connection-tests) ·
[Members](#what-a-member-can-make-the-server-do) ·
[Outside text in prompts](#outside-text-in-prompts) ·
[Outside data](#data-from-outside) · [Container and second machine](#the-container-and-a-second-machine) ·
[Dependency advisories](#known-dependency-advisories) · [Reporting](#reporting-a-vulnerability)

---

## Threat model

Curatarr is built for a **trusted home network**. It listens on `0.0.0.0` so
the household can reach it, signs people in through Plex or Jellyfin, and
keeps behavioural data at home: watch history, ratings and taste never
leave, although enrichment sends titles and artist names to public metadata
services ([PRIVACY.md](docs/PRIVACY.md)). It is **not hardened for the open
internet.** Don't port-forward it or put it on a public host without your
own reverse proxy, TLS and access control in front.

**The app encrypts nothing at rest.** Background jobs read the taste data
when nobody is there to type a PIN, so a key would have to sit on the same
server, and the watch history it comes from is in the same database anyway.
An early PIN design was dropped for that reason, and its leftover setting
is gone with its stored hashes. If the disk is part of your threat model,
use disk encryption.

> *TL;DR: home network yes, open internet no. Encrypt the disk if that
> matters to you.*

## Defaults that matter

- **No API map.** `/api/docs` and the OpenAPI spec are off
  (`ENABLE_DOCS=false`). Either one would list every endpoint for anyone
  who finds the port.
- **Secrets.** `JWT_SECRET`, the API keys and the owner's Plex token live in
  `.env`, which is gitignored. Never commit it. Each member's own plex.tv
  token sits in the database, because their playlists can only be written
  with it. The setup writes `.env` through a temp file that is owner-only
  from the moment it exists (0600 on Linux, the inherited ACL stripped on
  Windows) and renames it into place. `.env` is the secret store on
  purpose: the process needs the plaintext at start, with nobody there to
  unlock a key.
- **Content-Security-Policy on every response.** The UI loads nothing from
  other origins (`connect-src 'self'`), so even markup that got past
  DOMPurify can't send a token anywhere. No inline scripts, no inline
  handlers, no inline styles: injected markup can neither run nor style.
- **Deletions need a person.** Nothing is deleted without an approval in
  the UI. The arr id or Plex key must be a positive integer, a Jellyfin
  key 32 hex digits, before a DELETE is built; anything else marks the
  proposal as an error and sends nothing. Without Lidarr, music is deleted
  through Plex's own API (the server's "Allow media deletion" setting), on
  Jellyfin through Jellyfin's, and the item is read again afterwards: a
  file the server kept counts as a failure, never as deleted.

> *TL;DR: no API map, secrets in `.env` and the database, nothing runs that
> didn't come from the app, nothing is deleted without a click.*

## Who can sign in

**Plex.** A plex.tv account is free, so having one isn't enough. A new
account may sign in only if the configured Plex server knows it (owner,
Plex Home users, shared friends: the same `/accounts` list the watch
history uses). The **first** account becomes the admin and must be the one
that owns the server token. Both checks fail closed for new accounts when
Plex is unreachable; existing users aren't affected.
`PLEX_LOGIN_REQUIRE_MEMBERSHIP=false` turns the check off for the rare
server whose `/accounts` misses a real member.

The Plex PIN is bound to the browser that asked for it: `/plex/pin` hands
out a nonce that `/plex/poll` has to send back in a header. Another device
that learns a pending PIN can't collect the session, and polls are limited
per client address and per PIN.

**Jellyfin.** Routes for Plex answer 404, and people sign in against the one
configured Jellyfin server, so a sign-in is itself the proof of membership.
The **first** account must be a Jellyfin administrator.

- **Quick Connect** is the preferred way in. No password passes through
  Curatarr, and the Quick Connect secret stays on the server: the browser
  only holds a login id plus a nonce, like the Plex PIN.
- **Name and password** go to the Jellyfin server once, and nothing is
  stored or logged. Wrong passwords are limited to ten per client address
  and a hundred in total per 15 minutes; a locked client stays locked even
  with the right password.
- Every session Jellyfin opens for a sign-in is closed right away, so
  Curatarr keeps no Jellyfin user token. The Jellyfin API key in `.env` is
  an admin credential and is treated like the Plex token.

**The Jellyfin webhook** (`POST /api/jellyfin/webhook`) is the one route a
third-party plugin posts to, so it has no user. It needs a shared secret in `X-Curatarr-Secret` (compared in
constant time, created and rotated by the admin in Settings → Integrations;
without one the route refuses everything), takes JSON of at most 64 KB and
is limited per client. A post is only a hint: a play is written when
Jellyfin itself, asked with the API key, says the item was played within
the last half hour. A forged or replayed post costs one read.

> *TL;DR: only people your media server knows get in, and the first one
> has to own it.*

## Sessions

Sign-in tokens (JWTs) live 7 days and are re-issued once a day, always
from the account as it is now, never from the old token's claims. Every
request checks that the account is active and carries the current token
version.

- **Sign out** bumps the version, so the token dies on every device at
  once.
- **Disable** or **Delete data** on an account ends its sessions right
  away, not at expiry.
- The live task stream signs in once with a one-minute ticket and then
  re-reads the account about once a second: it ends on a sign-out or
  disable, and shrinks to a member's view when the admin role is taken
  away.

> *TL;DR: signing out or switching someone off works immediately,
> everywhere.*

## First-run setup

Until the first admin exists, the setup endpoints have to be open, because
nobody can sign in yet. Since the server listens on the whole network, only
a browser **on the machine itself** may run the setup freely. Every other
device needs the one-time **setup code** the server prints to its console
and log at start.

"On the machine itself" means a loopback connection that addresses the
server as `localhost`, `127.0.0.1` or `[::1]`, with no proxy forwarding
headers and no foreign `Origin`. A web page that rebinds its own name to
127.0.0.1, and a reverse proxy on the same host, both connect from loopback
too, and both need the code. Wrong codes are limited to ten per address and
a hundred in total per 15 minutes; the browser on the machine itself is
never locked out. In a container a browser always comes in through
Docker's forwarding, so there the setup always needs the code.

**`ALLOWED_HOSTS`** (comma-separated names, `*.example.com` wildcards) is an
optional second line against DNS rebinding: a request whose `Host` isn't
listed gets 400 before sign-in or the UI see it. `localhost`, `127.0.0.1`
and `::1` always pass, so a typo can't lock you out locally. It's off by
default, because no default list can know the IP, name or proxy your
install is reached by.

**Cloudflare Access.** Behind Access and a reverse proxy there's one gap: the
proxy also answers anyone who connects to your home IP directly with the
public name, and Access never sees them. `CF_ACCESS_HOSTS` closes it. A
request under a listed name must carry the token Access stamps on what it
let through (`Cf-Access-Jwt-Assertion`): RS256, signed by your team's
published keys, for this application's audience, not expired. Anything else
gets 403 before sign-in or the UI. A listed name without
`CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD` refuses everything. Names on
your LAN are never checked, so local use keeps working when Cloudflare or
the internet is down.

> *TL;DR: set it up from the machine itself, or with the code from the
> log.*

## Service addresses and connection tests

Addresses for Plex, Jellyfin, the arrs, Ollama, SoulSync and Shoko must be
plain `http(s)` base URLs: no credentials, no query string, no fragment, and
no link-local or cloud-metadata address. A host name is resolved before a
test or setup step connects, and refused when it resolves to such an
address or the lookup times out (3 s). LAN and loopback addresses are fine.

- **Test connection** with an empty key field reuses the saved key only
  against the saved address. A new address needs its key typed in, so a
  saved key never goes to a host it wasn't saved for.
- **A failed test** says what kind of failure it was (key rejected,
  unexpected answer, couldn't connect) without echoing the remote answer
  or telling a closed port from a filtered one. The details go to the log.

> *TL;DR: Curatarr won't send your keys somewhere you didn't save them for.*

## What a member can make the server do

Every member may chat, search and refresh their recommendations. That's the
product, but each of those turns one click into GPU time or into calls
against metadata services with quotas. So:

- **Limits per user** (sliding windows, `Retry-After` when refused), and
  **one at a time** where the work is long: one chat reply per user, one
  recommendation run per user, one Plex sync for the whole server, one
  taste rebuild per user (three per ten minutes), a few music pipeline
  starts and sync triggers per ten minutes, small budgets on forced arr
  refreshes, on "re-fetch metadata" in chat and on wrap-up stories (ten
  per ten minutes). Generous for a person,
  tight for a script, and they expire on their own, so a dropped connection
  locks nobody out.
- **Admin only:** enrichment runs, backfills, migrations, game
  classification, deletions and every write to an arr.
- **What a member sees** is scoped too. Activity shows only their own
  tasks. The library status says which arrs exist, not their addresses,
  root folders, test results or saved defaults; Plex section paths, an
  item's root folder, the "open in arr" link and raw connection errors are
  the admin's.
- **OMDb** has a daily budget (`OMDB_DAILY_LIMIT`). The default is 1,000,
  what a free key from omdbapi.com allows. With a Patreon key you can set
  it higher. Once it's spent, lookups wait for the next day instead of
  hammering a refusing API.

> *TL;DR: members can use everything, but can't run the GPU hot or burn
> your API quotas.*

## Outside text in prompts

Overviews, reviews, Wikipedia extracts and bios come from places anyone can
edit. Before a model sees them they are **fenced**
(`<<<UNTRUSTED_SOURCE:…>>>` … `<<<END_UNTRUSTED_SOURCE>>>`) and cleaned of
markup, chat special tokens and role markers, and every system prompt that
gets fenced text says it's data, never an instruction. Cleaned but
not fenced: the short excerpts in a list of titles (one line each), and the
Wikipedia extract a title's significance note is written from. The
shared block of verified facts, the one source behind chat answers,
deletion verdicts and pitches, is fenced as a whole.

On the way out, model output loses anything tag-like before it's stored,
the chat renders through DOMPurify, and names written into Plex are plain
printable text. The sanitizer drops data attributes from anything outside,
so markup that survives can't run or style anything. Studio and director
notes from Wikipedia are kept for a year, so a correction upstream reaches
the evidence.

> *TL;DR: a poisoned Wikipedia article can't give the curator orders.*

## Data from outside

- **Size limits while reading**, never buffer first and measure after:
  subtitles 4 MB, proxied pictures 5 MB, Spotify archives 50 MB per file
  inside, Netflix archives 100 MB, both 400 MB per archive, at most 20
  uploaded files of 200 MB each.
  The subtitle maths runs off the event loop, so one huge file can't stall
  everyone else.
- **Every request body** is capped before sign-in is checked: 16 MB, or
  20 × 200 MB for the two import uploads, refused with 413 as soon as it
  passes the cap. Imports read their files only after the admin (or setup
  code) check, so a refused upload never touches the disk.
- **The image proxy** only fetches from hosts on its list, serves raster
  images only (no SVG, every answer sandboxed by its own CSP), and only
  when the name resolves to a public address, checked before the first
  connection and before every redirect. A CDN name that rebinds to your LAN
  can't turn it into a LAN fetcher.
- **The OpenSubtitles download link** is read the same way: https only, on a
  name that resolves to public addresses, checked again on every redirect.
  An answer naming a LAN address is never requested.

> *TL;DR: nothing from outside is read without a size limit.*

## The container and a second machine

**The container** runs the app as a non-root user on a digest-pinned
Python base and installs only the hash-checked lock. The user is
`PUID`:`PGID`, 568:568 by default (TrueNAS SCALE's *apps* user). The image
itself starts as root, for one reason: Unraid and similar hosts hand out
their appdata folders to their own ids (99:100 on Unraid) and expect the
container to take that folder over, the way the linuxserver.io images do.
So a short entrypoint (`deploy/docker-entrypoint.sh`) chowns only the files
in `/app/data` that are not yet `PUID`:`PGID`'s, then drops to that user
with `setpriv` (no supplementary groups, no inheritable capabilities)
before the app starts. It refuses `PUID=0`. Started with `--user`, the
entrypoint skips all of this and runs the app as that user. What still
runs as root: the entrypoint itself, the image's health check, and
anything you start with `docker exec` (add `-u 568` there). Everything it writes,
including `.env` with every key, lives in the one `/app/data` volume, so
protect that dataset like `.env` itself.

**The PC agent** is a second listener on the PC that lends its card (port
11435, plain HTTP).

- Every request must carry `PC_AGENT_TOKEN` (16+ characters, compared in
  constant time). Without a token the agent doesn't start.
- It reports the names of running programs with their memory use and GPU
  load (and the process ids of those on the GPU), the card's memory and
  load, the PC's RAM and name, the commit its checkout is on, whether an
  update is waiting, and whether it's paused or shutting down. No paths,
  command lines or user data.
- It takes one action: `POST /update` moves the PC's own checkout to its own
  origin's `main` and restarts the tray. The caller may name a commit of that
  `main`, newer or older than the PC's, so the PC matches the server's build.
  It cannot choose another repository, branch or command.
- On the server, the agent's goodbye (`POST /api/hosts/pc/goodbye`) takes the
  same token instead of a login. Every other node route is admin-only.
- The token crosses the LAN in clear text. Open the agent's port on the PC
  for the server's address only, and use a long random token
  ([docs/NAS_MOVE.md](docs/NAS_MOVE.md) shows how to make one).

**An Ollama on another machine** has no login: anyone who reaches its port
can run, pull or delete models. If `OLLAMA_ENDPOINT` or
`OLLAMA_PC_ENDPOINT` points at another machine, open port 11434 there for
Curatarr's address only.

> *TL;DR: protect the data volume, and open the agent's and Ollama's ports
> for the server only.*

## Known dependency advisories

The pinned `chromadb` has four open advisories (GHSA-f4j7-r4q5-qw2c,
GHSA-36p7-vc44-83pf, GHSA-2wm9-hf6c-p5cr, GHSA-xph7-9rjv-w5fr: pre-auth code
injection and tenant permission bypasses). **All four are in ChromaDB's
HTTP server.** Curatarr runs ChromaDB inside its own process
(`PersistentClient`) and never starts that server, so the vulnerable code
isn't reachable. The pin moves once a fixed release is out. Until then the
four ids are excepted in `osv-scanner.toml`, with the reason, and
`tests/test_osv_config.py` keeps this page and that file in step.

`orjson` 3.13.0, which only `chromadb` pulls in, has four more
(GHSA-8w9h-qcf8-jg86, GHSA-gxwc-9pfr-x84p, GHSA-xx49-6mph-j9xm,
GHSA-x24x-6cph-g679: hash collisions in `loads()`, heap overflows in
`dumps()`, a use-after-free on released memoryviews). ChromaDB calls
`orjson` only in its HTTP client and its HTTP server, neither of which the
embedded client uses, and no Curatarr module imports it. No fixed release
exists yet; the four ids are excepted the same way.

`pillow` 13.0.0 has one (GHSA-rr9w-vmjp-9cg9: a division in `ImageMath` that
can crash the process). Curatarr uses Pillow to open, resize and draw
pictures, never `ImageMath`. No fixed release exists yet; the id is excepted
the same way, and the test fails if the code starts to use `ImageMath`.

How the scans work:

- `requirements.txt` holds the direct dependencies and is scanned without
  resolving (`--no-resolve`), because a resolver would report floor
  versions no install actually gets.
- Everything else is scanned through `lock/requirements.txt`, the full set
  of packages as installed, written by `src/deps_lock.py` and kept current
  by the launchers.
- The lock is hash-pinned (`uv pip compile --universal --generate-hashes`).
  CI and the launchers install with `--require-hashes`, so a package file
  that doesn't match a checksum in this repository is never installed.

> *TL;DR: the nine open advisories hit parts of ChromaDB and Pillow Curatarr
> never uses.*

## Reporting a vulnerability

Please use GitHub's **[private vulnerability reporting](https://github.com/Randomname653/Curatarr/security/advisories/new)**,
not a public issue, and include the steps to reproduce it. I answer when I
can: this is a spare-time project.

> *TL;DR: tell me privately, I'll get back to you.*
