"""Is there a newer Curatarr than this one?

The sidebar shows the running build and, for admins, "Update available"
when upstream has published something newer:

- **container:** the newest image of the track this one came from: a
  release image (``:latest``, ``:X.Y.Z``) is offered the newest release, the
  last successful docker run for a ``vX.Y.Z`` tag; a ``:main`` image the last
  successful run on main. Compared with the commit baked into this image.
- **git checkout (desktop):** the newest commit on main, compared with HEAD.

"Newer" comes from GitHub's compare (the published commit is AHEAD of this
one), not from inequality: a checkout running ahead of main (a dev branch)
is not told to update. Unauthenticated GitHub API, at most every CHECK_EVERY_S
(the anonymous limit is 60 requests an hour per address), the answer kept in
app_state so a restart does not ask again. Its switch in Settings ->
Integrations (GitHub) turns it off, and so does UPDATE_CHECK=false.

What changed in between, the way Sonarr and Radarr list it: a
pull request whose title starts with ``New:``, ``Fixed:`` or ``Security:``
is one line of the list, read from the merge commits the compare already
returns (no extra request); a title without one of the three stays out (CI
bumps, internals). A release image also gets the release notes of every
release between its own version and the newest (one more request, only when
an update is there).
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional

from src.services.http_client import USER_AGENT

logger = logging.getLogger(__name__)

REPO = "Randomname653/Curatarr"
API = "https://api.github.com"
STATE_KEY = "update_check"
# Hourly: 1-2 requests of the anonymous 60 per hour and address, and a new
# image takes ~10 min to build after a merge anyway.
CHECK_EVERY_S = 3600
RETRY_AFTER_ERROR_S = 1800
HOW = {
    "container": "Pull the new image, then redeploy: docker pull "
                 "ghcr.io/randomname653/curatarr:latest (TrueNAS shell) and edit + save the app, "
                 "or docker compose pull && docker compose up -d. With pull_policy: always "
                 "in the app's YAML, edit + save alone does both.",
    "container-main": "Pull the new image, then redeploy: docker pull "
                      "ghcr.io/randomname653/curatarr:main (TrueNAS shell) and edit + save the app, "
                      "or docker compose pull && docker compose up -d. With pull_policy: always "
                      "in the app's YAML, edit + save alone does both.",
    "git": "In the tray menu: Update now (a fast-forward to main, then a restart). "
           "Or git pull in the Curatarr folder and restart.",
}

_running = {"task": None}


def _settings():
    from src.config import settings
    return settings


def _parse(raw) -> dict:
    try:
        out = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def load_state() -> dict:
    from src.services.app_state import get_state
    return _parse(get_state(STATE_KEY))


async def aload_state() -> dict:
    from src.services.app_state import aget_state
    return _parse(await aget_state(STATE_KEY))


def save_state(state: dict) -> None:
    from src.services.app_state import set_state
    set_state(STATE_KEY, json.dumps(state))


def is_stale(state: dict, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    age = now - float(state.get("checked_at") or 0)
    return age >= (RETRY_AFTER_ERROR_S if state.get("error") else CHECK_EVERY_S)


def summarize(state: dict, build: dict) -> dict:
    """What the API tells the sidebar: only an answer about THIS build counts."""
    if not state or state.get("for_sha") != build.get("sha"):
        return {"update_available": None}
    out = {"update_available": state.get("update_available"),
           "latest": state.get("latest_sha"), "latest_short": (state.get("latest_sha") or "")[:7] or None,
           "latest_at": state.get("latest_at"), "latest_tag": state.get("latest_tag"),
           "behind_by": state.get("behind_by"), "checked_at": state.get("checked_at")}
    if out["update_available"]:
        out["how"] = HOW.get(_how_key(build), "")
        out["how_key"] = _how_key(build)          # the dialog's own, translated steps
        out["changes"] = state.get("changes") or []
        out["internal"] = int(state.get("internal") or 0)
        out["releases"] = state.get("releases") or []
        out["latest_label"] = state.get("latest_label")
        out["own_label"] = state.get("own_label")
    return out


# ── What changed in between ─────────────────────────────────────────────────
KINDS = ("new", "fixed", "security")
MAX_CHANGES = 60
MAX_RELEASES = 5
MAX_NOTES = 8000
_PREFIX = re.compile(r"^\s*(new|fixed|security)\s*:\s*(\S.*)$", re.I)
_PR_MERGE = re.compile(r"^Merge pull request #(\d+) from \S+$")
_SQUASH = re.compile(r"^(.*\S)\s+\(#(\d+)\)$")


def changes_from_commits(commits) -> list:
    """The New/Fixed/Security lines of a compare's commits, newest first.

    A merged pull request is its merge commit: the subject names the PR, the
    first line after it is the PR's title at merge time. A squash merge is
    "Title (#N)". Other commits (a PR's own commits, merges of main into a
    branch) are never read, so a prefixed commit inside a PR cannot list the
    same change twice."""
    out, seen = [], set()
    for c in commits or []:
        msg = ((c or {}).get("commit") or {}).get("message") or ""
        lines = [x.strip() for x in msg.splitlines()]
        subject = lines[0] if lines else ""
        title, pr = None, None
        m = _PR_MERGE.match(subject)
        if m:
            pr = int(m.group(1))
            title = next((x for x in lines[1:] if x), None)
        else:
            m = _SQUASH.match(subject)
            if m:
                title, pr = m.group(1), int(m.group(2))
        p = _PREFIX.match(title or "")
        if not p:
            continue
        kind, text = p.group(1).lower(), p.group(2).strip()[:300]
        text = text[:1].upper() + text[1:]   # "Fixed: one song" reads as a line
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"kind": kind, "text": text, "pr": pr})
    out.reverse()                      # compare lists oldest first
    return out[:MAX_CHANGES]


def internal_count(commits) -> int:
    """Merged pull requests in a compare whose title has none of the three
    prefixes: tests, CI, dependency bumps, speed. The dialog says how many,
    so a list of one line under "31 commits" does not look like a mistake."""
    prs = set()
    for c in commits or []:
        msg = ((c or {}).get("commit") or {}).get("message") or ""
        lines = [x.strip() for x in msg.splitlines()]
        subject = lines[0] if lines else ""
        m = _PR_MERGE.match(subject)
        title = next((x for x in lines[1:] if x), None) if m else None
        if not m:
            m = _SQUASH.match(subject)
            title = m.group(1) if m else None
        if m and not _PREFIX.match(title or ""):
            prs.add(int(m.group(2) if m.re is _SQUASH else m.group(1)))
    return len(prs)


def _version(tag) -> Optional[tuple]:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", str(tag or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def releases_between(releases, running: str) -> list:
    """The published releases newer than ``running`` ("1.2.1"), newest
    first, with their notes. Drafts, pre-releases and tags that are not
    plain X.Y.Z stay out."""
    own = _version(running)
    picked = []
    for r in releases or []:
        v = _version((r or {}).get("tag_name"))
        if not v or r.get("draft") or r.get("prerelease") or (own and v <= own):
            continue
        picked.append((v, {"tag": r.get("tag_name"), "name": (r.get("name") or r.get("tag_name") or "")[:200],
                           "published_at": r.get("published_at"),
                           "notes": (r.get("body") or "")[:MAX_NOTES]}))
    picked.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in picked[:MAX_RELEASES]]


_gh_rest_until = 0.0     # epoch seconds: GitHub said the hour's 60 calls are spent


async def _get(client, path: str) -> dict:
    global _gh_rest_until
    if time.time() < _gh_rest_until:
        raise RuntimeError("GitHub's rate limit: the check waits for its reset")
    r = await client.get(f"{API}{path}", headers={"Accept": "application/vnd.github+json",
                                                  "X-GitHub-Api-Version": "2022-11-28",
                                                  "User-Agent": USER_AGENT})
    if r.status_code == 429 or (r.status_code == 403 and (
            r.headers.get("x-ratelimit-remaining") == "0" or r.headers.get("retry-after")
            or "rate limit" in r.text.lower())):
        # A secondary limit can come without either header: GitHub asks for
        # at least a minute then (API audit review).
        # Asking again before the reset only counts against the next hour
        # (API audit).
        try:
            reset = float(r.headers.get("x-ratelimit-reset") or 0)
        except ValueError:
            reset = 0.0
        try:
            after = float(r.headers.get("retry-after") or 0)
        except ValueError:
            after = 0.0
        _gh_rest_until = max(reset, time.time() + after, time.time() + 60)
        logger.info("[update] GitHub's rate limit is spent; next check after %s",
                    time.strftime("%H:%M", time.localtime(_gh_rest_until)))
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    return r.json()


def _how_key(build: dict) -> str:
    if build.get("channel") == "container" and build.get("track") != "release":
        return "container-main"
    return build.get("channel") or ""


_RELEASE_TAG = re.compile(r"^v\d+\.\d+\.\d+$")


async def latest_published(client, channel: str, track: Optional[str] = None) -> tuple:
    """(sha, when, tag) of what upstream offers this kind of install; the
    tag (vX.Y.Z) only for a release image."""
    if channel == "container" and track == "release":
        # A tag push runs the workflow with the tag as its head_branch.
        data = await _get(client, f"/repos/{REPO}/actions/workflows/docker.yml/runs"
                                  f"?status=success&event=push&per_page=50")
        for run in data.get("workflow_runs") or []:
            if _RELEASE_TAG.match(run.get("head_branch") or ""):
                return run.get("head_sha"), run.get("updated_at"), run.get("head_branch")
        return None, None, None
    if channel == "container":
        data = await _get(client, f"/repos/{REPO}/actions/workflows/docker.yml/runs"
                                  f"?branch=main&status=success&event=push&per_page=1")
        runs = data.get("workflow_runs") or []
        return (runs[0].get("head_sha"), runs[0].get("updated_at"), None) if runs else (None, None, None)
    data = await _get(client, f"/repos/{REPO}/commits/main")
    return data.get("sha"), ((data.get("commit") or {}).get("committer") or {}).get("date"), None


# ── Build numbers ──────────────────────────────────────────────
# A build of main reads as the release it follows plus its commits since:
# "1.3.0+47", what `git describe` says (Sonarr's develop builds count up the
# same way). A release reads "1.3.0". The image carries its own number
# (CURATARR_BUILD_VERSION, docker workflow); the published one, and a
# checkout's, come from GitHub's compare against the newest release tag.

def build_label(tag: str, commits_since: int) -> str:
    """"1.3.0+47" for 47 commits after v1.3.0; "1.3.0" on the tag itself."""
    base = str(tag or "").lstrip("v")
    return f"{base}+{commits_since}" if commits_since else base


def newest_release_tag(tags) -> Optional[str]:
    """The highest plain vX.Y.Z of GitHub's tag list (no -beta and the like)."""
    best = None
    for t in tags or []:
        name = (t or {}).get("name")
        v = _version(name)
        if v and _RELEASE_TAG.match(name) and (best is None or v > best[0]):
            best = (v, name)
    return best[1] if best else None


async def _label_of(client, tag: str, sha: str) -> Optional[str]:
    """``sha`` as tag+commits, when it descends from ``tag``; else None."""
    cmp = await _get(client, f"/repos/{REPO}/compare/{tag}...{sha}")
    status = cmp.get("status")
    if status == "identical":
        return build_label(tag, 0)
    if status == "ahead":
        return build_label(tag, int(cmp.get("ahead_by") or 0))
    return None


async def _label_builds(client, build: dict, latest: str, state: dict) -> None:
    """The published main build's number, and a checkout's own (an image
    knows its own). Two or three requests, only while an update is there."""
    tags = await _get(client, f"/repos/{REPO}/tags?per_page=30")
    tag = newest_release_tag(tags if isinstance(tags, list) else [])
    if not tag:
        return
    state["latest_label"] = await _label_of(client, tag, latest)
    if build.get("channel") == "git":
        own_tag = f"v{build.get('version')}" if _version(build.get("version")) else tag
        state["own_label"] = await _label_of(client, own_tag, build["sha"])


async def refresh(build: dict, client=None) -> dict:
    """Ask GitHub once and store the answer. Never raises."""
    state = {"checked_at": time.time(), "for_sha": build.get("sha")}
    if not build.get("sha") or build.get("channel") not in HOW:
        state["error"] = "this build has no commit to compare"
        return state
    try:
        own = client is None
        if own:
            import httpx
            from src.services.http_client import tls_context
            client = httpx.AsyncClient(verify=tls_context(), timeout=10)
        try:
            latest, when, tag = await latest_published(client, build["channel"], build.get("track"))
            state.update(latest_sha=latest, latest_at=when, latest_tag=tag)
            if not latest:
                state["error"] = "nothing published yet"
            elif latest == build["sha"]:
                state.update(update_available=False, behind_by=0)
            else:
                cmp = await _get(client, f"/repos/{REPO}/compare/{build['sha']}...{latest}")
                # "ahead": the published commit is ahead of ours. "diverged"
                # (a local branch with its own commits) also lacks upstream's.
                status = cmp.get("status")
                state.update(update_available=status in ("ahead", "diverged"),
                             behind_by=int(cmp.get("ahead_by") or 0))
                if not cmp:
                    state.update(update_available=None, error="this build is unknown upstream")
                elif state["update_available"]:
                    state["changes"] = changes_from_commits(cmp.get("commits"))
                    state["internal"] = internal_count(cmp.get("commits"))
                    if build.get("track") != "release":
                        try:
                            await _label_builds(client, build, latest, state)
                        except Exception as e:  # noqa: BLE001 - the dialog then says "main"
                            logger.info("[update] build numbers unread: %s", e)
                    if build["channel"] == "container" and build.get("track") == "release":
                        try:
                            rel = await _get(client, f"/repos/{REPO}/releases?per_page=20")
                            state["releases"] = releases_between(
                                rel if isinstance(rel, list) else [], build.get("version") or "")
                        except Exception as e:  # noqa: BLE001 - the list without notes still stands
                            logger.info("[update] release notes unread: %s", e)
        finally:
            if own:
                await client.aclose()
    except Exception as e:  # noqa: BLE001 - a failed check only delays the hint
        state["error"] = f"{type(e).__name__}: {e}"[:200]
        logger.info("[update] check failed: %s", state["error"])
    return state


async def refresh_and_save(build: dict) -> dict:
    from src.database.runner import run_write
    state = await refresh(build)
    await run_write(save_state, state)
    if state.get("update_available"):
        logger.info("[update] a newer Curatarr is published: %s (%s commits ahead)",
                    (state.get("latest_sha") or "")[:7], state.get("behind_by"))
    return state


def enabled() -> bool:
    """The owner has not switched the check off: GitHub's switch in Settings ->
    Integrations, or UPDATE_CHECK=false in .env."""
    s = _settings()
    return bool(getattr(s, "UPDATE_CHECK", True)) and getattr(s, "service_on", lambda _id: True)("github")


def kick(build: dict, state: dict) -> None:
    """Start one background refresh when the stored answer is stale."""
    if not enabled() or not is_stale(state):
        return
    t = _running["task"]
    if t is not None and not t.done():
        return
    from src.services.bg_tasks import track_task
    _running["task"] = track_task(refresh_and_save(build), name="update_check")
