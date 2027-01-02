"""The Reconsider check: the label of a deletion card, decided again in code.

It uses the same rule as the deletion scan (services/title_rank) on evidence
read anew, and the judge's own verdict stored on the card. So it contradicts
the card only when something on record changed, and then it says what. The
chat turn explains the result.

What the owner said about other titles (services/owner_said) is told when both
sides name the same thing; it supports a verdict and decides none.

Fail-closed: when the evidence cannot be read there is no verdict. The turn
says the check did not run and why, and Reconsider runs it again; the model
never weighs on its own.
"""
from __future__ import annotations

import json
import logging
import re

from src.prompts import deletion as prompts
from src.prompts.shared import UNTRUSTED_RULE
from src.services import owner_said, title_rank
from src.services.llm_utils import curator_payload, scrub_untrusted
from src.services.ollama_hosts import host_for

logger = logging.getLogger(__name__)

_NONE = {"", "none", "n/a", "null", "-"}
_WS = re.compile(r"\s+")

_TASTE_LINE = re.compile(r"^OWNER TASTE:.*$", re.M)
# Where the household's own record stands: the OWNER line, the lines under
# OTHER HOUSEHOLD USERS, the owner's feedback and signals. A plot or an
# article that says "fans rewatch it" is no record of this household.
_RECORD = re.compile(r"^OWNER(?: FEEDBACK[^:\n]*| SIGNAL)?:.*$"
                     r"|^OTHER HOUSEHOLD USERS:\n(?:[ \t]+.*(?:\n|\Z))*", re.M)


def _about_title(facts: str) -> str:
    """The facts without the owner's and household's own lines: where a
    clashing trait of the title may stand (its overview counts)."""
    return _RECORD.sub("", _TASTE_LINE.sub("", facts or ""))


def _norm(text: str) -> str:
    return _WS.sub(" ", (text or "").strip().strip('"\'').lower())


def quoted(line: str, facts: str) -> str:
    """The excerpt when it really stands in the facts (whitespace and case
    aside, at least 8 characters), else "". An invented line is no signal."""
    q = _norm(line)
    if q in _NONE or len(q) < 8:
        return ""
    return line.strip() if q in _norm(facts) else ""


_ANY_SCORE = re.compile(r"\d\s*/\s*10+\b|\d\s*%|\bMETACRITIC\b", re.I)


def matched(fields: dict, statements: list, facts: str) -> tuple:
    """(the owner's statement against this title, the one for it), each None
    unless its words and the title's own line are both really quoted. A
    score is no trait."""
    def one(said_key: str, trait_key: str):
        trait = fields.get(trait_key, "")
        if not quoted(trait, _about_title(facts)) or _ANY_SCORE.search(trait):
            return None
        line = fields.get(said_key, "")
        for s in statements:
            # the other title's name alone is no reason
            words = line.split(f"'{s.about}'", 1)[-1].lstrip(": ") if s.about else line
            if quoted(line, s.line) and quoted(words, s.line):
                return s
        return None
    return one("said_against_line", "against_trait_line"), one("said_for_line", "for_trait_line")


def _told(s) -> str:
    """A statement as the curator may use it: a quote, or a memory."""
    about = f" about {s.about}" if s.about else ""
    if s.quote:
        return prompts.owner_wrote(s.date, about, s.text)
    return prompts.owner_once_said(about, s.text)


def result_block(verdict: str, keep: list[str], delete: list[str], why: str = "",
                 against=None, liked=None, changed: str = "") -> str:
    """The scan result the chat turn explains. Each side lists what is on
    record; an empty side is not mentioned as a finding. ``why`` is what
    decides the label, ``changed`` what is new since the card was made."""
    lines = ["", prompts.SCAN_RESULT_HEADER,
             f"VERDICT: {verdict}"]
    if why:
        lines.append(prompts.WHY + why)
    if changed:
        lines.append(prompts.CHANGED + changed)
    if keep:
        lines.append(prompts.ON_RECORD_FOR + " | ".join(keep))
    if delete:
        lines.append(prompts.ON_RECORD_AGAINST + " | ".join(delete))
    if liked:
        lines.append(prompts.SAID_FOR + _told(liked))
    if against:
        lines.append(prompts.SAID_AGAINST + _told(against))
    if not (keep or delete or liked or against):
        lines.append(prompts.NOTHING_ON_RECORD)
    lines.append(prompts.answer_shape(verdict))
    return "\n".join(lines) + "\n"


def card_ruling(proposal) -> tuple[str, dict]:
    """(the card's label, its stored ruling). A card from before the shared
    rule has none: then the judge's verdict is read off its badge, {} marks it."""
    try:
        factors = json.loads(getattr(proposal, "score_factors", None) or "{}")
    except (TypeError, ValueError):
        factors = {}
    ruling = factors.get("ruling") if isinstance(factors, dict) else None
    label = "OWNER CALL" if getattr(proposal, "stagnant", False) else "DELETE"
    return label, ruling if isinstance(ruling, dict) and ruling.get("judge") else {}


def _judge_said(proposal, ruling: dict) -> str:
    """The judge's own verdict behind the card: CUT also where a guard made
    an older card the owner's call."""
    if ruling:
        return str(ruling["judge"])
    guarded = '"guard"' in (getattr(proposal, "score_factors", None) or "")
    return "STAGNANT" if getattr(proposal, "stagnant", False) and not guarded else "CUT"


def since_card(was: str, ruling: dict, now: str, keep: list[str], against: list[str]) -> str:
    """What changed since the card was made, "" when its label stands."""
    if was == now:
        return ""
    if not ruling:
        return prompts.OLDER_CARD
    old = [*(ruling.get("keep") or []), *(ruling.get("against") or [])]
    new = [*keep, *against]
    fresh, gone = [x for x in new if x not in old], [x for x in old if x not in new]
    parts = [f"the card said {was}, now it is {now}"]
    if fresh:
        parts.append("on record now: " + " | ".join(fresh))
    if gone:
        parts.append("no longer on record: " + " | ".join(gone))
    return "; ".join(parts)


def what_is_new(before: str | None, now: str) -> str | None:
    """What the new scan result has that the stored one had not, "" for nothing,
    None without a stored one. Code compares, so no change can be made up. A longer
    or shorter quote of the same line is no change."""
    if not is_verdict(before or ""):
        return None

    def on_record(block: str) -> list[str]:
        marks = (prompts.ON_RECORD_FOR, prompts.ON_RECORD_AGAINST, prompts.SMALL_PRIZES,
                 prompts.SAID_FOR, prompts.SAID_AGAINST)
        return [part.strip() for line in block.splitlines() for m in marks if line.startswith(m)
                for part in line[len(m):].split(" | ") if part.strip()]

    old = [_norm(x) for x in on_record(before)]
    fresh = [x for x in on_record(now) if not any(_norm(x) in o or o in _norm(x) for o in old)]
    news = []
    if verdict_of(before) != verdict_of(now):
        news.append(f"the result was {verdict_of(before)} and is {verdict_of(now)} now")
    if fresh:
        news.append("on record now: " + " | ".join(fresh))
    return "; ".join(news)


def repeat_note(proposal, result: str) -> str:
    """For an owner who asks again after being told: when the last check ran
    and what is new since. "" the first time."""
    if not getattr(proposal, "scanned_at", None):
        return ""
    return prompts.scanned_before(f"{proposal.scanned_at:%Y-%m-%d %H:%M}",
                                  what_is_new(getattr(proposal, "scan_result", None), result))


def carried_block(stored: str) -> str:
    """The stored scan result for the turns after the re-evaluation: the
    verdict and its lines, without the one-turn instruction to explain it.
    Without it a later turn sees only its own earlier answer and makes up
    where the verdict came from."""
    lines = [ln for ln in (stored or "").splitlines()
             if ln.startswith(("VERDICT:", prompts.WHY, prompts.CHANGED, prompts.ON_RECORD_FOR.rstrip(), prompts.ON_RECORD_AGAINST.rstrip(),
                               prompts.SMALL_PRIZES, prompts.SAID_AGAINST, prompts.SAID_FOR,
                               prompts.NOTHING_ON_RECORD,
                               "The data does not decide"))]  # SMALL_PRIZES and the last: older stored results
    if not lines:
        return ""
    return prompts.carried_result(lines, keep=verdict_of(stored) == "KEEP")


class ScanFailed(Exception):
    """The check did not run; ``code`` is a SCAN_FAILED_REASONS key."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code if code in prompts.SCAN_FAILED_REASONS else "failed"
        self.reason = prompts.SCAN_FAILED_REASONS[self.code]


def _reason(e: Exception) -> str:
    """The SCAN_FAILED_REASONS key for a failed call."""
    from src.services.llm_errors import LLMFailure
    kind = getattr(e, "kind", None)
    if kind == LLMFailure.INFRA_TIMEOUT or "Timeout" in type(e).__name__:
        return "timeout"
    if kind == LLMFailure.INFRA_OFFLINE:
        return "offline"
    if kind == LLMFailure.INFRA_LOAD:
        return "load"
    return "failed"


async def said_signals(facts: str, statements: list, *, host=None) -> dict:
    """The lines where one of the owner's statements and this title name the
    same thing. The taste text stays out of it. Raises ScanFailed."""
    said = "\n".join("- " + scrub_untrusted(s.line) for s in statements)
    return await _copied_lines([{"role": "system", "content": f"{prompts.SAID_SYSTEM}\n{UNTRUSTED_RULE}"},
                                {"role": "user", "content": prompts.said_request(
        _TASTE_LINE.sub("", facts).rstrip(), said)}], owner_said.SCHEMA, host)


async def _copied_lines(messages: list, schema: dict, host) -> dict:
    from src.config import settings
    from src.services.llm_errors import post_chat

    host = host or host_for("chat")
    payload = curator_payload(messages, model=settings.CURATOR_MODEL, temperature=0.0,
                              num_predict=600, fmt=schema, seed=7,
                              repeat_penalty=1.0, host=host)
    from src.services import llm_priority as lp
    from src.services.turn_progress import step
    if lp.curator_busy():
        step("scan", "wait", "chat.status.scan_wait")
    try:
        # The chat turn takes the gate only after its context is built, so
        # this call queues like the warm-up does: interactive, a user waits.
        async with lp.curator_priority("reconsider signals", priority=lp.INTERACTIVE,
                                       role="chat"):
            data = await post_chat(host.url, payload, read_timeout=120)
        content = (data.get("message") or {}).get("content") or ""
    except Exception as e:  # noqa: BLE001 - every failure means: no verdict
        logger.warning("[scan] signals call failed: %s", e)
        raise ScanFailed(_reason(e)) from e
    # an empty or broken answer is no "none" on every field
    try:
        out = json.loads(content)
    except ValueError:
        out = None
    if not isinstance(out, dict) or not out:
        logger.warning("[scan] signals answer unreadable (%d chars)", len(content))
        raise ScanFailed("unreadable")
    return out


_ARR_SERVICES = {"radarr": "movie", "sonarr": None, "lidarr": "music"}


async def judge_item(proposal) -> dict:
    """The candidate item the judge saw for this proposal: the arr entry
    (year, overview, ids, added date) when the arr still lists it, filled up
    with what the proposal itself stores. Without it Reconsider would read
    less than the first verdict did."""
    category = proposal.category or "movie"
    service = (proposal.service or "").lower()
    key = str(proposal.media_id or "")
    item = {"title": proposal.title, "tmdb_id": proposal.tmdb_id,
            "tvdb_id": proposal.tvdb_id, "media_type": category, "category": category,
            "genres": proposal.genres, "service": service, "arr_id": key or None,
            "overview": proposal.synopsis or "",
            "added": proposal.added_at.isoformat() if getattr(proposal, "added_at", None) else None,
            # The judge's key shape: the server key for the media server's
            # music index, "<arr>:<id>" for an arr entry.
            "plex_rating_key": (f"{service}:{key}" if service in _ARR_SERVICES else key) or None}
    if service in _ARR_SERVICES and key:
        import asyncio

        from src.services.deletion_candidates import fetch_arr_candidates
        fetch_cat = _ARR_SERVICES[service] or category
        try:
            # A listing is cached for minutes; a cold one is one GET. Lidarr's
            # can take long on a big library, so the wait is capped either way.
            listed = await asyncio.wait_for(fetch_arr_candidates(fetch_cat), timeout=20)
        except Exception as e:  # noqa: BLE001 - the proposal's own fields still go in
            logger.info("[scan] %s listing unavailable for %r: %s", service, proposal.title, e)
            listed = []
        for it in listed:
            if it.get("service") == service and str(it.get("arr_id")) == key:
                item.update({k: v for k, v in it.items() if v not in (None, "", [], {})})
                break
    return item


def failed_block(reason: str) -> str:
    """What the turn says when the check did not run: no verdict. ``reason``
    is a SCAN_FAILED_REASONS key or already the English line."""
    return prompts.scan_failed(prompts.SCAN_FAILED_REASONS.get(reason, reason))


def verdict_of(block: str) -> str:
    """KEEP, DELETE or OWNER CALL: the verdict line of a SCAN RESULT block."""
    m = re.search(r"^VERDICT: (KEEP|DELETE|OWNER CALL)$", block or "", re.M)
    return m.group(1) if m else "OWNER CALL"


def is_verdict(block: str) -> bool:
    """True for a SCAN RESULT block (one worth keeping for later turns)."""
    return "[SCAN RESULT" in (block or "")


async def _owner_words(proposal, item: dict, facts: str, category: str, host) -> tuple:
    """matched() for this title; (None, None) when the check did not run:
    the data still decides then."""
    try:
        said = await owner_said.statements(proposal.user_id, item, category)
        if said:
            return matched(await said_signals(facts, said, host=host), said, facts)
    except Exception as e:  # noqa: BLE001 - no words is no vote either way
        logger.warning("[scan] %r: the owner's statements were not read: %s", proposal.title, e)
    return None, None


# What the scan defers as well (recommendations_engine._DEFERRAL_GATES): on
# these the data of this title cannot be trusted or read.
_UNREADABLE = {"evidence_mismatched": "misfiled", "household_unknown": "history",
               "owner_watch_unknown": "history"}


async def scan_result(proposal) -> str:
    """The SCAN RESULT block for a deletion proposal, or the failed_block
    when the check could not run (never a silent fallback)."""
    from src.services.pillars import build_evidence
    from src.services.turn_progress import step
    category = proposal.category or "movie"
    step("scan", "run", "chat.status.scan")
    try:
        item = await judge_item(proposal)
        ev = await build_evidence(item, proposal.user_id, category, host=host_for("chat"))
        flags = ev.get("flags") or {}
        for flag, code in _UNREADABLE.items():
            if flags.get(flag):
                raise ScanFailed(code)
        was, ruling = card_ruling(proposal)
        flags = {**flags, "owner_low": ruling.get("owner_low")}
        decision = title_rank.label(_judge_said(proposal, ruling), flags)
        keep, delete = title_rank.lines(flags)
        against = liked = None
        if decision.label != "KEEP":
            against, liked = await _owner_words(proposal, item, ev["facts"], category, host_for("chat"))
        logger.info("[scan] %r: %s %s (card %s; for %d, against %d; owner's words for %d, against %d)",
                    proposal.title, decision.label, decision.guard, was, len(keep), len(delete),
                    bool(liked), bool(against))
        step("scan", "done", "chat.status.scan_done")
        return result_block(
            decision.label, keep, delete, prompts.WHY_LABEL[decision.guard or decision.label], against, liked,
            since_card(was, ruling, decision.label, keep, delete))
    except ScanFailed as e:
        code = e.code
    except Exception as e:  # noqa: BLE001 - no verdict without the check
        logger.warning("[scan] result for %r failed: %s", proposal.title, e)
        code = _reason(e)
    step("scan", "fail", "chat.status.scan_failed",
         reason=_say_reason(code))
    return failed_block(code)


def _say_reason(code: str) -> str:
    """The reason in the running turn's language ('' outside a turn)."""
    from src.services.turn_progress import current
    p = current.get()
    return p.say(f"chat.scan_reason.{code}") if p is not None else ""
