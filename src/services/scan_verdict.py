"""The Level-2 scan's verdict, decided in code from quoted signals.

Asked to weigh evidence both ways, the curator read missing acclaim as a
reason to delete: niche titles with no award or critic score lost for what
the data lacked. Rules against it, a fact line about it and a narrower
delete side all failed on the bench (2026-12). So the model no longer weighs:
it copies data lines into fixed fields, one per signal, or "none". Code checks
each quote against the facts, reads the score band from the IMDb or rating
line, and decides. A field left "none" is no vote either way, so an absence
cannot count against a title. The chat turn then explains the result.

Fail-open: when the signals call fails, the scan runs as before (the model
weighs on its own) rather than without a verdict.
"""
from __future__ import annotations

import logging
import re

from src.services.ollama_hosts import host_for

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

SIGNALS_SYSTEM = """You copy lines from the FACTS into fields. You do not judge.
Each field holds ONE exact excerpt copied from the FACTS, or the word none.
- acclaim_line: an award, nomination, critic score, documented significance, or clearly positive reception text.
- owner_record_line: the owner played, finished or rewatched it, or another household user engaged with it.
- weak_reception_line: clearly negative reception text.
- taste_line: a phrase from the OWNER TASTE line that this title goes against.
- clashing_trait_line: the line about THIS title (premise, genre, themes, mood) that goes against that taste.
Copy, never paraphrase. When the FACTS hold no such line, write none."""

_NONE = {"", "none", "n/a", "null", "-"}
_NEGATED = re.compile(r"\bnot watched\b|\bnone have\b|\bno other\b|\bnever\b", re.I)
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

# Two tiers per keep signal. Strong acclaim: a win, an Oscar nomination, a
# high critic score. Strong record: finished, seen more than once, or the
# owner said they liked it. A strong signal keeps on its own; a thin one (a
# single nomination, a middling score, an unfinished watch) only weighs
# against what is on record for deleting.
STRONG_RT, STRONG_MC = 85, 75
_WIN = re.compile(r"\b(?:\d+\s+wins?|won|winner)\b", re.I)
_OSCAR_NOM = re.compile(r"nominated for \d+ oscars?", re.I)
_RT = re.compile(r"\b(?:RT|Rotten Tomatoes):?\s*(\d{1,3})\s*%", re.I)
_MC = re.compile(r"\bMETACRITIC:?\s*(\d{1,3})\b", re.I)
# The facts' own acclaim lines: read by code, so a score the signals call
# skipped still counts.
_ACCLAIM_LINE = re.compile(r"^\s*(?:Critics|Notable):.*$", re.I | re.M)
_DONE = re.compile(r"(?<!not )\bcompleted\b|\bwatched\s+(?:[2-9]|\d{2,})x|\brewatch|\byou said so\b", re.I)


def acclaim_strong(line: str) -> bool:
    if _WIN.search(line) or _OSCAR_NOM.search(line):
        return True
    rt, mc = _RT.search(line), _MC.search(line)
    return bool((rt and int(rt.group(1)) >= STRONG_RT) or (mc and int(mc.group(1)) >= STRONG_MC))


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
    """("strong" | "weak" | "", the line) from the first IMDb / rating line
    with a vote count. Too few votes, or none, is no band."""
    for m in _SCORE.finditer(_own_lines(facts)):
        score, votes = float(m.group(1)), int(m.group(2).replace(",", ""))
        if score >= STRONG_SCORE and votes >= STRONG_VOTES:
            return "strong", m.group(0).strip()
        if score <= WEAK_SCORE and votes >= WEAK_VOTES:
            return "weak", m.group(0).strip()
        return "", m.group(0).strip()
    return "", ""


def decide(signals: dict, facts: str) -> tuple[str, list[str], list[str]]:
    """(verdict, keep reasons, delete reasons) from the signals and facts.

    KEEP when strong acclaim or a strong household record is on record. Thin
    keep signals (a single nomination, a middling critic score, an unfinished
    watch, a strong IMDb score) keep only when nothing speaks against them,
    and make it the owner's call when something does. DELETE needs a weak
    score, weak reception or a taste clash quoted on BOTH sides, and nothing
    for keeping. A field left none is no vote either way."""
    s = signals or {}
    acclaim = quoted(s.get("acclaim_line", ""), facts)
    if not (acclaim and acclaim_strong(acclaim)):
        acclaim = facts_acclaim(facts) or acclaim
    record = quoted(s.get("owner_record_line", ""), _record_lines(facts))
    if record and _NEGATED.search(record):
        record = ""
    weak_text = quoted(s.get("weak_reception_line", ""), facts)
    taste = quoted(s.get("taste_line", ""), facts)
    trait = quoted(s.get("clashing_trait_line", ""), facts)
    band, score_line = score_band(facts)

    keep = [x for x in (acclaim, record) if x]
    if band == "strong":
        keep.append(score_line)
    delete = [x for x in (weak_text,) if x]
    if band == "weak":
        delete.append(score_line)
    if taste and trait:
        delete.append(f"{trait} (against the owner's taste: {taste})")

    if (acclaim and acclaim_strong(acclaim)) or (record and record_strong(record)):
        verdict = "KEEP"
    elif keep and not delete:
        verdict = "KEEP"
    elif delete and not keep:
        verdict = "DELETE"
    else:
        verdict = "OWNER CALL"
    return verdict, keep, delete


def result_block(verdict: str, keep: list[str], delete: list[str]) -> str:
    """The scan result the chat turn explains. Each side lists what is on
    record; an empty side is not mentioned as a finding."""
    lines = ["", "[SCAN RESULT — decided by Curatarr from the data above]",
             f"VERDICT: {verdict}"]
    if keep:
        lines.append("On record for keeping: " + " | ".join(keep))
    if delete:
        lines.append("On record against it: " + " | ".join(delete))
    if not keep and not delete:
        lines.append("The data does not decide it either way; hand it to the owner.")
    lines.append("Explain this result from these lines in your own voice. Do not "
                 "change the verdict and do not add reasons that are not listed. "
                 "Close with its VERDICT line.")
    return "\n".join(lines) + "\n"


def carried_block(stored: str) -> str:
    """The stored scan result for the turns after the re-evaluation: the
    verdict and its lines, without the one-turn instruction to explain it.
    Without it a later turn sees only its own earlier answer and makes up
    where the verdict came from."""
    lines = [ln for ln in (stored or "").splitlines()
             if ln.startswith(("VERDICT:", "On record for keeping:", "On record against it:",
                               "The data does not decide"))]
    if not lines:
        return ""
    return ("\n[EARLIER SCAN RESULT — Curatarr decided this verdict from the data when the owner "
            "pressed Reconsider; you explained it in this thread. KEEP or DELETE when the data "
            "points one way, OWNER CALL when it points both ways or neither. Pushback in the chat "
            "does not change it; the owner decides with the Delete or Keep button.]\n"
            + "\n".join(lines) + "\n")


async def scan_signals(facts: str, *, host=None) -> dict | None:
    """The quoted signals for one title, or None when the call failed."""
    import json

    from src.config import settings
    from src.services.llm_errors import post_chat
    from src.services.llm_utils import curator_payload

    host = host or host_for("chat")
    messages = [{"role": "system", "content": SIGNALS_SYSTEM},
                {"role": "user", "content": "FACTS:\n" + facts}]
    payload = curator_payload(messages, model=settings.CURATOR_MODEL, temperature=0.0,
                              num_predict=600, fmt=SIGNALS_SCHEMA, seed=7,
                              repeat_penalty=1.0, host=host)
    from src.services import llm_priority as lp
    try:
        # The chat turn takes the gate only after its context is built, so
        # this call queues like the warm-up does: interactive, a user waits.
        async with lp.curator_priority("level-2 signals", priority=lp.INTERACTIVE,
                                       role="chat"):
            data = await post_chat(host.url, payload, read_timeout=120)
        out = json.loads((data.get("message") or {}).get("content", "") or "{}")
        return out if isinstance(out, dict) else None
    except Exception as e:  # noqa: BLE001 - fail open: the scan weighs on its own
        logger.warning("[scan] signals call failed: %s", e)
        return None


async def scan_result(proposal) -> str:
    """The SCAN RESULT block for a deletion proposal, or "" (fail open)."""
    from src.services.pillars import build_evidence
    category = proposal.category or "movie"
    try:
        host = host_for("chat")
        item = {"title": proposal.title, "tmdb_id": proposal.tmdb_id,
                "tvdb_id": proposal.tvdb_id, "media_type": category,
                "genres": proposal.genres}
        facts = (await build_evidence(item, proposal.user_id, category, host=host))["facts"]
        signals = await scan_signals(facts, host=host)
        if signals is None:
            return ""
        verdict, keep, delete = decide(signals, facts)
        logger.info("[scan] %r: %s (keep %d, against %d)", proposal.title, verdict,
                    len(keep), len(delete))
        return result_block(verdict, keep, delete)
    except Exception as e:  # noqa: BLE001 - fail open: the scan weighs on its own
        logger.warning("[scan] result for %r failed: %s", proposal.title, e)
        return ""
