"""
Curatarr — App Context: the single source of truth for what the curator knows
ABOUT THE APP IT LIVES IN — surfaces, buttons, badges, verdict classes.

Knowledge layering by change velocity (each layer has exactly ONE home):

    Persona   (the voice)         — baked in the Modelfile; changes over months
    Law       (pillars, verdicts) — src/services/pillars.py; injected per call
    App       (UI, features)      — src/prompts/app.py, rendered here; injected per surface
    Evidence  (title facts)       — per-request builders (build_evidence, chat)

Rules:
- Routers COMPOSE these blocks; prompt prose about the app never lives inline
  in a router again. (That's how the curator ended up sending the user to
  Sonarr to delete a title while the 'Delete & exit' button sat top right,
  and improvising when asked what the 'Your call' badge means.)
- SCOPED injection: each surface gets its own block, not the whole app manual.
- Every UI label referenced here must exist VERBATIM in the frontend files (index.html + js/app.js) —
  enforced by tests/test_app_context_drift.py, so renaming a button without
  updating the prompt is a red test instead of a confident hallucination.
"""
import re as _re

# The texts and why they are worded so: src/prompts/app.py. Every chat turn
# carries APP_MAP_TEMPLATE; the details of a page (APP_HELP_TEMPLATES) go in
# only when the message is about that page (services/app_help).
from src.prompts.app import (
    APP_HELP_TEMPLATES, APP_MAP_TEMPLATE, DISCUSSION_UI_TEMPLATE, KB_HEALING_TEMPLATE,
    LIBRARY_ACTIONS_TEMPLATE, PRINCIPLE_REVIEW_TEMPLATE, STAGNANT_VERDICT_TEMPLATE,
)

# The whole manual in one block: the short map and every help section, for
# benches and checks that want everything the curator can be told.
APP_MANUAL_TEMPLATE = APP_MAP_TEMPLATE + "".join(APP_HELP_TEMPLATES.values())

# ── Rendering: the UI's names in the user's language ──────────────────────────
# A UI name in a template is ⟦key⟧, a key of frontend/i18n/<lang>.json - the
# same dictionary the UI is drawn from (services/i18n), so the curator names
# the button the user sees, in the user's UI language (UX design record 3.8),
# and the two cannot drift apart. The prose around it stays English: it is
# the curator's prompt, not the user's text.

# ⟦key|words⟧ keeps ``words`` in English where the prose names a thing by
# its kind ("Discovery cards") rather than by its English label.
_MARK = _re.compile(r"⟦([\w.]+)(?:\|([^⟧]*))?⟧")


def render(template: str, lang: str = "en") -> str:
    """``template`` with every ⟦key⟧ as its UI name in ``lang``."""
    from src.services.i18n import t
    return _MARK.sub(lambda m: m.group(2) if (m.group(2) is not None and lang == "en") else t(m.group(1), lang),
                     template)


def keys_in(template: str) -> list:
    return [m.group(1) for m in _MARK.finditer(template)]


# The blocks in English, as every caller without a user's language reads them.
DISCUSSION_UI_BLOCK = render(DISCUSSION_UI_TEMPLATE)
STAGNANT_VERDICT_BLOCK = render(STAGNANT_VERDICT_TEMPLATE)
PRINCIPLE_REVIEW_BLOCK = render(PRINCIPLE_REVIEW_TEMPLATE)
APP_MAP_BLOCK = render(APP_MAP_TEMPLATE)
APP_MANUAL_BLOCK = render(APP_MANUAL_TEMPLATE)
KB_HEALING_BLOCK = render(KB_HEALING_TEMPLATE)
LIBRARY_ACTIONS_BLOCK = render(LIBRARY_ACTIONS_TEMPLATE)


# ── Drift-test registry ───────────────────────────────────────────────────────
# The dictionary keys the templates name (⟦key⟧): tests/test_app_context_drift
# asserts each is in both dictionaries and drawn by the frontend.
REFERENCED_UI_KEYS: tuple[str, ...] = tuple(sorted({
    k for name, v in list(globals().items()) if name.endswith("_TEMPLATE") and isinstance(v, str)
    for k in keys_in(v)} | {k for v in APP_HELP_TEMPLATES.values() for k in keys_in(v)}))

# The labels still written verbatim: none has a UI key ('Report' names a
# view the UI no longer draws under that word in any language). Each must
# exist as is in the frontend files, and none be orphaned.
REFERENCED_UI_LABELS: tuple[str, ...] = (
    "Report",
)
