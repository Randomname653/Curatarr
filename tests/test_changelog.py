"""CHANGELOG.md lines are written on merge, from the PR's description.

Every PR used to append its line to the end of `## Unreleased`, so
the second of two open PRs always conflicted there (GitHub ignores
merge=union). The line moved into the PR's `## Changelog` section;
.github/workflows/changelog.yml runs src/changelog.py after each push to
main. Fixtures are invented.

    python tests/test_changelog.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import pathlib
import tempfile

from src import changelog as cl

BASE = ("# Changelog\r\n\r\n---\r\n\r\n## Unreleased\r\n\r\n- **Fixed:** an old thing (#10).\r\n"
        "- A wrapped line that mentions (#30) in passing and goes on\r\n  to its end (#11).\r\n"
        "\r\n---\r\n\r\n## 2026-11-30 - v1.3.0\r\n\r\n- older (#9).\r\n")

# ── which PRs a push merged ─────────────────────────────────────────────────
subjects = ["CHANGELOG: lines for #21",                       # git log: newest first
            "Merge pull request #22 from someone/branch-b",
            "A squashed change (#21)",
            "Merge pull request #20 from someone/branch-a",
            "Typo fix on main"]
check("merge and squash subjects give their PR, oldest first; other commits none",
      cl.merged_prs(subjects) == [20, 21, 22], cl.merged_prs(subjects))

# ── the line: the description's section, else the title ─────────────────────
body = ("## What & why\r\n\r\nSomething.\r\n\r\n## Changelog\r\n\r\n<!-- the template's hint -->\r\n"
        "**Fixed:** the sidebar keeps its place\r\nafter a reload\r\n\r\n## Checks\r\n\r\n- [x] green\r\n")
check("the section, comments dropped, joined, numbered",
      cl.entry(20, "Fixed: something else", body) == "- **Fixed:** the sidebar keeps its place after a reload (#20).",
      cl.entry(20, "Fixed: something else", body))
check("a bullet and a number the author wrote are not doubled",
      cl.entry(20, "", "## Changelog\n- **New:** a thing (#20).\n") == "- **New:** a thing (#20).")
last = ("## What\n\nSomething.\n\n## Changelog\nFixed: the badge reads right\n\n"
        "🤖 Generated with [a tool](https://example.test)\n")
check("a section written last ends before the footer (#472-#490 carried it into CHANGELOG.md)",
      cl.entry(24, "", last) == "- Fixed: the badge reads right (#24).", cl.entry(24, "", last))
check("...and before a rule or a second paragraph",
      cl.entry(25, "", "## Changelog\nNew: a thing\n---\nfooter\n") == "- New: a thing (#25)."
      and cl.entry(26, "", "## Changelog\n\nNew: a thing\nthat wraps\n\nA note for reviewers.\n")
      == "- New: a thing that wraps (#26).")
empty = "## Changelog\n\n<!-- one line for CHANGELOG.md -->\n\n## Checks\n"
check("only the template's comment: the title is the line, its prefix in bold",
      cl.entry(21, "security: backups carry no tokens", empty) == "- **Security:** backups carry no tokens (#21).",
      cl.entry(21, "security: backups carry no tokens", empty))
check("a title without a prefix stays plain (internals)",
      cl.entry(22, "Stale comments match the code", None) == "- Stale comments match the code (#22).")
long = cl.entry(23, "New: " + " ".join(["word"] * 60), "")
check("a long line wraps at 100 with a two-space continuation",
      all(len(l) <= 100 for l in long.split("\n")) and long.count("\n") >= 2
      and all(l.startswith("  ") for l in long.split("\n")[1:]) and long.endswith("(#23)."), long)

# ── into the file, in merge order, once ─────────────────────────────────────
texts = {20: ("Fixed: x", body), 21: ("security: backups carry no tokens", empty),
         22: ("Stale comments match the code", ""), 11: ("Fixed: already there", ""),
         30: ("New: mentioned elsewhere only", "")}
asked = []


def fetch(n):
    asked.append(n)
    return {"number": n, "title": texts[n][0], "body": texts[n][1]}


with tempfile.TemporaryDirectory() as d:
    f = pathlib.Path(d) / "CHANGELOG.md"
    f.write_bytes(BASE.encode("utf-8"))
    added = cl.run([20, 21, 11, 30], path=f, fetch=fetch, log=lambda s: None)
    out = f.read_bytes().decode("utf-8")
    check("new lines go to the end of Unreleased in merge order, CRLF kept",
          out == BASE.replace("  to its end (#11).\r\n",
                              "  to its end (#11).\r\n"
                              "- **Fixed:** the sidebar keeps its place after a reload (#20).\r\n"
                              "- **Security:** backups carry no tokens (#21).\r\n"
                              "- **New:** mentioned elsewhere only (#30).\r\n"), out)
    check("a PR already listed is skipped without asking GitHub; a mention inside another line is not a listing",
          added == [20, 21, 30] and asked == [20, 21, 30], (added, asked))
    again = cl.run([20, 21, 22], path=f, fetch=fetch, log=lambda s: None)
    after = f.read_bytes().decode("utf-8")
    check("a rerun adds only what is missing",
          again == [22] and after == out.replace("(#30).\r\n", "(#30).\r\n- Stale comments match the code (#22).\r\n"),
          after)
    f.write_text("# Changelog\n\n## 2026-11-30\n", encoding="utf-8")
    check("no Unreleased section: nothing written", cl.run([40], path=f, fetch=lambda n: {"title": "New: x"},
                                                           log=lambda s: None) == [])

check.done()
