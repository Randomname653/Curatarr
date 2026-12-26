"""The import rings among the services do not grow, and local imports without
a need go away.

Read from the source: which module in src/services/ imports which, at the
top of the file or inside a function. ``tests/import_baseline.json`` holds
what is there today, and nothing may be added to it:

- ``rings``: groups of modules that import each other in a circle. No new
  ring and no new module in one. At the top of the files there is none.
- ``mutual``: two modules that import each other directly.
- ``ring_imports``: who imports whom inside a ring. A new pair there closes
  a new circle.
- ``duplicate``: imports inside a function of a module the file already
  imports at the top. Goal: none. Use the import at the top.
- ``free``: imports inside a function that could stand at the top without
  closing a circle. New ones go to the top of the file.

An import inside a function that keeps a circle from closing at the top is
in neither of the last two. When something goes away, lower the baseline in
the same change with --update; it never adds anything. A renamed module is
renamed in the baseline by hand.

    python tests/test_import_ratchet.py            # check
    python tests/test_import_ratchet.py --update   # lower the baseline
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import sys
from collections import Counter
from pathlib import Path

from _import_graph import edges, graph, reachable, read_modules, rings

BASELINE = Path(__file__).resolve().parent / "import_baseline.json"
SERVICES = "src.services."
PAIR_LISTS = ("mutual", "ring_imports")
COUNTS = ("duplicate", "free")


def measure(modules: dict) -> dict:
    """The state in the baseline's form, pairs as "importer -> imported"."""
    every = edges(modules)
    at_top = {(e.source, e.target) for e in every if not e.local}
    inner = [e for e in every if e.source.startswith(SERVICES) and e.target.startswith(SERVICES)]
    pairs = {(e.source, e.target) for e in inner}
    found = rings(graph(pairs))
    ring_of = {m: i for i, ring in enumerate(found) for m in ring}
    # Through every module of src/: a circle may close outside the services.
    top_graph = graph(at_top)
    reach = {m: reachable(top_graph, m) for m in {b for _, b in pairs}}
    state: dict = {"duplicate": Counter(), "free": Counter()}
    for e in inner:
        pair = (e.source, e.target)
        if not e.local:
            continue
        if pair in at_top:
            state["duplicate"][_name(pair)] += 1
        elif ring_of.get(e.source, -1) != ring_of.get(e.target, -2) and e.source not in reach[e.target]:
            state["free"][_name(pair)] += 1
    return {
        "rings": [[m.removeprefix(SERVICES) for m in ring] for ring in found],
        "mutual": sorted(_name((a, b)) for a, b in pairs if a < b and (b, a) in pairs),
        "ring_imports": sorted(_name(p) for p in pairs if ring_of.get(p[0], -1) == ring_of.get(p[1], -2)),
        **{k: dict(sorted(state[k].items())) for k in COUNTS},
        "top_rings": rings(graph(p for p in at_top if p in pairs)),
    }


def _name(pair: tuple) -> str:
    return " -> ".join(m.removeprefix(SERVICES) for m in pair)


def added(now: dict, base: dict) -> dict:
    """What the baseline does not allow, per rule."""
    was = [set(r) for r in base["rings"]]
    out = {"rings": [sorted(set(r) - max(was, key=lambda w: len(w & set(r)), default=set()))
                     for r in now["rings"] if not any(set(r) <= w for w in was)]}
    for k in PAIR_LISTS:
        out[k] = sorted(set(now[k]) - set(base[k]))
    out["duplicate"] = _over(now["duplicate"], base["duplicate"])
    # An import that has left a ring may move to the top, but is not new.
    out["free"] = [p for p in _over(now["free"], base["free"]) if p not in base["ring_imports"]]
    return out


def _over(now: dict, base: dict) -> list:
    return [p for p, n in now.items() if n > base.get(p, 0)]


def lowered(now: dict, base: dict) -> dict:
    """The baseline after a change: what is still there, never anything new."""
    was = [set(r) for r in base["rings"]]
    out: dict = {"rings": base["rings"] if added(now, base)["rings"] else
                 [r for r in now["rings"] if any(set(r) <= w for w in was)]}
    for k in PAIR_LISTS:
        out[k] = [p for p in now[k] if p in set(base[k])]
    for k in COUNTS:
        out[k] = {p: min(n, base[k][p]) for p, n in now[k].items() if p in base[k]}
    out["free"] |= {p: n for p, n in now["free"].items()
                    if p not in base["free"] and p in base["ring_imports"]}
    out["free"] = dict(sorted(out["free"].items()))
    return out


def self_check() -> None:
    def state(**files) -> dict:
        return measure({f"src.services.{k}": (v, "src.services") for k, v in files.items()})

    local = "def f():\n    from src.services.{} import x\n".format
    a_b = {"a": "from src.services import b\n", "b": local("a"), "c": "", "d": ""}
    base = state(**a_b)
    check("a ring through a local import is seen, the top level has none",
          (base["rings"], base["mutual"], base["top_rings"]) == ([["a", "b"]], ["a -> b"], []))
    check("the import that keeps the circle open is neither free nor duplicate",
          base["free"] == {} and base["duplicate"] == {})
    check("no change adds nothing", not any(added(base, base).values()))

    def new(**files) -> dict:
        return {k: v for k, v in added(state(**{**a_b, **files}), base).items() if v}

    check("a second ring", new(c=local("d"), d=local("c"))["rings"] == [["c", "d"]])
    check("a module joining a ring", new(b=local("a") + local("c"), c=local("a"))["rings"] == [["c"]])
    check("a local import without a need", new(c=local("d")) == {"free": ["c -> d"]})
    check("the same at the top is fine", new(c="from src.services.d import x\n") == {})
    check("a local copy of an import at the top",
          new(c="from src.services import d\n" + local("d")) == {"duplicate": ["c -> d"]})
    three = {"a": local("b"), "b": local("c"), "c": local("a")}
    before = state(**three)
    after = state(**{**three, "b": local("c") + local("a")})
    check("a new import between two modules of a ring",
          added(after, before)["ring_imports"] == ["b -> a"])
    opened = state(**{**three, "c": ""})
    check("an opened ring makes nothing new, and --update lowers it",
          not any(added(opened, before).values()) and lowered(opened, before)["rings"] == []
          and lowered(opened, before)["free"] == {"a -> b": 1, "b -> c": 1})
    check("--update takes nothing new in", lowered(after, before)["ring_imports"] == before["ring_imports"])


def main() -> None:
    now = measure(read_modules())
    if "--update" in sys.argv or not BASELINE.exists():
        base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
        keep = lowered(now, base) if base else {k: v for k, v in now.items() if k != "top_rings"}
        BASELINE.write_text(json.dumps(keep, indent=1) + "\n", encoding="utf-8")
        print("baseline written")
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    self_check()
    new = added(now, base)
    check(f"no ring of imports at the top of the files ({now['top_rings']})", now["top_rings"] == [])
    check(f"no new ring and no new module in one ({new['rings']})", not new["rings"])
    check(f"no new pair that imports each other ({new['mutual']})", not new["mutual"])
    check(f"no new import inside a ring ({new['ring_imports']})", not new["ring_imports"])
    check(f"no local import of what the file imports at the top ({new['duplicate']})", not new["duplicate"])
    check(f"no new local import that could stand at the top ({new['free']})", not new["free"])
    check("what went away is out of the baseline (python tests/test_import_ratchet.py --update)",
          any(new.values()) or lowered(now, base) == base)
    print("  INFO  " + ", ".join([
        "rings " + "+".join(str(len(r)) for r in base["rings"]),
        *(f"{k} {len(base[k])}" for k in PAIR_LISTS), *(f"{k} {sum(base[k].values())}" for k in COUNTS)]))
    check.done()


if __name__ == "__main__":
    main()
