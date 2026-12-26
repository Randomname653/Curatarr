"""Who imports whom in src/, read from the source (nothing is imported)."""
import ast
from collections import defaultdict
from pathlib import Path
from typing import Iterator, NamedTuple

ROOT = Path(__file__).resolve().parents[1]


class Statement(NamedTuple):
    base: str          # "src.services.a" of ``from src.services.a import x``, "" for ``import m``
    names: list        # dotted: ["src.services.a.x"]
    line: int
    local: bool        # inside a function


class Edge(NamedTuple):
    source: str
    target: str
    line: int
    local: bool


def statements(source: str, package: str) -> Iterator[Statement]:
    """Every import statement but the TYPE_CHECKING ones. ``package``: the
    dotted package the file is in, for relative imports."""
    def walk(node: ast.AST, local: bool) -> Iterator[Statement]:
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.Import):
                yield Statement("", [a.name for a in n.names], n.lineno, local)
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ""
                if n.level:
                    parts = package.split(".")
                    base = ".".join(parts[:len(parts) - n.level + 1] + ([base] if base else []))
                yield Statement(base, [f"{base}.{a.name}" for a in n.names], n.lineno, local)
            elif isinstance(n, ast.If) and "TYPE_CHECKING" in ast.unparse(n.test):
                for other in n.orelse:
                    yield from walk(ast.Module([other], []), local)
            else:
                yield from walk(n, local or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    yield from walk(ast.parse(source), False)


def package_of(path: Path) -> str:
    return ".".join(path.relative_to(ROOT).parent.parts)


def read_modules() -> dict:
    """``{"src.services.x": (source, package)}`` for every file in src/."""
    out = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        name = package_of(path) if path.name == "__init__.py" else f"{package_of(path)}.{path.stem}"
        out[name] = (path.read_text(encoding="utf-8"), package_of(path))
    return out


def edges(modules: dict) -> list:
    """One edge per import statement and module it reaches."""
    out = []
    for name, (source, package) in modules.items():
        for s in statements(source, package):
            targets = {n if n in modules else s.base for n in s.names}
            out += [Edge(name, t, s.line, s.local) for t in sorted(targets)
                    if t in modules and t != name]
    return out


def graph(pairs) -> dict:
    out: dict = defaultdict(set)
    for a, b in pairs:
        out[a].add(b)
    return out


def reachable(g: dict, start: str) -> set:
    seen: set = set()
    todo = [start]
    while todo:
        for b in g.get(todo.pop(), ()):
            if b not in seen:
                seen.add(b)
                todo.append(b)
    return seen


def rings(g: dict) -> list:
    """Groups of modules that all reach each other, largest first."""
    reach = {a: reachable(g, a) for a in list(g)}
    left = {a for a in reach if a in reach[a]}
    out = []
    while left:
        a = min(left)
        ring = {b for b in reach[a] if a in reach.get(b, ())}
        out.append(sorted(ring))
        left -= ring
    return sorted(out, key=lambda r: (-len(r), r))
