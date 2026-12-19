"""English written into the server code may only go down; the
frontend modules have their own ratchet (test_i18n_ratchet.py).

The goal: one dictionary file per language (frontend/i18n/<lang>.json) and
no user-facing English left in the code, so a third language is one new
file. This counts, per file under src/, the text the user reads that is
still spelled out in Python:

* ``HTTPException(..., detail="...")``: a refusal in English
  (``UserError(409, "err.area.name", **values)`` answers in the UI's
  language instead, services/i18n), and a detail handed
  through (``detail=str(e)``, a variable, a constant's name): a service's
  English shown as it came (``UserError.of(409, e, "err.area.frame")``
  keeps the key a service raised with ``i18n.keyed``);
* ``{"title": "...", "text": "...", "label": "...", "message": "...",
  "error": "...", "reason": "...", "warning"/"note"/"summary"/"detail": ...}``
  with prose: a bell item, a card, a button label, a toast, a result (name
  the key instead: notifications.localise, ``i18n.failed``, ``i18n.spec``), and
  ``ProactiveMessage(message="...")``, a bell note shown as stored (write it
  with ``i18n.word(spec, ui_language(user))``);
* ``task_monitor.create/update/done/log/skip/error/...`` with prose: an
  Activity card (name a key instead: ``services/i18n.spec``), and the same
  through the helpers that hand a text on to it (``WRAPPERS``: ``_prog``,
  ``_report``, ``TaskFailed``, ...), and a rate limit's refusal
  (``rate_limit.enforce``, ``enter_or_409``: pass its key). The helpers and
  the last seven keys were added after an independent review
  found what the first counter missed; ``a + b`` and ``a if x else b``
  count as text, and so does the name of a module-level
  constant that holds a sentence (``"error": SOME_ENGLISH_CONSTANT``).

against ``tests/i18n_server_baseline.json``. A file may go down, never up; a file
not in the baseline must have none. When a file goes down, lower its number
in the same change (``--update`` writes only lower numbers). It also checks
that every key the server names (``UserError``, ``t("...")``) is in every
dictionary.

    python tests/test_i18n_server_ratchet.py            # check
    python tests/test_i18n_server_ratchet.py --update   # rewrite the baseline (only ever lower)
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BASELINE = Path(__file__).resolve().parent / "i18n_server_baseline.json"
# Dict keys whose prose the UI shows: a card, a bell item, a toast, a result.
# message/error/reason/warning/note/summary/detail were added later: the
# independent review found toasts and results the first three keys missed.
UI_KEYS = frozenset({"title", "text", "label", "message", "error", "reason", "warning", "note",
                     "summary", "detail"})
TASK_CALLS = frozenset({"create", "update", "done", "log", "skip", "error", "begin_step",
                        "substep", "rename"})
TASK_ARGS = frozenset({"name", "message", "summary", "reason", "error"})
# Helpers that hand their text on to task_monitor (an Activity card's line or
# summary) or raise it as a run's error: counted like task_monitor itself.
# rate_limit.enforce / enter_or_409 are counted too: their refusal is a
# 429/409 the user reads.
WRAPPERS = frozenset({"_prog", "_report", "_tick", "_say", "_msg", "msg", "_begin", "_carded",
                      "TaskFailed", "enforce", "enter_or_409"})
_PROSE = re.compile(r"[A-Za-z]{2,}\s+[A-Za-z]{2,}")
# A lowercase word of three letters next to a space: "Deleted {title}",
# "{n} pinned" - not a key ("bell.key_{why}_title"), an id ("princ-{tid}")
# or a code ("HTTP {status}").
_WORD = re.compile(r"(?:^|\s)[A-Za-z]?[a-z]{2,}|[A-Za-z]?[a-z]{2,}(?:\s|$)")
# Module-level constants that hold prose (NAME = "Some English sentence"),
# over all of src/: a constant handed into a UI answer by name is English
# too (NEW_ADDRESS_NEEDS_KEY went into a result's "error" that
# way, which a counter of literals alone misses). Filled by ``prose_constants``.
_CONSTS: set = set()


def prose_constants(trees) -> set:
    out = set()
    for tree in trees:
        for node in getattr(tree, "body", []):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper() \
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) \
                    and _PROSE.search(node.value.value):
                out.add(node.targets[0].id)
    return out


def _prose(node) -> bool:
    """A string literal or f-string that reads as words, not a key or id;
    or the name of a constant that holds such words."""
    if isinstance(node, ast.Name):
        return node.id in _CONSTS
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return bool(_PROSE.search(node.value))
    if isinstance(node, ast.JoinedStr):
        # One word around the values is words already ("Deleted {title}",
        # "{n} pinned"): two were needed once, and a dozen Activity lines
        # stayed English that way.
        text = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
        return bool(" " in text and _WORD.search(text))
    # "a" + f"b" + ..., and "a" if x else "b": the pieces of one text
    # (a deletion run's closing line can hide in a + chain).
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _prose(node.left) or _prose(node.right)
    if isinstance(node, ast.IfExp):
        return _prose(node.body) or _prose(node.orelse)
    return False


def _name(func) -> str:
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _owner(func) -> str:
    return _name(func.value) if isinstance(func, ast.Attribute) else ""


def count_tree(tree: ast.AST) -> dict:
    n = {"detail": 0, "passed": 0, "ui": 0, "task": 0, "wrap": 0}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) in WRAPPERS:
            args = list(node.args) + [kw.value for kw in node.keywords]
            n["wrap"] += sum(1 for a in args if _prose(a))
        elif isinstance(node, ast.Call) and _name(node.func) == "ProactiveMessage":
            # A bell/chat note: the bell shows ``message`` as stored.
            n["ui"] += sum(1 for kw in node.keywords if kw.arg == "message" and _prose(kw.value))
        elif isinstance(node, ast.Call) and _name(node.func) == "HTTPException":
            args = [kw.value for kw in node.keywords if kw.arg == "detail"] + node.args[1:2]
            n["detail"] += sum(1 for a in args if _prose(a))
            # A text handed through (str(e), a variable, a constant's name):
            # English from somewhere else, shown as it came
            # (UserError.of keeps a service's key).
            n["passed"] += sum(1 for a in args if not _prose(a)
                               and not (isinstance(a, ast.Constant) and isinstance(a.value, str)))
        elif isinstance(node, ast.Call) and _name(node.func) in TASK_CALLS \
                and _owner(node.func) == "task_monitor":
            args = [kw.value for kw in node.keywords if kw.arg in TASK_ARGS] + node.args[1:2]
            n["task"] += sum(1 for a in args if _prose(a))
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value in UI_KEYS and _prose(v):
                    n["ui"] += 1
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Subscript):
            # out["error"] = f"..." after the dict was built: the same
            # answer field, set later (outside review 2026-12-18 found two
            # deletion refusals this way).
            key = node.targets[0].slice
            if isinstance(key, ast.Constant) and key.value in UI_KEYS and _prose(node.value):
                n["ui"] += 1
    return n


def current() -> dict:
    out = {}
    trees = {f: ast.parse(f.read_text(encoding="utf-8")) for f in sorted(SRC.rglob("*.py"))}
    _CONSTS.clear()
    _CONSTS.update(prose_constants(trees.values()))
    for f, tree in trees.items():
        c = count_tree(tree)
        total = sum(c.values())
        if total:
            out[f.relative_to(ROOT).as_posix()] = total
    return out


def named_keys() -> set:
    """Keys the server names as literals: UserError(status, "key"),
    t("key", ...), spec("key", ...)."""
    keys = set()
    for f in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and _name(node.func) == "UserError" and len(node.args) >= 2:
                a = node.args[1]
            elif isinstance(node, ast.Call) and _name(node.func) == "keyed" and len(node.args) >= 2:
                a = node.args[1]
            elif isinstance(node, ast.Call) and _name(node.func) in ("t", "spec", "spec_of", "said_text") \
                    and node.args:
                a = node.args[0]
            else:
                continue
            if isinstance(a, ast.Constant) and isinstance(a.value, str) and "." in a.value:
                keys.add(a.value)
    return keys


def _self_check() -> dict:
    sample = '''
raise HTTPException(status_code=409, detail="The node is away")     # detail
raise HTTPException(404, f"No such title {x}")                       # detail
raise HTTPException(404, detail=str(e))                              # passed through
raise HTTPException(404, detail="task_not_found")                    # a code, not prose
raise UserError.of(409, e, "err.switch.refused")                     # keyed
raise UserError(409, "err.hosts.away", node=n)                       # keyed
item = {"title": "Rebuild the models", "kind": "x", "label": "OK"}    # ui (one word: not prose)
item2 = {"title": key, "text": "bell.node_code_text"}                # keys, not prose
task_monitor.update(task, message=f"Fetching {n} titles")            # task
task_monitor.create(name="enrichment", category="x")                 # an id
_report(task, "Wikipedia is switched off", noop=True)                # wrap
raise TaskFailed(f"{n} titles could not be read")                    # wrap
_prog(task, spec("task.enrich.step", n=n))                           # keyed
res = {"ok": False, "error": "the key was refused"}                  # ui
res2 = {"ok": False, "error": str(e), "reason": "cancelled"}         # not a literal / one word
note = ProactiveMessage(user_id=1, message="Open Deletions to retry")  # ui (a bell note)
note2 = ProactiveMessage(user_id=1, message=word(text, lang))        # keyed
_rl.enforce("chat", uid, 5, 60, "Too many messages at once")         # wrap
_rl.enforce("plex-poll-ip", ip, 5, 60, "err.rate.too_many")          # a scope and a key
_msg(f"{cat}: done" + (f" ({n} kept by the owner)" if n else ""))     # wrap (a + chain)
NEEDS_KEY = "Enter the key for this new address"
LANE = "summarizer"
res3 = {"ok": False, "error": NEEDS_KEY, "reason": LANE}             # ui (a prose constant), a code
task_monitor.update(task, message=f"Deleted {title}")                # task (one word is words)
task_monitor.update(task, message=f"{n} pinned")                     # task
_msg(f"bell.key_{why}_title")                                        # a key, not words
_msg(f"HTTP {status}")                                               # a code
out["error"] = f'"{title}" was NOT deleted'                         # ui (set after the dict)
out["status"] = "deleted"                                            # not a UI key
out["reason"] = "cancelled"                                          # one word
'''
    tree = ast.parse(sample)
    _CONSTS.clear()
    _CONSTS.update(prose_constants([tree]))
    return count_tree(tree)


if __name__ == "__main__" and "--update" in sys.argv:
    old = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
    now = current()
    if old is not None:
        now = {k: min(v, old.get(k, v)) for k, v in now.items() if k in old}
    BASELINE.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"baseline: {sum(now.values())} in {len(now)} files")
    sys.exit(0)

check("the counter: details (written or passed through), prose labels, task messages and their "
      "wrappers count; keys, codes and ids do not",
      _self_check() == {"detail": 2, "passed": 1, "ui": 5, "task": 3, "wrap": 4}, _self_check())

base = json.loads(BASELINE.read_text(encoding="utf-8"))
now = current()
up = {f: (n, base.get(f, 0)) for f, n in now.items() if n > base.get(f, 0)}
check("no file writes more English for the user than the baseline allows "
      "(name a dictionary key instead: services/i18n.UserError, notifications.localise)", not up, up)
down = {f: (now.get(f, 0), n) for f, n in base.items() if now.get(f, 0) < n}
check("a file that went down has its lower number in tests/i18n_server_baseline.json "
      "(python tests/test_i18n_server_ratchet.py --update)", not down, down)
print(f"  INFO  {sum(now.values())} English strings in {len(now)} files (baseline {sum(base.values())})")

from src.services.i18n import LANGUAGES, dictionary  # noqa: E402
keys = named_keys()
missing = {lang: sorted(k for k in keys if k not in dictionary(lang)) for lang in LANGUAGES}
check("every key the server names is in every dictionary",
      len(keys) > 5 and not any(missing.values()), missing)

check.done()
