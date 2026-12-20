"""The server reads the time through one clock (src/services/clock.py).

``utc_now()`` for whatever is stored, compared or sent; ``household_now()``
for what a person sets by the wall clock. A direct ``datetime.now()`` /
``utcnow()`` / ``utcfromtimestamp()`` / ``fromtimestamp()`` /
``date.today()`` elsewhere in src/ is how local time and UTC got mixed
before. The calls still left are counted per file against
``tests/clock_baseline.json``: a file may go down, never up, and a file not
in the baseline must have none.

    python tests/test_clock_ratchet.py            # check
    python tests/test_clock_ratchet.py --update   # rewrite the baseline (only ever lower)
"""
import _harness  # noqa: F401,I001 - first: temp stores

import ast
import json
import sys
from pathlib import Path

from _harness import check

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BASELINE = Path(__file__).with_name("clock_baseline.json")
CLOCK = SRC / "services" / "clock.py"

_ALWAYS = {"utcnow", "utcfromtimestamp"}             # only datetime has these
_ON_DATETIME = {"now", "today", "fromtimestamp"}     # datetime / date, or an alias of it
_DT_NAMES = {"datetime", "date", "_dt", "_rcdt", "dt"}


def _is_clock_read(node: ast.Call) -> bool:
    f = node.func
    if not isinstance(f, ast.Attribute):
        return False
    if f.attr in _ALWAYS:
        return True
    v = f.value
    name = v.id if isinstance(v, ast.Name) else v.attr if isinstance(v, ast.Attribute) else ""
    return f.attr in _ON_DATETIME and name in _DT_NAMES


def counts() -> dict:
    out = {}
    for p in sorted(SRC.rglob("*.py")):
        if p == CLOCK:
            continue
        n = sum(1 for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
                if isinstance(node, ast.Call) and _is_clock_read(node))
        if n:
            out[p.relative_to(ROOT).as_posix()] = n
    return out


now = counts()
base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}

if "--update" in sys.argv:
    up = {f: n for f, n in now.items() if n > base.get(f, 0)}
    if up and base:
        print("refusing to raise the baseline:", up)
        sys.exit(1)
    BASELINE.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"baseline: {sum(now.values())} calls in {len(now)} files")
    sys.exit(0)

grew = {f: (base.get(f, 0), n) for f, n in now.items() if n > base.get(f, 0)}
check("no file reads the clock directly more often than its baseline "
      "(use src/services/clock.py: utc_now / household_now)", not grew, grew)
fell = {f: (n, now.get(f, 0)) for f, n in base.items() if now.get(f, 0) < n}
check("the baseline is as low as the code (run with --update when a file went down)", not fell, fell)
print(f"  INFO  {sum(now.values())} direct clock reads in {len(now)} files "
      f"(baseline {sum(base.values())})")
check.done()
