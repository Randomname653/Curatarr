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
and a quiet question sat under a list of outages.

``needs_action`` counts the bell's items that wait for a decision or are a
danger; that number is the bell badge's share. ``settings_action`` counts
the Health items; it is the Settings bubble in the sidebar and the Health
tab's count.
"""
from __future__ import annotations

import logging
from src.services.clock import household_now

logger = logging.getLogger(__name__)


def _model_update_items() -> list[dict]:
    from src.routers.model_updates import _running
    from src.services import model_updates as mu
    items = []
    for m in mu.public_view(mu.load_state()):
        role, base = m["role"], m["base"]
        nid = f"model-update:{role}:{(m.get('remote') or '')[7:19]}"
        if _running.get("role") == role:
            kind = "reviewing" if _running.get("kind") == "review" else "testing"
            items.append({"id": nid, "kind": "model_update", "severity": "info",
                          "i18n": {"title": f"bell.mu_{kind}_title", "text": f"bell.mu_{kind}_text",
                                   "vars": {"base": base}},
                          "action": None})
        elif m.get("comparison") and m.get("eval_error") and not m["comparison"].get("evaluation"):
            items.append({"id": nid, "kind": "model_update", "severity": "danger",
                          "i18n": {"title": "bell.mu_review_failed_title", "text": "bell.mu_review_failed_text",
                                   "vars": {"base": base, "error": m["eval_error"][:160]}},
                          "action": {"key": "model_updates", "label": "", "i18n": "common.open"}})
        elif m.get("comparison"):
            s = m["comparison"].get("summary") or {}
            ev = m["comparison"].get("evaluation") or {}
            rec = {"i18n": f"bell.mu_rec_{ev.get('recommendation')}"
                   if ev.get("recommendation") in ("update", "stay", "either") else "bell.mu_rec_none"}
            if ev.get("guards"):
                rec = {"i18n": "bell.mu_rec_guard", "vars": {"rec": rec, "guard": ev["guards"][0]}}
            items.append({"id": nid, "kind": "model_update", "severity": "warn",
                          "i18n": {"title": "bell.mu_ready_title", "text": "bell.mu_ready_text",
                                   "vars": {"base": base, "same": s.get("verdicts_same"),
                                            "compared": s.get("verdicts_compared"),
                                            "pct": s.get("wording_similarity_pct"), "rec": rec}},
                          "action": {"key": "model_updates", "label": "", "i18n": "bell.mu_see_result"}})
        elif m.get("compare_error") and m["status"] == "update":
            items.append({"id": nid, "kind": "model_update", "severity": "danger",
                          "i18n": {"title": "bell.mu_test_failed_title", "text": "bell.mu_error_text",
                                   "vars": {"base": base, "error": m["compare_error"][:240]}},
                          "action": {"key": "model_updates", "label": "", "i18n": "common.open"}})
        elif m["status"] == "update":
            how = "bell.mu_how_test" if m.get("comparable") else "bell.mu_how_manual"
            items.append({"id": nid, "kind": "model_update", "severity": "warn",
                          "i18n": {"title": "bell.mu_new_title", "text": "bell.mu_new_text",
                                   "vars": {"base": base, "role": role, "how": {"i18n": how}}},
                          "action": {"key": "model_updates", "label": "",
                                     "i18n": "bell.mu_test" if m.get("comparable") else "bell.mu_details"}})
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
    usually somewhere else (a server's web app, a phone). On a desktop install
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
                      "i18n": {"title": "bell.game_q_title",
                               "text": "bell.game_q_gpu_text" if u.get("gpu") else "bell.game_q_text",
                               "vars": {"name": name, "node": node}},
                      "action": {"key": "game_yes", "label": "", "i18n": "bell.game_yes", "arg": name},
                      "secondary": {"key": "game_no", "label": "", "i18n": "bell.game_no", "arg": name}})
    _game_q_cache.update(at=now, items=items)
    return items


def forget_game_questions() -> None:
    """An answer came in: the next bell read asks again."""
    _game_q_cache["at"] = float("-inf")


_pc_update_hidden = {"until": 0.0}
# bake_drift stays in the bell itself: it holds work back and one click fixes it.
# What Settings > Health lists; every other kind is a question for the bell.
HEALTH_KINDS = frozenset({"model_update", "pc_update", "ollama_down", "sync_down", "key_refused",
                          "orphan_sections"})


def _pc_update_items() -> list[dict]:
    """The node runs other code than this server (services/node_match): it
    gets no work until it is updated. One click moves it to exactly this
    server's commit, forward or back; when it cannot move, the item says
    why. A server that does not know its own commit compares the node with
    main instead."""
    import time
    from src.services import node_match, pc_host
    if not pc_host.configured() or time.time() < _pc_update_hidden["until"]:
        return []
    if not pc_host.available():
        return []
    node = pc_host.node_name()
    b = pc_host.build() or {}
    c = node_match.code_state()
    action = {"key": "pc_update", "label": "", "i18n": "bell.node_update"}
    if c["match"] is None:
        if not b.get("behind"):
            return []
        n = int(b["behind"])
        item = {"id": f"pc-update:{(b.get('latest') or '')[:12]}", "kind": "pc_update",
                "i18n": {"title": "bell.node_behind_title",
                         "vars": {"node": node, "n": n, "reason": b.get("reason_i18n") or b.get("reason") or "?"}}}
        if b.get("can_update"):
            item["i18n"]["text"] = "bell.node_behind_text"
            return [{**item, "severity": "warn", "action": action}]
        item["i18n"]["text"] = "bell.node_behind_blocked"
        return [{**item, "severity": "info", "action": None}]
    if c["match"]:
        return []
    vars_ = {"node": node, "node_sha": (c["node"] or "")[:7], "server_sha": c["server"][:7],
             "reason": b.get("reason_i18n") or b.get("reason") or ""}
    item = {"id": f"pc-update:{c['server'][:12]}:{(c['node'] or '')[:12]}", "kind": "pc_update",
            "severity": "warn", "i18n": {"title": "bell.node_code_title", "vars": vars_}}
    if c["node"] is None:
        item["i18n"]["text"] = "bell.node_code_unknown"
        return [{**item, "action": None}]
    if b.get("reason"):
        item["i18n"]["text"] = "bell.node_code_blocked"
        return [{**item, "action": None}]
    item["i18n"]["text"] = "bell.node_code_text"
    return [{**item, "action": action}]


def _bake_drift_items() -> list[dict]:
    """A host's bakes differ from what this server's code would build
    (services/node_match: the system prompt, the base, the window). Rebuild
    runs the same build as Settings > Integrations > Rebuild models; on the
    node it also lifts the gate - drifting bakes get no work."""
    from src.services import node_match
    from src.services.ollama_hosts import pc_reachable, split
    hosts = ["main"] + (["pc"] if split() else [])
    items = []
    # Only the cache: the checks run from the Ollama watch and the node's poll.
    for host in hosts:
        drift = node_match.drift(host)
        if not drift:
            continue
        if host == "pc" and not pc_reachable():
            continue
        changes = [(d["model"], c) for d in drift for c in d.get("changes") or []]
        bases = sorted({c["want"] for _, c in changes if c["what"] == "base"})
        vars_ = {"host": node_match.host_label(host) if host == "pc" else "",
                 "models": ", ".join(d["model"] for d in drift), "bases": ", ".join(bases)}
        key = "_pc" if host == "pc" else ""
        text = ("bell.bake_drift_download" if bases else "bell.bake_drift_text") + key
        items.append({"id": f"bake-drift:{host}:" + ",".join(sorted(d["model"] for d in drift)),
                      "kind": "bake_drift", "severity": "warn",
                      "i18n": {"title": "bell.bake_drift_title" + key, "text": text, "vars": vars_,
                               "changes": changes},
                      "action": {"key": "rebuild_models", "label": "", "i18n": "bell.rebuild",
                                 "arg": host}})
    return items


def _change_text(model: str, change: dict, lang: str) -> str:
    from src.services.i18n import t
    what = change.get("what")
    if what == "base":
        return t("bell.drift_base", lang, model=model, have=change.get("have"), want=change.get("want"))
    if what == "num_ctx":
        return t("bell.drift_ctx", lang, model=model, have=change.get("have"), want=change.get("want"))
    return t("bell.drift_prompt", lang, model=model)


def localise(item: dict, lang: str) -> dict:
    """An item that names its words by key ({"i18n": {"title", "text",
    "vars"}}, the action's "i18n") gets them in ``lang``: the dictionaries
    are frontend/i18n/<lang>.json, the same files the UI reads."""
    from src.services.i18n import t
    # A copy: a provider may hand out cached items.
    item = {k: (dict(v) if isinstance(v, dict) else v) for k, v in item.items()}
    spec = item.pop("i18n", None)
    if spec:
        vars_ = {k: _word(v, lang) for k, v in (spec.get("vars") or {}).items()}
        if spec.get("changes"):
            vars_["changes"] = "; ".join(_change_text(m, c, lang) for m, c in spec["changes"])
        item["title"] = t(spec["title"], lang, **vars_)
        item["text"] = t(spec["text"], lang, **vars_)
    else:
        vars_ = {}
    for slot in ("action", "secondary", "tertiary"):
        a = item.get(slot)
        if isinstance(a, dict) and a.get("i18n"):
            a["label"] = t(a.pop("i18n"), lang, **vars_)
    return item


def localised(items: list[dict], lang: str | None) -> list[dict]:
    """``items`` in ``lang``; None leaves the keys for system_notifications
    (the member's language is read there)."""
    return items if lang is None else [localise(i, lang) for i in items]


def _word(value, lang: str):
    """A value that is itself a key, in ``lang`` (services/i18n.word)."""
    from src.services.i18n import word
    return word(value, lang)


def forget_pc_update() -> None:
    """An update was asked for: hide the item until the restarted agent has
    reported (it re-checks on start)."""
    import time
    _pc_update_hidden["until"] = time.time() + 120


def _ollama_down_items() -> list[dict]:
    """This server's Ollama stopped answering (host_watch, a probe every
    30 s). Nothing to click: it is restarted where it runs, and the waiting
    work resumes by itself."""
    from src.services import host_watch
    from src.services.ollama_hosts import split
    since = host_watch.down_since()
    if since is None:
        return []
    mins = max(1, int((household_now() - since).total_seconds() // 60))
    took = f"{mins} min" if mins < 120 else f"{mins // 60} h"
    vars_ = {"since": f"{since:%H:%M}", "took": took}
    text = "bell.ollama_down_text"
    if split():
        from src.services.pc_host import node_name
        vars_["node"], text = node_name(), "bell.ollama_down_split_text"
    return [{"id": f"ollama-down:{since:%Y%m%d%H%M}", "kind": "ollama_down", "severity": "danger",
             "i18n": {"title": "bell.ollama_down_title", "text": text, "vars": vars_},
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


def _summariser_switch_items() -> list[dict]:
    """The recommended summariser changed and this install still runs one the
    bench did not measure (services/summariser_switch): Measure time, Later
    or Keep current, then Switch."""
    from src.services.summariser_switch import bell_items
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
             "i18n": {"title": "bell.orphan_title", "text": "bell.orphan_text", "vars": {"n": n, "plays": plays}},
             "action": {"key": "open_plex_libraries", "label": "", "i18n": "bell.orphan_review"}}]


def _key_refused_items() -> list[dict]:
    """An outside service refusing our key (key_health); goes by itself with
    the first answer it accepts."""
    from src.services.key_health import notice_items
    return notice_items()


# (provider, admin_only) — append new kinds here.
PROVIDERS = [(_model_update_items, True), (_game_question_items, True),
             (_pc_update_items, True), (_bake_drift_items, True), (_ollama_down_items, True),
             (_sync_down_items, True), (_pitcher_switch_items, True),
             (_embedding_switch_items, True), (_summariser_switch_items, True),
             (_key_refused_items, True),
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
    if any("i18n" in i or any(isinstance(i.get(s), dict) and "i18n" in i[s]
                              for s in ("action", "secondary", "tertiary")) for i in items):
        from src.services.user_language import ui_language
        try:
            lang = ui_language(user.id)
        except Exception:  # noqa: BLE001 - English is the safe default
            lang = "en"
        items = [localise(i, lang) for i in items]
    for i in items:
        i["place"] = "health" if i["kind"] in HEALTH_KINDS else "bell"
    bell = [i for i in items if i["place"] == "bell"]
    return {"items": items,
            # a danger item has no button but must not hide behind a quiet bell
            "needs_action": sum(1 for i in bell if i.get("action") or i.get("severity") == "danger"),
            # Settings > Health: every item there is something to fix or update.
            "settings_action": len(items) - len(bell)}
