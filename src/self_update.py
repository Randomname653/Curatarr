"""A desktop install updates itself.

A Windows install is a git checkout of main. "Update" means exactly one
thing: fast-forward it to origin/main, then restart the way the tray always
restarts (its preflight installs what the lock asks for). Nothing is merged,
stashed or overwritten. A node is moved to a TARGET instead:
the commit its server runs (services/node_match), forward with a
fast-forward or back with ``reset --keep`` - only to a commit on its own
origin/main, never to anything the caller made up. The checkout is left
alone and the reason is said out loud when it:

- is not on main (a dev branch, a detached HEAD),
- has changes to tracked files,
- has commits of its own that main does not have.

The remote is whatever ``origin`` this checkout already names; no URL, ref
or command ever comes from outside (the server's update request carries none).
``check()`` fetches; the tray asks for it on demand, the PC agent every
CHECK_EVERY_S and reports the answer to the server.

    python -m src.self_update            check and print
    python -m src.self_update --apply    fast-forward when possible
    python -m src.self_update --apply SHA    move to that commit of main
"""
from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from src.paths import ROOT
from src.services.i18n import refuse

logger = logging.getLogger(__name__)

BRANCH = "main"
CHECK_EVERY_S = 3600      # a git fetch: no API quota involved
_TIMEOUT_S = 60


def _no_window() -> dict:
    try:
        from src.winproc import NO_WINDOW
        return dict(NO_WINDOW)
    except ImportError:
        return {}


def git(*args: str, root: Path = ROOT, run: Callable = subprocess.run) -> "tuple[int, str]":
    """(exit code, stdout+stderr) of one git command in the checkout. A
    missing git is (127, ...), a hang (124, ...); never raises."""
    try:
        p = run(["git", *args], cwd=str(root), capture_output=True, text=True,
                timeout=_TIMEOUT_S, **_no_window())
    except FileNotFoundError:
        return 127, "git is not installed or not on PATH"
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0]} did not finish within {_TIMEOUT_S} s"
    except OSError as e:
        return 126, str(e)
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def check(*, fetch: bool = True, root: Path = ROOT, run: Callable = subprocess.run) -> dict:
    """Where this checkout stands against origin/main:
    {"head", "latest", "behind", "ahead", "branch", "dirty", "can_update",
    "reason", "checked_at"}. ``reason`` says why it cannot update (or what
    failed); empty when it can or there is nothing to do."""
    out = {"head": None, "latest": None, "behind": None, "ahead": None, "branch": None,
           "dirty": False, "can_update": False, "reason": "", "checked_at": time.time()}

    def g(*a):
        return git(*a, root=root, run=run)

    rc, head = g("rev-parse", "HEAD")
    if rc != 0:
        refuse(out, "update.why.not_git" if rc != 127 else "update.why.no_git")
        return out
    out["head"] = head.splitlines()[-1].strip()
    rc, branch = g("rev-parse", "--abbrev-ref", "HEAD")
    name = branch.strip() if rc == 0 else ""
    out["branch"] = name if name and name != "HEAD" else None   # detached HEAD says "HEAD"
    rc, porcelain = g("status", "--porcelain", "--untracked-files=no")
    out["dirty"] = rc != 0 or bool(porcelain.strip())
    if fetch:
        rc, msg = g("fetch", "--quiet", "origin", BRANCH)
        if rc != 0:
            refuse(out, "update.why.no_origin", error=(msg.splitlines()[-1] if msg else str(rc))[:160])
            return out
    rc, latest = g("rev-parse", f"origin/{BRANCH}")
    if rc != 0:
        refuse(out, "update.why.no_branch", branch=BRANCH)
        return out
    out["latest"] = latest.strip()
    rc, counts = g("rev-list", "--left-right", "--count", f"HEAD...origin/{BRANCH}")
    try:
        ahead, behind = (int(x) for x in counts.split())
    except ValueError:
        refuse(out, "update.why.no_compare")
        return out
    out.update(ahead=ahead, behind=behind)
    if out["branch"] != BRANCH:
        if out["branch"]:
            refuse(out, "update.why.other_branch", branch=out["branch"], main=BRANCH)
        else:
            refuse(out, "update.why.detached", main=BRANCH)
    elif out["dirty"]:
        refuse(out, "update.why.dirty")
    elif ahead:
        refuse(out, "update.why.ahead", n=ahead, main=BRANCH)
    else:
        out["can_update"] = behind > 0
    return out


_HEX = frozenset("0123456789abcdef")


def is_commit_id(value) -> bool:
    """A full commit id: 40 lowercase hex, nothing else (no ref, no option)."""
    return isinstance(value, str) and len(value) == 40 and set(value) <= _HEX


# Files no running Curatarr reads: the changelog workflow commits
# CHANGELOG.md right after every merge, so a server built from the merge and
# a node on the workflow's commit run the same code one commit apart.
NOT_CODE = frozenset({"CHANGELOG.md"})


def same_code(a, b, *, root: Path = ROOT, run: Callable = subprocess.run) -> Optional[bool]:
    """Whether commits ``a`` and ``b`` differ in NOT_CODE files only. None
    when that cannot be said here: not two commit ids, or git does not know
    one of them (this checkout has not fetched it yet)."""
    if not (is_commit_id(a) and is_commit_id(b)):
        return None
    if a == b:
        return True
    rc, out = git("diff", "--name-only", a, b, root=root, run=run)
    if rc != 0:
        return None
    return {line.strip() for line in out.splitlines() if line.strip()} <= NOT_CODE


def apply(*, target: Optional[str] = None, root: Path = ROOT,
          run: Callable = subprocess.run) -> dict:
    """Fast-forward to origin/main when ``check`` allows it - or, with a
    ``target``, move to exactly that commit (see the module docstring).
    {"ok", "updated", "from", "to", "behind", "reason"}: ``ok`` with
    ``updated`` False means it was already there. A restart is the
    caller's job."""
    if target is not None:
        target = str(target).strip().lower()
        if not is_commit_id(target):
            return refuse({"ok": False, "updated": False, "from": None, "to": None, "behind": None},
                          "update.why.bad_target")
    st = check(root=root, run=run)
    res = {"ok": False, "updated": False, "from": st["head"], "to": st["head"],
           "behind": st["behind"], "reason": st["reason"], "reason_i18n": st.get("reason_i18n")}
    if st["reason"]:
        return res
    if target is not None:
        return _move_to(target, st, res, root=root, run=run)
    if not st["behind"]:
        res["ok"] = True
        return res
    rc, msg = git("merge", "--ff-only", "--quiet", f"origin/{BRANCH}", root=root, run=run)
    if rc != 0:
        refuse(res, "update.why.ff_refused", error=(msg.splitlines()[-1] if msg else str(rc))[:160])
        return res
    rc, head = git("rev-parse", "HEAD", root=root, run=run)
    res.update(ok=True, updated=True, to=head.strip() if rc == 0 else st["latest"])
    logger.info("[update] fast-forwarded %s -> %s (%s commits)",
                (res["from"] or "")[:7], (res["to"] or "")[:7], st["behind"])
    return res


def _move_to(target: str, st: dict, res: dict, *, root: Path, run: Callable) -> dict:
    """``apply`` with a target, after ``check`` found the checkout clean, on
    main and without commits of its own."""
    if st["head"] == target:
        res["ok"] = True
        return res
    # Only a commit that main has: the server's build, never a stray one.
    rc, _ = git("merge-base", "--is-ancestor", target, f"origin/{BRANCH}", root=root, run=run)
    if rc != 0:
        refuse(res, "update.why.not_on_main", sha=target[:7], main=BRANCH)
        return res
    rc, _ = git("merge-base", "--is-ancestor", "HEAD", target, root=root, run=run)
    forward = rc == 0
    # Back: reset --keep moves HEAD and the files and refuses where a
    # change of its own would be lost (check found none to begin with).
    cmd = ("merge", "--ff-only", "--quiet", target) if forward else ("reset", "--keep", "--quiet", target)
    rc, msg = git(*cmd, root=root, run=run)
    if rc != 0:
        refuse(res, "update.why.ff_refused" if forward else "update.why.back_refused",
               error=(msg.splitlines()[-1] if msg else str(rc))[:160])
        return res
    rc, head = git("rev-parse", "HEAD", root=root, run=run)
    res.update(ok=True, updated=True, to=head.strip() if rc == 0 else target)
    logger.info("[update] %s %s -> %s (the server's build)", "fast-forwarded" if forward else "went back",
                (res["from"] or "")[:7], (res["to"] or "")[:7])
    return res


class Checker:
    """The last ``check`` for the agent's report, refreshed in the background
    at most every CHECK_EVERY_S (a fetch is a network call; the server polls
    every 5 s)."""

    def __init__(self, check_fn: Callable[[], dict] = check, every: float = CHECK_EVERY_S):
        import threading
        self._check = check_fn
        self._every = every
        self._last: Optional[dict] = None
        self._lock = threading.Lock()
        self._running = False

    def _run(self) -> None:
        try:
            res = self._check()
        except Exception as e:  # noqa: BLE001 - a failed check is reported, never raised
            res = refuse({"checked_at": time.time()}, "update.why.check_failed", error=str(e)[:160])
        with self._lock:
            self._last, self._running = res, False

    def refresh(self) -> None:
        import threading
        with self._lock:
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._run, name="curatarr-update-check", daemon=True).start()

    def report(self) -> Optional[dict]:
        """The last answer (None before the first); kicks a refresh when stale."""
        with self._lock:
            last = self._last
        if last is None or time.time() - float(last.get("checked_at") or 0) >= self._every:
            self.refresh()
        if last is None:
            return None
        return {k: last.get(k) for k in ("head", "latest", "behind", "can_update", "reason",
                                         "reason_i18n", "checked_at")}

    def forget(self) -> None:
        with self._lock:
            self._last = None


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if "--apply" in sys.argv:
        i = sys.argv.index("--apply")
        r = apply(target=sys.argv[i + 1] if len(sys.argv) > i + 1 else None)
        print(r)
        sys.exit(0 if r["ok"] else 1)
    print(check())
