"""Curatarr — the insight miner: which facts are worth saying, and why.

The v1 fact sheet handed the curator ~40 equally weighted lines: nothing told
it that a 9-vs-6.4 contrarian gap is remarkable and "peak hour 21:00" is not,
and every tile rendered because data existed, not because it was
interesting. The miner turns the facts (services/wrapup_facts) into ranked
claim cards:

    {"id": "I03", "kind": "contrast", "slide": "twist", "score": 0.82,
     "claim": "You rated The Bear 9; the community gives it 6.4 (2,100 votes).",
     "why": "the widest gap between you and everyone else this period",
     "values": {...}, "say": {"gap": ["2.6 points", "two and a half points"]},
     "refs": ["The Bear"]}

* ``score`` (0..1) is how much the fact surprises: distance from what is
  usual, specificity (it names a title, a day, a person), and contrast (two
  facts pulling apart). Below ``FLOOR`` a card is dropped — a quiet period
  gets a shorter story, not padding.
* ``say`` holds the approved renderings of each number, rounding included
  ("58.3 hours" → "58 hours", "nearly 60 hours", "two and a half days"):
  the writer may round, from this list. The fact sheet carries them, so the
  number check accepts them.
* ``why`` says in plain words what makes it interesting — exactly what the
  flat sheet withheld.
* ``slide`` is the story beat the card belongs to (services/wrapup_story's
  arc): open, reveal, rhythm, moment, twist, court, balance, identity, music.

Pure: facts in, cards out; nothing is read or written.
"""
import contextvars
from typing import Optional

FLOOR = 0.35
MAX_CARDS = 12

_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven",
          8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}
_FRACTIONS = ((0.25, "a quarter"), (1 / 3, "a third"), (0.5, "half"),
              (2 / 3, "two thirds"), (0.75, "three quarters"))


# ── renderings ───────────────────────────────────────────────────────────────
# In the story's language: ``mine(facts, lang=...)`` sets it for the miners
# below, so the editor and the writer of a German story read "41,6 Stunden",
# "zwei von fünf", "735 Tage" - an English rendering in the brief was copied
# into the German text ("11.9 hours", "8 episodes"). English is the default
# and reads exactly as before.
_LANG: contextvars.ContextVar = contextvars.ContextVar("wrapup_lang", default="en")
_WORDS_DE = {1: "ein", 2: "zwei", 3: "drei", 4: "vier", 5: "fünf", 6: "sechs", 7: "sieben", 8: "acht",
             9: "neun", 10: "zehn", 11: "elf", 12: "zwölf"}
_FRACTIONS_DE = ((0.25, "ein Viertel"), (1 / 3, "ein Drittel"), (0.5, "die Hälfte"),
                 (2 / 3, "zwei Drittel"), (0.75, "drei Viertel"))
_NOUNS_DE = {"plays": "Wiedergaben", "episodes": "Folgen", "titles": "Titel", "weeks": "Wochen",
             "replays": "Wiederholungen", "votes": "Stimmen", "days": "Tage", "day": "Tag",
             "points": "Punkte", "hours": "Stunden", "months": "Monate", "years": "Jahre"}


def _de() -> bool:
    return _LANG.get() == "de"


def _fmt(x) -> str:
    """58.3 → '58.3' ('58,3'), 20.0 → '20', 2100 → '2,100' ('2.100')."""
    from src.services.wrapup_claims import num
    return num(x, "de" if _de() else "en")


def _int(n: int) -> str:
    return f"{n:,}".replace(",", ".") if _de() else f"{n:,}"


def say_count(n, noun: str = "") -> list:
    n = int(n or 0)
    if _de():
        if noun == "times":
            return [f"{_int(n)}-mal"] + ([f"{_WORDS_DE[n]}mal"] if n in _WORDS_DE and n > 1 else [])
        word = _NOUNS_DE.get(noun, noun)
        tail = f" {word}" if word else ""
        return [f"{_int(n)}{tail}"] + ([f"{_WORDS_DE[n]}{tail}"] if n in _WORDS_DE and n > 1 else [])
    tail = f" {noun}" if noun else ""
    out = [f"{n:,}{tail}"]
    if n in _WORDS:
        out.append(f"{_WORDS[n]}{tail}")
    return out


def say_hours(h) -> list:
    """58.3 → 58.3 hours, 58 hours, nearly 60 hours, two and a half days
    (German: 58,3 Stunden, 58 Stunden, fast 60 Stunden, zweieinhalb Tage)."""
    h = float(h or 0)
    de = _de()
    unit = " Stunden" if de else " hours"
    out = [f"{_fmt(round(h, 1))}{unit}"]
    if h >= 2:
        out.append(f"{_int(round(h))}{unit}")
    if h >= 10:
        up, down = (int(h // 10) + 1) * 10, int(h // 10) * 10
        if up - h <= 3:
            out.append(f"{'fast' if de else 'nearly'} {_int(up)}{unit}")
        elif h - down <= 3 and down:
            out.append(f"{'gut' if de else 'just over'} {_int(down)}{unit}")
    if h >= 48:
        days = h / 24
        half = round(days * 2) / 2
        whole = int(half)
        if de:
            words = _WORDS_DE.get(whole, _int(whole))
            out.append(f"{words}einhalb Tage" if half % 1 else f"{words} volle Tage")
        else:
            words = _WORDS.get(whole, f"{whole:,}")
            out.append(f"{words} and a half days" if half % 1 else f"{words} full days")
    elif 1.5 <= h < 2.25:
        out.append("etwa zwei Stunden" if de else "about two hours")
    return list(dict.fromkeys(out))


def say_minutes(m) -> list:
    m = int(m or 0)
    de = _de()
    out = [f"{m} {'Minuten' if de else 'minutes'}"]
    if m >= 90:
        h = m / 60
        unit = "Stunden" if de else "hours"
        out.append(f"{'fast' if de else 'nearly'} {int(h) + 1} {unit}" if (int(h) + 1) * 60 - m <= 10
                   else f"{_fmt(round(h, 1))} {unit}")
    return out


def say_share(x) -> list:
    """0.42 → 42%, two in five; 0.5 → half (German: 42 %, zwei von fünf, die Hälfte)."""
    x = float(x or 0)
    de = _de()
    out = [f"{round(x * 100)}{' %' if de else '%'}"]
    for v, words in (_FRACTIONS_DE if de else _FRACTIONS):
        if abs(x - v) <= 0.03:
            out.append(words)
            break
    else:
        for d in (5, 10):
            n = round(x * d)
            if 0 < n < d and abs(x - n / d) <= 0.02:
                if de:
                    out.append(f"{_WORDS_DE.get(n, n) if n > 1 else 'eins'} von {_WORDS_DE.get(d, d)}")
                else:
                    out.append(f"{_WORDS.get(n, n)} in {_WORDS.get(d, d)}")
                break
    return out


def say_days(d) -> list:
    d = int(d or 0)
    de = _de()
    out = say_count(d, "days" if d != 1 else "day")
    words = _WORDS_DE if de else _WORDS
    if d > 365:
        # "over" what it really is over: 330 days were "over a year" and 600
        # days "over one years" (audit 2026-12-03)
        years = d // 365
        if de:
            out.append("über ein Jahr" if years < 2 else f"über {words.get(years, years)} Jahre")
        else:
            out.append("over a year" if years < 2 else f"over {words.get(years, years)} years")
    elif d >= 50:
        out.append(f"{words.get(round(d / 30), round(d / 30))} {'Monate' if de else 'months'}")
    elif d >= 14:
        out.append(f"{words.get(round(d / 7), round(d / 7))} {'Wochen' if de else 'weeks'}")
    return list(dict.fromkeys(out))


def say_gb(gb) -> list:
    gb = float(gb or 0)
    out = [f"{_fmt(round(gb, 1))} GB"]
    if gb >= 1000:
        out.append(f"{_fmt(round(gb / 1024, 1))} TB")
    elif gb >= 10:
        out.append(f"{_int(round(gb))} GB")
    return list(dict.fromkeys(out))


def say_score(x) -> list:
    return [f"{_fmt(round(float(x), 1))}/10", _fmt(round(float(x), 1))]


def say_points(gap) -> list:
    if _de():
        return [f"{_fmt(gap)} Punkte"] + (["zweieinhalb Punkte"] if 2.4 <= gap <= 2.6 else [])
    return [f"{_fmt(gap)} points"] + (["two and a half points"] if 2.4 <= gap <= 2.6 else [])


# ── the miners ───────────────────────────────────────────────────────────────

def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _card(kind, slide, score, key, slots, why, values=None, say=None, refs=None,
          media_type: Optional[str] = None, private: bool = False) -> dict:
    """``key`` names the fact and ``slots`` hold its parts: the claim is
    rendered from them (services/wrapup_claims), in English for the editor
    and in the story's language for a slide the writer could not write.
    ``private``: the claim names something the household named itself (a
    device: "the Living Room TV", "Anna's iPad") - fine on the member's own
    screen, never on a share image (wrapup_story.js)."""
    from src.services.wrapup_claims import render, why as why_in
    refs = [r for r in (refs or []) if r]
    # specificity: a card that names something beats one that does not
    score = _clamp(score + (0.08 if refs else 0))
    card = {"kind": kind, "slide": slide, "score": round(score, 2), "key": key, "slots": slots,
            "claim": render(key, slots, _LANG.get()), "why": why_in(key, slots, _LANG.get(), why), "values": values or {}, "say": say or {}, "refs": refs,
            "media_type": media_type}
    if private:
        card["private"] = True
    return card


def _tempo(f) -> list:
    t, out = f.get("tempo") or {}, []
    if not t:
        return out
    h = t.get("hours") or 0
    prev = t.get("prev_hours")
    if prev:
        delta = (h - prev) / prev
        if abs(delta) >= 0.25:
            up = delta > 0
            out.append(_card(
                "contrast", "open", 0.35 + _clamp(abs(delta) / 2) * 0.5,
                "tempo_up" if up else "tempo_down", {"hours": h, "prev": prev, "change": abs(delta)},
                f"{'more' if up else 'less'} than the span before by {round(abs(delta) * 100)}%",
                {"hours": h, "prev_hours": prev, "delta": round(delta, 2)},
                {"hours": say_hours(h), "prev_hours": say_hours(prev),
                 "delta": say_share(abs(delta))}))
    night = (t.get("dayparts") or {}).get("night", 0)
    if night >= 0.25:
        out.append(_card("rhythm", "rhythm", 0.3 + night,
                         "night_share", {"share": night},
                         "most people's viewing ends before the night begins",
                         {"night": night}, {"night": say_share(night)}))
    streak = t.get("longest_streak_days") or 0
    if streak >= 5:
        out.append(_card("streak", "rhythm", 0.25 + _clamp(streak / 21) * 0.65,
                         "streak", {"days": streak},
                         "an unbroken run of days is effort made visible",
                         {"days": streak}, {"days": say_days(streak)}))
    bd = t.get("biggest_day") or {}
    active = t.get("active_days") or 0
    if bd and active >= 5 and h:
        ratio = (bd.get("hours") or 0) / (h / active)
        if ratio >= 2.5:
            out.append(_card("moment", "moment", 0.3 + _clamp((ratio - 2.5) / 5) * 0.5,
                             "big_day", {"date": bd["date"], "hours": bd["hours"], "plays": bd["plays"],
                                         "ratio": round(ratio)},
                             f"about {round(ratio)} times a usual day",
                             {"date": bd["date"], "hours": bd["hours"], "ratio": round(ratio, 1)},
                             {"hours": say_hours(bd["hours"]), "ratio": say_count(round(ratio), "times")}))
    return out


def _top(f) -> list:
    t, top = f.get("tempo") or {}, f.get("top") or []
    if not top or not t.get("hours"):
        return []
    first = top[0]
    share = (first.get("hours") or 0) / t["hours"]
    lead = share / max(0.01, (top[1]["hours"] / t["hours"]) if len(top) > 1 else 0.01)
    return [_card("superlative", "reveal", 0.35 + _clamp(share * 1.5) * 0.4 + _clamp((lead - 1) / 4) * 0.2,
                  "top_title_clear" if len(top) == 1 or lead >= 2 else "top_title",
                  {"title": first["title"], "hours": first["hours"], "share": share,
                   "runner_up": top[1]["title"] if len(top) > 1 and lead >= 2 else None},
                  "the title that owned the period" + (f", well clear of {top[1]['title']}"
                                                       if len(top) > 1 and lead >= 2 else ""),
                  {"hours": first["hours"], "share": round(share, 2), "plays": first.get("plays")},
                  {"hours": say_hours(first["hours"]), "share": say_share(share)},
                  [first["title"]], first.get("media_type"))]


def _binge(f) -> list:
    b, out = f.get("binge") or {}, []
    s = b.get("deepest_sitting")
    if s:
        out.append(_card("streak", "moment", 0.25 + _clamp(s["episodes"] / 12) * 0.6,
                         "binge", {"episodes": s["episodes"], "series": s["series"], "date": s["date"]},
                         "one more episode, again and again", {"episodes": s["episodes"]},
                         {"episodes": say_count(s["episodes"], "episodes")},
                         [s["series"]], s.get("media_type")))
    return out


def _contrasts(f) -> list:
    out = []
    c = f.get("contrarian")
    if c:
        gap = c.get("gap") or 0
        rated = c.get("basis") == "rated"
        out.append(_card("contrast", "twist", (0.3 + _clamp(gap / 3.5) * 0.6) * (1 if rated else 0.7),
                         "contrarian_rated" if rated else "contrarian_rewatched",
                         {"title": c["title"], "you": c["you"], "community": c["community"], "votes": c["votes"]},
                         "the widest gap between you and everyone else",
                         {"you": c["you"], "community": c["community"], "gap": gap},
                         {"community": say_score(c["community"]),
                          "gap": say_points(gap),
                          "votes": say_count(c["votes"], "votes")},
                         [c["title"]], c.get("media_type")))
    d = f.get("dismissal")
    if d:
        out.append(_card("contrast", "twist", 0.45 + _clamp((d["community"] - 7.8) / 1.2) * 0.4,
                         "dismissal", {"title": d["title"], "how": d["how"], "community": d["community"]},
                         "acclaim did not keep you there", {"community": d["community"]},
                         {"community": say_score(d["community"])}, [d["title"]], d.get("media_type")))
    cf = f.get("comfort")
    if cf and (cf.get("replays") or 0) >= 3:
        out.append(_card("confession", "moment", 0.25 + _clamp(cf["replays"] / 8) * 0.5,
                         "comfort_replays", {"title": cf["title"], "replays": cf["replays"]},
                         "a comfort title says more than a top list", {"replays": cf["replays"]},
                         {"replays": say_count(cf["replays"], "replays")},
                         [cf["title"]], cf.get("media_type")))
    return out


def _court(f) -> list:
    c, out = f.get("court") or {}, []
    if not c:
        return out
    bk = c.get("boldest_keep")
    # the keep that was played afterwards tells this one too, and better
    if bk and bk["title"] != (c.get("vindicated") or {}).get("title"):
        out.append(_card("court", "court", 0.55 + _clamp((bk["score"] - 80) / 20) * 0.35,
                         "court_keep", {"score": bk["score"], "title": bk["title"]},
                         "you overruled the curator where it was surest",
                         {"score": bk["score"], "defiant": c.get("defiant")},
                         {"score": [f"{bk['score']}{' %' if _de() else '%'}"], "defiant": say_count(c.get("defiant"), "titles")},
                         [bk["title"]], bk.get("media_type")))
    if (c.get("won") or 0) + (c.get("lost") or 0) >= 2:
        won, lost = c.get("won", 0), c.get("lost", 0)
        out.append(_card("court", "court", 0.45 + _clamp(abs(won - lost) / 5) * 0.35,
                         "court_debates", {"won": won, "lost": lost},
                         "who usually wins the argument", {"won": won, "lost": lost},
                         {"won": say_count(won), "lost": say_count(lost)},
                         [x["title"] for x in (c.get("talked_out_of"), c.get("talked_into")) if x]))
    elif c.get("decided", 0) >= 3:
        out.append(_card("court", "court", 0.4,
                         "court_decided", {k: c[k] for k in ("decided", "kept", "deleted", "overrides")},
                         "the year's verdicts", {k: c[k] for k in ("decided", "kept", "deleted", "overrides")},
                         {k: say_count(c[k]) for k in ("decided", "kept", "deleted", "overrides")}))
    return out


def _balance(f) -> list:
    out = []
    v = f.get("velocity") or {}
    if v and (v.get("gb_in") or v.get("gb_out")):
        net = v.get("net_gb") or 0
        big = max(v.get("gb_in") or 0, v.get("gb_out") or 0) or 1
        verdict = v.get("verdict")
        out.append(_card("balance", "balance", 0.35 + _clamp(abs(net) / big) * 0.45,
                         "balance", {"gb_in": v["gb_in"], "gb_out": v["gb_out"],
                                     # the server, not the person: no "a hoarder", no "a pruner"
                                     "verdict": ("the server got lighter" if verdict == "pruner"
                                                 else "the server grew" if verdict == "hoarder" else "in balance")},
                         "what the server gained against what it lost",
                         {"gb_in": v["gb_in"], "gb_out": v["gb_out"], "net_gb": net},
                         {"gb_in": say_gb(v["gb_in"]), "gb_out": say_gb(v["gb_out"]),
                          "net_gb": say_gb(abs(net))},
                         [x["title"] for x in (v.get("biggest_in"), v.get("biggest_out")) if x]))
    t = f.get("time_to_watch") or {}
    if t:
        lo = t["longest"]
        out.append(_card("confession", "balance", 0.3 + _clamp(lo["days"] / 400) * 0.6,
                         "wait_longest", {"title": lo["title"], "days": lo["days"]},
                         "the longest anything sat in the queue",
                         {"days": lo["days"], "median_days": t["median_days"]},
                         {"days": say_days(lo["days"]), "median_days": say_days(t["median_days"])},
                         [lo["title"]], lo.get("media_type")))
        if t.get("same_week_share", 0) >= 0.6:
            out.append(_card("rhythm", "balance", 0.3 + (t["same_week_share"] - 0.6),
                             "same_week", {"share": t["same_week_share"]}, "no backlog: things are watched as they land",
                             {"share": t["same_week_share"]}, {"share": say_share(t["same_week_share"])}))
    return out


def _identity(f) -> list:
    out = []
    a = f.get("auteurs") or {}
    for role, label in (("director", "director"), ("studio", "studio"), ("actor", "face")):
        x = a.get(role)
        if x:
            out.append(_card("identity", "identity", 0.3 + _clamp((x["count"] - 1) / 4) * 0.4
                             + _clamp(x["hours"] / 40) * 0.2,
                             f"auteur_{role}", {"name": x["name"], "count": x["count"], "hours": x["hours"],
                                                "titles": x["titles"][:3]},
                             f"the {label} behind most of the hours",
                             {"count": x["count"], "hours": x["hours"]},
                             {"count": say_count(x["count"], "titles"), "hours": say_hours(x["hours"])},
                             x["titles"][:3]))
    d = f.get("drift") or {}
    if d.get("label") in ("shifting", "new direction"):
        out.append(_card("identity", "identity", 0.55 if d["label"] == "shifting" else 0.8,
                         "drift", {"label": d["label"]},
                         "the period did not look like the ones before it", {"drift": d.get("drift")}))
    river = [m for m in (f.get("river") or []) if m.get("similarity") is not None]
    if river:
        turn = min(river, key=lambda m: m["similarity"])
        if turn["similarity"] < 0.5:
            out.append(_card("moment", "identity", 0.45 + _clamp((0.5 - turn["similarity"]) / 0.5) * 0.4,
                             "taste_turn", {"month": turn["month"], "titles": turn["top_titles"][:2]},
                             "the month least like the one before it", {"month": turn["month"]},
                             refs=turn["top_titles"][:2]))
    ds = f.get("discovery") or {}
    if ds and (ds.get("new_share", 0.5) >= 0.7 or ds.get("new_share", 0.5) <= 0.2):
        new = ds["new_share"]
        out.append(_card("identity", "identity", 0.3 + abs(new - 0.5) * 0.6,
                         "discovery_new" if new >= 0.7 else "discovery_old", {"share": new},
                         "mostly titles that were new" if new >= 0.7 else "old friends got the hours",
                         {"new_share": new}, {"new_share": say_share(new)},
                         [ds.get("best_new")] if new >= 0.7 else None))
    return out


def _music(f) -> list:
    m, out = f.get("music") or {}, []
    r = m.get("on_repeat")
    if r:
        out.append(_card("moment", "music", 0.3 + _clamp(r["plays"] / 15) * 0.55,
                         "on_repeat", {"track": r["track"], "artist": r["artist"], "plays": r["plays"],
                                       "date": r["date"]},
                         "one track, on repeat, all day", {"plays": r["plays"]},
                         {"plays": say_count(r["plays"], "times")}, [r["artist"]], "music"))
    sk = m.get("most_skipped")
    if sk:
        out.append(_card("confession", "music", 0.35 + _clamp(sk["skips"] / 15) * 0.4,
                         "skipped", {"track": sk["track"], "artist": sk["artist"], "skips": sk["skips"]},
                         "the track you keep not wanting", {"skips": sk["skips"]},
                         {"skips": say_count(sk["skips"], "times")}, [sk["artist"]], "music"))
    return out


def _moods(f) -> list:
    mo = (f.get("music") or {}).get("moods") or {}
    parts = mo.get("by_daypart") or {}
    out = []
    day = [(p, parts[p]) for p in ("morning", "afternoon") if p in parts]
    late = [(p, parts[p]) for p in ("evening", "night") if p in parts]
    if day and late:
        (dp, dx), (lp, lx) = max(day, key=lambda x: x[1]["hours"]), max(late, key=lambda x: x[1]["hours"])
        if dx["mood"] != lx["mood"]:
            out.append(_card("contrast", "music", 0.4 + _clamp((dx["share"] + lx["share"]) / 2) * 0.4,
                             "moods_split", {"day": dp, "day_mood": dx["mood"], "late": lp, "late_mood": lx["mood"]},
                             "the same person, two soundtracks a day apart",
                             {"day_share": dx["share"], "late_share": lx["share"]},
                             {"day_share": say_share(dx["share"]), "late_share": say_share(lx["share"])},
                             media_type="music"))
    top = (mo.get("top_moods") or [None])[0]
    if top and top["share"] >= 0.3:
        out.append(_card("identity", "music", 0.25 + _clamp(top["share"]) * 0.45,
                         "top_mood", {"share": top["share"], "mood": top["mood"]},
                         "the mood the year kept coming back to", {"share": top["share"]},
                         {"share": say_share(top["share"])}, media_type="music"))
    return out


def _devices(f) -> list:
    n = (f.get("devices") or {}).get("night")
    if not n or n["share"] < 0.5:
        return []
    return [_card("rhythm", "rhythm", 0.3 + _clamp(n["share"]) * 0.4 + _clamp(n["hours"] / 50) * 0.15,
                  "device_night", {"player": n["player"], "share": n["share"], "hours": n["hours"]},
                  "where the late hours were spent", {"share": n["share"], "hours": n["hours"]},
                  {"share": say_share(n["share"]), "hours": say_hours(n["hours"])}, private=True)]


def _decades(f) -> list:
    """"Your 1980s": the decade that held the most hours, when it held a
    real share and is not simply this one (nostalgia is the news); the
    curator writes the line, from the decade and its leading titles."""
    e = f.get("eras") or {}
    shares, tops = e.get("decades") or {}, e.get("decade_top") or {}
    if len(shares) < 2:
        return []
    lead, share = max(shares.items(), key=lambda kv: kv[1])
    end_year = int(str((f.get("period") or {}).get("end") or "2026")[:4] or 2026)
    if share < 0.25 or lead == f"{end_year // 10 * 10}s":
        return []
    titles = tops.get(lead) or []
    return [_card("identity", "decades", 0.35 + _clamp((share - 0.25) / 0.5) * 0.45,
                  "decade_titled" if titles else "decade", {"decade": lead, "share": share, "titles": titles[:3]},
                  "a decade that is not this one held the most time",
                  {"decade": lead, "share": share}, {"share": say_share(share)}, titles[:3])]


def _narrative(f) -> list:
    """The narrative facts (services/wrapup_narrative) as cards: a ritual, a
    comfort genre, the month one title owned, the after-midnight series, the
    title it started with. Each claim is the fact, numbers and all; the
    writer phrases it, it adds none."""
    out = []
    r = f.get("ritual") or {}
    if r:
        out.append(_card("rhythm", "rhythm", 0.4 + _clamp(r["weeks"] / max(1, r["of_weeks"])) * 0.4,
                         "ritual_title" if r["title"] else "ritual_kind",
                         {"weekday": r["weekday"], "daypart": r["daypart"], "title": r["title"],
                          "kind": r["media_type"], "weeks": r["weeks"], "of_weeks": r["of_weeks"]},
                         "the same evening and the same thing, week after week - a ritual, not a habit",
                         {"weeks": r["weeks"], "of_weeks": r["of_weeks"], "hours": r["hours"]},
                         {"weeks": say_count(r["weeks"], "weeks"),
                          # the hours are of all those evenings together: alone,
                          # "just over 90 hours" read as one Sunday (owner, 2026-12-03)
                          "hours": [f"{x} {'über' if _de() else 'over'} {r['weeks']} "
                                    f"{'Wochen' if _de() else 'weeks'}" for x in say_hours(r["hours"])]},
                         [r["title"]] if r["title"] else [], r["media_type"]))
    cg = f.get("comfort_genre") or {}
    if cg:
        out.append(_card("identity", "identity", 0.35 + _clamp(cg["plays"] / 15) * 0.35,
                         "comfort_genre", {"genre": cg["genre"], "plays": cg["plays"], "titles": cg["titles"]},
                         "comfort with a shape: not one title but a kind of story",
                         {"plays": cg["plays"]}, {"plays": say_count(cg["plays"], "plays")}, cg["titles"]))
    months = f.get("of_the_month") or []
    if months:
        m = max(months, key=lambda x: (x["share"], x["hours"]))
        out.append(_card("superlative", "moment", 0.35 + _clamp((m["share"] - 0.35) / 0.5) * 0.45,
                         "of_the_month", {"month": m["month"], "title": m["title"], "share": m["share"],
                                          "hours": m["hours"]},
                         "one title that owned a whole month", {"share": m["share"], "hours": m["hours"]},
                         {"share": say_share(m["share"]), "hours": say_hours(m["hours"])},
                         [m["title"]], m["media_type"]))
    n = f.get("night_shift") or {}
    if n:
        out.append(_card("rhythm", "rhythm", 0.35 + _clamp(n["share"] - 0.5) * 0.6 + _clamp(n["plays"] / 30) * 0.1,
                         "night_shift", {"title": n["title"], "night_plays": n["night_plays"], "plays": n["plays"]},
                         "a series kept for the hours after everyone else stopped",
                         {"night_plays": n["night_plays"], "plays": n["plays"], "share": n["share"]},
                         {"night_plays": say_count(n["night_plays"], "plays"), "share": say_share(n["share"])},
                         [n["title"]], n["media_type"]))
    key = (f.get("period") or {}).get("key") or ""
    first = ((f.get("first_last") or {}).get("first")) or {}
    if first.get("title") and not key.startswith("week:") and key != "all":
        out.append(_card("moment", "open", 0.36, "first_title", {"title": first["title"]},
                         "the first thing played in the period", {}, {}, [first["title"]],
                         first.get("media_type")))
    return out


ALWAYS_SHARE = 0.8          # of the months with any play, for "always there" (the page uses the same)


def _years(f) -> list:
    """The year against the years before it (services/wrapup_years, kept in
    the facts' extras): who stayed, what was new, who was always there, what
    burned out in three weeks."""
    y, out = (f.get("extras") or {}).get("years") or {}, []
    s = y.get("staying")
    if s:
        out.append(_card("identity", "identity", 0.4 + _clamp((s["years"] - 1) / 4) * 0.45,
                         "years_staying", {"title": s["title"], "since": s["since"], "years": s["years"]},
                         "in the top five year after year: not a phase",
                         {"years": s["years"], "since": s["since"]}, {"years": say_count(s["years"], "years")},
                         [s["title"]], s.get("media_type")))
    n = y.get("newcomer")
    if n:
        out.append(_card("moment", "moment", 0.36 + _clamp(1 / max(1, n["rank"])) * 0.3,
                         "years_newcomer", {"title": n["title"], "hours": n["hours"]},
                         "never played before this year, and it took real time",
                         {"hours": n["hours"], "rank": n["rank"]}, {"hours": say_hours(n["hours"])},
                         [n["title"]], n.get("media_type")))
    lo = y.get("loyal")
    if lo:
        # "always there" only where it was: four months of twelve is a title
        # that kept coming back, and saying "nearly every month" of it is false
        always = lo["months"] / max(1, lo["of_months"]) >= ALWAYS_SHARE
        out.append(_card("identity", "identity", 0.3 + _clamp(lo["months"] / max(1, lo["of_months"])) * 0.4,
                         "loyal_title" if always else "returning_title",
                         {"title": lo["title"], "months": lo["months"], "of_months": lo["of_months"]},
                         "there in nearly every month: company, not a visit" if always
                         else "not a phase and not a habit: it kept coming back",
                         {"months": lo["months"], "of_months": lo["of_months"]},
                         {"months": say_count(lo["months"], "months")}, [lo["title"]], lo.get("media_type")))
    ob = y.get("obsession")
    if ob:
        out.append(_card("moment", "moment", 0.45 + _clamp((ob["share"] - 0.8) / 0.2) * 0.2
                         + _clamp(ob["hours"] / 30) * 0.2,
                         "obsession_title", {"title": ob["title"], "hours": ob["hours"], "share": ob["share"],
                                             "start": ob["start"], "end": ob["end"]},
                         "almost all of it inside three weeks, and then it was over",
                         {"hours": ob["hours"], "share": ob["share"], "days": ob["days"]},
                         {"hours": say_hours(ob["hours"]), "share": say_share(ob["share"])},
                         [ob["title"]], ob.get("media_type")))
    return out


_VINDICATED = {"movie": "court_vindicated_film", "show": "court_vindicated_series",
               "anime": "court_vindicated_series", "music": "court_vindicated_music"}


def _aftermath(f) -> list:
    """What became of the court's decisions (wrapup_sections.aftermath, the
    graveyard's returns): a keep that was played, how many keeps were, how
    many deleted titles came back. Never a keep that was not played."""
    c, out = f.get("court") or {}, []
    v = c.get("vindicated") or {}
    if v and v.get("score") is not None and v.get("media_type") in _VINDICATED:
        out.append(_card("court", "court", 0.6 + _clamp((v["score"] - 60) / 40) * 0.3,
                         _VINDICATED[v["media_type"]], {"title": v["title"], "score": v["score"], "plays": v["plays"]},
                         "the curator was sure, you kept it - and then it was played",
                         {"score": v["score"], "plays": v["plays"]},
                         {"score": [f"{v['score']}{' %' if _de() else '%'}"], "plays": say_count(v["plays"], "times")},
                         [v["title"]], v["media_type"]))
    a = c.get("aftermath") or {}
    if a:
        out.append(_card("court", "court", 0.4 + _clamp(a["played"] / max(1, a["kept"])) * 0.3,
                         "court_aftermath", {"kept": a["kept"], "played": a["played"]},
                         "the keeps were not just kept", {"kept": a["kept"], "played": a["played"]},
                         {"kept": say_count(a["kept"]), "played": say_count(a["played"])}))
    g = (f.get("curatarr") or {}).get("graveyard") or {}
    if (g.get("returned") or 0) >= RETURNED_MIN and (g.get("deleted") or 0) >= RETURNED_OF_MIN:
        out.append(_card("court", "court", 0.4 + _clamp(g["returned"] / g["deleted"] * 4) * 0.3,
                         "court_returns", {"returned": g["returned"], "deleted": g["deleted"]},
                         "deleted is not always gone", {"returned": g["returned"], "deleted": g["deleted"]},
                         {"returned": say_count(g["returned"]), "deleted": say_count(g["deleted"])}))
    return out


RETURNED_MIN, RETURNED_OF_MIN = 2, 5        # returns worth a line, among at least this many deleted


def _comeback(f) -> list:
    """The title that came back after a year or more (wrapup_facts._comebacks,
    one per medium): what was watched before what was heard."""
    cb = (f.get("comebacks") or [None])[0]
    if not cb:
        return []
    return [_card("moment", "moment", 0.35 + _clamp(cb["gap_days"] / 1500) * 0.4,
                  "comeback", {"title": cb["title"], "days": cb["gap_days"]},
                  "gone for a year or more, and back", {"days": cb["gap_days"]},
                  {"days": say_days(cb["gap_days"])}, [cb["title"]], cb.get("media_type"))]


def _depth(f) -> list:
    """How two artists were listened to (wrapup_facts._depth): three songs
    over and over against far into the catalogue; one alone only where it is
    extreme."""
    d = (f.get("music") or {}).get("depth") or {}
    lo, de_ = d.get("loop"), d.get("deep")
    if lo and de_:
        return [_card("contrast", "music", 0.45 + _clamp(lo["loop_share"] - de_["loop_share"]) * 0.4,
                      "music_depth", {"loop_artist": lo["artist"], "loop_share": lo["loop_share"],
                                      "deep_artist": de_["artist"], "deep_songs": de_["songs"]},
                      "two artists, two ways of listening",
                      {"loop_share": lo["loop_share"], "deep_songs": de_["songs"]},
                      {"loop_share": say_share(lo["loop_share"]), "deep_songs": say_count(de_["songs"])},
                      [lo["artist"], de_["artist"]], "music")]
    if lo:
        return [_card("confession", "music", 0.4 + _clamp(lo["loop_share"] - 0.6) * 0.6,
                      "music_loop", {"artist": lo["artist"], "share": lo["loop_share"]},
                      "one artist, three songs", {"share": lo["loop_share"]},
                      {"share": say_share(lo["loop_share"])}, [lo["artist"]], "music")]
    if de_:
        return [_card("identity", "music", 0.35 + _clamp(de_["songs"] / 200) * 0.4,
                      "music_deep", {"artist": de_["artist"], "songs": de_["songs"]},
                      "far past the hits", {"songs": de_["songs"]},
                      {"songs": say_count(de_["songs"])}, [de_["artist"]], "music")]
    return []


def _sound(f) -> list:
    """What the music sounded like (services/wrapup_sonic, in the facts'
    extras): quieter at one time of day than another, and the year of the
    music next to the year of what was watched - one of the few facts that
    hold two media side by side."""
    from src.services.wrapup_sonic import AGE_GAP_MIN, GAP_MIN
    s, out = (f.get("extras") or {}).get("sound") or {}, []
    g = s.get("gap") or {}
    if g and g["db"] >= GAP_MIN:
        out.append(_card("contrast", "music", 0.35 + _clamp(g["db"] / 6) * 0.4,
                         "sound_daypart", {"quiet": g["quiet"], "loud": g["loud"], "gap": g["db"]},
                         "the same listener, turned down at one end of the day",
                         {"gap": g["db"]}, {"gap": [f"{_fmt(g['db'])} dB"]}, media_type="music"))
    video = (f.get("eras") or {}).get("viewing_age_year")
    if s.get("year") and video and abs(s["year"] - video) >= AGE_GAP_MIN:
        out.append(_card("contrast", "identity", 0.4 + _clamp(abs(s["year"] - video) / 30) * 0.4,
                         "music_age", {"music_year": s["year"], "video_year": video},
                         "the ears and the eyes live in different years",
                         {"music_year": s["year"], "video_year": video}))
    return out


_MINERS = (_tempo, _top, _binge, _contrasts, _court, _balance, _identity, _decades, _music, _moods,
           _devices, _narrative, _years, _sound, _aftermath, _comeback, _depth)


def mine(facts: dict, floor: float = FLOOR, limit: int = MAX_CARDS, lang: str = "en") -> list:
    """The cards worth saying, highest score first, numbered I01… - their
    claims and renderings in ``lang`` (en/de; the order and the ids are the
    same in every language)."""
    if not facts or facts.get("empty"):
        return []
    token = _LANG.set(lang if lang in ("en", "de") else "en")
    try:
        cards = [c for miner in _MINERS for c in miner(facts)]
    finally:
        _LANG.reset(token)
    cards = sorted((c for c in cards if c["score"] >= floor), key=lambda c: -c["score"])[:limit]
    for i, c in enumerate(cards, 1):
        c["id"] = f"I{i:02d}"
    return cards


def say_line(say: dict) -> str:
    """A card's approved renderings for the model, each slot's as a choice:
    '"85%" or "four in five"; "12 hours" or "just over 10 hours"' - the
    values only. The slot names ("new_share: 85%") were copied into a story
    as words, and a bare "85% | four in five" came back verbatim, bar and
    all ("283 days | nine months", owner's story, 2026-12-03)."""
    return "; ".join(" or ".join(f'"{x}"' for x in v) for v in (say or {}).values() if v)


def placeholders(cards: list) -> set:
    """The machine names a story must never say: the cards' keys and the
    names of their slots, values and renderings ("new_share", "top_title") -
    the ones that are no word of their own (they hold an underscore)."""
    out = set()
    for c in cards or []:
        for part in ("say", "values", "slots"):
            out |= {k for k in (c.get(part) or {}) if "_" in k}
        if "_" in (c.get("key") or ""):
            out.add(c["key"])
    return out


def sheet_block(cards: list) -> str:
    """The ranked block the fact sheet ends with: what is worth saying, why,
    and the renderings each number may take."""
    if not cards:
        return ""
    lines = ["WORTH SAYING (ranked — build the story from the top; the rest is background):"]
    for c in cards:
        say = say_line(c["say"])
        lines.append(f"{c['id']} [{c['slide']}, {c['score']}] {c['claim']} — why: {c['why']}."
                     + (f" Say: {say}." if say else ""))
    return "\n".join(lines)
