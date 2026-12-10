"""CHANGELOG.md's `## Unreleased` lines, written on merge.

Every pull request used to add its own line to CHANGELOG.md. Two open PRs
both appended to the end of `## Unreleased`, so the second one to merge
always conflicted, and GitHub ignores `merge=union` in .gitattributes. Now
the line lives in the PR's description, under a `## Changelog` heading, and
.github/workflows/changelog.yml runs this after every push to main: each PR
merged by the push gets its line at the end of `## Unreleased`, in merge
order, with its number.

* No `## Changelog` section (or only the template's comment): the title is
  the line, `Fixed: x` becoming `- **Fixed:** x (#N).`
* A PR whose number already appears in CHANGELOG.md is skipped, so a rerun,
  or a PR that still wrote its line by hand, never doubles it.
* Only standard library, and `gh` for the PR text: it runs before any
  dependency is installed.

    python -m src.changelog --range BEFORE..AFTER   lines for the PRs merged in that range
    python -m src.changelog --pr N                  the line for one PR
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Callable, List, Optional

try:                     # no console window when this runs from a Windows checkout
    from src.winproc import NO_WINDOW
except ImportError:      # run as a bare script path
    NO_WINDOW = {}

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
WIDTH = 100

# The two subjects a merged PR leaves on main's first-parent line; the same
# shapes src/services/update_check.py reads.
_PR_MERGE = re.compile(r"^Merge pull request #(\d+) from \S+$")
_SQUASH = re.compile(r"^.*\S\s+\(#(\d+)\)$")
_PREFIX = re.compile(r"^\s*(new|fixed|security)\s*:\s*(\S.*)$", re.I)
_SECTION = re.compile(r"^##\s+changelog\s*$", re.I)
# The PR's footer: a rule, or the "🤖 Generated with …" attribution line.
_FOOTER = re.compile(r"^(-{3,}|\*{3,}|_{3,}|🤖.*|generated with .*)$", re.I)


def merged_prs(subjects: List[str]) -> List[int]:
    """PR numbers from first-parent commit subjects, oldest first."""
    out = []
    for s in reversed(subjects):                      # git log lists newest first
        m = _PR_MERGE.match(s.strip()) or _SQUASH.match(s.strip())
        if m and int(m.group(1)) not in out:
            out.append(int(m.group(1)))
    return out


def section(body: str) -> str:
    """The first paragraph under `## Changelog`, comments removed, as one
    line. It ends at a blank line after its text, the next heading, or a
    footer (`---`, "🤖 Generated with …"): a section written last in the
    description carried the PR's footer into CHANGELOG.md (#472-#490)."""
    body = re.sub(r"<!--.*?-->", "", (body or "").replace("\r\n", "\n"), flags=re.S)
    lines, inside = [], False
    for line in body.split("\n"):
        s = line.strip()
        if _SECTION.match(s):
            inside = True
            continue
        if not inside:
            continue
        if re.match(r"^#{1,6}\s", s) or _FOOTER.match(s) or (not s and lines):
            break
        if s:
            lines.append(s)
    return " ".join(lines).strip()


def entry(number: int, title: str, body: str) -> str:
    """The CHANGELOG line for one PR, wrapped like the lines already there."""
    text = section(body)
    if not text:
        m = _PREFIX.match(title or "")
        text = f"**{m.group(1).capitalize()}:** {m.group(2).strip()}" if m else (title or "").strip()
    text = re.sub(r"^[-*]\s+", "", text)
    text = re.sub(r"\s*\(#\d+\)\.?\s*$", "", text).rstrip(" .")
    text = f"{text} (#{number})."
    return "\n".join(textwrap.wrap("- " + text, width=WIDTH, subsequent_indent="  ",
                                   break_long_words=False, break_on_hyphens=False))


def listed(text: str, number: int) -> bool:
    """True when an entry ends with this PR's number: `(#N).` at a line end,
    not a mention of it inside another entry."""
    return re.search(rf"\(#{number}\)\.?[ \t]*\r?$", text, re.M) is not None


def add(path: Path, number: int, line: str) -> bool:
    """Append `line` as the last entry of `## Unreleased`. False when the PR
    is already in the file or the section is missing. Keeps CRLF."""
    path = Path(path)
    raw = path.read_bytes().decode("utf-8")
    if listed(raw, number):
        return False
    eol = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.replace("\r\n", "\n").split("\n")
    if "## Unreleased" not in lines:
        return False
    i = lines.index("## Unreleased") + 1
    while i < len(lines) and not (lines[i].startswith("## ") or lines[i] == "---"):
        i += 1
    while lines[i - 1] == "":
        i -= 1
    lines[i:i] = line.split("\n")
    path.write_bytes(eol.join(lines).encode("utf-8"))
    return True


def _gh_pr(number: int) -> dict:
    r = subprocess.run(["gh", "pr", "view", str(number), "--json", "number,title,body"],
                       capture_output=True, text=True, encoding="utf-8", check=True, **NO_WINDOW)
    return json.loads(r.stdout)


def _git_subjects(rev_range: str) -> List[str]:
    r = subprocess.run(["git", "log", "--first-parent", "--format=%s", rev_range],
                       capture_output=True, text=True, encoding="utf-8", check=True, cwd=str(ROOT), **NO_WINDOW)
    return [s for s in r.stdout.splitlines() if s.strip()]


def run(numbers: List[int], path: Path = CHANGELOG, fetch: Callable[[int], dict] = _gh_pr,
        log=print) -> List[int]:
    """Add the line of every PR in `numbers` that is not in the file yet;
    returns the numbers added."""
    added = []
    for n in numbers:
        if listed(Path(path).read_bytes().decode("utf-8"), n):
            log(f"[changelog] #{n} already listed")
            continue
        pr = fetch(n)
        if add(path, n, entry(n, pr.get("title") or "", pr.get("body") or "")):
            added.append(n)
            log(f"[changelog] #{n} added")
    return added


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="CHANGELOG.md lines from merged pull requests")
    ap.add_argument("--range", help="git range BEFORE..AFTER of a push to main")
    ap.add_argument("--pr", type=int, action="append", default=[], help="a PR number (repeatable)")
    args = ap.parse_args(argv)
    numbers = list(args.pr)
    if args.range:
        numbers += merged_prs(_git_subjects(args.range))
    added = run(numbers)
    print(f"[changelog] {len(added)} line(s) added" + (": " + ", ".join(f"#{n}" for n in added) if added else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
