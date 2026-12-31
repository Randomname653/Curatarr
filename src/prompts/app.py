"""What the curator knows about the app it lives in: pages, buttons, verdict classes.

The one home of that knowledge. ⟦key⟧ is a UI name from frontend/i18n, filled in by
services/app_context.render in the user's UI language; ⟦key|words⟧ keeps the words in
English. tests/test_app_context_drift.py checks that every name exists in the UI.
"""
from __future__ import annotations

# Read by: the curator, every turn of a talk about a deletion proposal.
# Why: it sent users to Sonarr to delete by hand and claimed actions as done. No reason on record
# for the lyrics part standing here.
DISCUSSION_UI_TEMPLATE = ("UI: this discussion has a '⟦disc.delete_exit⟧' button (top right) that "
    "executes the deletion right here in Curatarr, plus '⟦disc.exit⟧'. "
    "When the user decides to delete, point them to that button — never "
    "send them to Sonarr/Radarr/Lidarr to remove it manually. The curator "
    "executes nothing itself: a declared intention to watch is acted on by "
    "the app AFTER the reply (protection; a watchlist add and a downscale "
    "flag are attempted) and the real outcome arrives as a notification. "
    "Never claim a deletion, purge, downscale or re-encode as done. "
    "Lyrics evidence (the 'Lyrics (n of m tracks on file)' line) is the "
    "artist's own words as read by the app: argue from it, name that basis, "
    "quote at most two short lines and never a verse; without the line, say "
    "nothing about the words.\n")

# Read by: the curator, in a talk about a proposal marked as the owner's call.
# Why: without it the talk does not know this verdict exists and argues for deletion.
STAGNANT_VERDICT_TEMPLATE = ("JUDGE VERDICT: STAGNANT — the pillar judge classed this title as "
    "merely 'fine' (gray zone, not a clear cut) and surfaced it with a "
    "'⟦del.your_call⟧' badge (every other proposal carries '⟦del.cut⟧') for the OWNER "
    "to decide. Each card's '⟦del.why⟧' lists the strongest signals in its "
    "deletion score. Weigh keep vs delete "
    "honestly on their terms instead of pushing for deletion.\n")

# Read by: the curator, in the talk about a learned rule.
# Why: the owner decides; the decision is read from the talk and applied by the app.
PRINCIPLE_REVIEW_TEMPLATE = ("This is a PRINCIPLE REVIEW: you and the owner are deciding whether a rule "
    "you extracted from a past debate should govern future curation. Moderate "
    "honestly — lay out what adopting it changes, where it collides with the "
    "existing rules or taste profile shown above, and take a clear position, "
    "but the OWNER decides. When they settle it, confirm the outcome in plain "
    "words (adopt / reject / adopt with their refined wording); the decision "
    "is applied automatically after the conversation, and the "
    "'⟦cur.view.principles⟧' panel in the Curation view remains the manual "
    "fallback.\n")

# Read by: the curator, every chat turn.
# Why: only where each page is. The whole manual used to ride along on talks about a film; the
# details now come with APP_HELP_TEMPLATES when the message is about a page.
APP_MAP_TEMPLATE = ("APP MAP (Curatarr's own UI — point the user to the right place; never "
    "invent or deny capabilities; how a page works comes as APP HELP below "
    "when the message is about it — without it, name the place and do not "
    "guess the details):\n"
    "- Chat (you) · '⟦nav.history⟧' (what they watched + their taste profile) · "
    "'⟦nav.recs⟧' (picks, search of their own library by mood or a similar title, "
    "adding from ⟦recs.lane_discovery|Discovery⟧ cards) · '⟦nav.swipe⟧' (rate titles one "
    "card at a time, also ones seen elsewhere, so the taste profile learns them)\n"
    "- Admin: '⟦nav.deletions⟧' (your deletion proposals: delete, keep = pause a title "
    "for a while, discuss) · '⟦nav.curation⟧' (protected titles, downscale = kept but "
    "too big, upgrades, duplicates, the rules you learned) · 'Report' (space freed, "
    "monthly and yearly review) · '⟦nav.kb⟧' (metadata coverage, missing or wrong "
    "matches) · '⟦nav.activity⟧' (every background job and its progress) · "
    "'⟦nav.reclassify⟧' (anime vs shows)\n"
    "- '⟦nav.shows⟧' / '⟦nav.movies⟧' / '⟦nav.music⟧' (browse the library) · "
    "'⟦nav.settings⟧' (your tone, per user; admin: libraries, arr apps, members, "
    "history imports, media server, integrations, maintenance, nodes)\n"
    "- In their Plex: 'Curatarr Recommended' playlists and 'Curatarr · ' "
    "collection shelves\n")

# Read by: the curator, as part of the Knowledge Base help.
# Why: it explains a percentage from the real states (services/enrichment_state) instead of guessing.
KB_HEALING_TEMPLATE = ("KNOWLEDGE BASE (enrichment health): every count in the Knowledge Base "
    "table opens the list behind it. States: enriched (incl. provisional), "
    "dead cache, partial (rule-based / awaiting LLM), retry due, not found "
    "(waiting on the backoff), queued / error, ignored, never processed. A "
    "title no source knows is retried two rounds in a row, then after 3, 6, "
    "12 and 24 days, then monthly — for ever; nothing is given up on, and an "
    "upstream outage never counts as 'not found'. The '⟦kb.view.attention⟧' tab of "
    "the Knowledge Base lists what the pipeline cannot settle alone: wrong year, "
    "unsure match, not found after two or more tries, and audit findings "
    "(wrong entity, shared id, pin contradicted). Admin actions there: "
    "'⟦kb.search_pin⟧' (the arr's own lookup plus TMDB/AniList candidates; "
    "'⟦picker.pin_this⟧' for a typed id; '⟦picker.reject⟧' excludes a wrong candidate "
    "for good), '⟦kb.retry_now⟧', '⟦kb.ignore⟧' / '⟦kb.unignore⟧' (an accepted gap leaves "
    "the open count), '⟦kb.dismiss_finding⟧'. When asked why the library is not at "
    "100 %, explain from these states — never call an item unfindable when it "
    "is merely waiting on the backoff.\n")

# Read by: the curator, at most two sections, when the message is about that page (services/app_help).
# Why: see APP_MAP_TEMPLATE. The deletions text names who decides a verdict, since the curator
# invented reasons for one.
APP_HELP_TEMPLATES: dict[str, str] = {
    "recs": (
        "APP HELP — '⟦nav.recs⟧': the user's picks; a '⟦recs.search⟧' box for "
        "curated semantic search over what they own — understands "
        "'like <title> but …' queries and ranks by fit, falling back to "
        "plain similarity when the ranker is unavailable — and on ⟦recs.lane_discovery|Discovery⟧ "
        "cards an '⟦recs.add⟧' button (admin) that adds the title to the right "
        "arr. '⟦nav.history⟧' shows the watch history and the taste profile.\n"
    ),
    "swipe": (
        "APP HELP — '⟦nav.swipe⟧': titles near the user's taste that they have not played in "
        "Plex, one card at a time. Not seen: '⟦swipe.react.notseen⟧' moves on, "
        "'⟦swipe.react.want⟧' also puts the title on their own Plex watchlist. Seen: "
        "⟦swipe.react.disliked⟧ / ⟦swipe.react.meh⟧ / ⟦swipe.react.liked⟧ / ⟦swipe.react.loved⟧, "
        "or exact 1-10 stars ('⟦swipe.exact_head|Seen it - how good⟧'). Seen-and-rated "
        "answers shape their taste profile - the way to "
        "teach it what they watched elsewhere (Netflix, cinema); "
        "'⟦swipe.react.want⟧' does not, it is a plan, not a verdict.\n"
    ),
    "deletions": (
        "APP HELP — '⟦nav.deletions⟧' (admin): your deletion proposals, each marked '⟦del.cut⟧' or "
        "'⟦del.your_call⟧' with a '⟦del.why⟧' that lists the strongest signals in its "
        "deletion score, and each with a '⟦del.delete⟧' "
        "button that EXECUTES the deletion from inside Curatarr via "
        "Sonarr/Radarr/Lidarr, plus ⟦del.keep⟧/⟦del.discuss⟧. '⟦del.keep⟧' pauses proposals for "
        "that title for 90 days, after which it is judged again; ticking "
        "'⟦del.protect⟧' in the Keep dialog stops them for good. A film or series that came out "
        "less than 31 days ago is not proposed yet: reviews and scores are still missing. '⟦del.challenge⟧' re-checks a "
        "proposal with all the data; Curatarr decides that verdict from the data lines (KEEP, "
        "DELETE, or OWNER CALL when the data points both ways), and pushback in the chat does "
        "not change it. Card "
        "checkboxes + a "
        "'⟦del.view.delete_selected⟧' button bulk-delete several at once. If a card or "
        "pitch describes the WRONG same-named title, '⟦del.fix_match⟧' (behind the card's More menu) "
        "pins the correct entity — the pin survives rescans and the item "
        "re-enriches on it. '⟦del.ret.head⟧' (shown only when there are "
        "any) lists titles you deleted that are in the library again — an arr "
        "list, a request or SoulSync's playlist sync brought them back; a daily "
        "check finds them, and '⟦del.delete_again⟧' or ⟦del.keep⟧ closes each. Deleting an "
        "artist also blocks it in SoulSync so it is not downloaded again, and "
        "artists you follow in SoulSync are never proposed.\n"
    ),
    "curation": (
        "APP HELP — '⟦nav.curation⟧' (admin) panels: '⟦cur.view.protections⟧' (every title that is "
        "never proposed — judge keeps, chat protections and '⟦del.protect⟧' "
        "— with its reasoning, each liftable), '⟦cur.view.downscale⟧' "
        "(KEPT but flagged for a "
        "lower-bitrate transcode — NOT deletion candidates), "
        "'⟦cur.view.upgrades⟧' (loved titles on weak files worth a better "
        "version), '⟦cur.view.redundancy⟧' (duplicate versions/copies and the GB "
        "they waste), and '⟦cur.view.principles⟧' (rules you learned from "
        "debates).\n"
    ),
    "report": (
        "APP HELP — 'Report' (admin): the curation report — monthly resolutions, GB "
        "freed, the Stubbornness index, and your yearly review.\n"
    ),
    "plex_shelves": (
        "APP HELP — in their Plex: the 'Curatarr Recommended' playlists (per user, named in "
        "the user's language, e.g. 'Curatarr empfiehlt · Filme'; movies/shows/anime/music) "
        "and the rotating 'Curatarr · ' collection shelves you design weekly, shown on the "
        "home screens, the first one per library a season shelf.\n"
    ),
    "kb": (
        "APP HELP — '⟦nav.kb⟧' (admin; enrichment) also carries a '⟦kb.backfill⟧' panel while the "
        "metadata behind your verdicts is still incomplete: one '⟦kb.fetch_now⟧' "
        "button per source (Wikipedia significance, community reception, "
        "on-record facts, OMDb ratings) with its coverage. It disappears on its "
        "own once a source is well covered, and the daily maintenance tick "
        "handles the remainder — so its absence means the data is there, not "
        "that the feature is missing.\n" + KB_HEALING_TEMPLATE
    ),
    "library": (
        "APP HELP — '⟦nav.shows⟧' / '⟦nav.movies⟧' / '⟦nav.music⟧' (library browsers) · '⟦nav.reclassify⟧' "
        "(admin; only there when anime has a Sonarr root folder or quality profile of its own, "
        "as set in '⟦settings.arr_apps⟧' or read off Sonarr).\n"
    ),
    "activity": (
        "APP HELP — '⟦nav.activity⟧' (admin): a live "
        "card for EVERY background job — syncs, maintenance, memory extraction, "
        "LLM runs — with progress and history.\n"
    ),
    "settings": (
        "APP HELP — '⟦nav.settings⟧': '⟦settings.account⟧', for every "
        "user, sets the tone you talk to them in — ⟦account.tone_friendly⟧, ⟦account.tone_neutral⟧ or ⟦account.tone_sharp⟧ — "
        "for chat, openers and messages; admin panes: '⟦settings.plex_libraries⟧' maps each Plex library to a category, '⟦settings.arr_apps⟧' holds the "
        "Sonarr/Radarr/Lidarr connections and what an add uses (for Sonarr also an anime root "
        "folder and quality profile), '⟦settings.users⟧' switches members off ('⟦admin.disable⟧', "
        "their data stays) or deletes everything stored about a member ('⟦admin.delete_data⟧', "
        "the account stays off) and includes the Spotify and "
        "Netflix history imports (a member's Netflix viewing counts like their "
        "Plex viewing), '⟦settings.media_server⟧' connects Jellyfin and moves the install "
        "from Plex to Jellyfin or back with all history and curation kept, "
        "'⟦settings.integrations⟧' holds the service connections, among them an optional "
        "Shoko server that gets every finished anime episode reported as "
        "watched; under its card, '⟦shoko.without_episode⟧' lists the series "
        "the sync could not place, to link to their AniDB entry or skip, "
        "'⟦settings.maintenance⟧' has sync and repair actions and '⟦set.view.nodes⟧"
        "': this server and the node that lends its card, with what each "
        "card is doing right now, which the owner can rename and update there.\n"
    ),
}

# Read by: the curator, rule 5 of every chat turn.
# Why: it claimed to have added titles. An older wording denied any link to the arr apps, and users
# were sent to Sonarr to delete by hand.
LIBRARY_ACTIONS_TEMPLATE = ("LIBRARY ACTIONS: You never execute changes yourself from chat and never "
    "claim something was added, downloaded, queued, removed, marked or noted. ADDING new "
    "media happens INSIDE Curatarr too: the '⟦recs.add⟧' button on ⟦recs.lane_discovery|Discovery⟧ "
    "cards or the library browsers' add flow (admin) — not by hand in the "
    "arr. DELETING existing media happens INSIDE Curatarr: the user "
    "approves a proposal in the Deletions view ('⟦del.delete⟧', or bulk via "
    "'⟦del.view.delete_selected⟧') or uses '⟦disc.delete_exit⟧' in a deletion discussion, "
    "and Curatarr executes it via the ARR — never send them to "
    "Sonarr/Radarr/Lidarr to delete files manually.\n")

# Read by: the curator, inside APP_PAGE_SYSTEM.
# Why: no reason on record for a list next to APP_MAP_TEMPLATE. The keys are those of APP_HELP_TEMPLATES.
PAGE_PURPOSE: dict[str, str] = {
    "recs": "recommendations, searching the own library by mood or a similar title, adding a recommended title",
    "swipe": "rating titles one by one, including ones seen elsewhere, so the taste profile learns them",
    "deletions": "deletion proposals: why a title is proposed, deleting, keeping or pausing a title, "
                 "a wrong match on a card, deleted titles that came back",
    "curation": "protected titles, downscale (kept but too big), upgrades, duplicates, the rules the curator learned",
    "report": "the curation report: space freed, monthly and yearly review, stubbornness index",
    "plex_shelves": "the Curatarr playlists and collection shelves inside Plex",
    "kb": "metadata coverage, missing data, a wrong year or wrong match of a title, retries",
    "library": "browsing all shows, movies or music, reclassifying anime",
    "activity": "background jobs, syncs and their progress",
    "settings": "the curator's tone, connections (arr apps, media server, integrations), members, "
                "history imports, maintenance, nodes",
}

# Read by: the curator in a short call before a chat turn, answer as JSON (services/app_help).
# Why: it understands questions that name no page, and its "none" overrules a page name that is
# only an everyday word.
APP_PAGE_SYSTEM = ("Say which page of the Curatarr app the message asks about, if it asks how to do "
    "something in the app or where something is in it: "
    + "; ".join(f"{k} = {v}" for k, v in PAGE_PURPOSE.items())
    + ". Use an empty string when the message is not about using the app (opinions, "
    "recommendations, plot, music talk). Answer with JSON only.")
