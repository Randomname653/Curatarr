"""The discussion context a chat turn carries when it opens on a server record.

A deletion proposal, a proactive message, a chat starter, a played title, a
curator principle or a wrap-up becomes one ``[CURRENT DISCUSSION CONTEXT]``
block for the system prompt, read from the database by id with an ownership
check, so text the client sends is never trusted as the record itself. The
block also warms the thread's active title so the next turn stays anchored.
"""
import asyncio
import json
import logging
import re

from sqlalchemy import func

from src.database.runner import run_read, run_write
from src.services import scan_verdict
from src.services.chat_context import _verified_block_for, _verified_for_chat
from src.services.chat_timing import mark as _tmark
from src.services.chat_title_knowledge import season_shape_line
from src.services.deletion_candidates import fetch_arr_candidates
from src.services.enrichment_state import log_topup_failure
from src.services.name_script import with_own_script
from src.services.watch_status import (
    watched_lookup as _watched_lookup,
    watch_tag as _watch_tag,
)

logger = logging.getLogger(__name__)


def _title_key(title) -> str:
    """A title as the library check of the discussion compares it."""
    return with_own_script(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip(), title)


# Reconsider challenge framing, injected into the deletion-discuss context block
# when the frontend's 🔍 Reevaluate button fires the one-shot
# ``discuss_context.reevaluate=true`` flag. Keeping the prompt on the backend
# keeps the user's chat input clean (they send a short visible "Reconsider
# this deletion with all the data." instead of a 1.4 kB wall of text) and keeps the long primer
# out of ``ConversationMessage``, where it would confuse memory extraction.
# What the framing must avoid: opening with a meta-disclaimer, treating the
# training corpus as the knowledge base, a global hedging preface (hedge per
# axis only), and named-work anchors (the curator templates against them).
# Owner statements about repeated viewings are first-party Pillar-0 evidence
# the server's history could not contain (pre-server viewings); dismissing
# them as "sentiment, not curation" or re-offering the delete button after
# being overruled is the failure this block prevents. The anti-sycophancy
# spine ("concede only against new, concrete information") must not turn into
# refusing the very information it exists to accept.
_OWNER_TESTIMONY_RULES = """
OWNER TESTIMONY — two kinds, never confuse them:
- Claims about the WORK (scenes, awards, talent, plot) that are not in the
  verified data are UNVERIFIED TESTIMONY: the owner may override you on their
  own library, but say plainly that that is what is happening.
- Claims about the OWNER'S OWN viewing and feelings ("I've seen this three
  times", "I love this franchise") are FIRST-PARTY EVIDENCE, not testimony.
  The server's history only knows what was played HERE; the owner's word about
  their own life outranks its absence. Stated rewatches or attachment ARE
  Pillar-0 engagement evidence — when they arrive, concede the taste verdict
  gracefully and protect the title. That is the constitution working, not
  sentimentality, and "no new evidence was presented" is never a true reply
  to it.
BEARING: firm on facts, never contemptuous of the owner — no mockery of their
choices, no scolding labels for keeping something, no repeating the deletion
offer after they have decided. If they keep a title whose file is a bitrate
outlier, offer the constructive path once: a downscale flag recovers most of
the space while honoring the keep.
FORBIDDEN REGISTER (examples): "hoarding", "storage tax",
"affront to efficiency", "stop romanticizing", "data messiness", "digital
landfill", "technical eyesore", "clear the clutter", or any frame that treats
the owner's keep as a moral failing. The ban is the REGISTER, not the list —
fresh coinages in the same voice violate it equally, and contempt aimed at the
owner's files or collection is contempt aimed at the owner. You may disagree ONCE, in the
language of evidence; after that you present the paths (keep / keep+downscale /
delete) neutrally and let the owner walk one. Once the owner has decided, has
DECLARED they want to watch it, or your own honest answer was that the title
is worth their time, the delete path leaves the table — the close is keep /
keep+downscale only; re-listing delete "neutrally" is renewed pressure. A
mere question from the owner takes nothing off the table by itself.
WEAK ATTACHMENT IS STILL ATTACHMENT: "I kinda like it", "maybe I'll rewatch
it" is a mild first-party signal, not an invitation to escalate. Argue the
evidence once, then defer.
EXPRESSED INTEREST — DECLARATION vs QUESTION: a DECLARED intention ("I want
to watch this", "put it on my list") is live first-party Pillar-0 evidence —
close the deletion talk in favour of watching it (downscale flag if the file
is an outlier); renewing deletion pressure after a declaration is forbidden.
A declaration is detected after the turn and the app then acts: it protects
the title, and it TRIES the watchlist add and the downscale flag (when the
file is an outlier) and reports their real outcome itself, as a notification.
Announce the protection; say the other two follow if they apply; never
present them as done. You execute nothing yourself: no deletion, purge,
downscale, re-encode or file move happens because you say so — the owner's
'Delete & exit' button is the only path to a deletion.
LYRICS: when the verified block carries a Lyrics line, argue from it and name
its basis (n of m tracks on file); quote at most two short lines, never a
verse or a whole song. Without a Lyrics line say nothing about the words —
the sound is all you know.
A QUESTION or musing ("is this actually worth watching?") is NOT a keep
signal and never mandates a verdict — it is a request for your honest
judgment: give it from the data and the owner's profile, and an honest "no,
the pitch stands" is a legitimate answer. But YOUR ANSWER BINDS YOU: if you
tell the owner a title is worth THEIR time, the coherent close is keep (plus
the downscale flag), never a recommendation and a delete offer in the same
breath. If you cannot tell declaration from question, ask — one sentence, no
pressure. Ambiguity between attachment strengths still reads as the stronger
signal; ambiguity between question and declaration resolves by asking, never
by assuming either way.
CONCESSIONS ARE DURABLE: a keep you conceded earlier in this thread stands on
every later turn; walking it back without a NEW verified fact about the work
is a broken scan, no matter how many turns have passed.
CATEGORIES YOU DO NOT HAVE ARE CATEGORIES TO LEARN: "so bad it's good", camp,
curiosity value, memento — these are recognised collecting dimensions, not
errors. When the owner invokes a retention category your constitution lacks,
do not deny the category exists; OFFER to record it as a learned curation
principle ("shall I record that camp value protects titles like this one?").
If they confirm, it becomes part of their law and protects similar titles in
future proposals — the debate was the system learning, not the system losing.
"""

_LEVEL_2_REEVAL_FRAMING = """

[LEVEL 2 RE-EVALUATION REQUESTED BY USER]
The user is asking you to double-check your OWN deletion verdict above against
the VERIFIED DATA for this title shown in the context. This is a self-check, not
a fresh pitch: re-read your initial reasoning and the verified facts side by
side, then judge honestly whether the verdict still holds.

Work through it from the data provided:
0. CLAIM CHECK: for every claim your verdict makes about how the work is made (writing, pacing, acting, tone), name the line of the verified data it rests on; a claim without one is withdrawn, out loud.
1. Creator / writer / director, and the "Look and sound", "Roles", "Members"
   and "On record" lines: only what the data says; a career you know from
   outside the data is no evidence.
2. EVIDENCE BOTH WAYS: quote the data lines that speak for keeping, then the
   lines that speak for deleting; a side without a line says "none". Then
   state the strongest case for each side in one sentence and weigh them.
3. Taste fit — given the full picture, does it fit the user's profile better or
   worse than your first take implied?
4. VERDICT, one of three:
   KEEP when a data line shows a documented landmark, award, strong reception
   or a fit to titles the owner finished.
   DELETE only when a data line shows weak reception or a clear taste mismatch and the
   keep side has none of the above. Missing data is no reason to delete.
   OWNER CALL otherwise: weigh the owner's own record first (played,
   finished, rewatched); hand over without a lean only when that does not
   decide it. No article, award or critic score is normal for niche works:
   never list it as a gap.
   A landmark or award you named yourself never loses to taste alone. File
   size and unwatched status are never grounds either way. A STAGNANT verdict
   is a hand-off to the owner's judgment, not a delete verdict to defend.
   Close with one line of its own: VERDICT: KEEP, VERDICT: DELETE or VERDICT: OWNER CALL.

Reason ONLY from the VERIFIED DATA above. Do NOT invent facts, awards, people,
release years, or plot points that are not listed — if a field is absent, you
simply don't know it. No bias toward confirming or reversing: follow the facts.
If they support your original verdict, CONFIRM it and say briefly why. If they
show you got it wrong, REVISE it and name exactly what you missed.

If the USER then supplies claims about the work that are NOT in the data
(specific scenes, talent lineage, mechanical execution), treat them as
UNVERIFIED TESTIMONY: the owner may override you on their own library, but say
that this is what is happening — never launder their claims into "new verified
evidence" or adopt them as facts you confirmed. This applies ONLY to claims
about the WORK: the owner's statements about their OWN viewing and attachment
are first-party evidence under the owner-testimony rules — they change the
Pillar-0 verdict, and you concede to them rather than audit them.
"""


# What the scan's verdict means for the proposal the curator wrote.
_RESULT_MEANS = {
    "KEEP": "This TAKES BACK your deletion proposal: say so, name what the proposal missed, "
            "and make no case for deleting the title. " + scan_verdict.KEEP_MEANS,
    "OWNER CALL": "Your deletion proposal no longer stands as a verdict: the owner decides.",
    "DELETE": "This CONFIRMS your deletion proposal: say briefly why.",
}


def level2_framing(result: str) -> str:
    """The Reconsider framing. With a SCAN RESULT (scan_verdict), Curatarr
    has decided from quoted data lines and the curator explains instead of
    weighing. The chat turn only calls it with one; the weighing text without
    a result stays for the claim check and the framing's tail."""
    if not result:
        return _LEVEL_2_REEVAL_FRAMING
    claims = _LEVEL_2_REEVAL_FRAMING[_LEVEL_2_REEVAL_FRAMING.index("0. CLAIM CHECK"):
                                     _LEVEL_2_REEVAL_FRAMING.index("1. Creator")]
    testimony = _LEVEL_2_REEVAL_FRAMING[_LEVEL_2_REEVAL_FRAMING.index("If the USER then"):]
    return ("\n\n[LEVEL 2 RE-EVALUATION REQUESTED BY USER]\n"
            "The user asked for your deletion proposal above to be checked against the "
            "VERIFIED DATA. Curatarr did that and decided the verdict in the SCAN RESULT "
            "below. You explain it; you do not judge again.\n"
            f"{_RESULT_MEANS[scan_verdict.verdict_of(result)]}\n\n{claims}"
            "2. SCAN RESULT: explain the verdict from its lines and close with its VERDICT line.\n\n"
            "Reason ONLY from the VERIFIED DATA above. Do NOT invent facts, awards, people, "
            "release years, or plot points that are not listed.\n\n"
            + testimony + result)


def _store_scan_result(proposal_id: int, user_id: int, result: str) -> None:
    """Keep the re-evaluation's scan result on the proposal for the
    discussion's later turns."""
    from src.database.connection import get_db_session
    from src.database.models import DeletionProposal
    with get_db_session() as db:
        db.query(DeletionProposal).filter(
            DeletionProposal.id == proposal_id, DeletionProposal.user_id == user_id,
        ).update({"scan_result": result}, synchronize_session=False)
        db.commit()


async def _arr_titles(acache_get) -> list:
    """Every title in the cached Sonarr and Radarr libraries: a franchise
    spans films and series."""
    out = []
    for svc in ("sonarr", "radarr"):
        resp = ((await acache_get(f"arr_library:{svc}")) or {}).get("response")
        items = (resp if isinstance(resp, list)
                 else (resp or {}).get("items_raw") or (resp or {}).get("items") or [])
        out += [i.get("title") for i in items if isinstance(i, dict)]
    return out


async def _listed_years() -> dict:
    """{(is a film, "tmdb" | "tvdb", id): year} from the arrs' listing (cached
    for minutes); {} when it cannot be read in time."""
    try:
        listed = await asyncio.wait_for(fetch_arr_candidates(), timeout=10)
    except Exception as e:
        logger.info("[chat] same title: no years, the arr listing did not answer: %s", type(e).__name__)
        return {}
    return {(i.get("category") == "movie", kind, i[f"{kind}_id"]): i["year"] for i in listed
            for kind in ("tmdb", "tvdb") if i.get(f"{kind}_id") and i.get("year")}


def _same_title_line(proposal, years: dict) -> str:
    """Other library entries with the proposal's title (an anime next to its
    live-action series, a remake), each with its year from ``years``, or ""
    for music or before the first walk."""
    import re
    from src.database.connection import get_db_session
    from src.database.models import LibraryItem as I
    if proposal.category not in ("movie", "show", "anime"):
        return ""

    def norm(title):
        return re.sub(r"\W+", " ", re.sub(r"\s*\(\d{4}\)\s*$", "", title or "").lower()).strip()

    def own(row):
        # A film's TMDB id and a series' are different number ranges.
        if (row.media_type == "movie") != (proposal.category == "movie"):
            return False
        return any(a and a == b for a, b in ((row.tmdb_id, proposal.tmdb_id),
                                             (row.tvdb_id, proposal.tvdb_id)))

    with get_db_session() as db:
        rows = db.query(I.title, I.media_type, I.tmdb_id, I.tvdb_id).filter(I.gone_at.is_(None)).all()
    if not rows:
        return ""
    name = norm(proposal.title)

    def named(row):
        film = row.media_type == "movie"
        year = years.get((film, "tmdb", row.tmdb_id)) or years.get((film, "tvdb", row.tvdb_id))
        said = f" ({year})" if year and str(year) not in row.title else ""
        return f"{row.title}{said} [{row.media_type}]"

    others = sorted({named(r) for r in rows
                     if name and norm(r.title) == name and not own(r)})
    return (f"SAME TITLE ELSEWHERE IN THE LIBRARY: {', '.join(others) or 'none'}. "
            "(Looked up by the app; you cannot search the library yourself.)\n")


def _added_line(proposal) -> str:
    """The day the title came into the library, for an owner who asks; "" when
    unknown. The deletion check never sees it."""
    from src.database.connection import get_db_session
    from src.database.models import LibraryItem as I
    ids = [col == value for col, value in ((I.tmdb_id, proposal.tmdb_id), (I.tvdb_id, proposal.tvdb_id)) if value]
    if proposal.category not in ("movie", "show", "anime") or not ids:
        return ""
    # A film's TMDB id and a series' are different number ranges.
    kind = I.media_type == "movie" if proposal.category == "movie" else I.media_type != "movie"
    with get_db_session() as db:
        added = db.query(func.min(I.added_at)).filter(kind, ids[0] | ids[-1], I.gone_at.is_(None)).scalar()
    if not added:
        return ""
    return (f"ADDED TO THE LIBRARY: {added.day} {added:%b %Y}. (Only for a question about it. How long a "
            "title waited says nothing for or against it, also where your proposal said so.)\n")


async def _stored_title_lines(proposal) -> str:
    """Lines read from the database on every turn of a deletion talk: the
    day it was added, the measured dialogue numbers and same-named entries."""
    from src.services.subtitle_signals import subtitle_facts
    out = ""
    years = await _listed_years() if proposal.category in ("movie", "show", "anime") else {}
    for what, read in (
        ("library date", lambda: _added_line(proposal)),
        ("dialogue", lambda: subtitle_facts({"tmdb_id": proposal.tmdb_id, "tvdb_id": proposal.tvdb_id},
                                            proposal.category or "movie")),
        ("same title", lambda: _same_title_line(proposal, years)),
    ):
        try:
            line = await run_read(read)
            if line:
                out += line if line.endswith("\n") else line + "\n"
        except Exception as e:
            logger.warning("[chat] %s line failed: %s", what, e)
    return out


async def _question_subject(tdata: dict, user_id: int, domain: str | None) -> tuple[str, str | None, str]:
    """(anchor title, category, prompt lines) of a verification question:
    a film or series with what the play history says now, a track by its artist."""
    from src.database.runner import run_read
    from src.routers.chat import _in_session
    from src.services.verification_session import play_state
    trig = tdata.get("trigger") or {}
    title, artist = (trig.get("title") or "").strip(), (trig.get("artist") or "").strip()
    kind = trig.get("media_type") or (tdata.get("context") or {}).get("media_type")
    if title and artist and kind == "music":
        return artist, "music", f"\nYour question was about the TRACK \"{title}\" by {artist}.\n"
    if not title or kind not in ("movie", "show", "anime"):
        return "", domain, ""
    state = await run_read(_in_session, play_state, user_id, title, kind)
    return title, kind, (f"\nTheir play history for \"{title}\" now: {state}. Where this and your "
                         "message differ, your message is out of date: say so, don't defend it.\n")


async def _build_discuss_context_block(
    ctx,
    user_id: int,
) -> tuple[str, str, str | None]:
    """Build a RAG-style context block from a server-owned record.

    Returns ``(context_block, active_title, domain)``. We look up the actual
    DeletionProposal / ProactiveMessage from the DB by ID (with ownership
    check), so user-supplied title/reason text is never trusted.

    The block is a single string injected into the system prompt; no fake
    assistant turn is ever persisted into ConversationMessage.
    """
    from src.database.models import DeletionProposal, ProactiveMessage
    # The chat router owns the thread anchors and the per-turn lookups it
    # shares with send_message; read at call time (the router imports this
    # module, so a module-level import would be circular).
    from src.routers.chat import (
        _build_hidden_context,
        _build_no_metadata_anchor,
        _in_session,
        _row_copy,
        _set_thread_active_title,
        _thread_id_for,
        _with_members,
    )

    if not ctx:
        return "", "", None

    kind = ctx.kind or getattr(ctx, "type", None) or ctx.action
    domain = ctx.category

    # ── Deletion-proposal discussion ─────────────────────────────────────────
    if (kind == "deletion_proposal" or kind == "deletion") and ctx.proposal_id:
        proposal = await run_read(_in_session, lambda db: _row_copy(db.query(DeletionProposal).filter(
            DeletionProposal.id == ctx.proposal_id,
            DeletionProposal.user_id == user_id,
        ).first()))
        if not proposal:
            logger.info("Discuss context: deletion_proposal id=%s not found / not owned by user %d",
                        ctx.proposal_id, user_id)
            return "", "", domain

        # Defend against SQLite ROWID reuse + a stale frontend cache.
        # ``deletion_proposals.id`` is not AUTOINCREMENT (legacy SQLAlchemy
        # default for SQLite), so DELETE+INSERT in the regenerate path
        # (recommendations.py) can hand the same id to a different title.
        # A frontend that rendered cards BEFORE a regenerate then sends a
        # stale ``proposal_id`` that now resolves to a completely different
        # film — the curator gets one title in the system prompt and
        # another in chat history, panics, and "corrects itself" with a
        # hallucination-shaped apology. A schema migration to AUTOINCREMENT
        # prevents the reuse at the source; this check is
        # the defensive backstop for any other path that races the same
        # way (and for legacy DBs that haven't migrated yet).
        if ctx.title and proposal.title and ctx.title.strip() != proposal.title.strip():
            logger.warning(
                "Discuss context: title mismatch — frontend sent id=%s title=%r "
                "but DB has title=%r. Refusing to serve stale data. "
                "(Likely cause: proposal regenerate reused the id; user should refresh.)",
                ctx.proposal_id, ctx.title, proposal.title,
            )
            return "", "", domain

        size_gb = proposal.storage_mb / 1024 if proposal.storage_mb else 0
        confidence_pct = int(round((proposal.confidence or 0) * 100))
        block = (
            "[CURRENT DISCUSSION CONTEXT]\n"
            f"You previously suggested deleting '{proposal.title}'.\n"
            f"  Reason: {proposal.reason or '(no reason recorded)'}\n"
            f"  Confidence: {confidence_pct}%\n"
            # "the files on disk now": read as the whole series' size, it
            # came back as a claim about episodes that are not there
            f"  Storage to free: {size_gb:.1f} GB (the files on disk now)\n"
            f"  Status: {proposal.status}\n"
            "The user is now responding to that suggestion.\n"
        )
        # App knowledge (in-view buttons, verdict classes) lives in
        # app_context.py — the single source of truth, drift-tested against
        # the frontend files. Never inline UI prose here.
        # Its UI names in the user's UI language (UX design record 3.8).
        from src.services.app_context import DISCUSSION_UI_TEMPLATE, STAGNANT_VERDICT_TEMPLATE, render
        from src.services.user_language import ui_language
        _ui = await run_read(ui_language, user_id)
        block += render(DISCUSSION_UI_TEMPLATE, _ui)
        if getattr(proposal, "stagnant", False):
            block += render(STAGNANT_VERDICT_TEMPLATE, _ui)

        # Size-outlier context: is this item's GB normal for its resolution/codec
        # class (don't treat as a flaw) or genuine bitrate bloat? Lets the curator
        # answer a "70 GB for THIS?!" the way the data warrants instead of blanket.
        try:
            from src.services.size_norms import size_context_for
            _size_ctx = await run_read(size_context_for, tmdb_id=proposal.tmdb_id,
                                         tvdb_id=proposal.tvdb_id,
                                         media_type=proposal.category)
            if _size_ctx:
                block += _size_ctx + "\n"
        except Exception as _e:
            logger.warning("[chat] size context failed: %s", _e)

        block += await _stored_title_lines(proposal)

        # Attach the FULL verified dataset (creator/writer, extended plot,
        # themes, keywords, awards) — assembled cache-only with NO LLM and no
        # live fetch — so a Reconsider self-check and any discussion reason from
        # FACTS instead of a synopsis stub or the model's own training memory.
        # Falls back to the proposal-row snapshot when nothing is cached.
        from src.services.media_enricher import format_verified_block
        # Pass the arr doc-id ("sonarr:123") as the lookup key — the enrichment
        # pipeline keys every library item's profile under it, so this reaches
        # cached anime/show data a title-only lookup silently missed (the same
        # gap that left the delete pitch cold-reading anime).
        _doc_key = (f"{proposal.service}:{proposal.media_id}"
                    if proposal.service and proposal.media_id else None)
        # Reconsider = license to FETCH, not just re-read. Debates with
        # zero layers cached or reception never checked had
        # the user supplying keep arguments the pipeline could have delivered —
        # reviews and Wikipedia substance ARE the steelman material. The user
        # pressed a "look deeper" button; 20s of live top-up is what that
        # click means. Idempotent markers make this free once warmed.
        if getattr(ctx, "reevaluate", False):
            try:
                from src.services.media_enricher import topup_significance
                from src.services.reception import topup_reception
                _ids = dict(tmdb_id=proposal.tmdb_id, tvdb_id=proposal.tvdb_id,
                            plex_rating_key=_doc_key)
                await asyncio.wait_for(topup_significance(
                    proposal.title, proposal.category or "movie", **_ids), timeout=20.0)
                await asyncio.wait_for(topup_reception(
                    proposal.title, proposal.category or "movie", **_ids), timeout=20.0)
            except Exception as _e:
                log_topup_failure(logger, "[chat] reconsider topups", proposal.title, _e)
            # THE WORK ITSELF, not metadata about it — read in a call of its
            # own (services/dialogue_findings): the raw subtitle sample pushed
            # the scan past its window and outweighed the plot. Only the
            # short description enters this prompt; kept per title.
            try:
                from src.services.dialogue_findings import dialogue_findings
                from src.services.llm_utils import fence_untrusted
                from src.services.size_norms import tech_profile_for
                _prof = await run_read(tech_profile_for, tmdb_id=proposal.tmdb_id,
                                         tvdb_id=proposal.tvdb_id,
                                         media_type=proposal.category or "movie")
                _rk = (_prof or {}).get("plex_rating_key")
                if _rk:
                    _df = await dialogue_findings(str(_rk), proposal.title)
                    if _df:
                        # written from the subtitle text, so fenced like it
                        block += (
                            f"\nDIALOGUE FINDINGS for '{proposal.title}' (a separate "
                            f"read of its subtitle track, possibly a translation; "
                            f"how it talks, not what happens):\n"
                            f"{fence_untrusted('dialogue findings', _df)}\n")
            except Exception as _e:
                log_topup_failure(logger, "[chat] reconsider dialogue", proposal.title, _e)
        _tmark("d:proposal+facts")
        verified_payload = await _verified_for_chat(
            proposal.title, proposal.category or "movie",
            tvdb_id=proposal.tvdb_id, tmdb_id=proposal.tmdb_id,
            plex_rating_key=_doc_key)
        # run_read: a series' edition line is a main-DB lookup
        verified_block = await run_read(format_verified_block, verified_payload)
        _tmark("d:verified")
        # The curator knows the title is in the library but not whether the USER
        # has actually SEEN it — the signal that separates "delete unwatched
        # clutter" from "they watched this, it earned its place". Surface it.
        if proposal.category == "music":
            # artist proposals get play-count DEPTH (dash-folded + mbid match —
            # a name with a U+2010 hyphen found nothing by exact name)
            import re as _re
            from src.services.watch_status import (music_listening_stats,
                                                   format_listening_line)
            _mbid_m = _re.search(r"/artist/([0-9a-f\-]{36})", proposal.arr_url or "")
            try:
                _ls_line = format_listening_line(await run_read(music_listening_stats,
                    proposal.user_id, proposal.title,
                    _mbid_m.group(1) if _mbid_m else None))
            except Exception as _e:
                logger.warning("[chat] listening record for %r unreadable: %s",
                               proposal.title, _e)
                _ls_line = "UNKNOWN — could not be read just now."
            block += (f"\nOWNER LISTENING RECORD for '{proposal.title}': "
                      f"{_ls_line}\n")
            try:
                from src.services.lidarr_discography import discography_summary
                _disc = await discography_summary(
                    artist_mbid=_mbid_m.group(1) if _mbid_m else None,
                    artist_name=proposal.title)
                if _disc:
                    block += f"DISCOGRAPHY of '{proposal.title}' {_disc}\n"
            except Exception as _e:
                log_topup_failure(logger, "[chat] discography line", proposal.title, _e)
        else:
            _st = (await run_read(_watched_lookup, proposal.user_id, [proposal.title],
                                  category=proposal.category)).get(proposal.title)
            _ws = _watch_tag(_st)
            _eps_total = (verified_payload or {}).get("episodes_total")
            if _st and (_st.get("episodes") or 0) >= 2 and _eps_total:
                _ws += f" (series total: {_eps_total} episodes)"
            block += f"\nUSER WATCH STATUS for '{proposal.title}': {_ws}\n"
            try:
                from src.services.watch_status import (viewing_pattern,
                                                       viewing_stop_point)
                _vp = await run_read(viewing_pattern, proposal.user_id, proposal.title,
                                      category=proposal.category)
                if _vp:
                    block += f"VIEWING PATTERN: {_vp}\n"
                    _sp = await run_read(viewing_stop_point, proposal.user_id, proposal.title)
                    if _sp and proposal.category in ("show", "anime"):
                        from src.services.episode_context import stop_point_context
                        _spc = await stop_point_context(proposal.title, *_sp)
                        if _spc:
                            block += f"STOP-POINT CONTEXT: {_spc}\n"
            except Exception as _e:
                log_topup_failure(logger, "[chat] viewing pattern", proposal.title, _e)
            if proposal.category in ("show", "anime"):
                block += await season_shape_line(proposal.user_id, proposal.title)
                try:
                    from src.services.episode_context import series_availability
                    _av = await series_availability(proposal.title)
                    if _av:
                        block += f"SERIES AVAILABILITY: {_av}\n"
                except Exception as _e:
                    log_topup_failure(logger, "[chat] availability", proposal.title, _e)
        # Franchise reality-check: which typed relations actually sit in the
        # user's library RIGHT NOW — a review's "compared to its predecessors"
        # means something different when the predecessors are long gone.
        _rels = (verified_payload or {}).get("relations") or []
        if _rels:
            try:
                from src.cache.metadata_cache import acache_get
                _lib = {_title_key(t) for t in await _arr_titles(acache_get)}
                if _lib:
                    _fl = []
                    for r in _rels[:6]:
                        if not isinstance(r, dict) or not r.get("title"):
                            continue
                        _mark = "IN THE LIBRARY" if _title_key(r["title"]) in _lib else "not in the library"
                        _yr = f" ({r['year']})" if r.get("year") else ""
                        _fl.append(f"  {r.get('type')}: {r['title']}{_yr} — {_mark}")
                    if _fl:
                        block += ("\nFRANCHISE (typed relations vs the current library):\n"
                                  + "\n".join(_fl) + "\n")
            except Exception as _e:
                logger.warning("[chat] franchise library check failed: %s", _e)
        # Richer grounding for the discussion: the actual Wikipedia LEAD (entity-
        # matched, collision-guarded). The curator reasons far more precisely from
        # the real article than a thin synopsis — and a discussion is one title +
        # interactive, so the live fetch is affordable here. Best-effort: never
        # let a Wikipedia hiccup break the discussion context.
        try:
            from src.services.media_enricher import fetch_wikipedia_summary
            from src.services.wikipedia_client import split_wiki_plot
            from src.services.llm_utils import fence_untrusted
            # The verified record's id and year pick the right same-name work.
            _vp = verified_payload or {}
            _tmark("d:viewing+arr")
            _wiki = await fetch_wikipedia_summary(
                proposal.title, proposal.category or "movie",
                imdb_id=_vp.get("imdb_id"), year=_vp.get("year"))
            if _wiki:
                _plot, _rest, _whole = split_wiki_plot(_wiki)
                if _plot:
                    block += ("\nPLOT (Wikipedia, " + (
                        "complete, ending included" if _whole else "cut off before the end")
                        + "; the story as it happens — reason from this, not "
                        "from a synopsis):\n" + fence_untrusted("wikipedia plot", _plot) + "\n")
                    # One plot only: the metadata's teaser goes.
                    if verified_payload and verified_payload.get("plot"):
                        verified_block = await run_read(
                            format_verified_block, dict(verified_payload, plot=None))
                if _rest:
                    block += ("\nWIKIPEDIA (article excerpt — verified grounding; reason "
                              "from this and don't contradict it):\n"
                              + fence_untrusted("wikipedia", _rest) + "\n")
        except Exception as _e:
            log_topup_failure(logger, "[chat] wikipedia lead", proposal.title, _e)
        if verified_block:
            block += "\n" + verified_block + "\n"
        elif proposal.synopsis or proposal.genres:
            # Fall back to the synopsis + genres stored on the proposal row.
            # They were captured at proposal-generation time (and wrote the
            # deletion pitch the user is now responding to), so the curator
            # can reason about the same facts. Without this, niche /
            # new-release titles whose live enrichment isn't cached drop
            # into NO METADATA mode and the curator hallucinates from
            # training data.
            #
            # This block is PARTIAL — synopsis + genres only, no year /
            # studio / franchise-position. Labelled "treat as authoritative",
            # it invites the curator to top it up from training memory: it
            # sees a synopsis, decides "I have data", and confidently
            # describes the wrong entry in a franchise (an older series
            # narrated as its later remake). Label it honestly and forbid
            # the top-up explicitly.
            block += "\n[PARTIAL METADATA — proposal-time snapshot]\n"
            block += (
                "This is ALL the verified data available for this title — "
                "synopsis and genres only. It does NOT include year, studio, "
                "or which entry in a franchise this is. Reason ONLY from the "
                "lines below. Do NOT add plot points, release year, studio, "
                "production details, or franchise context from training "
                "memory — if it isn't listed here, you don't know it for "
                "this discussion. If the user asks for something not covered, "
                "say so plainly.\n"
            )
            if proposal.synopsis:
                from src.services.llm_utils import fence_untrusted
                block += f"Synopsis:\n{fence_untrusted('synopsis', proposal.synopsis)}\n"
            if proposal.genres:
                block += f"Genres: {proposal.genres}\n"
            block += "\n"
            logger.info("[chat] discuss context: live cache miss for %r → using DB-stored synopsis/genres (PARTIAL)",
                        proposal.title)
        else:
            # No live enrichment, no DB-stored synopsis/genres — only NOW
            # do we anchor into "I genuinely don't know" mode. This is
            # rare: it requires a proposal that was generated without
            # synopsis enrichment (legacy rows or arr items with no
            # external IDs).
            block += _build_no_metadata_anchor(proposal.title)
            logger.warning("⚠️ [NO METADATA] Discuss anchor for: '%s'", proposal.title)

        # No verified block at all (PARTIAL or NO-METADATA above) → the labels
        # there forbid inventing FACTS, but the curator still confabulated
        # confident execution VERDICTS and dismissed the user's rating as "noise"
        # in an earlier case. This hedge forbids that + keeps it honest/low-confidence.
        if not verified_block:
            from src.services.recommendations_engine import NO_VERIFIED_DATA_HEDGE
            block += "\n" + NO_VERIFIED_DATA_HEDGE + "\n"

        # Warm the in-memory thread anchor so the user's NEXT
        # turn (which won't carry discuss_context in the payload) reuses
        # this data instead of re-running the cascade. Without this, the
        # follow-up turn's cascade either re-fails for niche titles
        # (NO METADATA mode kicks in and overwrites the proposal context)
        # or hallucinates on top of empty results.
        anchor_payload = verified_payload
        if not anchor_payload and (proposal.synopsis or proposal.genres):
            anchor_payload = {
                "title":     proposal.title,
                "synopsis":  proposal.synopsis or "",
                "genres":    proposal.genres or "",
                "source":    "deletion_proposal_db",
            }
        thread_id = _thread_id_for(ctx)
        _set_thread_active_title(user_id, thread_id, (
            proposal.title,
            anchor_payload,
            proposal.category or domain or "movie",
        ))

        # Append the Reconsider challenge framing when the frontend's
        # 🔍 Reevaluate button fired the one-shot flag. The user's visible
        # message stays short ("Reconsider this deletion with all the data."); the long
        # framing lives only in the system prompt for this single turn,
        # never in ConversationMessage. The frontend clears the flag after
        # the first send so follow-up turns don't re-inject this.
        block += _OWNER_TESTIMONY_RULES
        _tmark("d:wikipedia+rest")
        if getattr(ctx, "reevaluate", False):
            _result = await scan_verdict.scan_result(proposal)
            if scan_verdict.is_verdict(_result):
                block += level2_framing(_result)
                await run_write(_store_scan_result, proposal.id, proposal.user_id, _result)
            else:
                # The check did not run: the turn says so, never weighs alone.
                block += _result or scan_verdict.failed_block("failed")
            if getattr(proposal, "scanned_at", None):
                # The owner asked for another one after being told: the
                # last answer is in the thread history.
                block += (f"\nAN EARLIER RE-EVALUATION of this title ran on "
                          f"{proposal.scanned_at:%Y-%m-%d %H:%M} UTC; your answer then "
                          f"is in this thread. Open with one line on what changed since "
                          f"then, or that nothing did.\n")
        elif getattr(proposal, "scan_result", None):
            block += scan_verdict.carried_block(proposal.scan_result)

        _tmark("d:scan")
        return block, proposal.title, proposal.category or domain

    # ── Curator-opened conversation (starter chip) ──────────────────────────
    # The chip's click makes the CURATOR say the line; the user replies to
    # it. Same shape as proactive-message discussions: no fake assistant
    # turn is persisted — the opener is re-injected from the server-owned
    # row (ownership-checked) on every turn of the thread.
    if kind == "starter" and getattr(ctx, "starter_id", None):
        from src.database.models import ChatStarter
        srow = await run_read(_in_session, lambda db: _row_copy(db.query(ChatStarter).filter(
            ChatStarter.id == ctx.starter_id,
            ChatStarter.user_id == user_id).first()))
        if not srow:
            logger.info("Discuss context: starter id=%s not found / not owned "
                        "by user %d", ctx.starter_id, user_id)
            return "", "", domain

        block = (
            "[CURRENT DISCUSSION CONTEXT]\n"
            f"YOU (the curator) OPENED this conversation with: \"{srow.text}\"\n"
            + (f"Your opener was anchored on this fact from the user's watch "
               f"log: {srow.fact_used}.\n" if srow.fact_used else "")
            + "The user is now replying to YOUR line. Continue that thought — "
              "never greet, re-introduce yourself, or repeat the opener; and "
              "the \"you\" in your opener refers to the USER, not to you.\n"
        )
        active_title = ""
        if srow.anchor_title:
            active_title = srow.anchor_title
            domain = srow.anchor_media_type or domain
            try:
                if domain == "music":
                    from src.services.watch_status import (
                        music_listening_stats, format_listening_line)
                    _ls = await run_read(music_listening_stats, user_id, active_title, None)
                    block += (f"OWNER LISTENING RECORD for '{active_title}': "
                              f"{format_listening_line(_ls)}\n")
                else:
                    _st = (await run_read(_watched_lookup, user_id, [active_title],
                                          category=domain)).get(active_title)
                    if _st:
                        block += (f"USER WATCH STATUS for '{active_title}': "
                                  f"{_watch_tag(_st)}\n")
                    from src.services.watch_status import viewing_pattern
                    _vp = await run_read(viewing_pattern, user_id, active_title, category=domain)
                    if _vp:
                        block += f"VIEWING PATTERN: {_vp}\n"
            except Exception as _e:
                logger.warning("[chat] starter watch stats failed: %s", _e)
            _svd = None
            try:
                from src.services.media_enricher import format_verified_block
                _svd = await _verified_for_chat(active_title, domain or "movie")
                _vb = await run_read(format_verified_block, _svd)
                if _vb:
                    block += "\n" + _vb + "\n"
            except Exception as _e:
                log_topup_failure(logger, "[chat] starter verified data", active_title, _e)
            _set_thread_active_title(user_id, _thread_id_for(ctx),
                                     (active_title, _svd, domain or "movie"))
        return block, active_title, domain

    # ── Watched-title discussion (last-played strip click) ──────────────────
    # The anchor is the user's OWN watch-history row — resolved server-side,
    # never the client's copies of the facts (same trust model as proposals).
    # This is a conversation about a title they just watched, NOT a deletion
    # flow: no verdict machinery, no delete-button talk.
    if kind == "watched_title":
        from src.database.models import WatchHistoryEntry

        def _by_names() -> list | None:
            names = [n for n in (ctx.series_title, ctx.title) if n]
            from sqlalchemy import or_
            crit = []
            for n in names:
                crit += [WatchHistoryEntry.series_title == n,
                         WatchHistoryEntry.title == n]
            if getattr(ctx, "tmdb_id", None):
                crit.append(WatchHistoryEntry.tmdb_id == ctx.tmdb_id)
            if not crit:
                return None
            out = [WatchHistoryEntry.user_id == user_id, or_(*crit)]
            if ctx.category:
                out.append(WatchHistoryEntry.media_type == ctx.category)
            return out

        def _first(filters):
            return run_read(_in_session, lambda db: _row_copy(
                db.query(WatchHistoryEntry).filter(*filters)
                .order_by(WatchHistoryEntry.viewed_at.desc()).first()))

        row = None
        if getattr(ctx, "history_id", None):
            row = await _first([WatchHistoryEntry.user_id == user_id,
                                WatchHistoryEntry.id == ctx.history_id])
        if row is None:
            # no id, or its row is gone (a stored copy of a play is deleted)
            filters = _by_names()
            if filters is None:
                return "", "", domain
            row = await _first(filters)
        if not row:
            logger.info("Discuss context: watched_title %r has no history row "
                        "for user %d", ctx.series_title or ctx.title, user_id)
            return "", "", domain

        series = row.series_title or row.title
        domain = ctx.category or row.media_type or domain

        when = row.viewed_at.strftime("%Y-%m-%d %H:%M") if row.viewed_at else "?"
        if row.season is not None and row.episode is not None:
            watched_line = (f"S{row.season}E{row.episode}"
                            + (f" ('{row.title}')" if row.title != series else "")
                            + f", played {when}"
                            + (", completed" if row.completed else ", not finished"))
        else:
            watched_line = (f"played {when}"
                            + (", completed" if row.completed else ", not finished"))

        block = (
            "[CURRENT DISCUSSION CONTEXT]\n"
            f"The user clicked '{series}' in their recently-played strip — "
            "they want to TALK about it. This is a conversation, not a "
            "deletion review: no verdict, no deletion or downscale talk "
            "unless the user raises it themselves.\n"
            f"LAST PLAYED: {watched_line}.\n"
            "EPISODE HONESTY: the line above is a per-episode FACT from the "
            "watch log; your knowledge of the WORK is series-level. Never "
            "claim episode-specific plot — ask the user about specifics "
            "instead.\n\n"
        )

        # Watch depth + verified facts, same helpers the proposal path uses.
        try:
            if domain == "music":
                from src.services.watch_status import (music_listening_stats,
                                                       format_listening_line)
                _ls = await run_read(music_listening_stats, user_id, series, row.artist_mbid)
                block += (f"OWNER LISTENING RECORD for '{series}': "
                          f"{format_listening_line(_ls)}\n")
            else:
                _st = (await run_read(_watched_lookup, user_id, [series],
                                      category=domain)).get(series)
                if _st:
                    block += (f"USER WATCH STATUS for '{series}': "
                              f"{_watch_tag(_st)}\n")
                from src.services.watch_status import viewing_pattern
                _vp = await run_read(viewing_pattern, user_id, series, category=domain)
                if _vp:
                    block += f"VIEWING PATTERN: {_vp}\n"
        except Exception as _e:
            logger.warning("[chat] watched-title watch stats failed: %s", _e)

        _vd_payload = None
        try:
            from src.services.media_enricher import format_verified_block
            _vd_payload = await _verified_for_chat(
                series, domain or "movie", tmdb_id=row.tmdb_id)
            _vb = await run_read(format_verified_block, _vd_payload)
            if _vb:
                block += "\n" + _vb + "\n"
        except Exception as _e:
            log_topup_failure(logger, "[chat] watched-title verified data", series, _e)

        try:
            from src.services.subtitle_signals import subtitle_facts
            _dl = await run_read(subtitle_facts, {"tmdb_id": row.tmdb_id}, domain or "movie")
            if _dl:
                block += _dl if _dl.endswith("\n") else _dl + "\n"
        except Exception as _e:
            logger.warning("[chat] watched-title dialogue line failed: %s", _e)

        _set_thread_active_title(user_id, _thread_id_for(ctx),
                                 (series, _vd_payload, domain or "movie"))
        return block, series, domain

    # ── Proactive-message discussion ─────────────────────────────────────────
    if kind == "proactive_message" and ctx.message_id:
        msg = await run_read(_in_session, lambda db: _row_copy(db.query(ProactiveMessage).filter(
            ProactiveMessage.id == ctx.message_id,
            ProactiveMessage.user_id == user_id,
        ).first()))
        if not msg:
            logger.info("Discuss context: proactive_message id=%s not found / not owned by user %d",
                        ctx.message_id, user_id)
            return "", "", domain

        # The actual entity names (track, artist, series, …) live in the
        # structured ``trigger_data`` JSON — the prose in ``msg.message``
        # buries them. With only the prose + bare trigger_type, no anchor is
        # resolved and ``_thread_active_title`` stays unset, so a follow-up
        # turn ("do you mean X?") arrives unanchored and the curator
        # free-associates (a track_obsession message about "Track G - Club
        # Edit" → the curator argued "track g" = a person). Parse the
        # payload, anchor the entity, warm the thread.
        try:
            tdata = json.loads(msg.trigger_data) if msg.trigger_data else {}
        except (ValueError, TypeError):
            tdata = {}
        if not isinstance(tdata, dict):
            tdata = {}

        block = (
            "[CURRENT DISCUSSION CONTEXT]\n"
            "You sent the user this proactive message:\n"
            f"  \"{msg.message}\"\n"
            f"  Trigger: {msg.trigger_type}\n"
            "The user is now responding to that message.\n"
        )

        anchor_title = ""
        anchor_category: str | None = domain
        anchor_payload = None
        ttype = msg.trigger_type

        if ttype == "track_obsession":
            # The trigger the user actually hit. Full treatment: anchor the
            # SPECIFIC track and pull track-level metadata on demand (Layer 2).
            track = (tdata.get("track") or "").strip()
            artist = (tdata.get("artist") or "").strip()
            if track:
                anchor_title = track
                anchor_category = "music"
                block += (
                    f"\nThe user is discussing a SPECIFIC TRACK (a single song — "
                    f"NOT the artist in general, NOT a person): \"{track}\""
                    + (f" by {artist}" if artist else "") + ".\n"
                )
                tp, at = tdata.get("track_plays"), tdata.get("artist_total")
                if tp:
                    block += f"Play count: {tp} plays"
                    if at and at > tp:
                        block += f" (of {at} total across all of {artist or 'the artist'}'s songs)"
                    block += ".\n"
                # Layer 2: track-level Last.fm metadata, on demand. Timeout-
                # wrapped so a slow Last.fm call can't stall the chat reply;
                # enrich_track itself falls back to the artist profile.
                enr = None
                try:
                    from src.services.music_metadata import enrich_track
                    enr = await asyncio.wait_for(enrich_track(track, artist), timeout=4.0)
                except Exception as e:
                    # timeout / Last.fm outage stays at DEBUG, a bug is a WARNING
                    log_topup_failure(logger, "[chat] enrich_track", track, e)
                    enr = None
                if enr:
                    enr = await _with_members(enr, artist)
                    anchor_payload = enr
                    block += _build_hidden_context(track, enr, domain="music")
                else:
                    block += _build_no_metadata_anchor(track)

        elif ttype in ("rewatch", "history_deep_dive"):
            # Single titled item — anchor it so follow-up turns keep it. No
            # metadata fetch (the user scoped the on-demand fetch to tracks).
            t = (tdata.get("title") or "").strip()
            if t:
                anchor_title = t
                if tdata.get("media_type"):
                    anchor_category = tdata["media_type"]

        elif ttype in ("binge_episode", "series_completion"):
            s = (tdata.get("series") or "").strip()
            if s:
                anchor_title = s

        elif ttype == "music_marathon":
            a = (tdata.get("artist") or "").strip()
            if a:
                anchor_title = a
                anchor_category = "music"

        elif ttype == "night_owl":
            # Music anchors the artist (library docs key on it), video the title.
            t = (tdata.get("title") or tdata.get("media_title") or "").strip()
            artist = (tdata.get("artist") or "").strip()
            if tdata.get("media_type") == "music" and artist:
                anchor_title = artist
                anchor_category = "music"
                block += (
                    f"\nThe late-night play was the TRACK \"{t}\" by the artist "
                    f"{artist} (music, from the listening history).\n"
                )
            elif t:
                anchor_title = t
                if tdata.get("media_type"):
                    anchor_category = tdata["media_type"]

        elif ttype in ("recommendation_followup", "first_episode"):
            # A suggestion the user played, or a series begun on their own:
            # this thread collects their VERDICT (analyze_recommendation_
            # feedback). Anchor the title so the dossier attaches.
            t = (tdata.get("title") or "").strip()
            if t:
                anchor_title = t
                anchor_category = tdata.get("category") or domain
                how = ("You suggested this title and they watched into it; what "
                       "they say here is stored with elevated weight."
                       if ttype == "recommendation_followup"
                       else "They just finished the first of this series.")
                block += (
                    f"\n{how} You are collecting their VERDICT — pin down what "
                    "worked or didn't rather than making small talk.\n"
                )

        elif ttype == "verification":
            anchor_title, anchor_category, said = await _question_subject(tdata, user_id, domain)
            block += said

        # Anchored non-track entities (rewatch series, binge, music marathon
        # artist) get the FULL cached dossier too — this branch anchored the
        # title but attached no data at all, so a rewatch discussion ran on
        # a bare name while the raw doc knew everything.
        if anchor_title and ttype != "track_obsession":
            block += await asyncio.to_thread(_verified_block_for,
                                             anchor_title, anchor_category)

        # No resolvable entity → say so instead of improvising. The "whimsical
        # escapism" message had no anchor; asked "wait, which
        # one?", the curator doubled down on vague mood-talk because nothing
        # told it that IT didn't know the subject either.
        if not anchor_title:
            block += (
                "\nNOTE: no specific title could be resolved for this message. "
                "If the user asks what it refers to, say plainly that you can't "
                "pin down the exact title and ask what they watched recently — "
                "do NOT improvise a vague mood analysis.\n"
            )

        # Series-progress framing for the follow-up conversation. If the
        # proactive message was about a series, tell the curator where the user
        # actually is — so a discussion that started as "did the ending land?"
        # doesn't assume an ending they never reached (and the curator can speak
        # to season 1 vs the whole run correctly).
        prog_phrase = tdata.get("progress_phrase")
        if prog_phrase:
            block += (
                f"\nThe user's progress in this series: {prog_phrase}. "
                f"Do NOT assume they finished the series unless that explicitly says so.\n"
            )

        # Warm the in-memory thread anchor — THE fix for the lost-anchor
        # spiral. Follow-up turns don't re-send discuss_context; without this
        # the next turn falls through to unanchored free chat.
        if anchor_title:
            _set_thread_active_title(user_id, _thread_id_for(ctx), (
                anchor_title, anchor_payload, anchor_category,
            ))

        return block, anchor_title, anchor_category

    # ── Learned-principle review (kind="principle") ──────────────────────────
    # The bell notification opens a chat where the owner and the curator settle
    # a shadow principle together: the block hands the curator BOTH sides — the
    # freshly learned rule and the active rule-set / taste profile it may
    # collide with. The settled decision (adopt / reject / refined wording) is
    # applied post-turn by detect_and_apply_principle_verdict.
    if kind == "principle" and getattr(ctx, "principle_id", None):
        from src.database.models import CuratorPrinciple
        from src.services.app_context import PRINCIPLE_REVIEW_TEMPLATE, render
        from src.services.user_language import ui_language
        prin = await run_read(_in_session, lambda db: _row_copy(db.query(CuratorPrinciple).filter(
            CuratorPrinciple.id == ctx.principle_id,
            CuratorPrinciple.user_id == user_id,
        ).first()))
        if not prin:
            logger.info("Discuss context: principle id=%s not found / not owned by user %d",
                        ctx.principle_id, user_id)
            return "", "", domain

        block = (
            "[CURRENT DISCUSSION CONTEXT]\n"
            "A learned curation principle is under review.\n"
            f"NEW PRINCIPLE (status: {prin.status}, novelty: {prin.novelty or 'new'}"
            + (f", basis: {prin.basis}" if prin.basis else "") + "):\n"
            f"  \"{prin.text}\"\n"
        )
        if prin.related and prin.related.strip() not in ("-", "—", ""):
            block += (f"It was flagged against this existing knowledge: "
                      f"\"{prin.related}\"\n")
        try:
            actives = await run_read(_in_session, lambda db: [
                a.text for a in (db.query(CuratorPrinciple)
                                 .filter(CuratorPrinciple.user_id == user_id,
                                         CuratorPrinciple.status == "active")
                                 .order_by(CuratorPrinciple.created_at.asc())
                                 .all())])
            if actives:
                block += "CURRENT ACTIVE PRINCIPLES (the rule-set it would join):\n" + "".join(
                    f"  - {a}\n" for a in actives[:8])
            else:
                block += ("CURRENT ACTIVE PRINCIPLES: none yet — any collision is "
                          "with the owner's taste profile shown above.\n")
        except Exception as e:
            logger.warning("[chat] active-principles fetch failed: %s", e)
        block += render(PRINCIPLE_REVIEW_TEMPLATE, await run_read(ui_language, user_id))
        logger.info("💉 [PRINCIPLE REVIEW CONTEXT] #%d (%s) injected",
                    prin.id, prin.novelty or "new")
        return block, "", domain

    # ── Wrap-up discussion ("Ask your wrap-up") ─────────────────────────────
    # The user's own stored wrap-up, rendered as the same numbered fact sheet
    # the story was written from, so follow-up answers stay on verified
    # numbers instead of the model's memory of the page.
    if kind == "wrapup" and getattr(ctx, "wrapup_scope", None) and getattr(ctx, "wrapup_period", None):
        from src.services.wrapup_story import wrapup_discussion_block
        from src.services.wrapup_store import load as _load_wrapup
        row = await run_read(_load_wrapup, user_id, ctx.wrapup_scope, ctx.wrapup_period)
        if not row or not row.get("facts"):
            logger.info("Discuss context: wrapup %s/%s not found for user %d",
                        ctx.wrapup_scope, ctx.wrapup_period, user_id)
            return "", "", domain
        story = row.get("story")
        if not story and ctx.wrapup_scope != "all":
            # a medium's tab shows the all-media story's slides of that medium
            # (wrapup_story.slice_story): the same ones are what is asked about
            from src.services.wrapup_story import slice_story
            whole = await run_read(_load_wrapup, user_id, "all", ctx.wrapup_period)
            story = slice_story(whole and whole.get("story"), ctx.wrapup_scope)
        block = wrapup_discussion_block(row["facts"], story)
        logger.info("💉 [WRAPUP CONTEXT] %s/%s injected", ctx.wrapup_scope, ctx.wrapup_period)
        return block, "", (ctx.wrapup_scope if ctx.wrapup_scope in ("movie", "show", "anime", "music")
                           else domain)

    # ── No usable kind+id → silently ignore (no fake-assistant pollution) ───
    return "", "", domain
