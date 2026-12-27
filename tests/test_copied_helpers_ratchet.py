"""One helper, one place: copies and new name-folding rules do not come in.

Two sessions that each need "the title, normalised" each write one, and the
two drift apart. Counted against ``tests/copied_helpers_baseline.json``,
which only ever goes down:

- ``copies``: functions in src/ whose bodies are the same, line for line
  (docstring and names of the functions aside, tiny ones not counted).
  Import the one that is there.
- ``ascii_folds``: patterns that throw away everything but a-z and 0-9, per
  file. A name in Cyrillic or Japanese becomes "" there, and two such names
  look like the same one. For titles there is
  ``library_memory.normalize_title``, which keeps every script; a key that
  must stay a-z0-9 for Latin names goes through ``name_script.with_own_script``.

A listed copy that only moved to another file or name: change its line in the
baseline by hand, ``--update`` does not add lines.

    python tests/test_copied_helpers_ratchet.py            # check
    python tests/test_copied_helpers_ratchet.py --update   # lower the baseline
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).with_name("copied_helpers_baseline.json")
SMALLEST = 350      # characters of the dumped body; below it a match says nothing
_ASCII_ONLY = re.compile(r"\[\^(?=[^\]]*a-z)(?=[^\]]*0-9)(?![^\]]*\\w)[^\]]*\]")
_RE_CALLS = {"sub", "compile", "split", "findall"}


def bodies(source: str, name: str) -> dict:
    """{body: ["file::function", ...]} of one file."""
    out = defaultdict(list)

    def walk(node: ast.AST, names: list) -> None:
        for n in ast.iter_child_nodes(node):
            here = names
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                here = [*names, n.name]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = n.body[1:] if ast.get_docstring(n) is not None else n.body
                dump = "\n".join(ast.dump(s) for s in body)
                if len(dump) >= SMALLEST:
                    out[dump].append(f"{name}::{'.'.join(here)}")
            walk(n, here)

    walk(ast.parse(source), [])
    return out


def ascii_folds(source: str) -> int:
    return sum(1 for n in ast.walk(ast.parse(source))
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr in _RE_CALLS and n.args
               and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
               and _ASCII_ONLY.search(n.args[0].value))


def measure(files: dict) -> dict:
    same, folds = defaultdict(list), Counter()
    for name, source in files.items():
        for dump, where in bodies(source, name).items():
            same[dump] += where
        if n := ascii_folds(source):
            folds[name] = n
    return {"copies": sorted(sorted(g) for g in same.values() if len(g) > 1),
            "ascii_folds": dict(sorted(folds.items()))}


def added(now: dict, base: dict) -> dict:
    """What the baseline does not allow. Counted, so a second copy inside
    one function name does not hide."""
    known = [Counter(g) for g in base["copies"]]
    return {"copies": [g for g in now["copies"] if not any(Counter(g) <= k for k in known)],
            "ascii_folds": {f: n for f, n in now["ascii_folds"].items()
                            if n > base["ascii_folds"].get(f, 0)}}


def self_check() -> None:
    body = "(x):\n    y = [v for v in x if v and v.strip()]\n    z = sorted(set(y))\n    return z[:3] + y\n"
    one = {"a.py": "def f" + body}
    base = measure(one)
    check("one function is no copy", base["copies"] == [])
    two = measure({**one, "b.py": "def g" + body.replace("):\n", "):\n    'Doc.'\n", 1)})
    check("a copy under another name, with a docstring", two["copies"] == [["a.py::f", "b.py::g"]])
    check("...is not allowed", added(two, base)["copies"] == [["a.py::f", "b.py::g"]])
    three = measure({**one, "b.py": "def g" + body, "c.py": "def h" + body})
    check("a third copy of a known pair is not allowed either", len(added(three, two)["copies"]) == 1)
    check("fewer copies are fine", not added(two, three)["copies"])
    check.table("a-z0-9 only", [
        ("a title fold", 're.sub(r"[^a-z0-9]+", " ", s)', 1),
        ("digits first, compiled", 're.compile("[^0-9a-z]")', 1),
        ("every script kept", r're.sub(r"[^\w]+", " ", s)', 0),
        ("letters it looks for", 're.findall("[a-z0-9]+", s)', 0)], ascii_folds)


def main() -> None:
    now = measure({p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8")
                   for p in sorted((ROOT / "src").rglob("*.py"))})
    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
    new = added(now, base) if base else {"copies": [], "ascii_folds": {}}
    if "--update" in sys.argv or base is None:
        if any(new.values()):
            print("refusing to raise the baseline:", new)
            sys.exit(1)
        BASELINE.write_text(json.dumps(now, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print("baseline written")
        base = now
    self_check()
    check(f"no new copy of a function (import the one that is there): {new['copies']}", not new["copies"])
    check("no new pattern that keeps only a-z and 0-9 (use library_memory.normalize_title or name_script.with_own_script): "
          f"{new['ascii_folds']}", not new["ascii_folds"])
    check("the baseline is as low as the code (run with --update when something went away)",
          any(new.values()) or now == base)
    print(f"  INFO  {len(base['copies'])} groups of copies, "
          f"{sum(base['ascii_folds'].values())} a-z0-9 patterns in {len(base['ascii_folds'])} files")
    check.done()


if __name__ == "__main__":
    main()
