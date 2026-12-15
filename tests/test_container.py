"""The container image: Curatarr on a NAS.

Docker itself is not available where this battery runs; the docker workflow
builds the image and starts it. These checks pin what that build relies on:
the .env lives in the data volume, the install is the hash-checked lock, the
process is not root, and nothing secret or bulky is sent as build context.

    python tests/test_container.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from src.paths import env_file  # noqa: E402


# ── where the .env lives ────────────────────────────────────────────────────
root = Path("/app")
check("without CURATARR_ENV_FILE the .env sits next to the app (desktop installs unchanged)",
      env_file(root, {}) == root / ".env" and env_file(root, {"CURATARR_ENV_FILE": "  "}) == root / ".env")
check("CURATARR_ENV_FILE moves it (the container: into the data volume)",
      env_file(root, {"CURATARR_ENV_FILE": "/app/data/.env"}) == Path("/app/data/.env"))

# ── the Dockerfile ──────────────────────────────────────────────────────────
df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
lines = [l.strip() for l in df.splitlines() if l.strip() and not l.strip().startswith("#")]
base = next(l for l in lines if l.startswith("FROM "))
check("the base image is pinned to a digest", re.search(r"@sha256:[0-9a-f]{64}$", base))
check("the install is the hash-checked lock",
      "pip install --require-hashes -r lock/requirements.txt" in df)
# The instructions as (keyword, argument), continuation lines joined.
instrs = [l.strip().split(None, 1) for l in re.sub(r"\\\n\s*", " ", df).splitlines()
          if l.strip() and not l.strip().startswith("#")]
image_env = {}
for kw, arg in instrs:
    if kw == "ENV":
        image_env.update(p.split("=", 1) for p in arg.split() if "=" in p)
check("no USER: the image starts as root only for the entrypoint, which drops to PUID:PGID",
      [a for k, a in instrs if k == "USER"] == []
      and [json.loads(a) for k, a in instrs if k == "ENTRYPOINT"] == [["/usr/local/bin/docker-entrypoint.sh"]])
check("the entrypoint is copied in and made executable",
      ["deploy/docker-entrypoint.sh", "/usr/local/bin/docker-entrypoint.sh"]
      in [a.split() for k, a in instrs if k == "COPY"]
      and any(a.startswith("chmod 0755 /usr/local/bin/docker-entrypoint.sh") for k, a in instrs if k == "RUN"))
check("PUID/PGID default to TrueNAS's apps user", image_env.get("PUID") == image_env.get("PGID") == "568",
      image_env)


# The entrypoint, run rather than read: under sh with fakes for id, find,
# chown and setpriv on PATH that log what they were asked.
def _entry(uid: str, env: dict, chown_fails: bool = False):
    import shutil
    import subprocess
    import tempfile
    sh = shutil.which("sh") or shutil.which("bash")
    if not sh:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "log"
        fakes = {
            "id": f'echo {uid}',
            "find": f'echo "find $*" >> "{log.as_posix()}"; ' + ("exit 1" if chown_fails else "exit 0"),
            "setpriv": f'echo "setpriv $*" >> "{log.as_posix()}"',
            "app": f'echo "app $*" >> "{log.as_posix()}"',
        }
        for name, body in fakes.items():
            p = Path(tmp) / name
            p.write_bytes(f"#!/bin/sh\n{body}\n".encode())
            p.chmod(0o755)
        path = Path(tmp).as_posix() + os.pathsep + os.environ.get("PATH", "")
        # The script as checked out: a CRLF copy would not start under sh.
        r = subprocess.run([sh, (ROOT / "deploy" / "docker-entrypoint.sh").as_posix(), "app", "--x"],
                           env={**os.environ, "PATH": path, **env}, capture_output=True, text=True)
        logged = log.read_text() if log.exists() else ""
        return r.returncode, logged, r.stderr


if _entry("0", {}) is None:
    print("  SKIP  the entrypoint runs: no sh on PATH (it runs in CI)")
else:
    rc, log, _ = _entry("0", {"PUID": "", "PGID": ""})
    check("as root with no PUID/PGID: hands /app/data to 568:568, then setpriv runs the app as 568",
          rc == 0 and "find /app/data" in log and "-user 568" in log
          and "setpriv --reuid=568 --regid=568 --clear-groups --inh-caps=-all -- app --x" in log,
          (rc, log))
    rc, log, _ = _entry("0", {"PUID": "99", "PGID": "100"})
    check("Unraid's ids: chown only what is not 99:100's, then the app as 99:100",
          rc == 0 and "! -user 99 -o ! -group 100" in log and "chown -h 99:100" in log
          and "setpriv --reuid=99 --regid=100" in log, (rc, log))
    rc, log, err = _entry("0", {"PUID": "0"})
    check("PUID=0 is refused before anything is touched", rc == 1 and log == "" and "root" in err, (rc, err))
    rc, log, err = _entry("0", {"PUID": "abc"})
    check("a PUID that is no number is refused", rc == 1 and log == "" and "number" in err, (rc, err))
    rc, log, err = _entry("0", {"PUID": "99", "PGID": "100"}, chown_fails=True)
    check("a share that refuses chown: a warning, the app still starts",
          rc == 0 and "warning" in err and "setpriv --reuid=99" in log, (rc, log, err))
    rc, log, _ = _entry("1000", {"PUID": "99"})
    check("started as non-root (--user): no chown, no setpriv, the app runs as it is",
          rc == 0 and log == "app --x\n", (rc, log))
check("the .env path is inside the data volume",
      "CURATARR_ENV_FILE=/app/data/.env" in df and 'VOLUME ["/app/data"]' in df)
copied = " ".join(l for l in lines if l.startswith("COPY "))
check("everything the app reads from its root is in the image",
      all(p in copied for p in ("src/", "frontend/", "assets/", "requirements.txt", "lock/")))
# The start command: the last top-level CMD (HEALTHCHECK has a CMD of its
# own), with its continuation lines joined.
cmd = re.findall(r"^CMD (.*?)(?<!\\)$", re.sub(r"\\\n\s*", " ", df), re.M)[-1]
check("uvicorn starts the app, binding the container's interface",
      '"uvicorn"' in cmd and '"--host", "0.0.0.0"' in cmd)
check("no --reload in the container", "--reload" not in cmd)

# ── what is never sent as build context ─────────────────────────────────────
ignore = {l.strip() for l in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
check("data, the .env and the venv stay out of the build context",
      {".env", "data/", "venv/", ".git"} <= ignore)

# ── the compose file ────────────────────────────────────────────────────────
compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
check("compose pulls the published image (GHCR names are lower-case)",
      "image: ghcr.io/randomname653/curatarr:latest" in compose)
check("compose mounts one volume at /app/data", re.search(r"- [^:\n]+:/app/data\s*$", compose, re.M))

# ── the workflow that builds it ─────────────────────────────────────────────
wf = (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
check("the image is published from main only, after the smoke test",
      "github.ref == 'refs/heads/main'" in wf and wf.index("Smoke test") < wf.index("Publish main to GHCR"))


# Two tracks, run rather than read: the Build and Publish steps' scripts run
# under bash with a fake docker that logs its arguments, once per matrix arch,
# then the manifest job's script, for a push to main and for a release tag,
# each step only when its `if` holds.
def _run_steps(steps, ref: str, extra: dict) -> list:
    import shutil
    import subprocess
    import tempfile
    import types

    bash = shutil.which("bash")
    if not bash:
        return None
    github = types.SimpleNamespace(ref=ref, event_name="push", ref_name=ref.rsplit("/", 1)[-1])
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "docker.log"
        fake = Path(tmp) / "docker"
        fake.write_text('#!/bin/sh\necho "$@" >> "$DOCKER_LOG"\n', encoding="utf-8")
        fake.chmod(0o755)
        for step in steps:
            name = step.get("name") or ""
            if not (name == "Build" or name.startswith("Publish") or name.startswith("Join")):
                continue
            cond = (step.get("if") or "True").replace("&&", " and ").replace("||", " or ")
            if not eval(cond, {"startsWith": lambda a, b: a.startswith(b), "github": github}):  # noqa: S307 - the workflow's own conditions
                continue
            env = {**os.environ, "PATH": tmp + os.pathsep + os.environ.get("PATH", ""), "DOCKER_LOG": str(log),
                   "GITHUB_REF": ref, "GITHUB_SHA": "a" * 40, "IMAGE": "ghcr.io/x/curatarr",
                   "GH_TOKEN": "t", "ACTOR": "a", "TAG": github.ref_name, **extra}
            subprocess.run([bash, "-e", "-c", step["run"]], env=env, check=True,
                           capture_output=True, timeout=30)
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


import yaml  # noqa: E402

jobs = yaml.safe_load(wf)["jobs"]
arches = [m["arch"] for m in jobs["image"]["strategy"]["matrix"]["include"]]
check("the image is built for amd64 and arm64", sorted(arches) == ["amd64", "arm64"], arches)
check("the manifest job waits for every architecture", jobs["manifest"]["needs"] == "image")


def _run_publish(ref: str) -> tuple | None:
    runs = [_run_steps(jobs["image"]["steps"], ref, {"ARCH": a}) for a in arches]
    join = _run_steps(jobs["manifest"]["steps"], ref, {})
    if join is None or None in runs:
        return None   # no bash on PATH
    return [line for r in runs for line in r], join


tag_of = lambda ref: ref.rsplit(":", 1)[-1]  # noqa: E731
pushed = lambda log: sorted(tag_of(line.split()[-1]) for line in log if line.startswith("push "))  # noqa: E731
joined = lambda log: sorted(tag_of(line.split()[line.split().index("-t") + 1])  # noqa: E731
                            for line in log if line.startswith("buildx imagetools create"))
sources = lambda log: sorted(tag_of(w) for line in log if line.startswith("buildx imagetools create")  # noqa: E731
                             for w in line.split()[line.split().index("-t") + 2:])
_main, _tag = _run_publish("refs/heads/main"), _run_publish("refs/tags/v1.2.0")
if _main is None or _tag is None:
    print("  SKIP  the publish scripts run: no bash on PATH (it runs in CI)")
else:
    main_arch, main_join = _main
    tag_arch, tag_join = _tag
    main_log, tag_log = main_arch + main_join, tag_arch + tag_join
    check("each architecture pushes only its own suffixed tag",
          pushed(main_arch) == ["sha-aaaaaaa-amd64", "sha-aaaaaaa-arm64"]
          and pushed(tag_arch) == ["1.2.0-amd64", "1.2.0-arm64"], (main_arch, tag_arch))
    check("a merge to main joins :main and its sha tag, never :latest",
          joined(main_join) == ["main", "sha-aaaaaaa"], main_join)
    check("a release tag joins :X.Y.Z and moves :latest", joined(tag_join) == ["1.2.0", "latest"], tag_join)
    check("every joined tag is made from exactly the per-arch tags that were pushed",
          set(sources(main_join)) == set(pushed(main_arch)) and set(sources(tag_join)) == set(pushed(tag_arch)),
          (sources(main_join), sources(tag_join)))
    check("each build is labelled with its track",
          any("CURATARR_BUILD_TRACK=main" in line for line in main_log)
          and any("CURATARR_BUILD_TRACK=release" in line for line in tag_log), (main_log[:1], tag_log[:1]))


def run_blocks(text):
    """The script of every ``run:`` step: its own line plus the lines indented
    deeper than the ``run:`` key."""
    out, cur, indent = [], None, 0
    for line in text.splitlines():
        stripped = line.lstrip()
        depth = len(line) - len(stripped)
        if cur is not None:
            if stripped and depth <= indent:
                out.append("\n".join(cur))
                cur = None
            else:
                cur.append(line)
                continue
        m = re.match(r"(\s*)(?:- )?run:(.*)$", line)
        if m:
            indent, cur = len(m.group(1)), [m.group(2)]
    if cur is not None:
        out.append("\n".join(cur))
    return out


scripts = run_blocks(wf)
check("no workflow expression is interpolated into a shell script (they go through env:)",
      scripts and not any("${{" in s for s in scripts))

check.done()
