"""Prompt texts live in src/prompts, each with a note.

- Every public name there has a comment right above it: who reads the text
  ("Read by:"), what is put in ("Filled in:", for a function) and the reason
  for the wording ("Why:"). No known reason is said as such.
- src/prompts holds text only: it imports nothing from the app.
- Long prose elsewhere in src/ is counted per file against
  ``tests/prompt_home_baseline.json``, which only ever goes down: a new
  prompt belongs in src/prompts. A long text no model reads: change the
  file's line in the baseline by hand.

    python tests/test_prompt_home.py            # check
    python tests/test_prompt_home.py --update   # lower the baseline
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "src" / "prompts"
BASELINE = Path(__file__).with_name("prompt_home_baseline.json")
WORDS = 40      # a text this long is prose; below it labels and messages drown the count


def long_texts(source: str) -> int:
    """Strings of WORDS words or more, docstrings aside. An f-string counts as one."""
    tree = ast.parse(source)
    skip = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    count = 0
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            skip |= {id(v) for v in n.values}
            text = " ".join(v.value for v in n.values
                            if isinstance(v, ast.Constant) and isinstance(v.value, str))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            text = n.value
        else:
            continue
        count += id(n) not in skip and len(text.split()) >= WORDS
    return count


def without_note(source: str) -> list:
    """Public names of a prompt file whose comment above lacks a part."""
    lines, bad = source.splitlines(), []
    for n in ast.parse(source).body:
        if isinstance(n, ast.FunctionDef):
            name, needs = n.name, ("Read by:", "Filled in:", "Why:")
        elif isinstance(n, ast.Assign):
            name, needs = ast.unparse(n.targets[0]).strip("()"), ("Read by:", "Why:")
        else:
            continue
        note, at = [], n.lineno - 2
        while at >= 0 and lines[at].startswith("#"):
            note.append(lines[at])
            at -= 1
        if not name.startswith("_") and not all(any(p in ln for ln in note) for p in needs):
            bad.append(name)
    return bad


def app_imports(source: str) -> list:
    return [n.module or "." for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)
            and (n.level or (n.module or "").startswith("src"))
            and not (n.module or "").startswith("src.prompts")]


def main() -> None:
    prose = "word " * WORDS
    check("a long text counts once, also as an f-string",
          long_texts(f'A = "{prose}"\nB = f"{prose}{{A}}{prose}"\n') == 2)
    check("a docstring and a short text do not count",
          long_texts(f'"""{prose}"""\nA = "short"\ndef f():\n    """{prose}"""\n') == 0)
    check("a name without a full note is found",
          without_note('# Read by: x\n# Why: y\nA = ""\nB = ""\n# Read by: x\n# Why: y\ndef c():\n    pass\n')
          == ["B", "c"])
    check("an import of the app is found",
          app_imports("import re\nfrom src.services import x\nfrom src.prompts import y\n") == ["src.services"])

    files = sorted(p for p in HOME.glob("*.py") if p.name != "__init__.py")
    check("src/prompts holds the deletion prompts", HOME / "deletion.py" in files)
    for p in files:
        text = p.read_text(encoding="utf-8")
        check(f"{p.name}: every text says who reads it and why it is worded so ({without_note(text)})",
              not without_note(text))
        check(f"{p.name}: text only, nothing from the app ({app_imports(text)})", not app_imports(text))

    now = {}
    for p in sorted((ROOT / "src").rglob("*.py")):
        if HOME not in p.parents and (n := long_texts(p.read_text(encoding="utf-8"))):
            now[p.relative_to(ROOT).as_posix()] = n
    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else now
    if "--update" in sys.argv:
        base = {f: min(n, base.get(f, 0)) for f, n in now.items() if base.get(f)}
        BASELINE.write_text(json.dumps(base, indent=1) + "\n", encoding="utf-8")
        print("baseline written")
    more = {f: n for f, n in now.items() if n > base.get(f, 0)}
    check(f"no new prompt outside src/prompts ({more or 'none'})", not more)
    less = {f: n for f, n in base.items() if now.get(f, 0) < n}
    check(f"what moved is out of the baseline ({less or 'none'}: --update)", not less)
    print(f"  INFO  {sum(now.values())} long texts in {len(now)} files outside src/prompts")
    check.done()


if __name__ == "__main__":
    main()
