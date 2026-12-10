"""The build under the sidebar and the "Update available" check.

build_info knows which commit runs (the image's CURATARR_BUILD_SHA, or HEAD
of a git checkout read from .git). update_check asks GitHub whether upstream
has published something newer - the last successful docker run on main for
a container, the newest main commit for a checkout - and only a published
commit AHEAD of ours counts. Fakes only: GitHub is never called.

    python tests/test_update_check.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import re
import shutil
import subprocess
import sys
import textwrap
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from src.services import build_info as bi  # noqa: E402
from src.services import update_check as uc  # noqa: E402


A = "a" * 40
B = "b" * 40
C = "c" * 40

# ── build_info ──────────────────────────────────────────────────────────────
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    check("no .git and no build env: unknown", bi.build({}, root)["channel"] == "unknown"
          and bi.build({}, root)["sha"] is None)
    b = bi.build({"CURATARR_BUILD_SHA": A, "CURATARR_BUILD_DATE": "2026-10-23T10:00:00Z"}, root)
    check("the image's build env wins: container channel, short sha, date",
          b["channel"] == "container" and b["sha"] == A and b["short"] == "aaaaaaa"
          and b["built"] == "2026-10-23T10:00:00Z" and b["version"])

    git = root / ".git"
    (git / "refs/heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs/heads/main").write_text(B + "\n")
    b = bi.build({}, root)
    check("a checkout: HEAD -> loose ref", b["channel"] == "git" and b["sha"] == B)

    (git / "refs/heads/main").unlink()
    (git / "packed-refs").write_text(f"# pack-refs with: peeled\n{C} refs/heads/main\n")
    check("...or packed-refs", bi.git_head(root) == C)

    (git / "HEAD").write_text(A + "\n")
    check("...or a detached HEAD", bi.git_head(root) == A)

    # A worktree: .git is a file naming its dir; refs live in the common dir.
    wt = root / "wt"
    wtdir = git / "worktrees" / "wt"
    wtdir.mkdir(parents=True)
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wtdir}\n")
    (wtdir / "HEAD").write_text("ref: refs/heads/feature\n")
    (wtdir / "commondir").write_text("../..\n")
    (git / "refs/heads/feature").write_text(B + "\n")
    check("a worktree: its HEAD, the common dir's refs", bi.git_head(wt) == B)

    (git / "HEAD").write_text("ref: refs/heads/gone\n")
    check("a ref that exists nowhere: None, no error", bi.git_head(root) is None)


# ── update_check.refresh, against a fake GitHub ─────────────────────────────
class Resp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeGitHub:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def get(self, url, headers=None):
        self.calls.append(url)
        for frag, (code, data) in self.routes.items():
            if frag in url:
                return Resp(code, data)
        return Resp(404, {})


def runs(sha):
    return (200, {"workflow_runs": [{"head_sha": sha, "updated_at": "2026-10-23T12:00:00Z"}]})


def refresh(build, routes):
    gh = FakeGitHub(routes)
    return asyncio.run(uc.refresh(build, client=gh)), gh


container = {"sha": A, "channel": "container"}
st, gh = refresh(container, {"/actions/workflows/docker.yml/runs": runs(A)})
check("container on the published build: no update, no compare call",
      st["update_available"] is False and st["for_sha"] == A and len(gh.calls) == 1
      and "branch=main" in gh.calls[0] and "status=success" in gh.calls[0])

st, gh = refresh(container, {"/actions/workflows/docker.yml/runs": runs(B),
                             f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 4})})
check("a newer image published: update, 4 commits newer",
      st["update_available"] is True and st["behind_by"] == 4 and st["latest_sha"] == B)

st, _ = refresh({"sha": A, "channel": "git"},
                {"/commits/main": (200, {"sha": B, "commit": {"committer": {"date": "d"}}}),
                 f"/compare/{A}...{B}": (200, {"status": "behind", "ahead_by": 0})})
check("a checkout AHEAD of main (a dev branch) is not told to update",
      st["update_available"] is False)

st, _ = refresh({"sha": A, "channel": "git"},
                {"/commits/main": (200, {"sha": B}),
                 f"/compare/{A}...{B}": (200, {"status": "diverged", "ahead_by": 2})})
check("diverged (own commits, and upstream's missing): update", st["update_available"] is True)

st, _ = refresh(container, {"/actions/workflows/docker.yml/runs": runs(B)})
check("a build GitHub does not know: no answer, an error to retry",
      st["update_available"] is None and "unknown upstream" in st["error"])

st, _ = refresh(container, {"/actions/workflows/docker.yml/runs": (403, {"message": "rate limit"})})
check("rate limited: an error, never raises", "error" in st and "update_available" not in st)

# ── tracks: a release image is offered releases, a :main image main builds ──
release = {"sha": A, "channel": "container", "track": "release"}
tag_runs = (200, {"workflow_runs": [
    {"head_branch": "main", "head_sha": C, "updated_at": "t3"},           # newer main build: not a release
    {"head_branch": "v1.2.0-beta", "head_sha": C, "updated_at": "t2"},    # not a plain release tag
    {"head_branch": "v1.2.0", "head_sha": B, "updated_at": "t1"}]})
st, gh = refresh(release, {"/actions/workflows/docker.yml/runs": tag_runs,
                           f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 9})})
check("a release image is offered the newest vX.Y.Z build, not a newer main build",
      st["latest_sha"] == B and st["update_available"] is True and "branch=main" not in gh.calls[0])
check("...and the dialog learns its tag", st["latest_tag"] == "v1.2.0"
      and uc.summarize(st, release)["latest_tag"] == "v1.2.0")
st, _ = refresh(release, {"/actions/workflows/docker.yml/runs": (200, {"workflow_runs": [
    {"head_branch": "main", "head_sha": C, "updated_at": "t"}]})})
check("no release published yet: nothing offered", st["latest_sha"] is None and "error" in st)
with tempfile.TemporaryDirectory() as tmp:
    b_rel = bi.build({"CURATARR_BUILD_SHA": A, "CURATARR_BUILD_TRACK": "release"}, Path(tmp))
    b_old = bi.build({"CURATARR_BUILD_SHA": A}, Path(tmp))
    check("the image's track: release when built so, main otherwise (old images too)",
          b_rel["track"] == "release" and b_old["track"] == "main" and bi.build({}, Path(tmp))["track"] is None)
ok_state = {"for_sha": A, "update_available": True}
check("the hint names the tag to pull: :latest for a release image, :main for a main image",
      ":latest" in uc.summarize(ok_state, b_rel)["how"] and ":main" in uc.summarize(ok_state, b_old)["how"])

# ── what changed in between (Sonarr-style New / Fixed / Security) ──────────
def commit(msg):
    return {"commit": {"message": msg}}


compare_commits = [   # GitHub lists them oldest first
    commit("Fixed: a typo inside a PR branch"),                          # a PR's own commit: never read
    commit("Merge pull request #10 from me/a\n\nNew: the bell lists what changed"),
    commit("Merge pull request #11 from me/b\n\n🛡️ Sentinel: [LOW] internal title"),
    commit("Merge remote-tracking branch 'origin/main' into me/c"),
    commit("Merge pull request #12 from me/c\n\nfixed:  one song is one play"),
    commit("Security: tokens stay out of backups (#13)"),               # a squash merge
    commit("Merge pull request #14 from me/d\n\nFixed: one song is one play"),  # same text again
]
ch = uc.changes_from_commits(compare_commits)
check("only prefixed PR titles count, newest first, kind lower-case, text trimmed and capitalised",
      ch == [{"kind": "security", "text": "Tokens stay out of backups", "pr": 13},
             {"kind": "fixed", "text": "One song is one play", "pr": 12},
             {"kind": "new", "text": "The bell lists what changed", "pr": 10}], ch)
check("the PRs without a prefix are counted, not listed; one PR seen twice counts once",
      uc.internal_count(compare_commits) == 1 and uc.internal_count(None) == 0
      and uc.internal_count(compare_commits + [commit("Bump lock (#15)"),
                                               commit("Merge pull request #15 from x/y\n\nBump lock")]) == 2)
check("nothing usable: an empty list, no error", uc.changes_from_commits(None) == []
      and uc.changes_from_commits([{}, {"commit": None}]) == [])

rels = [{"tag_name": "v1.2.3", "name": "Curatarr v1.2.3", "body": "**b**", "published_at": "p3"},
        {"tag_name": "v1.2.2", "name": "Curatarr v1.2.2", "body": "a"},
        {"tag_name": "v1.3.0-beta", "name": "beta", "prerelease": True},
        {"tag_name": "v1.2.4", "draft": True},
        {"tag_name": "v1.2.1", "name": "own"},
        {"tag_name": "v1.10.0", "name": "Curatarr v1.10.0", "body": "x" * 9000}]
picked = uc.releases_between(rels, "1.2.1")
check("releases newer than the running one, newest first by number (1.10 > 1.2), "
      "no drafts or betas, notes capped",
      [r["tag"] for r in picked] == ["v1.10.0", "v1.2.3", "v1.2.2"]
      and len(picked[0]["notes"]) == uc.MAX_NOTES, [r["tag"] for r in picked])

main_build = {"sha": A, "channel": "container", "version": "1.2.1"}
st, gh = refresh(main_build, {"/actions/workflows/docker.yml/runs": runs(B),
                              f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 7,
                                                            "commits": compare_commits})})
check("a :main image: the lines come from the compare; the only request more is the tags (build number)",
      [c["pr"] for c in st["changes"]] == [13, 12, 10] and "releases" not in st and len(gh.calls) == 3
      and "/tags" in gh.calls[2] and st.get("latest_label") is None, gh.calls)
s = uc.summarize(st, main_build)
check("the summary: the internal count, the steps' key, no tag for a :main build",
      s["internal"] == 1 and s["how_key"] == "container-main" and s["latest_tag"] is None, s)
rel_build = dict(main_build, track="release")
st, gh = refresh(rel_build, {"/actions/workflows/docker.yml/runs": (200, {"workflow_runs": [
                                 {"head_branch": "v1.2.3", "head_sha": B, "updated_at": "t"}]}),
                             f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 7,
                                                           "commits": compare_commits}),
                             "/releases?": (200, rels)})
check("a release image: the release notes in between too (one request more)",
      [r["tag"] for r in st["releases"]] == ["v1.10.0", "v1.2.3", "v1.2.2"] and len(gh.calls) == 3
      and st["changes"])
st, _ = refresh(rel_build, {"/actions/workflows/docker.yml/runs": (200, {"workflow_runs": [
                                {"head_branch": "v1.2.3", "head_sha": B, "updated_at": "t"}]}),
                            f"/compare/{A}...{B}": (200, {"status": "ahead", "commits": compare_commits}),
                            "/releases?": (403, {"message": "rate limit"})})
check("release notes unreadable: the update and its lines still stand",
      st["update_available"] is True and st["changes"] and "releases" not in st and "error" not in st)
st, gh = refresh(main_build, {"/actions/workflows/docker.yml/runs": runs(A)})
check("nothing newer: no lines asked for", "changes" not in st and len(gh.calls) == 1)
s = uc.summarize({"for_sha": A, "update_available": True, "changes": ch, "releases": picked}, main_build)
check("the summary hands both lists to the sidebar", s["changes"] == ch and s["releases"] == picked)
check("...and none when nothing is newer",
      "changes" not in uc.summarize({"for_sha": A, "update_available": False, "changes": ch}, main_build))

# ── build numbers: "1.3.0+47", the release plus its commits since ───────────
check("a build's label: release plus commits, the tag alone on the tag",
      uc.build_label("v1.3.0", 47) == "1.3.0+47" and uc.build_label("v1.3.0", 0) == "1.3.0")
check("the newest release tag by number, betas left out",
      uc.newest_release_tag([{"name": "v1.2.0"}, {"name": "v1.10.0-beta"}, {"name": "v1.10.0"}, {"name": "x"}])
      == "v1.10.0" and uc.newest_release_tag([]) is None)
tags = (200, [{"name": "v1.3.0"}, {"name": "v1.2.1"}])
st, gh = refresh(main_build, {"/actions/workflows/docker.yml/runs": runs(B),
                              f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 3}),
                              "/tags": tags,
                              f"/compare/v1.3.0...{B}": (200, {"status": "ahead", "ahead_by": 50})})
check("a :main update: the published build reads as the release plus its commits",
      st["latest_label"] == "1.3.0+50" and "own_label" not in st
      and uc.summarize(st, main_build)["latest_label"] == "1.3.0+50", st)
git_build = {"sha": A, "channel": "git", "version": "1.3.0"}
st, gh = refresh(git_build, {"/commits/main": (200, {"sha": B}),
                             f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 3}),
                             "/tags": tags,
                             f"/compare/v1.3.0...{B}": (200, {"status": "ahead", "ahead_by": 50}),
                             f"/compare/v1.3.0...{A}": (200, {"status": "ahead", "ahead_by": 47})})
check("a checkout learns its own number too", st["latest_label"] == "1.3.0+50" and st["own_label"] == "1.3.0+47"
      and uc.summarize(st, git_build)["own_label"] == "1.3.0+47", st)
st, _ = refresh(main_build, {"/actions/workflows/docker.yml/runs": runs(B),
                             f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 3}),
                             "/tags": tags,
                             f"/compare/v1.3.0...{B}": (200, {"status": "diverged", "ahead_by": 50})})
check("a build that does not descend from the tag gets no number", st.get("latest_label") is None
      and st["update_available"] is True)
st, _ = refresh(main_build, {"/actions/workflows/docker.yml/runs": runs(B),
                             f"/compare/{A}...{B}": (200, {"status": "ahead", "ahead_by": 3}),
                             "/tags": (403, {"message": "rate limit"})})
check("tags unreadable: the update and its lines still stand", st["update_available"] is True
      and "error" not in st and st.get("latest_label") is None)
with tempfile.TemporaryDirectory() as tmp:
    b = bi.build({"CURATARR_BUILD_SHA": A, "CURATARR_BUILD_VERSION": "1.3.0+47"}, Path(tmp))
    check("the image knows its own number", b["label"] == "1.3.0+47")
    check("...an image from before the numbers has none", bi.build({"CURATARR_BUILD_SHA": A}, Path(tmp))["label"] is None)

st, gh = refresh({"sha": None, "channel": "unknown"}, {})
check("no commit to compare: GitHub is not asked", gh.calls == [] and "error" in st)

# ── staleness, summary, kick ────────────────────────────────────────────────
now = time.time()
check("a fresh answer is kept for an hour", not uc.is_stale({"checked_at": now - 3000}, now)
      and uc.is_stale({"checked_at": now - 3601}, now))
check("an error is retried after 30 min", uc.is_stale({"checked_at": now - 1801, "error": "x"}, now)
      and not uc.is_stale({"checked_at": now - 600, "error": "x"}, now))
check("never asked: stale", uc.is_stale({}, now))

s = uc.summarize({"for_sha": A, "update_available": True, "latest_sha": B, "behind_by": 3}, container)
check("summary for this build: latest, how to update", s["update_available"] is True
      and s["latest_short"] == "bbbbbbb" and "TrueNAS" in s["how"])
check("an answer about ANOTHER build (the image changed) does not count",
      uc.summarize({"for_sha": C, "update_available": True}, container) == {"update_available": None})
check("no how-to when nothing is newer",
      "how" not in uc.summarize({"for_sha": A, "update_available": False}, container))

started = []
saved = (uc._settings, uc._running["task"])
import src.services.bg_tasks as bg  # noqa: E402
saved_track = bg.track_task


class Done:
    def done(self):
        return False


def fake_track(coro, name=None):
    coro.close()
    started.append(name)
    return Done()


bg.track_task = fake_track
try:
    uc._settings = lambda: type("S", (), {"UPDATE_CHECK": False})()
    uc._running["task"] = None
    uc.kick(container, {})
    check("UPDATE_CHECK=false: never asks", started == [])
    uc._settings = lambda: type("S", (), {"UPDATE_CHECK": True, "service_on": staticmethod(lambda sid: sid != "github")})()
    uc.kick(container, {})
    check("GitHub switched off in Settings -> Integrations: never asks", started == [])
    uc._settings = lambda: type("S", (), {"UPDATE_CHECK": True})()
    uc.kick(container, {"checked_at": time.time()})
    check("a fresh answer: no refresh", started == [])
    uc.kick(container, {})
    uc.kick(container, {})
    check("stale: ONE background refresh, not one per request", started == ["update_check"])
finally:
    uc._settings, uc._running["task"] = saved
    bg.track_task = saved_track

# ── the endpoint ────────────────────────────────────────────────────────────
import src.main as main  # noqa: E402  (importing runs no lifespan)

saved = (uc.aload_state, uc.kick, bi._cache.get("value"), uc.enabled)
kicked = []


async def fake_load():
    return {"for_sha": A, "update_available": True, "latest_sha": B, "behind_by": 1}


uc.aload_state = fake_load
uc.kick = lambda b, s: kicked.append(b["sha"])
uc.enabled = lambda: True
bi._cache["value"] = dict(container, version="9.9", short="aaaaaaa", built=None)
try:
    member = asyncio.run(main.system_version(user=type("U", (), {"is_admin": False})()))
    check("a member sees the build, not the update status, and starts no check",
          member["short"] == "aaaaaaa" and "update" not in member and kicked == [])
    admin = asyncio.run(main.system_version(user=type("U", (), {"is_admin": True})()))
    check("an admin gets the update status, and a refresh is kicked",
          admin["update"]["update_available"] is True and kicked == [A])
    uc.enabled = lambda: False
    off = asyncio.run(main.system_version(user=type("U", (), {"is_admin": True})()))
    check("switched off: no update hint (a stored answer would go stale unnoticed), no check",
          "update" not in off and kicked == [A])
finally:
    uc.aload_state, uc.kick, uc.enabled = saved[0], saved[1], saved[3]
    if saved[2] is None:
        bi._cache.pop("value", None)
    else:
        bi._cache["value"] = saved[2]

# ── wiring ──────────────────────────────────────────────────────────────────
docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
check("the image carries its commit, after the dependency layer (pip stays cached)",
      "ARG CURATARR_BUILD_SHA" in docker and "ENV CURATARR_BUILD_SHA=$CURATARR_BUILD_SHA" in docker
      and docker.index("pip install") < docker.index("ARG CURATARR_BUILD_SHA")
      and "org.opencontainers.image.revision=$CURATARR_BUILD_SHA" in docker)
wf = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
check("the docker workflow passes the commit (from the env, no ${{ }} in the script)",
      '--build-arg CURATARR_BUILD_SHA="$GITHUB_SHA"' in wf
      and 'printenv CURATARR_BUILD_SHA)" = "$GITHUB_SHA"' in wf)
# The workflow's build number, run (not read): its shell lines from
# "desc=$(" to the echo, with git describe's answer put in by hand. The smoke
# test in the workflow checks that the number lands in the image.
_sh = re.search(r"^ *desc=\$\(git describe.*?\n(.*?)^ *echo \"build number", wf, re.S | re.M)
_bash = shutil.which("bash")
if _sh and _bash:
    def _label(desc):
        script = f"desc='{desc}'\n" + textwrap.dedent(_sh.group(1)) + 'printf %s "$label"\n'
        return subprocess.run([_bash, "-ec", script], capture_output=True, text=True).stdout
    check("the workflow's build number: release plus commits, the release alone on its tag, none without a tag",
          _label("v1.3.0-458-g5cd1b7de") == "1.3.0+458" and _label("v1.3.0-0-gd5c5121a") == "1.3.0"
          and _label("v10.2.13-7-gabcdef0") == "10.2.13+7" and _label("") == "",
          [_label(d) for d in ("v1.3.0-458-g5cd1b7de", "v1.3.0-0-gd5c5121a", "")])
else:
    check("the workflow still computes a build number from git describe", _sh is not None)
compose = (ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8")
check("compose offers pull_policy: always, off by default (not every line is fast)",
      "# pull_policy: always" in compose
      and not any(l.strip() == "pull_policy: always" for l in compose.splitlines()))

sys.path.insert(0, str(ROOT / "tests"))
import frontend_files as ff  # noqa: E402
html, js = ff.markup(), ff.script()
check("the sidebar footer has the version and a hidden admin update button",
      'id="sb-version"' in html and 'id="sb-update"' in html
      and 'data-action="showUpdateInfo"' in html
      and html.index('class="sb-footer"') < html.index('id="sb-version"'))
check("...wired: the action is registered and setUser loads the version",
      "  showUpdateInfo,\n" in (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
      and "loadVersion();" in (ROOT / "frontend/js/auth.js").read_text(encoding="utf-8")
      and "/api/system/version" in js)

check.done()
