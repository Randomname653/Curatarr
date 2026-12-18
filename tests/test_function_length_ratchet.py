"""No function in src/ over 300 lines; the ones that are may only shrink.

A function of a thousand lines cannot be tested step by step, and a
reviewer cannot hold it in their head. The refactor queue cuts the worst
ones into short orchestrators of named steps; this keeps the gains and
stops new giants.

Counts every function and method in src/ (nested ones under their parent,
``outer.inner``) from its ``def`` line to its last line, decorators and
docstring included. A function over the limit must be in
``tests/function_length_baseline.json`` and may not grow past its number;
one that is not in it may not pass the limit. When a function shrinks,
lower its number in the same change (the test says so); at 300 or less
it leaves the baseline.

    python tests/test_function_length_ratchet.py            # check
    python tests/test_function_length_ratchet.py --update   # rewrite the baseline (only ever lower)
"""
import _harness  # noqa: F401,I001 - first: temp stores

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BASELINE = Path(__file__).resolve().parent / "function_length_baseline.json"
LIMIT = 300
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def lengths(tree: ast.Module, prefix: str) -> dict:
    """``{"<prefix>::<qualname>": lines}`` for every function in ``tree``."""
    out: dict = {}

    def walk(node: ast.AST, names: list) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (*_DEFS, ast.ClassDef)):
                here = [*names, child.name]
                if isinstance(child, _DEFS):
                    start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                    key = f"{prefix}::{'.'.join(here)}"
                    # Two defs of one name (a conditional twin) count as the longer.
                    out[key] = max(out.get(key, 0), child.end_lineno - start + 1)
                walk(child, here)
            else:
                walk(child, names)

    walk(tree, [])
    return out


def current() -> dict:
    out: dict = {}
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(ROOT).as_posix()
        out.update(lengths(ast.parse(f.read_text(encoding="utf-8")), rel))
    return {k: n for k, n in out.items() if n > LIMIT}


def _self_check() -> list:
    """The counter itself, on a tiny module: nesting, methods, decorators."""
    sample = (
        "@deco\n"           # 1  decorator counts
        "def a():\n"        # 2
        "    def b():\n"    # 3  nested: a.b, 2 lines
        "        pass\n"    # 4
        "    return 1\n"    # 5
        "class C:\n"        # 6
        "    async def m(self):\n"  # 7  method: C.m, 2 lines
        "        pass\n"    # 8
    )
    got = lengths(ast.parse(sample), "x.py")
    want = {"x.py::a": 5, "x.py::a.b": 2, "x.py::C.m": 2}
    return [] if got == want else [f"counter self-check: {got}, expected {want}"]


def main() -> int:
    errors = _self_check()
    now = current()
    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    if "--update" in sys.argv:
        # Only ever lower: a function over its number (or new) keeps the old
        # one, so --update cannot paper over a regression.
        merged = {k: min(n, base[k]) if k in base else n
                  for k, n in now.items() if k in base or not base}
        BASELINE.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"baseline written: {len(merged)} functions over {LIMIT} lines")
        return 0
    passed = 0
    for k, n in sorted(now.items()):
        allowed = base.get(k)
        if allowed is None:
            errors.append(f"{k}: {n} lines, the limit is {LIMIT} - cut it into named steps")
        elif n > allowed:
            errors.append(f"{k}: grew to {n} lines (baseline {allowed}) - cut it, never grow it")
    for k, allowed in sorted(base.items()):
        n = now.get(k, 0)
        if n < allowed:
            gone = "is at or under the limit now" if n == 0 else f"is down to {n}"
            errors.append(f"{k} {gone} (baseline {allowed}) - lower it in {BASELINE.name} "
                          f"(python tests/{Path(__file__).name} --update)")
        else:
            passed += 1
    for e in errors:
        print(f"  FAIL  {e}")
    print(f"  {'PASS' if not errors else 'INFO'}  {len(now)} functions over {LIMIT} lines "
          f"(baseline {len(base)}, longest {max(now.values(), default=0)})")
    print(f"\n{passed + (not errors)} passed, {len(errors)} failed")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
