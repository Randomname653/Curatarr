"""The discussion context a chat turn opens on (services/chat_discuss).

Pins what each kind of server record turns into: the deletion proposal's
block (header, Wikipedia plot split, owner-testimony rules on every turn, the
Level-2 framing only on a reevaluate turn, the thread anchor it warms), the
ownership and stale-id refusals, a proactive message, a starter, a curator
principle and a wrap-up. No network: the verified data and the Wikipedia
article are stubbed where the builder reads them at call time.

Every title here is invented.

    python tests/test_chat_discuss.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from types import SimpleNamespace

conn = app_db()

import src.routers.chat as chat  # noqa: E402
import src.services.chat_after_turn as after  # noqa: E402
import src.services.chat_discuss as cd  # noqa: E402
from src.prompts import deletion as prompts  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.reception as reception  # noqa: E402
from src.database.models import (  # noqa: E402
    ChatStarter, CuratorPrinciple, DeletionProposal, ProactiveMessage, User)

with conn.get_db_session() as db:
    a = User(plex_user_id="cd-1", plex_username="One")
    b = User(plex_user_id="cd-2", plex_username="Two")
    db.add_all([a, b])
    db.commit()
    A, B = a.id, b.id
    db.add_all([
        DeletionProposal(id=41, user_id=A, media_id="7", title="Film CD", service="radarr",
                         reason="Unwatched for years.", confidence=0.82, storage_mb=20480.0,
                         status="pending", category="movie", tmdb_id=9001),
        DeletionProposal(id=42, user_id=B, media_id="8", title="Film Other", service="radarr",
                         category="movie"),
        DeletionProposal(id=43, user_id=A, media_id="9", title="Film Snapshot", service="radarr",
                         category="movie", synopsis="A heist goes wrong.", genres="Crime"),
        ProactiveMessage(id=51, user_id=A, trigger_type="rewatch",
                         trigger_data=json.dumps({"title": "Series CD", "media_type": "show"}),
                         message="Back to Series CD?", read=False),
        ChatStarter(id=61, user_id=A, text="Still thinking about Film CD?",
                    fact_used="played twice last month", anchor_title="Film CD",
                    anchor_media_type="movie"),
        CuratorPrinciple(id=71, user_id=A, text="Camp value protects cult films.",
                         status="pending", novelty="new", basis="debate"),
        CuratorPrinciple(id=72, user_id=A, text="Keep what the household rewatches.",
                         status="active"),
    ])
    db.commit()

wiki_calls, verified_calls, topups = [], [], []


async def fake_verified(title, media_type, **ids):
    verified_calls.append((title, media_type, ids))
    if title == "Film CD":
        return {"title": title, "plot": "Teaser plot.", "year": 1999, "imdb_id": "tt0000001"}
    return None


async def fake_wiki(title, media_type="movie", *, imdb_id=None, year=None, **kw):
    wiki_calls.append((title, media_type, imdb_id, year))
    if title != "Film CD":
        return None
    return "Film CD is a film.\n\n== Plot ==\nThe story unfolds.\n\n== Reception ==\nWell liked."


async def fake_topup(title, media_type, **ids):
    topups.append((title, media_type))


def fake_format(vd):
    if not vd:
        return ""
    return "VERIFIED: " + vd["title"] + (" | plot: " + vd["plot"] if vd.get("plot") else "")


saved = (cd._verified_for_chat, me.fetch_wikipedia_summary, me.format_verified_block,
         me.topup_significance, reception.topup_reception)
cd._verified_for_chat = fake_verified
me.fetch_wikipedia_summary = fake_wiki
me.format_verified_block = fake_format
me.topup_significance = fake_topup
reception.topup_reception = fake_topup


def ctx(**kw):
    base = dict(kind=None, type=None, action=None, category=None, proposal_id=None,
                message_id=None, title=None, reevaluate=False)
    base.update(kw)
    return SimpleNamespace(**base)


def run(c, uid=A):
    return asyncio.run(cd._build_discuss_context_block(c, uid))


try:
    check("router re-exports the builder", chat._build_discuss_context_block
          is cd._build_discuss_context_block)

    # -- empty and refused --------------------------------------------------------
    check("no context → nothing", run(None) == ("", "", None))
    check("unknown kind → nothing, category kept",
          run(ctx(kind="mystery", category="anime")) == ("", "", "anime"))
    check("another member's proposal → nothing",
          run(ctx(kind="deletion_proposal", proposal_id=42, category="movie"))
          == ("", "", "movie"))
    check("stale id whose title differs → refused",
          run(ctx(kind="deletion_proposal", proposal_id=41, title="Film Renamed",
                  category="movie")) == ("", "", "movie"))

    # -- deletion proposal ----------------------------------------------------------
    block, anchor, dom = run(ctx(kind="deletion", proposal_id=41, title=" Film CD ",
                                 category="movie"))
    check("proposal anchors on its title and category", (anchor, dom) == ("Film CD", "movie"))
    check("header carries reason, confidence, storage and status", block.startswith(
        "[CURRENT DISCUSSION CONTEXT]\n"
        "You previously suggested deleting 'Film CD'.\n"
        "  Reason: Unwatched for years.\n"
        "  Confidence: 82%\n"
        "  Storage to free: 20.0 GB (the files on disk now)\n"
        "  Status: pending\n"
        "The user is now responding to that suggestion.\n"), block[:300])
    check("verified data looked up by the arr doc key",
          verified_calls[-1] == ("Film CD", "movie",
                                 {"tvdb_id": None, "tmdb_id": 9001,
                                  "plex_rating_key": "radarr:7"}), verified_calls[-1:])
    check("Wikipedia asked with the verified id and year",
          wiki_calls[-1] == ("Film CD", "movie", "tt0000001", 1999))
    check("the plot section rides as PLOT, the rest as an excerpt",
          "\nPLOT (Wikipedia, complete, ending included; the story as it happens — "
          "reason from this, not from a synopsis):\n<<<UNTRUSTED_SOURCE:wikipedia plot>>>\n"
          "The story unfolds.\n<<<END_UNTRUSTED_SOURCE>>>\n" in block
          and "\nWIKIPEDIA (article excerpt — verified grounding; reason from this "
              "and don't contradict it):\n" in block)
    check("the teaser plot goes once the article's plot is there",
          "\nVERIFIED: Film CD\n" in block and "Teaser plot." not in block)
    check("watch status for an unseen title", "\nUSER WATCH STATUS for 'Film CD': " in block)
    check("owner-testimony rules close a plain turn, no Level-2 framing",
          block.endswith(prompts.OWNER_TESTIMONY) and "LEVEL 2 RE-EVALUATION" not in block)
    check("no top-ups on a plain turn", topups == [])
    # The owner's word about their own viewing is evidence, and disagreeing
    # with it has a register; these rules ride on every turn.
    check("the two kinds of owner testimony are distinguished",
          "OWNER TESTIMONY — two kinds" in block
          and "FIRST-PARTY EVIDENCE, not testimony" in block)
    check("stated rewatches are Pillar-0 evidence that wins concession",
          "Stated rewatches or attachment ARE" in block)
    check("no contempt, no re-offered delete after the owner decided",
          "no repeating the deletion" in block and "never contemptuous of the owner" in block)
    check("an overruled bitrate outlier gets the downscale offer, once",
          "downscale flag recovers most of" in block)
    check("the forbidden register is named, not implied",
          "FORBIDDEN REGISTER" in block and '"hoarding"' in block
          and '"storage tax"' in block)
    check("disagree once, then present the paths neutrally", "You may disagree ONCE" in block)
    check("weak attachment is still attachment", "WEAK ATTACHMENT IS STILL ATTACHMENT" in block)
    check("an unknown retention category becomes a principle offer, not a denial",
          "CATEGORIES YOU DO NOT HAVE ARE CATEGORIES TO LEARN" in block
          and "OFFER to record it as a learned curation" in block)
    # After the owner speaks: a declared intention ends the deletion talk, a
    # question gets an honest answer that then binds the close, and ambiguity
    # is asked about. The forbidden register covers new words in the same voice.
    check("a DECLARED intention to watch closes the deletion talk",
          "EXPRESSED INTEREST — DECLARATION vs QUESTION" in block
          and "renewing deletion pressure after a declaration is forbidden" in block)
    check("a question is answered honestly, not counted as a keep signal",
          "is NOT a keep\nsignal" in block
          and '"no,\nthe pitch stands" is a legitimate answer' in block)
    check("the curator's own 'worth your time' answer binds its close",
          "YOUR ANSWER BINDS YOU" in block
          and "never a recommendation and a delete offer in the same" in block)
    check("question-vs-declaration ambiguity resolves by asking",
          "ambiguity between question and declaration resolves by asking" in block)
    check("the register ban is the register, not the word list",
          '"digital\nlandfill"' in block
          and "The ban is the REGISTER, not the list" in block)
    check("...and fresh coinages in the same voice are named as violations",
          "fresh coinages in the same voice violate it equally" in block)
    check("after a decision or expressed interest, delete leaves the close",
          "the delete path leaves the table — the close is keep /\nkeep+downscale only" in block)
    check("attachment-strength ambiguity still reads owner-favouring",
          "Ambiguity between attachment strengths still reads as the stronger\nsignal" in block)
    check("a conceded keep binds later turns of the thread",
          "CONCESSIONS ARE DURABLE: a keep you conceded earlier in this thread stands on\n"
          "every later turn" in block)
    warmed = chat._get_thread_active_title(A, "deletion_proposal:41")
    check("the thread anchor is warmed with the verified payload",
          warmed and warmed[0] == "Film CD" and warmed[2] == "movie"
          and warmed[1]["imdb_id"] == "tt0000001", warmed)

    import src.services.scan_verdict as sv
    _scan = {"result": ""}

    async def _fake_scan_result(proposal):
        return _scan["result"]
    sv.scan_result = _fake_scan_result
    block2, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                           reevaluate=True))
    check("a check that did not run gives no verdict and no weighing",
          block2.endswith(prompts.OWNER_TESTIMONY + sv.failed_block("failed"))
          and "EVIDENCE BOTH WAYS" not in block2 and "VERDICT: KEEP" not in block2)
    check("a reevaluate turn tops up significance and reception",
          topups == [("Film CD", "movie"), ("Film CD", "movie")], topups)
    _scan["result"] = sv.result_block("OWNER CALL", [], [])
    block2b, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                            reevaluate=True))
    check("with a scan result the turn explains it instead of weighing",
          block2b.endswith(_scan["result"]) and "EVIDENCE BOTH WAYS" not in block2b
          and "answer as the SCAN RESULT says" in block2b)
    check("the Reconsider testimony paragraph keeps the owner's own viewing as evidence",
          "This applies ONLY to claims" in block2b
          and "This applies ONLY to claims" not in block)
    _scan["result"] = sv.failed_block("the model did not answer in time")
    block2c, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                            reevaluate=True))
    check("a failed check says why and adds no framing",
          block2c.endswith(_scan["result"]) and "answer as the SCAN RESULT says" not in block2c
          and "LEVEL 2 RE-EVALUATION" not in block2c)
    _scan["result"] = ""   # an empty answer counts as a failed check too
    check("...a first one says nothing about an earlier one", "AN EARLIER RE-EVALUATION" not in block2)

    # The owner chose "Reconsider again": the turn learns when the last ran.
    after._mark_scanned(B, 41)          # another member's stamp does not land
    with conn.get_db_session() as db:
        check("a scan stamp lands only on the owner's proposal",
              db.get(DeletionProposal, 41).scanned_at is None)
    after._mark_scanned(A, 41)
    with conn.get_db_session() as db:
        stamp = db.get(DeletionProposal, 41).scanned_at
    check("...the owner's scan is stamped", stamp is not None)
    from src.routers.recommendations import _proposal_dict
    with conn.get_db_session() as db:
        served = _proposal_dict(db.get(DeletionProposal, 41))
    check("the card gets the stamp (the button asks before another)",
          served["scanned_at"] == stamp.isoformat(), served.get("scanned_at"))
    block4, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                           reevaluate=True))
    check("a repeat check that did not run says nothing about changes",
          block4.endswith(prompts.OWNER_TESTIMONY + sv.failed_block("failed")), block4[-300:])
    _scan["result"] = sv.result_block("OWNER CALL", [], [])
    block4b, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                            reevaluate=True))
    check("a repeat without news says so and goes on to points not used yet",
          f"{stamp:%Y-%m-%d %H:%M} UTC" in block4b and "Nothing on record has changed" in block4b
          and "not used yet" in block4b, block4b[-600:])
    _scan["result"] = sv.result_block("DELETE", [], ["panned as dull"])
    block4c, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie",
                            reevaluate=True))
    check("...with news it opens on them, as code found them",
          "on record now: panned as dull" in block4c and "Nothing on record has changed" not in block4c,
          block4c[-600:])
    _scan["result"] = sv.result_block("OWNER CALL", [], [])
    run(ctx(kind="deletion_proposal", proposal_id=41, category="movie", reevaluate=True))
    _scan["result"] = ""
    block5, _, _ = run(ctx(kind="deletion_proposal", proposal_id=41, category="movie"))
    check("...a plain discussion turn does not", "AN EARLIER RE-EVALUATION" not in block5)
    check("...but carries the stored scan result, so a later turn knows where the verdict came from",
          "[EARLIER SCAN RESULT" in block5 and "VERDICT: OWNER CALL" in block5
          and "Explain this result" not in block5.split("[EARLIER SCAN RESULT", 1)[-1], block5[-600:])
    with conn.get_db_session() as db:
        check("the scan result is stored on the owner's proposal",
              "VERDICT: OWNER CALL" in (db.get(DeletionProposal, 41).scan_result or ""))

    block3, anchor3, _ = run(ctx(kind="deletion_proposal", proposal_id=43, category="movie"))
    check("no verified data → the proposal-time snapshot, labelled partial",
          "\n[PARTIAL METADATA — proposal-time snapshot]\n" in block3
          and "A heist goes wrong." in block3 and anchor3 == "Film Snapshot")
    warmed3 = chat._get_thread_active_title(A, "deletion_proposal:43")
    check("...and the snapshot warms the thread anchor",
          warmed3 and warmed3[1] == {"title": "Film Snapshot", "synopsis": "A heist goes wrong.",
                                     "genres": "Crime", "source": "deletion_proposal_db"},
          warmed3)

    # -- proactive message ------------------------------------------------------------
    check("another member's message → nothing",
          run(ctx(kind="proactive_message", message_id=51, category="show"), uid=B)
          == ("", "", "show"))
    pblock, panchor, pdom = run(ctx(kind="proactive_message", message_id=51, category="show"))
    check("a message anchors on the entity in its trigger data",
          panchor == "Series CD" and pblock.startswith("[CURRENT DISCUSSION CONTEXT]\n")
          and "Back to Series CD?" in pblock, (panchor, pdom, pblock[:200]))
    check("...and warms its own thread",
          (chat._get_thread_active_title(A, "proactive_message:51") or ("",))[0] == "Series CD")

    # -- starter ------------------------------------------------------------------------
    sblock, sanchor, sdom = run(ctx(kind="starter", starter_id=61))
    check("a starter re-injects the opener and its fact", sblock.startswith(
        "[CURRENT DISCUSSION CONTEXT]\n"
        "YOU (the curator) OPENED this conversation with: \"Still thinking about Film CD?\"\n"
        "Your opener was anchored on this fact from the user's watch log: "
        "played twice last month.\n"), sblock[:300])
    check("...anchored on its title and medium", (sanchor, sdom) == ("Film CD", "movie"))
    check("another member's starter → nothing",
          run(ctx(kind="starter", starter_id=61), uid=B) == ("", "", None))

    # -- principle ------------------------------------------------------------------------
    rblock, ranchor, _ = run(ctx(kind="principle", principle_id=71))
    check("a principle under review lists the active rule-set", rblock.startswith(
        "[CURRENT DISCUSSION CONTEXT]\n"
        "A learned curation principle is under review.\n"
        "NEW PRINCIPLE (status: pending, novelty: new, basis: debate):\n"
        "  \"Camp value protects cult films.\"\n"
        "CURRENT ACTIVE PRINCIPLES (the rule-set it would join):\n"
        "  - Keep what the household rewatches.\n") and ranchor == "", rblock[:400])

    # -- wrap-up --------------------------------------------------------------------------
    check("a missing wrap-up → nothing, category kept",
          run(ctx(kind="wrapup", wrapup_scope="movie", wrapup_period="2026",
                  category="movie")) == ("", "", "movie"))
finally:
    (cd._verified_for_chat, me.fetch_wikipedia_summary, me.format_verified_block,
     me.topup_significance, reception.topup_reception) = saved

check.done()
