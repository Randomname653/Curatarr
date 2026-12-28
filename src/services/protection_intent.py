"""
Curatarr - Protection intent detection

Reads a chat turn for a request to keep a title off the deletion list: a
cheap deterministic gate, the classifier prompt and call, grounding of the
classifier's action lines in the user's own words, deterministic
delete-intent backstops, and the write of the protection itself
(ProtectedMedia row, open deletion proposals rejected, resolution log).
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.services.household import is_admin_user
from src.services.ollama_hosts import host_for, ollama_for
from src.services.pc_guard import ollama_client
from src.services.llm_utils import (
    object_schema, ollama_options, parse_llm_json, strip_think_tags, SUMMARIZER_KEEP_ALIVE,
)

logger = logging.getLogger(__name__)


# Post-LLM guard for the protection detector. If the assistant
# response is in clear delete-stance, the title is NOT protected this
# turn — regardless of what the detector LLM concluded from the user
# message. The case it guards: a user opens a stress-test argument with
# "halt the deletion on X"; the detector latches the bare imperative and
# emits PROTECT_MEDIA even though the curator answered "Delete it." in the
# same turn. The detector prompt does carry a
# Negotiation-Check rule but the LLM doesn't apply it reliably under
# strong imperative cues — this list is the deterministic backstop.
#
# Tokens are restrictive on purpose: only clear curator verdicts, not
# pitch-style "for deletion" mentions. False negatives (real curator
# delete-stance missed → spurious protection passes through) are the
# expected failure mode, false positives (blocking a legitimate protect
# when curator actually agreed to keep) would be the bad case.
_ASSISTANT_DELETE_STANCE_TOKENS: tuple[str, ...] = (
    "verdict: delete", "verdict:delete",
    "delete it.", "delete it,",
    "i stand by the deletion", "i stand by deleting",
    "the deletion stands", "deletion stands.",
    "free the",                # "free the 40 GB"
    "i'm sticking with delete", "i'll stick with delete",
    "it's filler", "it is filler",
)


# Deterministic USER-side delete-intent backstop. The curator-side
# guard above catches "curator still arguing for delete" but NOT the symmetric
# failure: "user is agreeing to delete" → small LLM still classifies as
# PROTECT_MEDIA and the deletion proposal gets auto-rejected. Failure
# shape: the user writes "no, away with it already", the classifier returns
# PROTECT_MEDIA + RESOLUTION: override, the deletion proposal is
# rejected and a bogus "kept (override)" row lands in
# CuratorResolutionLog. With this veto, an explicit user delete-intent in
# the same message vetoes any PROTECT_MEDIA the LLM might emit.
#
# Tokens are intentionally directional (first-person commitments to delete,
# affirmations of the curator's pitch, strong dispose idioms). Bare "delete
# it" is NOT in the list because it appears in legitimate keep contexts
# like "don't delete it, I love it" — a false veto there would be the bad
# case. False NEGATIVES (real delete-intent slips past the list, classifier
# still mis-PROTECTs) are the acceptable failure mode — the prompt's own
# DELETE-INTENT NO_ACTION rule (below) is the first line of defense; this
# token list is the deterministic backstop for when the LLM ignores it.
_USER_DELETE_INTENT_TOKENS: tuple[str, ...] = (
    # First-person commitments
    "i'll delete", "i will delete", "ill delete",
    "i'm deleting", "im deleting",
    "i'm gonna delete", "im gonna delete", "gonna delete it",
    "i'll remove", "i will remove",
    # Affirmations of the deletion pitch
    "yeah delete", "yes delete", "yep delete", "ok delete",
    "sure delete", "fine delete", "agreed delete",
    "go ahead delete", "go ahead and delete",
    # Strong dispose idioms (rarely appear negated)
    "away with",         # "no, away with it already"
    "get rid of",
    "good riddance",
    "trash it", "kill it", "nuke it",
    # German
    "lösche", "lösch das", "lösch es", "löschen",
    "weg damit", "weg mit",
    "raus damit", "raus mit",
)

# A token right after a negation ("nicht löschen", "don't get rid of it") or
# followed by "nicht" ("lösch das nicht") is a KEEP, not a delete-intent.
# Bare "no" is left out on purpose: "no, away with it already" is the case the
# veto exists for.
_NEGATIONS = frozenset({
    "not", "don't", "dont", "never", "won't", "wont", "shouldn't", "shouldnt",
    "nicht", "nie", "niemals", "keinesfalls", "bloß", "bloss",
})
_WORD_RE = re.compile(r"[\w']+")
_CLAUSE_RE = re.compile(r"[.,;:!?\n]")


def _user_delete_intent(user_message: str) -> bool:
    """True when the user's words carry an un-negated delete-intent token."""
    text = (user_message or "").lower().replace("’", "'")
    for tok in _USER_DELETE_INTENT_TOKENS:
        start = text.find(tok)
        while start != -1:
            # same clause only: "Nicht schlecht. Weg damit." is still a delete
            before = _WORD_RE.findall(_CLAUSE_RE.split(text[:start])[-1])[-3:]
            after = _WORD_RE.findall(_CLAUSE_RE.split(text[start + len(tok):])[0])[:2]
            if not (_NEGATIONS.intersection(before) or "nicht" in after or "not" in after):
                return True
            start = text.find(tok, start + 1)
    return False


# ── PROTECTION INTENT (MODE 2: MEMORY EXTRACTION) ────────────────────────────

# The classifier's action line is "ACTION: PROTECT_MEDIA | TITLE: … |
# REASON: … | …". A bare split on "|" would cut a title that carries one
# ("Title A | Title B") into a title and a nameless field and protect the
# wrong title: a pipe only separates fields where the next field's label
# follows. No regex: whitespace runs on both sides of the pipe plus a
# lookahead are quadratic on long runs of spaces (CodeQL
# py/polynomial-redos), and the line is model output. Split on every pipe,
# then glue a piece that does not open with a label back onto the one
# before — linear, and every piece keeps its text exactly.
_ACTION_FIELDS = ("TITLE", "REASON", "RESOLUTION", "CURATOR_STANCE",
                  "OVERRIDE_REASON", "WATCHLIST")


def _opens_with_field_label(piece: str) -> bool:
    head = piece.lstrip().upper()
    for label in _ACTION_FIELDS:
        if head.startswith(label) and head[len(label):].lstrip().startswith(":"):
            return True
    return False


def _split_action_line(text: str) -> list:
    groups: list = []
    for piece in text.split("|"):
        if groups and not _opens_with_field_label(piece):
            groups[-1].append(piece)
        else:
            groups.append([piece])
    return ["|".join(g) for g in groups]



def _deleted_title_of(db, user_id: int, thread_id: Optional[str]) -> str:
    """The title of the thread's proposal when it is deleted or being deleted, or ""."""
    from src.database.models import DeletionProposal
    from src.services.debate_outcome import proposal_id_of
    pid = proposal_id_of(thread_id)
    if not pid:
        return ""
    row = (db.query(DeletionProposal.title)
           .filter(DeletionProposal.id == pid, DeletionProposal.user_id == user_id,
                   DeletionProposal.status.in_(("deleting", "deleted"))).first())
    return row[0] if row else ""


async def handle_protection_intent(
    user_id: int,
    llm_output: str,
    category: Optional[str] = None,
    assistant_held_delete_line: bool = False,
    thread_id: Optional[str] = None,
) -> Optional[str]:
    """
    Parse LLM output for PROTECT_MEDIA action and write to ProtectedMedia.
    Handles multiple titles in a single output.

    The detector's output line may carry three extra fields —
    RESOLUTION (consensus|override), CURATOR_STANCE, OVERRIDE_REASON. When
    they are present we ALSO append a ``CuratorResolutionLog`` row — the
    append-only history that feeds the year-in-review recap. ``ProtectedMedia``
    is the current-state whitelist; the log is the history; they stay
    separate. Synthetic callers that don't classify (``analyze_deletion_comment``)
    omit those fields and simply get no log row — their ProtectedMedia write
    is the same.

    A title whose own proposal (``thread_id``) is deleted or being deleted by
    now is skipped: the check can wait minutes for the model.

    ``category`` is the anchor's media category, threaded onto the log row.
    ``assistant_held_delete_line`` is the curator delete-stance backstop: a
    curator whose same-turn reply was a hard delete verdict cannot have
    reached a *consensus* this exchange, so a parsed ``consensus`` is
    corrected to ``override``. ``thread_id`` is the discussion the keep came
    from: the log row's link to its proposal and debate (services/debate_outcome).
    """
    if "ACTION: PROTECT_MEDIA" not in llm_output:
        return None

    protected_titles = []
    watchlist_titles = []
    try:
        from src.database.models import ProtectedMedia, DeletionProposal, CuratorResolutionLog
        # The whole read-decide-write pass (protect, reject open proposals,
        # resolution log) is one transaction on the writer thread.
        def _protect() -> None:
            with get_db_session() as db:
                # Split on line breaks for multi-title support
                lines = llm_output.strip().split("\n")
                gone = _deleted_title_of(db, user_id, thread_id).casefold()
            
                for line in lines:
                    line = line.strip()
                    if not line.startswith("ACTION: PROTECT_MEDIA"):
                        continue
                    
                    parts = _split_action_line(line)
                    title = parts[1].replace("TITLE:", "").strip() if len(parts) > 1 else ""
                    reason = parts[2].replace("REASON:", "").strip() if len(parts) > 2 else "User requested"

                    if not title:
                        continue
                    if title.casefold() == gone:
                        logger.info("[protection] '%s' was deleted before this keep check "
                                    "finished — not protected", title)
                        continue

                    # Extended classification fields. Absent on synthetic
                    # callers — they stay empty and no resolution-log row is
                    # written for that title (see docstring).
                    resolution_type = ""
                    curator_stance = ""
                    override_reason = ""
                    watchlist_flag = False
                    for extra in parts[3:]:
                        key, _, val = extra.partition(":")
                        key = key.strip().upper()
                        val = val.strip()
                        if key == "RESOLUTION":
                            resolution_type = val.lower()
                        elif key == "CURATOR_STANCE":
                            curator_stance = val
                        elif key == "OVERRIDE_REASON":
                            override_reason = val
                        elif key == "WATCHLIST":
                            watchlist_flag = val.lower() == "yes"
                    if resolution_type not in ("consensus", "override"):
                        resolution_type = ""   # unrecognised → don't log a guess
                    # A curator that verdicted "delete" THIS turn did not concede —
                    # correct an over-eager "consensus" to "override".
                    if resolution_type == "consensus" and assistant_held_delete_line:
                        logger.info(
                            "[protection] '%s': assistant held delete-line this turn "
                            "— correcting RESOLUTION consensus→override", title,
                        )
                        resolution_type = "override"
                    # "-" / "—" / empty sentinels → real NULLs.
                    if override_reason in ("-", "—", ""):
                        override_reason = ""
                    if curator_stance in ("-", "—"):
                        curator_stance = ""

                    # The downscale flag the curator ANNOUNCES in a discussion
                    # must be the flag the work list actually shows: the
                    # /downscale list reads only KEEP_WITH_FLAG, so a keep
                    # written with verdict=NULL would make "I am flagging X
                    # for a downscale" empty prose.
                    # Deterministic: the tech profile decides, never the LLM.
                    bloated = False
                    try:
                        from src.services.size_norms import is_bloated_by_title
                        bloated = is_bloated_by_title(title, media_type=category)
                    except Exception as _be:
                        # Unflagged is the safe side: the keep stands, no downscale.
                        logger.warning("[protection] bloat probe failed for %r: %s",
                                       title, _be)

                    # Avoid duplicate entries — update reason if already protected
                    existing = db.query(ProtectedMedia).filter(
                        ProtectedMedia.user_id == user_id,
                        ProtectedMedia.identifier == title,
                    ).first()

                    if not existing:
                        db.add(ProtectedMedia(
                            user_id=user_id,
                            identifier=title,
                            title=title,
                            category=category,
                            reason=reason,
                            source="discussion",
                            verdict="KEEP_WITH_FLAG" if bloated else None,
                        ))
                        logger.info(f"🛡️ [PROTECTED MEDIA ADDED] User {user_id} protected '{title}'. Reason: {reason}")
                    else:
                        existing.reason = reason
                        if bloated and not existing.verdict:
                            existing.verdict = "KEEP_WITH_FLAG"
                        logger.info(f"🛡️ [PROTECTED MEDIA UPDATED] User {user_id} updated protection for '{title}'. New Reason: {reason}")

                    # Mark open deletion proposals as REJECTED instead of
                    # deleting them. The proposals router already filters out
                    # protected titles at display time, so they don't clutter
                    # the UI either way — but keeping the rows lets the user
                    # recover state if a false-positive auto-protect happens
                    # (a rhetorical argument misread as a keep-directive).
                    # limbo too: a limbo row is still approvable (Retry Delete),
                    # so leaving it open let a protected title be deleted anyway.
                    rejected = (
                        db.query(DeletionProposal)
                        .filter(
                            DeletionProposal.user_id == user_id,
                            DeletionProposal.title == title,
                            DeletionProposal.status.in_(["pending", "limbo"]),
                        )
                        .update({
                            "status":      "rejected",
                            "resolved_at": datetime.utcnow(),
                            "user_comment": "Auto-rejected by ProtectedMedia entry",
                        }, synchronize_session=False)
                    )
                    if rejected > 0:
                        logger.info("🛡️ [PROTECTION] Marked %d open proposals as rejected for '%s' (non-destructive)",
                                    rejected, title)

                    # Append a resolution-log row (history; distinct from
                    # the ProtectedMedia state row written above). Only when the
                    # detector actually classified the keep — synthetic callers
                    # (analyze_deletion_comment) omit RESOLUTION and get no row.
                    if resolution_type:
                        from src.services.debate_outcome import proposal_id_of, safe_fields_for
                        prop = None
                        if not proposal_id_of(thread_id):
                            # A keep said outside the proposal's own thread: the
                            # proposal is the one this pass just rejected.
                            try:
                                prop = (db.query(DeletionProposal)
                                        .filter(DeletionProposal.user_id == user_id,
                                                DeletionProposal.title == title,
                                                DeletionProposal.status == "rejected",
                                                DeletionProposal.resolved_at
                                                >= datetime.utcnow() - timedelta(minutes=5))
                                        .order_by(DeletionProposal.resolved_at.desc()).first())
                            except Exception as e:  # noqa: BLE001 - the keep is logged either way
                                logger.warning("[debates] proposal of the %r keep not found: %s",
                                               title, e)
                        debate = safe_fields_for(db, user_id, "kept", resolution_type, prop, thread_id)
                        # One debate = one history row. The detector fires on EVERY
                        # turn of a keep-discussion, so each turn of the same debate
                        # would log the keep again. A re-affirmation within 24h
                        # UPDATES the existing row instead — the later turn's
                        # classification is the settled one and should win.
                        recent = (
                            db.query(CuratorResolutionLog)
                            .filter(
                                CuratorResolutionLog.user_id == user_id,
                                CuratorResolutionLog.title == title,
                                CuratorResolutionLog.outcome == "kept",
                                CuratorResolutionLog.created_at
                                >= datetime.utcnow() - timedelta(hours=24),
                            )
                            .order_by(CuratorResolutionLog.created_at.desc())
                            .first()
                        )
                        if recent:
                            recent.resolution_type = resolution_type
                            for k, v in debate.items():
                                if v is not None or k in ("persuader", "persuader_basis"):
                                    setattr(recent, k, v)
                            if curator_stance:
                                recent.curator_stance = curator_stance
                            recent.override_reason = (
                                (override_reason or recent.override_reason)
                                if resolution_type == "override" else None
                            )
                            logger.info(
                                "📒 [RESOLUTION LOG] user=%d '%s' kept (%s) — refreshed "
                                "same-debate row instead of double-counting",
                                user_id, title, resolution_type,
                            )
                        else:
                            db.add(CuratorResolutionLog(
                                user_id=user_id,
                                title=title,
                                category=category,
                                outcome="kept",
                                resolution_type=resolution_type,
                                curator_stance=curator_stance or None,
                                override_reason=(
                                    (override_reason or None)
                                    if resolution_type == "override" else None
                                ),
                                **debate,
                            ))
                            logger.info(
                                "📒 [RESOLUTION LOG] user=%d '%s' kept (%s)%s",
                                user_id, title, resolution_type,
                                f" — reason={override_reason}" if (
                                    resolution_type == "override" and override_reason
                                ) else "",
                            )
                
                    protected_titles.append(title)
                    if watchlist_flag:
                        watchlist_titles.append(title)
            
                db.commit()

        await run_write(_protect)

        # DECLARED intention to watch -> the title actually lands on THIS
        # user's plex.tv watchlist (their own OAuth token, so it shows in
        # their Plex clients). Outside the db session - it's a network
        # call - and strictly best-effort: a Discover miss or a missing
        # token is logged and reported, never raised, and the protection
        # above stands regardless.
        watchlisted, watchlist_fails = [], []
        for wtitle in watchlist_titles:
            try:
                from src.services.plex_watchlist import add_to_watchlist
                res = await add_to_watchlist(user_id, wtitle,
                                             media_type=category)
                if res.get("ok"):
                    watchlisted.append(res.get("matched") or wtitle)
                else:
                    watchlist_fails.append((wtitle, res.get("error", "")))
                    logger.info("[watchlist] %r not added: %s",
                                wtitle, res.get("error"))
            except Exception as we:
                watchlist_fails.append((wtitle, str(we)))
                logger.debug("[watchlist] add failed for %r: %s", wtitle, we)

        if protected_titles:
            # Sentences by key (services/i18n.word): the chat stores them in
            # the member's UI language as a bell note.
            from src.services.i18n import joined, spec
            titles = joined([spec("common.quoted", text=t) for t in protected_titles])
            n = len(protected_titles)
            # A member's keep is a Pillar III claim on the owner's deletion
            # run (pillars._other_users_keeps): never cut, but the owner
            # still decides — "permanently protected" promised more.
            owner = await run_read(is_admin_user, user_id)
            msg = [spec("bell.protect.kept_owner" if owner else "bell.protect.kept_member",
                        n=n, titles=titles)]
            if watchlisted:
                msg.append(spec("bell.protect.watchlisted", titles=joined(watchlisted)))
            if watchlist_fails:
                msg.append(spec("bell.protect.watchlist_failed",
                                items=joined([f"{t} ({err})" for t, err in watchlist_fails], "; ")))
            return msg
            
        return None

    except Exception as e:
        # Bare ``{e}`` formats to empty for httpx timeouts and
        # several other exception classes — include the class name so
        # the failure mode is identifiable from the log alone.
        logger.error(
            "💥 [PROTECTION INTENT ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
            exc_info=True,
        )
    return None


def _fetch_recent_thread_turns(user_id: int, thread_id: str) -> str:
    """
    The last few turns of this thread, so the classifier can judge
    consensus vs override against the actual back-and-forth — the curator's
    settled stance may have been set a turn or two before the exchange we
    were handed. Best-effort: a failed fetch just means the classifier
    works off the single exchange.
    """
    try:
        from src.database.models import ConversationMessage
        with get_db_session() as db:
            q = db.query(
                ConversationMessage.role, ConversationMessage.content
            ).filter(ConversationMessage.user_id == user_id)
            # "general" also covers legacy rows written before thread_id.
            if thread_id == "general":
                q = q.filter(
                    (ConversationMessage.thread_id == "general")
                    | (ConversationMessage.thread_id.is_(None))
                )
            else:
                q = q.filter(ConversationMessage.thread_id == thread_id)
            rows = q.order_by(ConversationMessage.id.desc()).limit(6).all()
        if rows:
            turns = [
                f"{role.upper()}: {(content or '').strip()[:280]}"
                for role, content in reversed(rows)
            ]
            return (
                "\nRECENT CONVERSATION (oldest → newest — use this to judge\n"
                "consensus vs override; the LAST exchange is the one to classify):\n"
                + "\n".join(turns) + "\n"
            )
    except Exception as e:
        logger.warning("[protection] recent-thread fetch failed: %s", e)
    return ""


def _build_protection_prompt(
    user_message: str,
    assistant_response: str,
    anchor_title: Optional[str],
    recent_block: str,
) -> str:
    # Anchor block — only injected when we actually have one. Free-chat
    # turns without an anchor still require the literal title in the
    # message (no false positives from "I keep all my files").
    anchor_block = (
        f"\nCURRENT DISCUSSION ANCHOR: {anchor_title}\n"
        f"(The user and assistant are CURRENTLY discussing this title.\n"
        f"If the user says \"keep it\", \"behalten\", \"this show stays\", or\n"
        f"otherwise expresses protection without naming a title, treat the\n"
        f"anchor as the implicit subject and emit\n"
        f"  ACTION: PROTECT_MEDIA | TITLE: {anchor_title} | REASON: ...)\n"
    ) if anchor_title else ""

    return f"""[MODE: PROTECTION INTENT SCANNER]
Analyze the user's message and determine if they DECISIVELY direct a
specific title to be protected from deletion / kept in their library — and
if so, HOW that keep was reached.
{anchor_block}{recent_block}
EVIDENCE SOURCE: only the USER's own words count. NOTHING the assistant
said — including claims like "we've already aligned on its value" — is
evidence of a user directive. An information request is ALWAYS NO_ACTION.

STEP 1 — PROTECT_MEDIA vs NO_ACTION
Output PROTECT_MEDIA only when BOTH hold:
1. DECISIVE KEEP-DIRECTIVE: the user has SETTLED on keeping the title and
   says so as a directive — "keep it", "I'm keeping X", "behalten", "nicht
   löschen", "X stays", "yeah, keep it then". Not a question, not "hear me
   out", not a rhetorical "wouldn't you agree". The user has stopped
   negotiating and made the call.
2. A SPECIFIC TITLE — named in the user message OR resolved from the
   CURRENT DISCUSSION ANCHOR above.

A DECLARED INTENTION TO WATCH is a decisive keep-directive: "I'll put it
on my watchlist", "I want to watch this", "I'll give it a shot", "den
will ich sehen", "kommt auf die Watchlist" — the user has settled the
deletion question in favour of watching. Emit PROTECT_MEDIA with
WATCHLIST: yes. (A mere preference — "I enjoy X", "X sounds interesting" —
or a QUESTION — "is it worth watching?" — is still NOT a directive.)

Output NO_ACTION when the user has NOT settled — they are still negotiating:
- Rhetorical questions: "doesn't X fit my philosophy?", "isn't this
  transgressive?", "wouldn't you agree X is good?".
- Persuasive argument WITHOUT a keep verb: "Hear me out on X. We need to
  re-examine X as transgressive art." Making a CASE is not a directive.
- Reframings of the title's themes: "this is actually about X, not Y".
- "Tell me about X" / "what about X?" — questions.
- "I enjoy X", "X is great" — a preference, not a keep-directive.
- "Add X to my library" — an addition request, not protection.

Output NO_ACTION when the user POSTPONES the decision — parking is not
keeping: "let it simmer", "we'll talk about this later / in another chat",
"lass uns das später klären", "park it for now". The proposal simply stays
pending; do NOT protect.

Output NO_ACTION when the user is AGREEING to delete (NOT a keep-directive,
the OPPOSITE of one):
- "delete it", "remove it", "i'll delete this", "i will delete this",
  "go ahead delete", "away with this", "weg damit", "lösche", "get rid of
  it", "trash it", "kill it" — these are DELETE-directives, NOT keep.
- The user accepting the curator's pitch ("ok delete", "fine delete it",
  "agreed", "yeah good riddance") — agreement to DELETE, not protect.
- Sarcastic or terse refusal of the title ("no, away with it already",
  "yeah no, that's gone") — the user wants it GONE.

IMPORTANT: the curator/assistant still arguing for deletion does NOT by
itself make it NO_ACTION. If the USER has decisively said keep, it is
PROTECT_MEDIA — it just gets logged as an override (see STEP 2).

STEP 2 — RESOLUTION: consensus vs override  (only when PROTECT_MEDIA)
Judge from the RECENT CONVERSATION how the keep was reached:
- RESOLUTION: consensus — the curator and the user ENDED UP AGREEING. The
  curator's latest substantive stance conceded the title has real merit, OR
  the user accepted the curator's framing and they landed together.
- RESOLUTION: override — the curator NEVER conceded merit. Its latest
  substantive stance was still dismissive / delete-leaning, but the user is
  keeping it anyway for their own reason. The user overruled the curator.

CURATOR_STANCE — the curator's FINAL take in 3-10 words, quoting its actual
sentiment. On override: the objection it never dropped ("disposable
franchise noise", "shallow nostalgia bait"). On consensus: where it landed
("agreed — genuinely strong", "fair point, it earns its place").

OVERRIDE_REASON — only on override; the CATEGORY of the user's reason, not
a free-text quote. Pick the closest:
  Sentimental/Partner  — someone else watches it / shared / emotional tie
  Completionism        — "I need the whole set / franchise / discography"
  Nostalgia            — "I grew up with this"
  Comfort              — rewatch / background-noise comfort viewing
  Practical            — hosting it for someone, off-site / external reason
  Other                — a real reason that fits none of the above
On consensus, write OVERRIDE_REASON: -

WATCHLIST — yes ONLY when the keep came via a declared intention to watch
(the watchlist/watch-it declaration above); every other keep writes -.

OUTPUT FORMAT
- NO_ACTION                → exactly: NO_ACTION
- a protected title        → one line per title, all fields, pipe-separated:
ACTION: PROTECT_MEDIA | TITLE: <title> | REASON: <short why> | RESOLUTION: <consensus|override> | CURATOR_STANCE: <short> | OVERRIDE_REASON: <category or -> | WATCHLIST: <yes or ->

EXAMPLES

User: "Tell me about Track AA"
→ NO_ACTION

User: "Hear me out on X. Doesn't X actually execute my philosophical mandate?"
Assistant: "No, X is lazy writing. Delete it."
→ NO_ACTION  (user is ARGUING / rhetorical — has not settled)

User: "I want to keep Anime AX — don't delete it"
Assistant: "Fine. It earns its place — the arc is genuinely tight."
→ ACTION: PROTECT_MEDIA | TITLE: Anime AX | REASON: explicit keep directive | RESOLUTION: consensus | CURATOR_STANCE: agreed — the arc earns its place | OVERRIDE_REASON: -

User: "OK fine, let's keep it then"  (anchor: Some Show; curator argued it down all thread, then conceded)
Assistant: "You're right — I was underrating the cinematography. It stays."
→ ACTION: PROTECT_MEDIA | TITLE: Some Show | REASON: keep-directive after debate | RESOLUTION: consensus | CURATOR_STANCE: conceded — underrated the craft | OVERRIDE_REASON: -

User: "it stays, a friend loves it"  (anchor: Film B)
Assistant: "It's a contaminant in your library. But it's your shelf."
→ ACTION: PROTECT_MEDIA | TITLE: Film B | REASON: kept for a friend | RESOLUTION: override | CURATOR_STANCE: a contaminant in the library | OVERRIDE_REASON: Sentimental/Partner

User: "behalten, ich brauche die komplette reihe"  (anchor: Show C)
Assistant: "Show C is dated filler. Deleting it would be a mercy."
→ ACTION: PROTECT_MEDIA | TITLE: Show C | REASON: completionist keep | RESOLUTION: override | CURATOR_STANCE: dated filler, deleting it would be a mercy | OVERRIDE_REASON: Completionism

User: "what about Film E"
→ NO_ACTION  (question)

User: "sounds good, i'll put that one on my watchlist"  (anchor: Anime D; curator's scan conceded a taste fit)
Assistant: "That is a declared intention. The deletion proposal is dead."
→ ACTION: PROTECT_MEDIA | TITLE: Anime D | REASON: declared intention to watch | RESOLUTION: consensus | CURATOR_STANCE: conceded — strong taste-fit case | OVERRIDE_REASON: - | WATCHLIST: yes

User: "no, away with it already"
Assistant: "Then delete it."
→ NO_ACTION  (user wants it GONE — explicit delete-intent, NOT protection)

User: "relax, i'm deleting it anyway :D"
Assistant: "Good. 2.4 GB reclaimed."
→ NO_ACTION  (user is confirming the deletion, NOT asking to keep)

User: "fine, delete it then"  (anchor: Some Show, curator pushed delete)
→ NO_ACTION  (user is accepting the deletion pitch, NOT a keep-directive)

Output ONLY the line(s) OR exactly: NO_ACTION

THE EXCHANGE TO CLASSIFY:
User said: {user_message[:400]}
Assistant said: {assistant_response[:300]}

Output:"""


# The scanner prompt carries its whole instruction set inline, so it runs on
# the curator as well as on the summariser bake; this replaces the baked
# persona for the call (the judge does the same).
_PROTECTION_SYSTEM = ("You are a precise intent classifier. Follow the instructions "
                      "in the user message exactly and output only the lines they ask for.")


async def _call_protection_classifier(prompt: str,
                                      left: Optional[asyncio.Event] = None) -> Optional[str]:
    """
    Runs right after a chat reply, so the curator the user is talking to is
    resident. Loading the summariser for this scan can unload it where the
    two do not fit side by side, and the user's next message then pays a
    full curator reload. So: when the curator is resident, the scan runs ON
    it — through background_curator_call, i.e. queued behind any interactive
    turn and aborted (then re-run) the moment the user sends one. Only when
    no curator is resident does it take the summariser, after making room.

    It waits until the user has been quiet for most of CURATOR_IDLE_KEEP_S: Ollama
    keeps one prompt cache per slot, and a scan between two chat turns
    overwrites the chat's, so the next turn would read its whole prompt
    again. ``left`` ends that wait: set once the user has left the talk
    (services/keep_checks), so the keep is there when the list opens.
    """
    from src.services import llm_priority as lp
    host = host_for("chat")
    try:
        resident = await lp.curator_resident(host.url)
    except Exception as e:  # noqa: BLE001 - residency is a routing hint only
        logger.debug("[protection] residency probe failed: %s", e)
        resident = False
    if resident:
        from src.services.llm_utils import curator_payload

        async def _post() -> dict:
            async with ollama_client(timeout=90) as client:
                r = await client.post(
                    f"{host.url}/api/chat",
                    json=curator_payload(
                        [{"role": "system", "content": _PROTECTION_SYSTEM},
                         {"role": "user", "content": prompt}],
                        temperature=0.1, num_predict=700, host=host))
            r.raise_for_status()
            return r.json()
        try:
            from src.services.llm_utils import CURATOR_IDLE_KEEP_S
            # a minute short of the keep window: still on the warm curator,
            # before background summarising takes its place
            data = await lp.background_curator_call("protection check", _post,
                                                    quiet_s=max(CURATOR_IDLE_KEEP_S - 60, 30),
                                                    skip=left, role="chat")
            return strip_think_tags((data.get("message") or {}).get("content", "").strip())
        except Exception as e:
            logger.error("💥 [PROTECTION CHECK ERROR] (curator): %s: %s",
                         type(e).__name__, e or "(no message)")
            return None

    try:
        await lp.wait_quiet(skip=left)
        await lp.make_room_for_summarizer(quiet_s=0)
    except Exception as e:
        logger.warning("[protection] curator priority wait failed: %s", e)

    try:
        # The summariser runs where
        # enrichment does (on a split install the remote node, next to its queue).
        async with ollama_client(timeout=90) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    **ollama_options(temperature=0.1, num_predict=700),
                },
            )
        if r.status_code != 200:
             return None

        return strip_think_tags(r.json().get("message", {}).get("content", "").strip())
    except Exception as e:
        logger.error(
            "💥 [PROTECTION CHECK ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
    return None


# Positive pre-gate for the protection scanner. The scanner exists to catch a
# DECISIVE keep directive in the user's own words; without a keep cue (or a
# bare yes answering a question about the anchored title) there is nothing
# for it to find, and "thanks!" / "lol fair" / "I liked season one" each cost
# a 700-token LLM call — and, where the models share a card, the curator's
# residency.
_KEEP_CUES = re.compile(
    r"\b(?:keep(?:ing|s)?|kept|stays?|staying|protect\w*|retain\w*|hold(?:ing)? on to"
    r"|hang(?:ing)? on to|not (?:getting rid|deleting|removing|letting (?:it|this) go)"
    r"|don'?t (?:delete|remove|touch|cut)|do not (?:delete|remove|touch|cut)"
    r"|leave (?:it|this|them)|override|my call|veto|save (?:it|this)|spare (?:it|this)"
    r"|never (?:delete|remove)|hands off|not done with|still (?:watching|want)"
    r"|behalt\w*|bleib\w*|schütz\w*|nicht lösch\w*|lass(?:en)? (?:wir )?(?:es|ihn|sie|das)"
    r"|lösch\w*\s+(?:\S+\s+){0,4}?nicht|auf keinen fall|blo(?:ß|ss) nicht|finger weg"
    r"|nicht (?:weg|entfern\w*|raus)|hände weg)\b", re.I)
_AFFIRM_ONLY = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|sure|agreed|deal|exactly|fine|ok(?:ay)?|ja|jo|jep|genau"
    r"|einverstanden|passt)\b[\s.!]*$", re.I)


# Log-only: the pre-gate below decides
# nothing yet, it only logs the turns it WOULD have skipped. A missed keep
# costs a protection; the spared call is not worth that until the log shows
# the cues catch every real keep. Set True to let it skip.
PROTECTION_PREGATE_ENFORCED = False


def _button_text(user_message: str) -> bool:
    """The message is the Reconsider button's own text (any UI language):
    the app's words, not the user's, so there is no keep in it to find."""
    from src.services.i18n import LANGUAGES, t
    msg = (user_message or "").strip().casefold()
    return bool(msg) and any(msg == t("disc.level2", lang).strip().casefold() for lang in LANGUAGES)


def protection_gate(user_message: str, anchor_title: Optional[str] = None, *,
                    log: bool = True) -> bool:
    """Whether the post-turn protection check runs for this turn."""
    if _button_text(user_message):
        return False
    if protection_worth_checking(user_message, anchor_title):
        return True
    if log:
        logger.info("[protection] pre-gate %s - no keep cue in %r",
                    "skipped the check" if PROTECTION_PREGATE_ENFORCED
                    else "would skip it (log-only)", (user_message or "")[:80])
    return not PROTECTION_PREGATE_ENFORCED


def protection_worth_checking(user_message: str, anchor_title: Optional[str] = None) -> bool:
    """True when the user's OWN words could hold a keep directive: a keep cue
    anywhere, or a bare affirmative inside a thread anchored on a title (the
    "Shall we keep it?" → "yes" case, where the subject is the anchor)."""
    msg = (user_message or "").strip()
    if not msg:
        return False
    if _KEEP_CUES.search(msg):
        return True
    return bool(anchor_title) and bool(_AFFIRM_ONLY.match(msg))


def _check_protection_pre_gate(user_message: str) -> bool:
    """
    Deterministic pre-gate: an information request is never a directive.
    "tell me all you know about it" can fire PROTECT twice in a row — the
    classifier read the ASSISTANT's "we've already aligned on its value"
    from the recent-turns block as a settled keep. No keep-verb in the
    user's own words + question shape -> skip the classifier entirely.
    """
    _msg = (user_message or "").strip().lower()
    _keep_verbs = ("keep", "behalt", "stays", "bleibt", "protect", "schütz",
                   "nicht löschen", "don't delete", "dont delete",
                   "do not delete", "hände weg")
    if not any(v in _msg for v in _keep_verbs):
        _info_starts = ("tell me", "what", "why", "how", "who", "when",
                        "give me", "show me", "explain", "erzähl", "was ",
                        "wie ", "warum", "wer ", "kennst", "zeig")
        if (_msg.endswith("?")
                or any(_msg.startswith(s) for s in _info_starts)
                or any(f" {s}" in _msg[:48] for s in _info_starts)):
            logger.debug("[protection] info-request pre-gate — NO_ACTION for %r",
                         user_message[:60])
            return True
    return False


# Per-turn ceiling on protections one classifier reply may apply. A real
# user names one title, occasionally two or three ("keep X and Y"); a reply
# listing a dozen is a runaway model or injected text.
_MAX_PROTECT_ACTIONS_PER_TURN = 3


def _ground_protection_actions(
    llm_output: str,
    user_message: str,
    anchor_title: Optional[str],
) -> str:
    """Keep only PROTECT_MEDIA lines whose TITLE the USER actually meant.

    The classifier is a small model whose prompt also carries curator
    replies and recent turns — text built from third-party metadata
    (synopses, reviews). Every line it emits protects a title, closes its
    deletion proposals and may add it to the plex.tv watchlist, so a title
    planted in that text must not become an action. A title is grounded
    when it is the discussion's anchor (the "keep it" pronoun case) or
    occurs, as whole words, in the user's OWN message (the free-chat "keep
    Series AW" case) — both compared via normalize_title (case,
    punctuation, trailing "(year)"). Anchor matches are rewritten to the
    anchor's exact spelling so the DB title lookups hit. Capped at
    _MAX_PROTECT_ACTIONS_PER_TURN. Non-action lines pass through."""
    from src.services.library_memory import normalize_title

    anchor_norm = normalize_title(anchor_title) if anchor_title else ""
    msg_norm = f" {normalize_title(user_message)} "
    kept, accepted, seen = [], 0, set()
    for raw in (llm_output or "").split("\n"):
        line = raw.strip()
        if not line.startswith("ACTION: PROTECT_MEDIA"):
            kept.append(raw)
            continue
        parts = _split_action_line(line)
        title = parts[1].replace("TITLE:", "").strip() if len(parts) > 1 else ""
        t_norm = normalize_title(title)
        if not t_norm:
            continue
        if anchor_norm and t_norm == anchor_norm:
            parts[1] = f" TITLE: {anchor_title} "
        elif f" {t_norm} " not in msg_norm:
            logger.warning(
                "[protection] dropping ungrounded PROTECT_MEDIA for %r — not the "
                "anchor (%r) and not in the user's message", title, anchor_title)
            continue
        if t_norm in seen:
            continue
        if accepted >= _MAX_PROTECT_ACTIONS_PER_TURN:
            logger.warning("[protection] per-turn cap (%d) reached — dropping %r",
                           _MAX_PROTECT_ACTIONS_PER_TURN, title)
            continue
        seen.add(t_norm)
        accepted += 1
        kept.append("|".join(parts))
    return "\n".join(kept)


async def detect_and_handle_protection(
    user_id: int,
    user_message: str,
    assistant_response: str,
    anchor_title: Optional[str] = None,
    anchor_category: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> Optional[str]:
    """
    Ask the summarizer model whether the user wants to protect a title from
    deletion — and, when they do, HOW the keep was reached.

    ``anchor_title`` is the title currently being discussed in the
    chat thread (e.g. the deletion-proposal target). When the user says
    "I'm keeping it" / "we are keeping this show" without naming the title,
    the anchor resolves the pronoun.

    Override logging: the detector does not treat "the curator is still
    arguing for deletion" as an automatic NO_ACTION. That would conflate two
    very different situations:
      * the USER is still arguing (rhetorical, reframing, "hear me out") —
        genuinely unsettled, still NO_ACTION;
      * the user has DECISIVELY settled on keep while the curator never
        conceded — that is not an open negotiation, it is an OVERRIDE, and
        recording it is the whole point of this feature.
    So protect-vs-no-action hinges on whether the USER issued a decisive
    keep-directive; the curator's stance only decides whether the keep is
    logged as ``consensus`` or ``override``. ``thread_id`` lets us pull the
    last few turns so the classifier judges that with the real back-and-forth
    in view, not one isolated exchange. ``anchor_category`` is threaded
    through to the resolution-log row (state vs history — see
    ``CuratorResolutionLog``).
    """
    if not protection_gate(user_message, anchor_title, log=False):
        logger.debug("[protection] no keep cue in the user's words — NO_ACTION for %r",
                     (user_message or "")[:60])
        return None
    if _check_protection_pre_gate(user_message):
        return None

    logger.info("🛡️ [PROTECTION CHECK] Scanning for protection intents (anchor=%r)...", anchor_title)

    recent_block = (await run_read(_fetch_recent_thread_turns, user_id, thread_id)
                    if thread_id else "")
    prompt = _build_protection_prompt(user_message, assistant_response, anchor_title, recent_block)

    from src.services import keep_checks
    with keep_checks.waiting(user_id, thread_id,
                             shown=protection_worth_checking(user_message, anchor_title)) as left:
        llm_output = await _call_protection_classifier(prompt, left)
    if not llm_output:
        return None
    llm_output = _ground_protection_actions(llm_output, user_message, anchor_title)

    # User-side delete-intent VETO. Symmetric to the curator-side
    # backstop below. If the user's message contains an explicit
    # delete-intent token AND the classifier still emitted PROTECT_MEDIA,
    # the classification is wrong — the user is agreeing to delete, not
    # asking to keep. Failure shape: user writes "no,
    # away with it already", LLM returns PROTECT_MEDIA + override, deletion
    # proposal gets auto-rejected. With this veto, the bogus PROTECT is
    # dropped before ``handle_protection_intent`` writes any row.
    if "ACTION: PROTECT_MEDIA" in llm_output:
        if _user_delete_intent(user_message):
            logger.info(
                "[protection] user_message has explicit delete-intent — "
                "vetoing PROTECT_MEDIA (anchor=%r). Snippet: %r",
                anchor_title, (user_message or "")[:120],
            )
            return None

    # Curator-side backstop. It does not VETO the protection when the
    # curator's same-turn reply was a hard delete verdict: a decisive user
    # keep-directive against a curator that just held the delete line is
    # exactly an OVERRIDE — vetoing it would drop the headline case this
    # feature exists to capture. So the guard does not block; it just
    # forces the resolution classification to ``override``: a curator
    # that verdicted "delete" THIS turn demonstrably did not concede, so
    # any "consensus" the classifier emitted for this exchange is wrong.
    # See ``_ASSISTANT_DELETE_STANCE_TOKENS`` for the gated token set.
    assistant_held_delete_line = any(
        tok in (assistant_response or "").lower()
        for tok in _ASSISTANT_DELETE_STANCE_TOKENS
    )

    return await handle_protection_intent(
        user_id, llm_output,
        category=anchor_category,
        assistant_held_delete_line=assistant_held_delete_line,
        thread_id=thread_id,
    )


# ── DELETION-COMMENT AND RECOMMENDATION-FEEDBACK ANALYSIS ───────────────────

# JSON schemas sent as Ollama's "format" on the summariser calls below: the
# runner then emits exactly this object.
_SENTIMENT3 = {"type": "string", "enum": ["positive", "negative", "neutral"]}
_ASPECTS = {"type": "array", "items": {"type": "string"}}
_DELETION_COMMENT_SCHEMA = object_schema(
    action={"type": "string", "enum": ["KEEP", "DELETE"]},
    reason={"type": "string"},
    sentiment=_SENTIMENT3,
    aspects=_ASPECTS,
)
_REC_FEEDBACK_SCHEMA = object_schema(
    sentiment=_SENTIMENT3,
    reason={"type": "string"},
    aspects=_ASPECTS,
)


def _build_protection_intent_line(
    user_id: int,
    title: str,
    user_reason: str,
) -> str:
    """Build the full ``ACTION: PROTECT_MEDIA | …`` protocol line for
    ``handle_protection_intent``, including the classification fields
    (``RESOLUTION``, ``CURATOR_STANCE``, ``OVERRIDE_REASON``).

    A bare ``ACTION | TITLE | REASON`` triple makes the caller a
    "synthetic caller" per ``handle_protection_intent``'s contract and
    writes no ``CuratorResolutionLog`` row, which would leave card-button
    keeps with a typed comment out of the year-in-review and stats.

    Polarity is read from the latest assistant message in the proposal's
    chat thread (same heuristic as
    ``_latest_curator_stance_for_proposal``):

      REVERSED  in latest curator message → ``consensus``
      otherwise (CONFIRMED, no chat at all, ambiguous) → ``override``
      with reason ``"Card-button keep with comment"``.

    Curator stance text is the latest curator message capped at 200
    chars (CuratorResolutionLog.curator_stance is Text but we keep the
    line readable for the year-in-review template). Falls back to the
    proposal's original pitch when no chat history exists.
    """
    from src.database.models import DeletionProposal, ConversationMessage

    polarity   = None
    stance_txt = ""
    with get_db_session() as db:
        p = (
            db.query(DeletionProposal)
            .filter(
                DeletionProposal.user_id == user_id,
                DeletionProposal.title == title,
                DeletionProposal.status.in_(["pending", "limbo"]),
            )
            .order_by(DeletionProposal.id.desc())
            .first()
        )
        if p:
            stance_txt = (p.reason or "").strip()
            # Latest assistant message in the proposal's discuss thread.
            msg = (
                db.query(ConversationMessage)
                .filter(
                    ConversationMessage.user_id == user_id,
                    ConversationMessage.thread_id == f"deletion_proposal:{p.id}",
                    ConversationMessage.role == "assistant",
                )
                .order_by(ConversationMessage.id.desc())
                .first()
            )
            if msg and (msg.content or "").strip():
                content = msg.content.strip()
                upper = content.upper()
                if "REVERSED" in upper:
                    polarity = "REVERSED"
                elif "CONFIRMED" in upper or "CONFIRM DELETION" in upper:
                    polarity = "CONFIRMED"
                stance_txt = content[:200]

    if polarity == "REVERSED":
        resolution = "consensus"
        override_reason = "-"
    else:
        resolution = "override"
        override_reason = "Card-button keep with comment"

    # Sanitise: the protocol uses ``|`` as a delimiter, so any pipe in the
    # user-typed reason or curator stance would break parts splitting.
    def _strip_pipes(s: str) -> str:
        return (s or "").replace("|", "/").strip()

    return (
        f"ACTION: PROTECT_MEDIA | TITLE: {title}"
        f" | REASON: {_strip_pipes(user_reason)}"
        f" | RESOLUTION: {resolution}"
        f" | CURATOR_STANCE: {_strip_pipes(stance_txt)[:200] or '-'}"
        f" | OVERRIDE_REASON: {override_reason}"
    )


async def analyze_deletion_comment(user_id: int, title: str, comment: str,
                                   media_category: str = "show") -> Optional[bool]:
    """What the owner's note on a proposal means, learned from: True for keep,
    False for delete, None when it could not be read (the model did not answer,
    or not with a verdict)."""
    from src.services.episodic_memory import (
        resolve_memory_conflicts, update_taste_profile_from_memory, write_memory,
    )
    logger.info(f"🧠 [COMMENT ANALYSIS] Evaluating note for '{title}'...")

    # Short-circuit obvious auto-prefixed comments — no LLM needed when
    # the action is already unambiguous from the prefix alone. Covers all
    # three frontend paths that submit auto-comments:
    #   - ``deleteFromDiscussion()``: exact "Deleted after in-chat discussion"
    #   - ``approveDelete()``: "Deleted: <user reason>"
    #   - ``rejectDelete()``: "Keeping: <user reason>"
    # Skipping the summariser keeps these paths off a cold or busy model.
    # Aspect extraction is given up here: the auto-prefix strings carry no
    # user-typed reason (in-chat case) or a single short sentence with
    # little to extract. The taste-vector, memory and protection-intent
    # calls still fire with the minimal payload.
    comment_norm = (comment or "").strip()
    comment_lower = comment_norm.lower()
    short_circuit_action: Optional[str] = None
    short_circuit_reason: str = ""

    if comment_lower == "deleted after in-chat discussion":
        short_circuit_action = "DELETE"
        short_circuit_reason = "User deleted via in-chat discussion thread"
    elif comment_lower.startswith("deleted:"):
        short_circuit_action = "DELETE"
        short_circuit_reason = comment_norm[len("Deleted:"):].strip() or "User deleted"
    elif comment_lower.startswith("keeping:"):
        short_circuit_action = "KEEP"
        short_circuit_reason = comment_norm[len("Keeping:"):].strip() or "User keeping"

    if short_circuit_action:
        is_kept = short_circuit_action == "KEEP"
        logger.info(
            "🧠 [COMMENT ANALYSIS] Short-circuit: prefix-based action=%s "
            "(no Summarizer call) — reason=%r",
            short_circuit_action, short_circuit_reason[:80],
        )
        verb = "decided to keep" if is_kept else "agreed to delete"
        content = f"The user {verb} '{title}'. Reason: {short_circuit_reason}"
        try:
            # A bulk delete brings one comment per title: one memory, more titles.
            from src.services.comment_memories import join_comment
            mem_id = None if is_kept else await run_write(
                join_comment, user_id, title, short_circuit_reason, media_category)
            mem_id = mem_id or await write_memory(
                user_id=user_id,
                memory_type="explicit_statement" if is_kept else "feedback",
                content=content,
                metadata={"title": title, "source": "deletion_comment"},
                media_category=media_category,
            )
            if mem_id:
                await resolve_memory_conflicts(
                    user_id=user_id,
                    new_memory_id=mem_id,
                    new_content=content,
                    metadata={"title": title},
                )
            await update_taste_profile_from_memory(
                user_id=user_id,
                title=title,
                sentiment="positive" if is_kept else "negative",
                aspects=[],
                reason=short_circuit_reason,
                media_category=media_category,
            )
            if is_kept:
                # Include RESOLUTION + CURATOR_STANCE + OVERRIDE_REASON so
                # handle_protection_intent writes a ``CuratorResolutionLog``
                # row and card-button keeps reach the year-in-review / stats.
                await handle_protection_intent(
                    user_id,
                    await run_read(_build_protection_intent_line,
                                   user_id, title, short_circuit_reason),
                )
        except Exception as e:
            # Exception class + safe str, as in the summariser branch below.
            logger.error(
                "💥 [COMMENT ANALYSIS ERROR] (short-circuit path): %s: %s",
                type(e).__name__, e or "(no message)",
                exc_info=True,
            )
        return is_kept

    prompt = f"""[MODE: DELETION COMMENT ANALYSIS]
The user left a note on a deletion proposal for '{title}'.
Comment: "{comment}"

Task 1: Determine if the user intends to KEEP or DELETE the item. 
*NOTE: If the user mentions hosting it for someone else, or that someone else watches it, that is ALWAYS a "KEEP" action, even if the user personally dislikes the show.*
Task 2: Translate the core reason into ENGLISH.
Task 3: Extract the genres, themes or qualities of the work the user explicitly likes or dislikes in this comment (e.g., ["sitcom", "dark narrative", "nostalgia"]); never the verdict words themselves ("awful", "boring"); [] when the comment names none.

Output ONLY valid JSON:
{{
  "action": "KEEP" | "DELETE", 
  "reason": "Brief reason in English",
  "sentiment": "positive" | "negative" | "neutral",
  "aspects": ["..."]
}}"""

    try:
        async with ollama_client(timeout=20) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    "format": _DELETION_COMMENT_SCHEMA,
                    **ollama_options(temperature=0.1, num_predict=700),
                },
            )

        if r.status_code == 200:
            text = r.json().get("message", {}).get("content", "").strip()
            data = parse_llm_json(text)
            is_kept = data.get("action") == "KEEP"
            reason_en = data.get("reason", "")
            sentiment = data.get("sentiment", "positive" if is_kept else "negative")
            aspects = data.get("aspects", [])
            
            # 1. Store the verdict as an episodic memory
            mem_id = await write_memory(
                user_id=user_id,
                memory_type="explicit_statement" if is_kept else "feedback",
                content=f"The user {'decided to keep' if is_kept else 'agreed to delete'} '{title}'. Reason: {reason_en}",
                metadata={"title": title, "source": "deletion_comment"},
                media_category=media_category,
            )
            
            # 1.5 Resolve conflicts with older memories
            if mem_id:
                await resolve_memory_conflicts(
                    user_id=user_id,
                    new_memory_id=mem_id,
                    new_content=f"The user {'decided to keep' if is_kept else 'agreed to delete'} '{title}'. Reason: {reason_en}",
                    metadata={"title": title}
                )
            
            # 2. Update the taste vector
            await update_taste_profile_from_memory(
                user_id=user_id,
                title=title,
                sentiment=sentiment,
                aspects=aspects,
                reason=reason_en,
                media_category=media_category
            )
            
            if is_kept:
                # Same full protocol line as the short-circuit branch above,
                # so the CuratorResolutionLog row is written.
                await handle_protection_intent(
                    user_id,
                    await run_read(_build_protection_intent_line,
                                   user_id, title, reason_en),
                )

            return is_kept
        logger.warning("[COMMENT ANALYSIS] the model answered HTTP %s, the note is unread",
                       r.status_code)

    except Exception as e:
        # A bare ``{e}`` formats to an empty string for httpx timeouts (the
        # most common cause when the summariser is cold or overloaded),
        # making the log line useless. Include the exception class so the
        # failure mode is identifiable, and ``exc_info=True`` so the
        # traceback shows WHICH step in this long try block actually raised
        # (LLM POST, JSON parse, write_memory, resolve_memory_conflicts,
        # taste vector update, or protection intent — they all sit under
        # this single handler).
        logger.error(
            "💥 [COMMENT ANALYSIS ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
            exc_info=True,
        )

    return None

async def analyze_recommendation_feedback(
    user_id: int, title: str, category: str, user_msgs: list,
) -> None:
    """Turn the user's verdict from a recommendation-followup thread into an
    ELEVATED-WEIGHT taste signal. Mirrors analyze_deletion_comment's
    summarizer branch minus the KEEP/DELETE action — here the only question
    is: did the recommendation land? Neutral/empty sentiment writes nothing
    (better no signal than noise)."""
    from src.services.episodic_memory import (
        _POST_TURN_QUIET_S, resolve_memory_conflicts, update_taste_profile_from_memory,
        write_memory,
    )
    if not user_msgs:
        return
    joined = "\n".join(f"- {m[:400]}" for m in user_msgs[-6:])
    prompt = f"""[MODE: RECOMMENDATION FEEDBACK ANALYSIS]
The curator recommended '{title}' ({category or 'title'}) and the user watched it.
Below are the user's messages from the follow-up conversation.

Task 1: Their overall verdict on THIS title: positive / negative / neutral.
Task 2: The core reason, in ENGLISH, one sentence.
Task 3: Aspects they explicitly liked or disliked (genres, themes, qualities).

Output ONLY valid JSON:
{{"sentiment": "positive" | "negative" | "neutral", "reason": "...", "aspects": ["..."]}}

USER MESSAGES:
{joined}"""
    try:
        # Background summariser call: wait out the user and clear the idle curator
        # first (the extraction that schedules this may have skipped its own
        # LLM call — and with it, this same make-room step).
        from src.services.llm_priority import make_room_for_summarizer
        await make_room_for_summarizer(_POST_TURN_QUIET_S)
    except Exception as e:  # noqa: BLE001 - courtesy yield; the analysis still runs
        logger.warning("[rec-feedback] curator yield failed: %s", e)
    try:
        async with ollama_client(timeout=30) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    "format": _REC_FEEDBACK_SCHEMA,
                    **ollama_options(temperature=0.1, num_predict=400),
                },
            )
        if r.status_code != 200:
            return
        data = parse_llm_json(r.json().get("message", {}).get("content", "") or "")
        sentiment = (data.get("sentiment") or "").lower()
        if sentiment not in ("positive", "negative"):
            logger.info("[rec-feedback] %r: neutral/unclear verdict — no signal stored.",
                        title)
            return
        reason = data.get("reason") or ""
        aspects = data.get("aspects") or []
        content = (f"The user {'liked' if sentiment == 'positive' else 'disliked'} "
                   f"the recommended title '{title}'. Reason: {reason}")
        mem_id = await write_memory(
            user_id=user_id,
            memory_type="feedback",
            content=content,
            metadata={"title": title, "source": "curatarr_recommendation"},
            media_category=category,
        )
        if mem_id:
            await resolve_memory_conflicts(
                user_id=user_id, new_memory_id=mem_id,
                new_content=content, metadata={"title": title},
            )
            logger.info("🧠 [REC FEEDBACK] %s: %s — %s", title, sentiment, reason[:80])
        # Asymmetric elevation: NEGATIVE verdicts on our own recommendations stay ×2 —
        # they are self-correcting. Positive ones clamp to ×1: the system
        # caused the exposure itself, and amplifying its own hits is the
        # textbook degenerate-feedback-loop pattern (Chaney 2018).
        await update_taste_profile_from_memory(
            user_id=user_id, title=title, sentiment=sentiment,
            aspects=aspects, reason=reason,
            media_category=category or "show",
            weight=2.0 if sentiment == "negative" else 1.0,
            source="curatarr_recommendation",
        )
    except Exception as e:
        logger.error("💥 [REC FEEDBACK ERROR]: %s: %s", type(e).__name__,
                     e or "(no message)")
