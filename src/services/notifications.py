"""System notifications for the bell: things the app wants the user to act on.

The bell started as the curator's proactive messages plus learned
principles (both assembled in the browser). System-level notices — first of
all "a model you run has new weights" — come from here instead: one list,
built server-side from small providers, so adding a kind is one function
and the frontend renders every kind the same way.

An item: ``{"id", "kind", "severity": "info"|"warn"|"danger", "title",
"text", "action": {"key", "label", "arg"?} | None, "secondary"?: {...}}``.
``action.key`` names a frontend handler from a fixed map (notifications.js
SYS_ACTIONS) — the server never sends a function name to call; ``arg`` is
the one value that handler gets (data, escaped like any other).

Every item has a ``place``. "health": something to fix or to update, shown
under Settings > Health (a service refusing its key or not answering, a
model or the PC with an update, plays from a library no longer mapped) -
the *arr apps' System > Health and Home Assistant's Repairs keep these apart
from messages the same way. "bell": a question answered right there (a
game, a switch offer, a Wrap-Up ready). The bell had grown to hold both,
and a quiet question sat under a list of outages (2026-12-03).

``needs_action`` counts the bell's items that wait for a decision or are a
danger; that number is the bell badge's share. ``settings_action`` counts
the Health items; it is the Settings bubble in the sidebar and the Health
tab's count.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _model_update_items() -> list[dict]:
    from src.routers.model_updates import _running
    from src.services import model_updates as mu
    items = []
    for m in mu.public_view(mu.load_state()):
        role, base = m["role"], m["base"]
        nid = f"model-update:{role}:{(m.get('remote') or '')[7:19]}"
        if _running.get("role") == role:
            review = _running.get("kind") == "review"
            items.append({"id": nid, "kind": "model_update", "severity": "info",
                          "title": (f"The current model reviews the {base} test" if review
                                    else f"Testing the new {base}"),
                          "text": ("Blind, both orders, then a recommendation — progress in Activity."
                                   if review else
                                   "Old against new on ten of your titles — progress in Activity."),
                          "action": None})
        elif m.get("comparison") and m.get("eval_error") and not m["comparison"].get("evaluation"):
            items.append({"id": nid, "kind": "model_update", "severity": "danger",
                          "title": f"Review failed: {base}",
                          "text": f"The test result stands; the review broke off ({m['eval_error'][:160]}).",
                          "action": {"key": "model_updates", "label": "Open"}})
        elif m.get("comparison"):
            s = m["comparison"].get("summary") or {}
            ev = m["comparison"].get("evaluation") or {}
            rec = ({"update": "The current model recommends the update.",
                    "stay": "The current model recommends staying.",
                    "either": "The current model sees no clear winner."}.get(ev.get("recommendation"), "")
                   + (" (Hard rule: " + ev["guards"][0] + ".)" if ev.get("guards") else ""))
            items.append({"id": nid, "kind": "model_update", "severity": "warn",
                          "title": f"Test result ready: {base}",
                          "text": (f"{s.get('verdicts_same')} of {s.get('verdicts_compared')} verdicts unchanged, "
                                   f"wording {s.get('wording_similarity_pct')} % alike. "
                                   f"{rec or 'Take the update or stay on the pinned version.'}"),
                          "action": {"key": "model_updates", "label": "See the result"}})
        elif m.get("compare_error") and m["status"] == "update":
            items.append({"id": nid, "kind": "model_update", "severity": "danger",
                          "title": f"Update test failed: {base}",
                          "text": m["compare_error"][:240],
                          "action": {"key": "model_updates", "label": "Open"}})
        elif m["status"] == "update":
            how = ("Test old against new on your titles, then decide."
                   if m.get("comparable") else
                   "Update by hand when you want it — no test for this role yet.")
            items.append({"id": nid, "kind": "model_update", "severity": "warn",
                          "title": f"New weights for {base} ({role})",
                          "text": f"Your models still run the pinned version. {how}",
                          "action": {"key": "model_updates",
                                     "label": "Test old vs new" if m.get("comparable") else "Details"}})
    return items


_GAME_Q_MAX = 3
# "at" is time.monotonic(), which counts from boot: -inf means "never read",
# so a host up for under 30 s still asks (0.0 served the empty list).
_game_q_cache: dict = {"at": float("-inf"), "items": []}


def _game_question_items() -> list[dict]:
    """The "is this a game?" question for the PC's unclassified programs, kept in the bell
    until answered: the toast only reached an admin who had the app open
    while the program ran. A program that drew on the card comes first and
    says so - it keeps Curatarr off the PC until it is answered. Cached 30 s:
    every open client polls the bell.

    Only with a PC agent: the programs are the PC's, and the admin is
    usually somewhere else (the NAS's app, a phone). On a desktop install
    the toast comes up on the machine the program runs on."""
    from src.services import pc_host
    if not pc_host.configured():
        return []
    import time
    now = time.monotonic()
    if now - _game_q_cache["at"] < 30:
        return _game_q_cache["items"]
    from src.services.process_monitor import get_unknown_processes
    items = []
    for u in get_unknown_processes()[:_GAME_Q_MAX]:
        name = u["name"]
        node = pc_host.node_name()
        items.append({"id": f"game-question:{name.lower()}", "kind": "game_question",
                      "severity": "warn" if u.get("gpu") else "info",
                      "title": f"Is {name} a game?",
                      "text": (f"It draws on the graphics card of {node}: Curatarr keeps its "
                               "work off that card while it runs. Your answer decides next time."
                               if u.get("gpu") else
                               f"A large program on {node}. A game frees the card for it; "
                               "anything else is never asked again."),
                      "action": {"key": "game_yes", "label": "Yes, a game", "arg": name},
                      "secondary": {"key": "game_no", "label": "Not a game", "arg": name}})
    _game_q_cache.update(at=now, items=items)
    return items


def forget_game_questions() -> None:
    """An answer came in: the next bell read asks again."""
    _game_q_cache["at"] = float("-inf")


_pc_update_hidden = {"until": 0.0}
# What Settings > Health lists; every other kind is a question for the bell.
HEALTH_KINDS = frozenset({"model_update", "pc_update", "ollama_down", "sync_down", "key_refused",
                          "orphan_sections"})


def _pc_update_items() -> list[dict]:
    """The node runs an older Curatarr than main (its agent checks every
    hour and reports it). One click updates it; when it cannot fast-forward,
    the bell says why and how instead."""
    import time
    from src.services import pc_host
    if not pc_host.configured() or time.time() < _pc_update_hidden["until"]:
        return []
    b = pc_host.build()
    if not b or not b.get("behind"):
        return []
    n = int(b["behind"])
    behind = f"{n} commit{'s' if n != 1 else ''} behind main"
    title = f"{pc_host.node_name(cap=True)} runs an older Curatarr"
    if b.get("can_update"):
        return [{"id": f"pc-update:{(b.get('latest') or '')[:12]}", "kind": "pc_update",
                 "severity": "warn", "title": title,
                 "text": f"It is {behind}. Updating restarts its agent: work on its card "
                         f"moves to this server for a few seconds.",
                 "action": {"key": "pc_update", "label": f"Update {pc_host.node_name()}"}}]
    return [{"id": f"pc-update:{(b.get('latest') or '')[:12]}", "kind": "pc_update",
             "severity": "info", "title": title,
             "text": f"It is {behind}, and cannot update itself: {b.get('reason') or 'unknown'}. "
                     f"Run git pull in its Curatarr folder.",
             "action": None}]


def forget_pc_update() -> None:
    """An update was asked for: hide the item until the restarted agent has
    reported (it re-checks on start)."""
    import time
    _pc_update_hidden["until"] = time.time() + 120


def _ollama_down_items() -> list[dict]:
    """This server's Ollama stopped answering (host_watch, a probe every
    30 s). Nothing to click: it is restarted where it runs, and the waiting
    work resumes by itself."""
    from datetime import datetime
    from src.services import host_watch
    from src.services.ollama_hosts import split
    since = host_watch.down_since()
    if since is None:
        return []
    mins = max(1, int((datetime.now() - since).total_seconds() // 60))
    took = f"{mins} min" if mins < 120 else f"{mins // 60} h"
    chat = ""
    if split():
        from src.services.pc_host import node_name
        chat = f" Chat runs on {node_name()} while it is on."
    return [{"id": f"ollama-down:{since:%Y%m%d%H%M}", "kind": "ollama_down", "severity": "danger",
             "title": "This server's Ollama is not answering",
             "text": (f"Since {since:%H:%M} ({took}). Embeddings, the summariser (enrichment, lyrics, "
                      f"memories) and search wait.{chat} Restart the Ollama app on this server; "
                      f"the waiting work resumes by itself."),
             "action": None}]


def _sync_down_items() -> list[dict]:
    """Plex/Jellyfin or an arr failing for six hours and more (sync_health).
    Retry now runs the job that talks to it; the notice goes by itself with
    the next success."""
    from src.services.sync_health import notice_items
    return notice_items()


def _embedding_switch_items() -> list[dict]:
    """A better search model is available, its switch running or done
    (services/embedding_switch): offered once, Switch or Keep."""
    from src.services.embedding_switch import bell_items
    return bell_items()


def _pitcher_switch_items() -> list[dict]:
    """The recommended deletion model changed and this install still runs an
    older one (services/pitcher_switch): offered once, Switch or Keep."""
    from src.services.pitcher_switch import bell_items
    return bell_items()


def _wrapup_items(user) -> list[dict]:
    """"Your November is ready" for this member, until played or put off
    (services/wrapup_shelf)."""
    from src.services.wrapup_shelf import bell_items
    return bell_items(user)


ORPHAN_STATE_KEY = "orphan_sections"


def _orphan_section_items() -> list[dict]:
    """Plays Curatarr is missing from Plex libraries it has no category for
    (the weekly orphan check, and the repair right after the owner's choice,
    write what is left; it clears with a check that finds none). Was a "message from the curator" in the bell: a library
    setting, worded as a chat line, and asked again every week."""
    import json
    from src.services.app_state import get_state
    try:
        found = json.loads(get_state(ORPHAN_STATE_KEY) or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(found, list) or not found:
        return []
    plays = sum(int(o.get("count") or 0) for o in found if isinstance(o, dict))
    n = len(found)
    return [{"id": f"orphan-sections:{n}:{plays}", "kind": "orphan_sections", "severity": "warn",
             "title": f"Plays from {n} Plex librar{'ies' if n != 1 else 'y'} no longer mapped",
             "text": (f"{plays} plays come from libraries Curatarr has no category for, so they are "
                      f"missing from taste profiles. Map them to a category, or leave them out."),
             "action": {"key": "open_plex_libraries", "label": "Review"}}]


def _key_refused_items() -> list[dict]:
    """An outside service refusing our key (key_health); goes by itself with
    the first answer it accepts."""
    from src.services.key_health import notice_items
    return notice_items()


# (provider, admin_only) — append new kinds here.
PROVIDERS = [(_model_update_items, True), (_game_question_items, True),
             (_pc_update_items, True), (_ollama_down_items, True),
             (_sync_down_items, True), (_pitcher_switch_items, True),
             (_embedding_switch_items, True), (_key_refused_items, True),
             (_orphan_section_items, True)]
# Providers about the member themself: called with the user, for everyone.
USER_PROVIDERS = [_wrapup_items]


def system_notifications(user) -> dict:
    items = []
    for provider, admin_only in PROVIDERS:
        if admin_only and not getattr(user, "is_admin", False):
            continue
        try:
            items += provider()
        except Exception as e:   # one broken source must not empty the bell
            logger.warning("[notifications] %s failed: %s", provider.__name__, e)
    for provider in USER_PROVIDERS:
        try:
            items += provider(user)
        except Exception as e:
            logger.warning("[notifications] %s failed: %s", provider.__name__, e)
    for i in items:
        i["place"] = "health" if i["kind"] in HEALTH_KINDS else "bell"
    bell = [i for i in items if i["place"] == "bell"]
    return {"items": items,
            # a danger item has no button but must not hide behind a quiet bell
            "needs_action": sum(1 for i in bell if i.get("action") or i.get("severity") == "danger"),
            # Settings > Health: every item there is something to fix or update.
            "settings_action": len(items) - len(bell)}
