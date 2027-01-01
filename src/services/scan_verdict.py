"""The Reconsider scan's verdict, decided in code from quoted signals.

Asked to weigh evidence both ways, the curator read missing acclaim as a
reason to delete: niche titles with no award or critic score lost for what
the data lacked. Rules against it, a fact line about it and a narrower
delete side all failed on the bench (2026-12). So the model no longer weighs:
it copies data lines into fixed fields, one per signal, or "none". Code checks
each quote against the facts, reads the score band from the IMDb or rating
line, and decides. A field left "none" is no vote either way, so an absence
cannot count against a title. The chat turn then explains the result.

The automatic taste text hit deleted and kept titles alike on the bench, so
it only stops a thin KEEP. What the owner said about other titles
(services/owner_said) counts when both sides name the same thing.

Fail-closed: when the signals call or the evidence fails, there is no
verdict. The turn says the check did not run and why, and Reconsider runs it
again; the model never weighs on its own.
"""
from __future__ import annotations

import logging
import re

from src.prompts import deletion as prompts
from src.prompts.shared import UNTRUSTED_RULE
from src.services import owner_said
from src.services.llm_utils import curator_payload, scrub_untrusted
from src.services.ollama_hosts import host_for
from src.services.prizes import BIG, COUNT, big_prizes

logger = logging.getLogger(__name__)

# Score bands, read from the facts' IMDb / rating line. A score from a
# handful of voters is no signal at all.
STRONG_SCORE, STRONG_VOTES = 7.5, 1000
WEAK_SCORE, WEAK_VOTES = 5.5, 100

_FIELD_MAX = 300
SIGNALS_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "acclaim_line": {"type": "string", "maxLength": _FIELD_MAX},
        "owner_record_line": {"type": "string", "maxLength": _FIELD_MAX},
        "weak_reception_line": {"type": "string", "maxLength": _FIELD_MAX},
        "taste_line": {"type": "string", "maxLength": _FIELD_MAX},
        "clashing_trait_line": {"type": "string", "maxLength": _FIELD_MAX},
    },
    "required": ["acclaim_line", "owner_record_line", "weak_reception_line",
                 "taste_line", "clashing_trait_line"],
}

_NONE = {"", "none", "n/a", "null", "-"}
# A household line that says nobody engaged. Only that part of a quote is
# dropped: the next line (another member who did) still counts, and a
# "never" in the owner's own words ("never gets old") is no negation.
_NEGATED = re.compile(r"\bnot (?:yet )?(?:watched|played|started|seen)\b|\bunwatched\b"
                      r"|\bnever (?:watched|played|started|finished|seen|opened)\b"
                      r"|\bnone have\b|\bno other\b|\bnobody\b", re.I)
_PARTS = re.compile(r"\n|\s+\|\s+|;\s+|(?<=[.!?])\s+")
# Only a line that starts with the label is a score line: the same words
# inside a note or a bio are third-party text, not the rating on record.
_SCORE = re.compile(r"^[ \t]*(?:IMDb|Rating):\s*([0-9]+(?:\.[0-9]+)?)/10\s*\(([0-9][0-9,]*)\s*votes\)",
                    re.M)
# Fenced prose (a Wikipedia fallback, an arr overview) is quoted whole, line
# breaks and all, so it can hold a line that looks like ours. The metadata
# fence is one field per line (verified_data.format_verified_block). Third-
# party text cannot write a marker (scrub_untrusted), and a fence cut short
# by the prompt budget runs to the end.
_PROSE_FENCE = re.compile(r"<<<UNTRUSTED_SOURCE:(?!metadata>>>)[^<>\n]*>>>.*?"
                          r"(?:<<<END_UNTRUSTED_SOURCE>>>|\Z)", re.S)
_WS = re.compile(r"\s+")

# Two tiers per keep signal. Strong acclaim: a big prize won (services/prizes), an Oscar nomination, a high critic score.
# Strong record: finished, seen more than once, or the owner said they liked it.
# A strong signal keeps on its own; a thin one (a nomination for a big prize, a
# middling score, an unfinished watch) only weighs against what is on record
# for deleting. A bare count ("2 wins & 5 nominations total") is a small prize:
# it neither keeps nor counts as stature, it only stops a DELETE.
STRONG_RT, STRONG_MC = 85, 75
_RT = re.compile(r"\b(?:RT|Rotten Tomatoes):?\s*(\d{1,3})\s*%", re.I)
_MC = re.compile(r"\bMETACRITIC:?\s*(\d{1,3})\b", re.I)
# The facts' own acclaim lines: read by code, so a score the signals call
# skipped still counts.
_ACCLAIM_LINE = re.compile(r"^\s*(?:Critics|Notable):.*$", re.I | re.M)
# Where strong acclaim may stand: the critics' and award lines and the
# documented significance. A plot, a bio or a director note that says
# someone "won" something is no award for this title.
_STRONG_SOURCE = re.compile(r"^\s*(?:Critics|Notable|Significance|On record):.*$", re.I | re.M)
_TASTE_LINE = re.compile(r"^OWNER TASTE:.*$", re.M)
_DONE = re.compile(r"(?<!not )(?<!never )(?<!not yet )\bcompleted\b|\bwatched\s+(?:[2-9]|\d{2,})x|\brewatch|\byou said so\b", re.I)


def acclaim_strong(line: str) -> bool:
    if big_prizes(line):
        return True
    rt, mc = _RT.search(line), _MC.search(line)
    return bool((rt and int(rt.group(1)) >= STRONG_RT) or (mc and int(mc.group(1)) >= STRONG_MC))


def small_prizes(line: str) -> str:
    """The parts of an acclaim line that only count prizes and name no big one."""
    return " | ".join(p for p in line.split(" | ") if COUNT.search(p)
                      and not re.search(BIG, p, re.I) and not _RT.search(p) and not _MC.search(p))


def _own_lines(facts: str) -> str:
    """The facts without fenced prose: what code may read a score or an
    acclaim line from."""
    return _PROSE_FENCE.sub("", facts or "")


# Where the household's own record stands: the OWNER line, the lines under
# OTHER HOUSEHOLD USERS, the owner's feedback and signals. A plot or an
# article that says "fans rewatch it" is no record of this household.
_RECORD = re.compile(r"^OWNER(?: FEEDBACK[^:\n]*| SIGNAL)?:.*$"
                     r"|^OTHER HOUSEHOLD USERS:\n(?:[ \t]+.*(?:\n|\Z))*", re.M)


def _record_lines(facts: str) -> str:
    """The facts' household-record lines: where an owner_record_line quote
    must stand."""
    return "\n".join(m.group(0) for m in _RECORD.finditer(_own_lines(facts)))


def facts_acclaim(facts: str) -> str:
    """The first acclaim line of the facts that is strong on its own, or ""."""
    for m in _ACCLAIM_LINE.finditer(_own_lines(facts)):
        if acclaim_strong(m.group(0)):
            return m.group(0).strip()
    return ""


def _strong_sources(facts: str) -> str:
    """The facts' acclaim-labelled lines: where a quote may count as strong."""
    return "\n".join(m.group(0) for m in _STRONG_SOURCE.finditer(_own_lines(facts)))


def _taste_lines(facts: str) -> str:
    """The OWNER TASTE line: where a taste_line quote must stand."""
    return "\n".join(m.group(0) for m in _TASTE_LINE.finditer(_own_lines(facts)))


def _about_title(facts: str) -> str:
    """The facts without the owner's and household's own lines: where a
    clashing trait of the title may stand (its overview counts)."""
    return _RECORD.sub("", _TASTE_LINE.sub("", facts or ""))


def _drop_negated(record: str) -> str:
    """The quote without its parts that say nobody engaged."""
    kept = [p.strip() for p in _PARTS.split(record) if p.strip() and not _NEGATED.search(p)]
    out = " | ".join(kept)
    return out if len(_norm(out)) >= 8 else ""


def record_strong(line: str) -> bool:
    return bool(_DONE.search(line))


def _norm(text: str) -> str:
    return _WS.sub(" ", (text or "").strip().strip('"\'').lower())


def quoted(line: str, facts: str) -> str:
    """The excerpt when it really stands in the facts (whitespace and case
    aside, at least 8 characters), else "". An invented line is no signal."""
    q = _norm(line)
    if q in _NONE or len(q) < 8:
        return ""
    return line.strip() if q in _norm(facts) else ""


def score_band(facts: str) -> tuple[str, str]:
    """("strong" | "weak" | "", the line) from the IMDb / rating line with
    the most votes: a thin second source does not hide a well-voted one.
    Too few votes, or none, is no band."""
    best = None
    for m in _SCORE.finditer(_own_lines(facts)):
        score, votes = float(m.group(1)), int(m.group(2).replace(",", ""))
        if best is None or votes > best[1]:
            best = (score, votes, m.group(0).strip())
    if best is None:
        return "", ""
    score, votes, line = best
    if score >= STRONG_SCORE and votes >= STRONG_VOTES:
        return "strong", line
    if score <= WEAK_SCORE and votes >= WEAK_VOTES:
        return "weak", line
    return "", line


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


def decide(signals: dict, facts: str, against=None, liked=None) -> tuple[str, list[str], list[str]]:
    """(verdict, keep reasons, delete reasons) from the signals and facts.

    KEEP when strong acclaim or a strong household record is on record. Thin
    keep signals (a nomination for a big prize, a middling critic score, an unfinished
    watch, a strong IMDb score) keep only when nothing speaks against them,
    and make it the owner's call when something does. DELETE needs a weak
    score, weak reception or a comment of the owner's (``against``; a memory
    sums up and fits too much, it only stops a thin KEEP), and nothing
    for keeping; ``liked``, the owner's words for it, stops a DELETE but keeps
    nothing alone. A clash with the taste text only stops a thin KEEP. Small prizes are no reason to keep, but with one on record it
    is the owner's call. A field left none is no vote either way."""
    s = signals or {}
    # Acclaim quoted from anywhere is a thin keep signal; it is strong only
    # when it stands in a critic, award or significance line.
    acclaim = quoted(s.get("acclaim_line", ""), facts)
    acclaim_is_strong = bool(acclaim and acclaim_strong(acclaim)
                             and quoted(acclaim, _strong_sources(facts)))
    if not acclaim_is_strong:
        found = facts_acclaim(facts)
        acclaim, acclaim_is_strong = (found, True) if found else (acclaim, False)
    small = "" if acclaim_is_strong else small_prizes(acclaim)
    if small:
        acclaim = " | ".join(p for p in acclaim.split(" | ") if p not in small.split(" | "))
    record = quoted(s.get("owner_record_line", ""), _record_lines(facts))
    if record:
        record = _drop_negated(record)
    # The delete side reads only Curatarr's own lines: third-party prose
    # (a plot, an article) cannot vote a title out.
    weak_text = quoted(s.get("weak_reception_line", ""), _own_lines(facts))
    taste = quoted(s.get("taste_line", ""), _taste_lines(facts))
    trait = quoted(s.get("clashing_trait_line", ""), _about_title(facts))
    band, score_line = score_band(facts)

    keep = [x for x in (acclaim, record) if x]
    if band == "strong":
        keep.append(score_line)
    delete = [x for x in (weak_text,) if x]
    if band == "weak":
        delete.append(score_line)
    clash = bool(taste and trait)

    if acclaim_is_strong or (record and record_strong(record)):
        verdict = "KEEP"
    elif keep and not delete and not against and not clash:
        verdict = "KEEP"
    elif (delete or getattr(against, "quote", False)) and not keep and not small and not liked:
        verdict = "DELETE"
    else:
        verdict = "OWNER CALL"
    return verdict, keep, delete




def _told(s) -> str:
    """A statement as the curator may use it: a quote, or a memory."""
    about = f" about {s.about}" if s.about else ""
    if s.quote:
        return prompts.owner_wrote(s.date, about, s.text)
    return prompts.owner_once_said(about, s.text)


def result_block(verdict: str, keep: list[str], delete: list[str], small: str = "",
                 against=None, liked=None) -> str:
    """The scan result the chat turn explains. Each side lists what is on
    record; an empty side is not mentioned as a finding."""
    lines = ["", prompts.SCAN_RESULT_HEADER,
             f"VERDICT: {verdict}"]
    if keep:
        lines.append(prompts.ON_RECORD_FOR + " | ".join(keep))
    if delete:
        lines.append(prompts.ON_RECORD_AGAINST + " | ".join(delete))
    if small:
        lines.append(prompts.SMALL_PRIZES + small)
    if liked:
        lines.append(prompts.SAID_FOR + _told(liked))
    if against:
        lines.append(prompts.SAID_AGAINST + _told(against))
    if not (keep or delete or small or liked or against):
        lines.append(prompts.NOTHING_ON_RECORD)
    lines.append(prompts.answer_shape(
        verdict, rests_on_word=bool(verdict == "DELETE" and against and not delete)))
    return "\n".join(lines) + "\n"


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
             if ln.startswith(("VERDICT:", prompts.ON_RECORD_FOR.rstrip(), prompts.ON_RECORD_AGAINST.rstrip(),
                               prompts.SMALL_PRIZES, prompts.SAID_AGAINST, prompts.SAID_FOR,
                               prompts.NOTHING_ON_RECORD,
                               "The data does not decide"))]  # the last: older stored results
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


async def scan_signals(facts: str, *, host=None) -> dict:
    """The quoted signals for one title. Raises ScanFailed when the call
    failed or did not answer with the fields."""
    return await _copied_lines([{"role": "system", "content": f"{prompts.SCAN_SIGNALS_SYSTEM}\n{UNTRUSTED_RULE}"},
                                {"role": "user", "content": "FACTS:\n" + facts}],
                               SIGNALS_SCHEMA, host)


async def said_signals(facts: str, statements: list, *, host=None) -> dict:
    """The lines where one of the owner's statements and this title name the
    same thing. The taste text stays out of it. Raises ScanFailed."""
    said = "\n".join("- " + scrub_untrusted(s.line) for s in statements)
    return await _copied_lines([{"role": "system", "content": f"{prompts.SAID_SYSTEM}\n{UNTRUSTED_RULE}"},
                                {"role": "user", "content": prompts.said_request(
        _TASTE_LINE.sub("", facts).rstrip(), said)}], owner_said.SCHEMA, host)


async def _copied_lines(messages: list, schema: dict, host) -> dict:
    import json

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


async def scan_result(proposal) -> str:
    """The SCAN RESULT block for a deletion proposal, or the failed_block
    when the check could not run (never a silent fallback)."""
    from src.services.pillars import build_evidence
    from src.services.turn_progress import step
    category = proposal.category or "movie"
    step("scan", "run", "chat.status.scan")
    try:
        host = host_for("chat")
        item = await judge_item(proposal)
        facts = (await build_evidence(item, proposal.user_id, category, host=host))["facts"]
        try:
            signals = await scan_signals(facts, host=host)
        except ScanFailed:
            # The node was given up meanwhile (a game, a full card): once more
            # on the server, with facts cut to its window.
            again = host_for("chat")
            if again.url == host.url:
                raise
            logger.info("[scan] %r: asked again on %s", proposal.title, again.url)
            facts = (await build_evidence(item, proposal.user_id, category, host=again))["facts"]
            signals = await scan_signals(facts, host=again)
        against = liked = None
        # A strong KEEP stands whatever the owner said about other titles.
        if decide(signals, facts, against=True)[0] != "KEEP":
            against, liked = await _owner_words(proposal, item, facts, category, host_for("chat"))
        verdict, keep, delete = decide(signals, facts, against, liked)
        small = "" if verdict == "KEEP" else small_prizes(quoted(signals.get("acclaim_line", ""), facts))
        logger.info("[scan] %r: %s (keep %d, against %d, owner's words for %d, against %d)", proposal.title,
                    verdict, len(keep), len(delete), bool(liked), bool(against))
        step("scan", "done", "chat.status.scan_done")
        return result_block(verdict, keep, delete, small, against, liked)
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
