"""
Curatarr — the wrap-up story: the fact sheet, the stand-in, the task.

``render_fact_sheet`` numbers what wrapup_facts decided — facts F#, titles
T#, owned-unwatched picks U#, clusters C# — and ends with the ranked insight
cards (services/wrapup_insights). The curator writes the story from those
cards in services/wrapup_writer (an editor picks, a writer tells, every
sentence checked against the cards it cites, repaired slide by slide). When
the curator cannot answer at all, ``fallback_story`` stands in, built from
the same facts, so the page never shows an error where a story should be.

The same fact sheet is the hidden context of an "Ask your wrap-up" chat
thread (routers/chat, kind "wrapup"), so the follow-up conversation stays
on the same verified numbers.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

PHASES = ("Counting plays", "Finding the outliers", "Mapping taste clusters",
          "Fetching artwork", "Curator is writing", "Checking the facts")

_NUM_RE = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*")


def _norm_num(n: str) -> str:
    """'50,000' → '50000', '13,5' → '13.5', '120.0' → '120'."""
    if re.fullmatch(r"\d{1,3}(,\d{3})+", n):
        n = n.replace(",", "")
    n = n.replace(",", ".")
    if re.fullmatch(r"\d+\.0+", n):
        n = n.split(".")[0]
    return n


def numbers_in(text: str) -> set:
    return {_norm_num(n) for n in _NUM_RE.findall(text or "")}


def _pct(x) -> int:
    return round(100 * (x or 0))


# ── the fact sheet ──────────────────────────────────────────────────────────

def render_fact_sheet(f: dict) -> tuple:
    """(sheet text, index). The index maps every reference to what it stands
    for and holds the numbers the prose may use."""
    facts: list = []
    items: dict = {}
    picks: dict = {}
    clusters: dict = {}
    posters = f.get("posters") or {}

    def fact(text: str) -> str:
        fid = f"F{len(facts) + 1}"
        facts.append(f"{fid}: {text}")
        return fid

    def item(title: str, media_type: Optional[str] = None) -> str:
        for k, v in items.items():
            # the same name in another medium is another title
            if v["title"] == title and (not media_type or not v.get("media_type")
                                        or v["media_type"] == media_type):
                if media_type and not v.get("media_type"):
                    v["media_type"] = media_type
                return k
        tid = f"T{len(items) + 1}"
        items[tid] = {"title": title, "media_type": media_type, "poster": posters.get(title)}
        return tid

    def pick(title: str, media_type: Optional[str], poster: Optional[str] = None,
             year=None, reason: Optional[str] = None) -> str:
        uid = f"U{len(picks) + 1}"
        picks[uid] = {"title": title, "media_type": media_type,
                      "poster": poster or posters.get(title), "year": year, "reason": reason}
        return uid

    p = f.get("period") or {}
    t = f.get("tempo") or {}
    fact(f"Period: {p.get('label', '')}. Scope: {f.get('scope', 'all')}.")
    if t:
        approx = "about " if t.get("hours_estimated_share", 0) > 0.25 else ""
        fact(f"{approx}{t['hours']} hours over {t['plays']} plays on {t['active_days']} "
             f"active days; longest daily streak {t['longest_streak_days']} days.")
        if t.get("prev_hours"):
            fact(f"Same span before: {t['prev_hours']} hours.")
        dp = t.get("dayparts") or {}
        fact(f"Peak hour {t['peak_hour']}:00; {_pct(dp.get('night'))}% at night, "
             f"{_pct(dp.get('evening'))}% in the evening, {_pct(t.get('weekend_share'))}% on weekends.")
        bd = t.get("biggest_day") or {}
        if bd:
            fact(f"Biggest day {bd['date']}: {bd['hours']} hours, {bd['plays']} plays.")
        if t.get("title_streak"):
            s = t["title_streak"]
            fact(f"Longest run with one title: {item(s['title'])} {s['title']} on {s['days']} days in a row.")
    for i, top in enumerate(f.get("top") or []):
        ref = item(top["title"], top["media_type"])
        fact(f"Top {i + 1}: {ref} {top['title']} ({top['media_type']}) — {top['hours']} hours, {top['plays']} plays.")
    fl = f.get("first_last") or {}
    if fl.get("first") and fl.get("last") and fl["first"]["title"] != fl["last"]["title"]:
        a, b = fl["first"], fl["last"]
        fact(f"First play of the period: {item(a['title'], a['media_type'])} {a['title']}; "
             f"last: {item(b['title'], b['media_type'])} {b['title']}.")
    c = f.get("completion")
    if c:
        fact(f"Finished {_pct(c['completion_rate'])}% of video plays; dropped {_pct(c['drop_rate'])}% early.")
    c = f.get("comfort")
    if c:
        fact(f"Comfort title {item(c['title'], c.get('media_type'))} {c['title']}: {c['replays']} replays; "
             f"{_pct(c['comfort_share'])}% of finished plays were rewatches.")
    b = f.get("binge") or {}
    if b.get("deepest_sitting"):
        s = b["deepest_sitting"]
        fact(f"Deepest sitting: {s['episodes']} episodes of {item(s['series'], s.get('media_type'))} "
             f"{s['series']} in one go on {s['date']}.")
    if b.get("in_48h"):
        s = b["in_48h"]
        fact(f"{s['episodes']} episodes of {item(s['series'], s.get('media_type'))} {s['series']} inside 48 hours.")
    e = f.get("eras")
    if e:
        o, n = e["oldest"], e["newest"]
        fact(f"Viewing age {e['viewing_age_year']} (the hour-weighted median release year). "
             f"Oldest {item(o['title'])} {o['title']} ({o['year']}), newest {item(n['title'])} "
             f"{n['title']} ({n['year']}).")
        sp = e["split"]
        fact(f"Release age: {_pct(sp.get('fresh'))}% this or last year, {_pct(sp.get('recent'))}% "
             f"2-7 years old, {_pct(sp.get('catalogue'))}% older.")
        if e.get("shortest") and e.get("longest"):
            s, lo = e["shortest"], e["longest"]
            fact(f"Shortest film {item(s['title'], 'movie')} {s['title']} ({s['minutes']} min), "
                 f"longest {item(lo['title'], 'movie')} {lo['title']} ({lo['minutes']} min).")
    h = f.get("highbrow_comfort")
    if h:
        line = (f"Time split: acclaimed {_pct(h['highbrow'])}%, comfort rewatches {_pct(h['comfort'])}%, "
                f"everything else {_pct(h['other'])}%.")
        if h.get("top_highbrow"):
            line += f" Top acclaimed pick {item(h['top_highbrow'])} {h['top_highbrow']}."
        fact(line)
    c = f.get("contrarian")
    if c:
        fact(f"Contrarian gem {item(c['title'], c.get('media_type'))} {c['title']}: you {c['you']}/10 "
             f"({c['basis']}), community {c['community']}/10 from {c['votes']} votes.")
    d = f.get("dismissal")
    if d:
        fact(f"Walked away from {item(d['title'], d.get('media_type'))} {d['title']} ({d['how']}), "
             f"community {d['community']}/10.")
    d = f.get("discovery")
    if d:
        fact(f"{_pct(d['new_share'])}% of the time went to titles new to you "
             f"({d['new_titles']} new, {d['returning_titles']} returning).")
    for cb in f.get("comebacks") or []:
        fact(f"Comeback: {item(cb['title'])} {cb['title']}, back after {cb['gap_days']} days away.")
    m = f.get("music")
    if m:
        for a in m.get("top_artists", [])[:3]:
            fact(f"Artist {item(a['artist'], 'music')} {a['artist']}: {a['hours']} hours, {a['plays']} plays.")
        if m.get("on_repeat"):
            r = m["on_repeat"]
            fact(f"On repeat: '{r['track']}' by {item(r['artist'], 'music')} {r['artist']}, "
                 f"{r['plays']} plays on {r['date']}.")
        if m.get("skip_rate") is not None:
            fact(f"Skipped {_pct(m['skip_rate'])}% of tracks on Spotify.")
        if m.get("most_skipped"):
            ms_ = m["most_skipped"]
            fact(f"Skipped most often: '{ms_['track']}' by {ms_['artist']}, {ms_['skips']} times.")
        mo = m.get("moods")
        if mo:
            fact("Moods (Plex's tags, share of the tagged listening): "
                 + ", ".join(f"{x['mood']} {_pct(x['share'])}%" for x in mo["top_moods"])
                 + f"; {_pct(mo['coverage'])}% of the music time is tagged.")
            if mo.get("top_styles"):
                fact("Styles: " + ", ".join(x["style"] for x in mo["top_styles"]) + ".")
            for part, x in (mo.get("by_daypart") or {}).items():
                fact(f"In the {part}: mostly {x['mood']} ({_pct(x['share'])}% of "
                     f"{x['hours']} tagged hours).")
    dv = f.get("devices")
    if dv:
        fact("Played on: " + ", ".join(f"{x['player']} {x['hours']} hours ({_pct(x['share'])}%)"
                                       for x in dv["top"]) + ".")
        if dv.get("night"):
            n = dv["night"]
            fact(f"After 23:00 mostly on {n['player']} ({_pct(n['share'])}% of {n['hours']} night hours).")
    g = f.get("genres")
    if g:
        fact("Top genres: " + ", ".join(f"{x['genre']} {_pct(x['share'])}%" for x in g["top"]) + ".")
        for x in g.get("rising", []):
            fact(f"Rising vs your past: {x['genre']} +{x['pp']} points.")
        for x in g.get("fading", []):
            fact(f"Fading vs your past: {x['genre']} {x['pp']} points.")
        if g.get("first_time"):
            fact(f"Genres played for the first time: {', '.join(g['first_time'])}.")
    cu = f.get("curatarr") or {}
    if cu.get("graveyard"):
        gy = cu["graveyard"]
        fact(f"Deleted {gy['deleted']} titles, {gy['gb_freed']} GB freed; biggest "
             f"{item(gy['biggest']['title'], gy['biggest'].get('media_type'))} {gy['biggest']['title']} "
             f"({gy['biggest']['gb']} GB).")
    if cu.get("came_back"):
        cb = cu["came_back"]
        fact(f"Deleted, then back in the library anyway: {item(cb['title'], cb.get('media_type'))} {cb['title']}.")
    if cu.get("shield"):
        s = cu["shield"]
        line = f"Kept {s['overrides']} titles over the curator's objection"
        if s.get("top_reason"):
            line += f", most often for '{s['top_reason']}'"
        line += "."
        if s.get("fiercest"):
            fr = s["fiercest"]
            line += f" Most recent: {item(fr['title'])} {fr['title']} — the curator called it \"{fr['curator_stance']}\"."
        fact(line)
    if cu.get("most_debated"):
        d = cu["most_debated"]
        fact(f"Most debated: {item(d['title'], d.get('media_type'))} {d['title']}, {d['messages']} "
             f"of your messages, ended {d['outcome']}.")
    for pr in cu.get("principles") or []:
        fact(f"New curation principle you established: \"{pr[:160]}\".")
    if cu.get("dust_collector"):
        d = cu["dust_collector"]
        uid = pick(d["title"], d.get("media_type"))
        fact(f"Dust collector {uid} {d['title']}: {d['gb']} GB on disk, never played by you.")
    for la in f.get("look_ahead") or []:
        uid = pick(la["title"], la.get("media_type"), la.get("poster"), la.get("year"),
                   la.get("reason"))
        line = f"Owned, unwatched pick {uid} {la['title']}"
        if la.get("year"):
            line += f" ({la['year']})"
        if la.get("reason"):
            line += f": {la['reason']}"
        fact(line + ".")
    dr = f.get("drift") or {}
    if dr:
        fact(f"Taste drift against your own past: {dr['label']}.")
        for cl in dr.get("clusters") or []:
            clusters[cl["id"]] = cl
            fact(f"Cluster {cl['id']} around {', '.join(cl['top_titles'])}: {_pct(cl['share'])}% now, "
                 f"{_pct(cl['share_before'])}% before ({cl['trend']}).")

    c = f.get("court") or {}
    if c:
        fact(f"Debates decided: {c['decided']} ({c['kept']} kept, {c['deleted']} deleted, "
             f"{c['overrides']} kept over the curator's objection); you won {c['won']}, "
             f"the curator won {c['lost']}.")
        if c.get("boldest_keep"):
            b = c["boldest_keep"]
            fact(f"Boldest keep: {item(b['title'], b.get('media_type'))} {b['title']}, which the judge "
                 f"was {b['score']}% sure should go ({c['defiant']} kept at 80% or more).")
        if c.get("talked_into"):
            t = c["talked_into"]
            fact(f"The curator talked you into deleting {item(t['title'], t.get('media_type'))} "
                 f"{t['title']} after {t['turns']} of your messages.")
        if c.get("talked_out_of"):
            t = c["talked_out_of"]
            fact(f"You talked the curator out of deleting {item(t['title'], t.get('media_type'))} {t['title']}.")
    v = f.get("velocity") or {}
    if v:
        grew = {"hoarder": "the server grew", "pruner": "the server got lighter"}.get(v.get("verdict"), "in balance")
        fact(f"Server: {v['gb_in']} GB arrived, {v['gb_out']} GB left ({grew}).")
    t = f.get("time_to_watch") or {}
    if t:
        lo = t["longest"]
        fact(f"New titles waited a median {t['median_days']} days before the first play; longest "
             f"{item(lo['title'], lo.get('media_type'))} {lo['title']}, {lo['days']} days; "
             f"{_pct(t['same_week_share'])}% played within a week of arriving.")
    for role, x in (f.get("auteurs") or {}).items():
        refs = ", ".join(f"{item(n)} {n}" for n in x["titles"][:3])
        fact(f"Most-watched {role}: {x['name']}, {x['count']} titles, {x['hours']} hours ({refs}).")
    from src.services.wrapup_insights import mine, sheet_block
    worth = sheet_block(mine(f))

    traits = (f.get("traits") or [])[:3]
    sheet = "\n".join(facts)
    if worth:
        sheet += "\n\n" + worth
    if traits:
        sheet += "\n\nTRAITS (pick one as archetype_trait): " + "; ".join(
            f"{tr['key']} ({tr['evidence']})" for tr in traits)
    allowed = numbers_in(sheet)
    return sheet, {"facts": {x.split(":", 1)[0] for x in facts}, "items": items,
                   "picks": picks, "clusters": clusters, "numbers": allowed,
                   "traits": [tr["key"] for tr in traits]}


def finish_story(story: dict, idx: dict) -> dict:
    """What the UI needs next to the story: every ref resolved to its title and
    artwork, so the page never looks a title up by the model's spelling."""
    return {**story, "refs": {**idx["items"], **idx["picks"]},
            "clusters": {k: {"top_titles": v.get("top_titles")} for k, v in idx["clusters"].items()}}


# ── the deterministic stand-in ──────────────────────────────────────────────

TRAIT_TITLES = {
    "night_owl": ("The Midnight Shift", "Most of it happened after the house went quiet."),
    "matinee": ("The Weekend Matinee", "Weekend afternoons did the heavy lifting."),
    "completionist": ("The Completionist", "Started it, finished it."),
    "sampler": ("The Sampler", "Plenty of first episodes, fewer second ones."),
    "scout": ("The Scout", "Mostly things you had never played before."),
    "loyalist": ("The Loyalist", "Old friends got most of the hours."),
    "archivist": ("The Archivist", "Your viewing age is older than your hardware."),
    "day_one": ("Day One", "If it came out this year, you were there."),
    "binger": ("The Binger", "One more episode was never one."),
    "highbrow": ("The Highbrow", "The acclaimed shelf did not gather dust."),
    "comfort_seeker": ("The Comfort Rewatcher", "Familiar ground, by choice."),
    "contrarian": ("The Contrarian", "Your favourites are not the crowd's."),
    "purger": ("The Purger", "The server is lighter for it."),
    "defender": ("The Defender", "Some titles stay because you said so."),
}


# The same archetypes in German - names of a way of watching, never of a
# person (stage 3.7: the stand-in speaks the story's language).
TRAIT_TITLES_DE = {
    "night_owl": ("Die Nachtschicht", "Das meiste lief, als das Haus schon still war."),
    "matinee": ("Die Wochenend-Matinee", "Die Wochenendnachmittage haben die Arbeit gemacht."),
    "completionist": ("Bis zum Abspann", "Angefangen, zu Ende geschaut."),
    "sampler": ("Die Kostprobe", "Viele erste Folgen, weniger zweite."),
    "scout": ("Auf Entdeckung", "Vor allem Dinge, die du noch nie gesehen hattest."),
    "loyalist": ("Alte Freunde", "Alte Bekannte bekamen die meisten Stunden."),
    "archivist": ("Das Archiv", "Dein Sehalter ist älter als deine Hardware."),
    "day_one": ("Ab Tag eins", "Kam es dieses Jahr heraus, warst du dabei."),
    "binger": ("Noch eine Folge", "Eine Folge mehr war nie nur eine."),
    "highbrow": ("Das gute Regal", "Das preisgekrönte Regal hat keinen Staub angesetzt."),
    "comfort_seeker": ("Vertrautes Terrain", "Bekannter Boden, ganz bewusst."),
    "contrarian": ("Gegen den Strom", "Deine Lieblinge sind nicht die der Masse."),
    "purger": ("Frühjahrsputz", "Der Server ist leichter dafür."),
    "defender": ("Die Verteidigung", "Manche Titel bleiben, weil du es gesagt hast."),
}
_NO_TRAIT = {"en": ("Your Period in Review", "What you played, told plainly."),
             "de": ("Dein Rückblick", "Was lief, schlicht erzählt.")}
_FALLBACK = {
    "en": {"where": "Where the hours went", "led": "{title} led the period",
           "took": "{title}: {hours} hours over {plays} plays.",
           "rest": "The rest of the shelf", "rotation": "Also in heavy rotation",
           "next": "Next, if you feel like it: {title}."},
    "de": {"where": "Wohin die Stunden gingen", "led": "{title} vorne",
           "took": "{title}: {hours} Stunden in {plays} Wiedergaben.",
           "rest": "Der Rest des Regals", "rotation": "Auch oft gelaufen",
           "next": "Als Nächstes, wenn du magst: {title}."},
}


def trait_title(key: Optional[str], lang: str = "en") -> tuple:
    """(title, subhead) of the archetype for ``key`` in ``lang`` (en/de)."""
    table = TRAIT_TITLES_DE if lang == "de" else TRAIT_TITLES
    return table.get(key) or _NO_TRAIT.get(lang) or _NO_TRAIT["en"]


def fallback_story(f: dict, idx: dict, lang: str = "en") -> dict:
    """The same shape, written from the facts alone: archetype from the
    strongest trait, chapters from the top titles, every sentence a fact,
    in the story's language."""
    from src.services.wrapup_claims import num
    tx = _FALLBACK.get(lang) or _FALLBACK["en"]
    traits = f.get("traits") or []
    key = traits[0]["key"] if traits else None
    title, sub = trait_title(key, lang)
    by_title = {v["title"]: k for k, v in idx["items"].items()}
    top = f.get("top") or []
    chapters = []
    if top:
        refs = [by_title[t["title"]] for t in top[:2] if t["title"] in by_title]
        lead = top[0]
        chapters.append({"title": tx["where"], "kicker": tx["led"].format(title=lead["title"]),
                         "commentary": tx["took"].format(title=lead["title"], hours=num(lead["hours"], lang),
                                                         plays=num(lead["plays"], lang)),
                         "item_refs": refs, "fact_refs": []})
    rest = [by_title[t["title"]] for t in top[2:5] if t["title"] in by_title]
    if rest:
        chapters.append({"title": tx["rest"], "kicker": tx["rotation"],
                         "commentary": ", ".join(idx["items"][r]["title"] for r in rest) + ".",
                         "item_refs": rest, "fact_refs": []})
    pick = next(iter(idx["picks"]), None)
    hook = None
    if pick:
        hook = {"challenge": tx["next"].format(title=idx["picks"][pick]["title"]),
                "item_ref": pick, "fact_refs": []}
    return {"archetype_title": title, "archetype_subhead": sub, "archetype_trait": key,
            "era_chapters": chapters, "roast_and_toast": None, "look_ahead_hook": hook,
            "cluster_names": [], "share_line": title}


# ── the background task ─────────────────────────────────────────────────────

def _voice(user_id: int, cards: list) -> tuple:
    """(language, quotes): the user's language - their setting under
    Settings → Account, else the one they write to the curator in
    (services/user_language, UX design record 3.8) - and, unless they turned
    it off, their own words from the debates about the cards' titles.
    Blocking."""
    from src.database.connection import get_db_session
    from src.services.user_language import user_language
    from src.services.wrapup_writer import quotes_allowed, user_quotes
    lang = user_language(user_id)
    with get_db_session() as db:
        titles = list(dict.fromkeys(r for c in cards for r in c.get("refs") or []))
        quotes = user_quotes(db, user_id, titles) if quotes_allowed(user_id) else []
    return lang, quotes


async def generate_wrapup(user_id: int, scope: str, period_key: str, is_admin: bool, task,
                          ahead: bool = False) -> None:
    """Facts → drift → artwork → story → checks → stored. Reports each phase
    to the task monitor (the page's ticker reads it)."""
    from src.database.runner import run_read, run_write
    from src.routers.wrapup import attach_posters
    from src.services.task_monitor import task_monitor
    from src.services.wrapup_facts import build_wrapup_facts, taste_drift, taste_river
    from src.services.wrapup_insights import MAX_CARDS, mine
    from src.services.wrapup_store import load, save_error, save_facts, save_story
    from src.services.wrapup_writer import write

    def step(i):
        task_monitor.update(task, processed=i, message=PHASES[i])

    try:
        step(0)
        facts = await run_read(build_wrapup_facts, user_id, scope, period_key, is_admin=is_admin)
        step(1)
        if facts.get("empty") or not facts.get("eligible"):
            task_monitor.skip(task, "not enough played in this period yet")
            return
        if ahead and _unmoved(await run_read(load, user_id, scope, period_key), facts):
            # written ahead (the nightly pass), and nothing was played since:
            # the story the member knows stays - no curator call for it
            task_monitor.skip(task, "the numbers did not move")
            return
        step(2)
        drift = await taste_drift(user_id, scope, period_key)
        if drift:
            facts["drift"] = drift
        river = await taste_river(user_id, scope, period_key)
        if river:
            facts["river"] = river
        step(3)
        await attach_posters(facts)
        await run_write(save_facts, user_id, scope, period_key, facts)
        step(4)
        sheet, idx = render_fact_sheet(facts)
        # A week or a month tells a mini story: its strongest few cards.
        limit = MINI_STORY_CARDS if period_key.startswith(("week:", "month:")) else MAX_CARDS
        cards = mine(facts, limit=limit)
        lang, quotes = await run_read(_voice, user_id, cards)
        if lang != "en":
            # the same cards, said in the story's language for the editor and the writer
            cards = mine(facts, limit=limit, lang=lang)
        story, source, model = await write(facts, sheet, idx, cards, quotes=quotes, lang=lang)
        step(5)
        if story is None:
            logger.info("[wrapup] %s/%s/%s: deterministic story (%s)", user_id, scope, period_key, source)
            story, source = fallback_story(facts, idx, lang), "fallback"
        # the language it is written in: the page offers a rewrite once the
        # user's language is another (routers/wrapup "story_lang")
        done = {**finish_story(story, idx), "lang": lang}
        await run_write(save_story, user_id, scope, period_key, facts["facts_hash"], done, source, model)
        task_monitor.done(task, "Wrap-up written" if source != "fallback" else "Wrap-up written without the curator")
    except Exception as e:                  # a task must never die silently
        logger.warning("[wrapup] generation failed for %s/%s/%s: %s", user_id, scope, period_key, e)
        try:
            await run_write(save_error, user_id, scope, period_key, str(e))
        except Exception as e2:
            logger.warning("[wrapup] could not record the error: %s", e2)
        task_monitor.error(task, str(e)[:200])


def _unmoved(row: Optional[dict], facts: dict) -> bool:
    """Whether the stored story is the curator's own, in the current format,
    and written for exactly these numbers. Pure."""
    from src.services.wrapup_writer import STORY_FMT
    story = (row or {}).get("story") or {}
    return bool(story and row.get("story_source") != "fallback" and story.get("fmt", 1) >= STORY_FMT
                and row.get("story_hash") == facts.get("facts_hash"))


# ── "Ask your wrap-up": the chat thread's hidden context ───────────────────

def wrapup_discussion_block(facts: dict, story: Optional[dict]) -> str:
    """The discuss-context block for a chat thread about one wrap-up: its fact
    sheet and what the page said. The chat answers from these numbers."""
    sheet, _ = render_fact_sheet(facts)
    block = ("[CURRENT DISCUSSION CONTEXT]\n"
             "The user is looking at their wrap-up and wants to talk about it.\n"
             "WRAP-UP FACTS (computed from their own history — the only numbers you may quote):\n"
             f"{sheet}\n")
    if story:
        block += "WHAT THE PAGE SAYS:"
        if story.get("archetype_title"):
            block += f" archetype \"{story['archetype_title']}\""
        if story.get("archetype_subhead"):
            block += f" — {story['archetype_subhead']}"
        block += "\n"
        # a story borrowed for one medium has slides and no chapters of its own
        chapters = story.get("era_chapters") or [{"title": s.get("headline"), "commentary": s.get("text")}
                                                 for s in story.get("slides") or []]
        for c in chapters:
            block += f"  Chapter \"{c.get('title', '')}\": {c.get('commentary', '')}\n"
        rt = story.get("roast_and_toast") or {}
        if rt:
            block += f"  Roast: {rt.get('roast', '')}\n  Toast: {rt.get('toast', '')}\n"
    block += ("Answer their questions from these facts. If they ask for a number that is not "
              "here, say the wrap-up does not have it rather than estimating one. You may "
              "disagree with what the page said — it was your own first draft.\n")
    return block


# ── the season: written ahead, so the page opens with a story ──────────────

_REFRESH_DAYS = 7


# The month a "Your month is ready" card offers: written in its first days.
MONTH_STORY_DAYS = 7
# A week's or a month's story is a mini story: the strongest few cards.
MINI_STORY_CARDS = 5


def due_wrapups(row_for, now=None, local=None, zone=None) -> list:
    """(scope, period) pairs worth writing ahead for one user, given
    ``row_for(scope, period)`` → the stored row or None. The rolling month is
    kept at most a week old; in the first MONTH_STORY_DAYS days of a month on
    the member's clock the month just ended is written once, a mini story
    for "Your month is ready"; from 1 December the current year is written
    (and refreshed weekly while it fills), and in the first two weeks of
    January the closed year once more, so the final version covers every
    day.

    "Once" means once by the curator: a stand-in story (``story_source``
    fallback - the curator was away, a game started) does not count as
    written, so the next run tries again while the window lasts. "Written
    after the 1st" compares ``story_at`` (UTC) with the member's local
    midnight of the 1st in UTC. ``zone`` (the member's) gives both clocks;
    without it ``local`` is the member's wall clock and the offset is taken
    from it."""
    from datetime import datetime, timedelta
    now = now or datetime.utcnow()
    if zone is not None:
        from src.services.user_time import to_local, to_utc
        local = to_local(now, zone)

        def utc_of(wall):
            return to_utc(wall, zone)
    else:
        local = local or now
        offset = timedelta(minutes=round((local - now).total_seconds() / 60))

        def utc_of(wall):
            return wall - offset
    out = []

    def stale(row, written_after=None):
        if not row or not row.get("story"):
            return True
        try:
            at = datetime.fromisoformat(row["story_at"])
        except (TypeError, ValueError):
            return True
        from src.services.wrapup_writer import STORY_FMT
        if (row.get("story") or {}).get("fmt", 1) < STORY_FMT:
            return True             # written before the renderings came as a choice
        if written_after is not None:
            return at < written_after or row.get("story_source") == "fallback"
        # At most a week old - and no sooner. "Or the numbers moved" was here
        # too: a rolling window's numbers move every day, so the weekly story
        # was written every night (audit 2026-12-03). The pass itself leaves a
        # story alone whose numbers did not move (generate_wrapup).
        return now - at > timedelta(days=_REFRESH_DAYS)

    if stale(row_for("all", "30d")):
        out.append(("all", "30d"))
    if local.day <= MONTH_STORY_DAYS:
        y, m = (local.year, local.month - 1) if local.month > 1 else (local.year - 1, 12)
        month = f"month:{y}-{m:02d}"
        if stale(row_for("all", month), written_after=utc_of(datetime(local.year, local.month, 1))):
            out.append(("all", month))
    if local.month == 12 and stale(row_for("all", f"year:{local.year}")):
        out.append(("all", f"year:{local.year}"))
    if local.month == 1 and local.day <= 14:
        closed = f"year:{local.year - 1}"
        if stale(row_for("all", closed), written_after=utc_of(datetime(local.year, 1, 1))):
            out.append(("all", closed))
    return out


async def pregenerate_all(task=None) -> bool:
    """Custodian task: write the due wrap-ups of every active user in the
    background (one at a time — each is a curator call). A user who is
    writing one by hand right now is skipped for that wrap-up."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.database.runner import run_read
    from src.services.task_monitor import task_monitor
    from src.services.wrapup_store import load

    def _users():
        with get_db_session() as db:
            return [(u.id, bool(u.is_admin), u.plex_username)
                    for u in db.query(User).filter(User.is_active == True).all()]  # noqa: E712

    def _due(uid):
        from src.services.user_time import user_zone_by_id
        return due_wrapups(lambda scope, period: load(uid, scope, period), zone=user_zone_by_id(uid))

    ok = True
    users = await run_read(_users)
    for i, (uid, admin, name) in enumerate(users):
        for scope, period in await run_read(_due, uid):
            tid = f"wrapup-{uid}-{scope}-{period}"
            if any(t["id"] == tid for t in task_monitor.get_running()):
                continue
            if task is not None:
                task_monitor.update(task, processed=i, total=len(users),
                                    message=f"Writing {name}'s wrap-up ({period})…")
            sub = task_monitor.create(f"Wrap-up: {scope} · {period}", "wrapup",
                                      total=len(PHASES), task_id=tid)
            task_monitor.start(sub)
            await generate_wrapup(uid, scope, period, admin, sub, ahead=_weekly(period))
            if sub.status.value == "error":
                ok = False
    return ok


def _weekly(period: str) -> bool:
    """The periods the pass refreshes week by week (the rolling month, the
    year while it fills): only these may keep an unmoved story. A month or a
    year just closed is written once more whatever its numbers. Pure."""
    return period == "30d" or period.startswith("year:")


WARM_SCOPES = ("all", "anime", "show", "movie", "music")


def warm_periods(local) -> list:
    """The periods a member opens most: the last 30 days (where the page
    opens), this year, the month just ended (its card and the bell's "your
    month is ready") - and in January the year just closed, which is the one
    everybody opens then. Pure."""
    from datetime import timedelta
    prev = local.replace(day=1) - timedelta(days=1)
    out = ["30d", f"year:{local.year}", f"month:{prev.year}-{prev.month:02d}"]
    if local.month == 1:
        out.append(f"year:{local.year - 1}")
    return out


async def warm_all(task=None) -> bool:
    """Custodian task: every active member's most opened periods made ready
    (warm). No curator call - it runs while a game holds the card, which the
    stories written ahead cannot."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.database.runner import run_read
    from src.services.task_monitor import task_monitor

    def _users():
        with get_db_session() as db:
            return [(u.id, bool(u.is_admin)) for u in db.query(User).filter(User.is_active == True).all()]  # noqa: E712
    users = await run_read(_users)
    for i, (uid, admin) in enumerate(users):
        if task is not None:
            task_monitor.update(task, processed=i, total=len(users))
        await warm(uid, admin)
    # the next songs' loudness and album year, for "your sound" (services/wrapup_sonic)
    from src.services import wrapup_sonic
    await wrapup_sonic.collect()
    return True


async def warm(uid: int, admin: bool) -> None:
    """Facts and soundtrack of the periods a member opens most, for every
    medium, ready before they open them: the anime tab used to compute its
    facts, ask the media server and fetch its pictures at the first tap -
    minutes on a busy server (owner, 2026-12-03). Never raises."""
    from datetime import datetime
    from types import SimpleNamespace

    from src.database.runner import run_read
    from src.routers.wrapup import current_facts
    from src.services import wrapup_sound as ws
    from src.services.user_time import to_local, user_zone_by_id
    try:
        local = to_local(datetime.utcnow(), await run_read(user_zone_by_id, uid))
    except Exception:   # noqa: BLE001 - no zone: the server's clock
        local = datetime.now()
    who = SimpleNamespace(id=uid, is_admin=admin)
    try:
        from src.services.wrapup_facts import available
        mine = set((await run_read(available, uid)).get("scopes") or WARM_SCOPES)
    except Exception:   # noqa: BLE001 - not known: every medium
        mine = set(WARM_SCOPES)
    for period in warm_periods(local):
        for scope in WARM_SCOPES:
            if scope not in mine:
                continue            # a medium the member never played has no tab
            try:
                facts, _row = await current_facts(who, scope, period)
                if facts and not facts.get("empty"):
                    await ws.plan_for(uid, scope, period, fresh=True)
            except Exception as e:   # noqa: BLE001 - the member opens it cold, no worse
                logger.debug("[wrapup] warm %s/%s for %s: %s", scope, period, uid, e)


# ── one medium out of the all-media story ───────────────────────────────────

def slice_story(story: dict | None, scope: str) -> dict | None:
    """The all-media story told for one medium, without writing a new one:
    the curator's slides whose titles are of that medium, and the pick to
    end on if it is. The archetype and the roast and toast speak of the
    whole period, so they stay out. None when no slide is left. Pure."""
    from src.services.wrapup_facts import scope_types
    if not story or story.get("version") != 2 or scope == "all":
        return None
    types = set(scope_types(scope))
    refs = story.get("refs") or {}

    def ours(ref_ids):
        kinds = [(refs.get(r) or {}).get("media_type") for r in ref_ids or []]
        return bool(kinds) and any(k in types for k in kinds)
    # A slide's own medium first (the card's: a ritual, a night series, a mood
    # name no title the fact sheet numbered, and were in no medium's tab);
    # the media of its titles for a slide written before it carried one.
    slides = [s for s in story.get("slides") or []
              if (s.get("media_type") in types if s.get("media_type") else ours(s.get("item_refs")))]
    if not slides:
        return None
    hook = story.get("look_ahead_hook")
    return {"version": 2, "slides": slides, "refs": refs, "lang": story.get("lang"),
            "look_ahead_hook": hook if hook and ours([hook.get("item_ref")]) else None,
            "sliced_from": "all"}
