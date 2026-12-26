"""Imports go one way: routers use services, services use the database.

The database package imports neither services nor routers. The services
that still import a router are counted, and the count only goes down.

The deletion services run without the recommendations router.

The router imports the deletion services; a service that imports the
router back only works once the router happens to be loaded. Here the
router cannot be imported at all, and the stance read and the bulk-delete
runner still do their work. No ``src/services/deletion_*.py`` module may
add an import from ``src.routers``, also inside a function. The other way
round, the router calls the services through their modules and keeps no
copied names.

    python tests/test_deletion_service_layering.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import ast
import asyncio
import sys
from pathlib import Path

sys.modules["src.routers.recommendations"] = None   # any import of it raises ImportError

conn = app_db()

import src.services.deletion_actions as da  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
from _checks import with_users  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import ConversationMessage, DeletionProposal  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

with_users(conn.engine, 1)

with conn.get_db_session() as db:
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="deletion_proposal:7",
                               content="Weighed it again.\n\nVERDICT: KEEP"))
    db.add(DeletionProposal(id=8, user_id=1, title="Bulk Gone", service="radarr", media_id=8,
                            reason="pitch", confidence=0.8, storage_mb=100,
                            status="pending", category="movie"))
    db.commit()

# ── stance read ──────────────────────────────────────────────────────────────
stance, polarity = da._curator_stance(1, 7, fallback_pitch="the pitch")
check("stance: the latest curator reply and its verdict, router not importable",
      stance.endswith("VERDICT: KEEP") and polarity == "REVERSED")
check("stance: no thread -> the pitch, no polarity",
      da._curator_stance(1, 99, fallback_pitch="  the pitch ") == ("the pitch", None))

# ── bulk runner ──────────────────────────────────────────────────────────────
probed, sent = [], []


async def fake_probe(service):
    probed.append(service)
    return True


async def fake_execute(p):
    sent.append(p.title)
    return True


dc._probe_arr = fake_probe
da._execute_arr_delete = fake_execute
settings.RADARR_URL, settings.RADARR_API_KEY = "http://radarr.test", "test-key"
task = task_monitor.create(name="Bulk delete (layering)", category="curation", total=1)
asyncio.run(da._run_bulk_delete_bg(task, 1, [8], ""))
with conn.get_db_session() as db:
    status = db.get(DeletionProposal, 8).status
check(f"bulk runner: one probe per arr through deletion_candidates ({probed})",
      probed == ["radarr"])
check(f"bulk runner: the item is deleted ({sent}, {status})",
      sent == ["Bulk Gone"] and status == "deleted")
check("bulk runner: the one-run guard is released", da._bulk_delete_running is False)

# ── no router import in any deletion service ─────────────────────────────────
# Two older back-imports are known and pinned by name, so no new one joins
# them: the queued analysis replays the route itself, and the returns check
# reads the library listing the library router caches.
KNOWN = {"deletion_queue.py": {"src.routers.recommendations": ["get_deletion_proposals"]},
         "deletion_returns.py": {"src.routers.library": ["_fetch_arr_library"]}}
services = Path(__file__).resolve().parent.parent / "src" / "services"
modules = sorted(services.glob("deletion_*.py"))
check("the deletion services are found", len(modules) >= 4)
for path in modules:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("src.routers"):
            found.setdefault(n.module, []).extend(a.name for a in n.names)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name.startswith("src.routers"):
                    found.setdefault(a.name, []).append("*")
    check(f"{path.name} imports from src.routers only what is known ({found})",
          found == KNOWN.get(path.name, {}))

# ── every service, and the database package ──────────────────────────────────
# Only ever lowered: a service that needs something from a router gets it
# moved into a service instead.
SERVICES_TO_ROUTERS = 31


def imports_of(source: str, package: str, layers: tuple) -> list[int]:
    """Lines whose import reaches ``src.<layer>``, also inside a function.
    ``package``: the dotted package the file is in, for relative imports."""
    lines = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Import):
            names = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                parts = package.split(".")
                base = ".".join(parts[:len(parts) - n.level + 1] + ([base] if base else []))
            names = [f"{base}.{a.name}" for a in n.names]
        else:
            continue
        if any(name == f"src.{x}" or name.startswith(f"src.{x}.") for name in names for x in layers):
            lines.append(n.lineno)
    return sorted(lines)


def imports_in(folder: str, layers: tuple) -> list[str]:
    src = services.parent
    return [f"{path.relative_to(src).as_posix()}:{line}"
            for path in sorted((src / folder).rglob("*.py"))
            for line in imports_of(path.read_text(encoding="utf-8"),
                                   ".".join(path.relative_to(src.parent).parent.parts), layers)]


SAMPLE = """
import src.routers.chat
from src.routers.chat import a, b
from src import routers
from ..routers import chat
from src.services import routers_of_the_past
def f():
    from src.routers import chat
"""
check("every way to write the import is found, and nothing else",
      imports_of(SAMPLE, "src.services", ("routers",)) == [2, 3, 4, 5, 8])
check("...also from a package below the services",
      imports_of("from ...routers import chat", "src.services.media_server", ("routers",)) == [1])

back = imports_in("services", ("routers",))
check(f"services import routers in at most {SERVICES_TO_ROUTERS} places, now {len(back)}: move what "
      f"is needed into a service ({back if len(back) > SERVICES_TO_ROUTERS else 'ok'})",
      len(back) <= SERVICES_TO_ROUTERS)
check(f"the ceiling follows a drop: set SERVICES_TO_ROUTERS to {len(back)}",
      len(back) >= SERVICES_TO_ROUTERS)
up = imports_in("database", ("services", "routers"))
check(f"the database package imports no service and no router ({up})", up == [])

# ── one name per function: the router keeps no copy ──────────────────────────
# A name the router imported from a service would be a second binding: a
# patch on the service misses the router's calls. The router reads these
# modules through the module object instead.
root = services.parent
router = ast.parse((root / "routers" / "recommendations.py").read_text(encoding="utf-8"))
SERVICES = {f"src.services.{m}" for m in ("deletion_actions", "deletion_candidates", "rec_art")}
copied = [a.name for n in ast.walk(router) if isinstance(n, ast.ImportFrom)
          and n.module in SERVICES for a in n.names]
check(f"the router copies no name from the deletion and art services ({copied})", copied == [])

# Imports inside a function fail only when the job runs, so they are read here.
defined = {n.name for n in router.body
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
wanted = {(path.name, a.name) for path in root.rglob("*.py")
          for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
          if isinstance(n, ast.ImportFrom) and n.module == "src.routers.recommendations"
          for a in n.names}
missing = sorted(w for w in wanted if w[1] not in defined)
check(f"every name the app imports from the router is defined there ({missing})",
      len(wanted) >= 1 and missing == [])

check.done()
