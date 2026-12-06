"""Is there a newer Curatarr than this one? (2026-10-23)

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

What changed in between (2026-11-29), the way Sonarr and Radarr list it: a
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
# image takes ~10 min to build after a merge anyway (2026-10-24, was 6 h).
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
           "latest_at": state.get("latest_at"), "behind_by": state.get("behind_by"),
           "checked_at": state.get("checked_at")}
    if out["update_available"]:
        out["how"] = HOW.get(_how_key(build), "")
        out["changes"] = state.get("changes") or []
        out["releases"] = state.get("releases") or []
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
        # at least a minute then (API audit review, 2026-12-03).
        # Asking again before the reset only counts against the next hour
        # (API audit, 2026-12-03).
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
    """(sha, when) of what upstream offers this kind of install."""
    if channel == "container" and track == "release":
        # A tag push runs the workflow with the tag as its head_branch.
        data = await _get(client, f"/repos/{REPO}/actions/workflows/docker.yml/runs"
                                  f"?status=success&event=push&per_page=50")
        for run in data.get("workflow_runs") or []:
            if _RELEASE_TAG.match(run.get("head_branch") or ""):
                return run.get("head_sha"), run.get("updated_at")
        return None, None
    if channel == "container":
        data = await _get(client, f"/repos/{REPO}/actions/workflows/docker.yml/runs"
                                  f"?branch=main&status=success&event=push&per_page=1")
        runs = data.get("workflow_runs") or []
        return (runs[0].get("head_sha"), runs[0].get("updated_at")) if runs else (None, None)
    data = await _get(client, f"/repos/{REPO}/commits/main")
    return data.get("sha"), ((data.get("commit") or {}).get("committer") or {}).get("date")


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
            latest, when = await latest_published(client, build["channel"], build.get("track"))
            state.update(latest_sha=latest, latest_at=when)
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
