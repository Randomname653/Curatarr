"""Subtitle-derived execution signals: parsing, stripping, and honest refusal.

    python tests/run_all.py

Every check here exists because a specific way of being wrong was identified
before the code was written:

* raw type-token ratio falls purely with text length, so a long film would
  look "less varied" than a short one by construction — the code must use a
  length-invariant measure, and the test proves it does by comparing both on
  the same text doubled;
* forced tracks carry only signage and would report a talkative film as
  nearly silent — measuring one is worse than measuring nothing;
* SDH tracks carry bracketed sound cues and lyrics that are not dialogue;
* CJK scripts have no whitespace word boundaries, so a words-per-minute
  figure there is an artifact of the writing system;
* a bare number in an evidence block gets promoted to a verdict by the model
  (the file-size lesson), so the caveat must travel with it, always.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import app_db  # noqa: E402  (first: temp stores, not the live data/)

# The OpenSubtitles budget and block flags live in app_state: a real, migrated
# temp database, not whatever the developer's data/curatarr.db happens to hold.
app_db()

from src.services.subtitle_signals import (  # noqa: E402
    count_sdh_markers, format_dialogue_line, looks_forced, mattr, parse_cues,
    script_of, strip_non_dialogue, subtitle_metrics, tokenize,
)

SRT = """1
00:00:01,000 --> 00:00:03,500
Hello there, old friend.

2
00:00:04,000 --> 00:00:06,000
<i>You look well.</i>

3
00:01:30,000 --> 00:01:32,000
It has been a long time.
"""

SDH_SRT = """1
00:00:01,000 --> 00:00:03,000
[door slams]

2
00:00:04,000 --> 00:00:06,000
MARY: I told you not to come.

3
00:00:07,000 --> 00:00:09,000
♪ and the night goes on ♪

4
00:00:10,000 --> 00:00:12,000
(sighs) Then leave.

5
00:00:13,000 --> 00:00:15,000
DANGER — KEEP OUT
"""


def _synthetic_cues(n, step=10.0, text="some words spoken here"):
    return [(i * step, i * step + 2.0, text) for i in range(n)]


def _distinct_words(n):
    """n genuinely distinct word tokens.

    NOT "w0 w1 w2 ...": tokenize() drops digits by design, so numbered words
    all collapse to a single type and any diversity test built on them would
    pass without measuring anything.
    """
    import string
    pairs = [a + b for a in string.ascii_lowercase for b in string.ascii_lowercase]
    assert n <= len(pairs)
    return pairs[:n]


def test_parse_cues_basic():
    cues = parse_cues(SRT)
    assert len(cues) == 3, cues
    assert cues[0][0] == 1.0 and cues[0][1] == 3.5
    assert "old friend" in cues[0][2]
    assert cues[2][0] == 90.0


def test_parse_cues_survives_malformed_blocks():
    broken = SRT + "\n\n99\nNOT A TIMESTAMP\nsome text\n\n100\n00:0X:99,--- --> zz\nmore\n"
    # A bad block must cost only itself, never the other cues.
    assert len(parse_cues(broken)) == 3


def test_parse_cues_accepts_vtt_dot_millis():
    vtt = "WEBVTT\n\n00:00:02.000 --> 00:00:04.000\nA line.\n"
    cues = parse_cues(vtt)
    assert len(cues) == 1 and cues[0][0] == 2.0


def test_parse_cues_empty_and_none():
    assert parse_cues("") == []
    assert parse_cues(None) == []


def test_strip_removes_sound_cues_lyrics_and_signage():
    raw = "\n".join(c[2] for c in parse_cues(SDH_SRT))
    clean = strip_non_dialogue(raw)
    for gone in ("door slams", "sighs", "night goes on", "KEEP OUT", "MARY:"):
        assert gone not in clean, f"{gone!r} survived stripping: {clean!r}"
    # ...while the actual dialogue is untouched.
    assert "I told you not to come." in clean
    assert "Then leave." in clean


def test_strip_keeps_plain_dialogue_intact():
    raw = "\n".join(c[2] for c in parse_cues(SRT))
    clean = strip_non_dialogue(raw)
    assert "Hello there, old friend." in clean
    assert "You look well." in clean          # italics tag removed, words kept


def test_sdh_markers_separate_the_two_track_kinds():
    sdh = count_sdh_markers("\n".join(c[2] for c in parse_cues(SDH_SRT)))
    plain = count_sdh_markers("\n".join(c[2] for c in parse_cues(SRT)))
    assert sdh >= 4 and plain == 0, (sdh, plain)


# -- the reason this module does not use raw TTR ----------------------------
# Vocabulary grows sublinearly while tokens grow linearly, so plain TTR sinks
# as a text lengthens regardless of how varied it is. MATTR averages over a
# fixed window and does not. Doubling a text is the cleanest demonstration:
# the vocabulary is identical, so a length-invariant measure must not move.

def test_mattr_is_length_invariant_where_raw_ttr_is_not():
    vocab = _distinct_words(137)
    base = tokenize(" ".join(vocab[i % 137] for i in range(400)))
    doubled = base + base
    raw_ttr_base = len(set(base)) / len(base)
    raw_ttr_doubled = len(set(doubled)) / len(doubled)
    assert raw_ttr_doubled < raw_ttr_base * 0.75, (
        "premise broken: raw TTR should collapse when the text is doubled")
    m1, m2 = mattr(base), mattr(doubled)
    assert m1 is not None and m2 is not None
    assert abs(m1 - m2) < 0.02, (m1, m2)


def test_mattr_refuses_texts_shorter_than_its_window():
    assert mattr(tokenize("only a handful of words here")) is None
    assert mattr([]) is None


def test_mattr_ranks_varied_above_repetitive():
    varied = tokenize(" ".join(_distinct_words(300)))
    repetitive = tokenize(" ".join(["yes no"] * 150))
    assert mattr(varied) > mattr(repetitive)


def test_forced_track_detection():
    # A signage-only track: few cues, clustered early in a long film.
    assert looks_forced(_synthetic_cues(20), duration_min=100)
    # Many cues but covering only the first minutes of a feature.
    assert looks_forced(_synthetic_cues(200, step=0.5), duration_min=100)
    # A real track: many cues spanning the runtime.
    assert not looks_forced(_synthetic_cues(600, step=10.0), duration_min=100)
    assert looks_forced([], duration_min=100)


def test_script_detection_reads_text_not_tags():
    assert script_of("Hello there, old friend") == "latin"
    assert script_of("こんにちは、元気ですか") == "unspaced"
    assert script_of("") == "other"
    assert script_of("12345 !!! ...") == "other"


def test_metrics_refuse_cjk_because_word_counts_are_meaningless():
    cues = _synthetic_cues(600, step=10.0, text="こんにちは、元気ですか")
    assert subtitle_metrics(cues, 100.0) == {}


def test_metrics_refuse_forced_and_empty_input():
    assert subtitle_metrics(_synthetic_cues(20), 100.0) == {}
    assert subtitle_metrics([], 100.0) == {}
    assert subtitle_metrics(_synthetic_cues(600), 0) == {}


def test_metrics_shape_and_silence_arithmetic():
    # 600 cues, one every 10s, each 2s long -> an 8s gap: never "silent".
    talky = subtitle_metrics(_synthetic_cues(600, step=10.0), 100.0)
    assert talky and talky["silent_min"] == 0.0
    # Same cue count spread over 60s steps -> 58s gaps, all silent.
    quiet = subtitle_metrics(_synthetic_cues(600, step=60.0), 600.0)
    assert quiet["silent_min"] > 500
    assert quiet["words_per_min"] < talky["words_per_min"]
    for key in ("words_per_min", "silent_share", "coverage", "total_words",
                "cue_count", "metrics_v"):
        assert key in talky


def test_sdh_flag_from_track_name_and_from_content():
    cues = _synthetic_cues(600, step=10.0)
    assert subtitle_metrics(cues, 100.0, track_name="English (SDH)")["is_sdh"]
    assert not subtitle_metrics(cues, 100.0, track_name="English")["is_sdh"]


# -- the line the judge actually sees ---------------------------------------

def test_line_is_empty_when_there_is_nothing_to_say():
    assert format_dialogue_line({}) == ""
    assert format_dialogue_line(None) == ""


def test_line_always_carries_its_caveat():
    m = subtitle_metrics(_synthetic_cues(600, step=10.0), 100.0)
    line = format_dialogue_line(m, lang="en")
    assert line.startswith("DIALOGUE:")
    assert "words/min" in line and "without dialogue" in line
    # The file-size lesson: the number may never travel without the sentence
    # that stops it from becoming a verdict.
    assert "indicative, never decisive" in line
    assert "condensed by design" in line
    assert "not penalised here" in line


# -- the wiring: where the numbers go, and what the law says about them ------
# These are source-level guards, in the style of tests/test_evidence_guards.py:
# the value of the metric depends entirely on the sentence that travels with
# it, so a refactor must not be able to separate them silently.

_SRC = Path(__file__).resolve().parents[1] / "src"
_PILLARS = (_SRC / "services" / "pillars.py").read_text(encoding="utf-8")
_ENGINE = (_SRC / "services" / "recommendations_engine.py").read_text(encoding="utf-8")
_SIGNALS = (_SRC / "services" / "subtitle_signals.py").read_text(encoding="utf-8")


def _chat_and_discuss() -> str:
    # the discussion context builder lives in services/chat_discuss
    return "\n".join((_SRC / rel).read_text(encoding="utf-8")
                     for rel in ("routers/chat.py", "services/chat_discuss.py"))


def test_evidence_block_asks_for_the_dialogue_line():
    assert "from src.services.subtitle_signals import subtitle_facts" in _PILLARS
    # The facts are assembled as budget sections (prompt_budget.fit); the
    # dialogue line is one of them — the first to go on a short window, as
    # the weakest evidence the judge gets.
    assert "dialogue_line" in _PILLARS and 'Section("dialogue", dialogue_line' in _PILLARS
    assert '"dialogue_signal": False' in _PILLARS


def test_law_forbids_reading_sparse_dialogue_as_a_defect():
    # One edit to _PILLARS_BODY reaches the judge and the discussion alike,
    # since both interpolate it — so this single check covers both surfaces.
    assert "Sparse dialogue is not thin writing" in _PILLARS
    assert "never a defect" in _PILLARS.lower() or "NEVER a defect" in _PILLARS
    assert "condensed by design" in _PILLARS


def test_dialogue_line_survives_the_monologue_strip():
    # _lean_facts removes OWNER TASTE / TECH / OWNER SIGNAL before the prose
    # pass. DIALOGUE is execution evidence the pitch may legitimately cite —
    # it must NOT join that list.
    strip_block = _PILLARS.split("def _lean_facts")[1][:600]
    assert "DIALOGUE" not in strip_block


def test_metrics_are_fetched_outside_the_gpu_gate():
    # The fetch is network I/O; build_evidence runs while the curator holds
    # the GPU. So the top-up belongs in the pre-judge warm-up, and the judge
    # side must be a pure DB read.
    assert "topup_subtitle_metrics" in _ENGINE
    assert "topup_subtitle_metrics" not in _PILLARS
    # The real condition: the fetch must happen BEFORE the curator takes the
    # GPU gate, next to the other top-ups — not inside the judging loop.
    call_at = _ENGINE.index("topup_subtitle_metrics(")
    gate_at = _ENGINE.index("await curator_start(_gate_label")
    assert call_at < gate_at, "subtitle fetch must precede curator_start"
    sig_at = _ENGINE.index("topup_significance(")
    assert abs(call_at - sig_at) < 3000, "should sit with the other top-ups"


def test_module_never_trusts_the_candidate_plex_key():
    # A deletion candidate carries "radarr:1234" in plex_rating_key — the
    # enrichment key, not a Plex one. Resolving through the tech profile is
    # the only path that yields a key Plex will answer to.
    assert "_resolve_plex_key" in _SIGNALS
    assert "tech_profile_for" in _SIGNALS
    assert 'item.get("plex_rating_key")' not in _SIGNALS


def test_tri_state_contract_is_documented_and_distinguished():
    # Empty dict and None must mean different things, or a network blip gets
    # stamped as "this title has no subtitles" forever.
    assert "TRI-STATE" in _SIGNALS
    assert "do NOT stamp" in _SIGNALS or "must NOT\n    stamp" in _SIGNALS
    assert "if m is None:" in _SIGNALS


# -- the OpenSubtitles fallback: quota is the design constraint --------------
# The anonymous tier allows 5 downloads a day and a free login 10-20, against
# up to 60 candidates in one scan; only a VIP account (1000/day) makes batch
# use viable. So the budget is checked BEFORE any network call, and running
# out must read as TRANSIENT — stamping it would mark a title "has no
# subtitles" forever because we happened to be busy that day.

import asyncio as _asyncio

import src.services.subtitle_signals as _ss


def _run(coro):
    return _asyncio.run(coro)


def test_no_api_key_is_transient_not_a_verdict():
    orig = _ss._os_conf
    _ss._os_conf = lambda: ("", "", "", 400)
    try:
        assert _run(_ss.fetch_opensubtitles("tt0000001")) is None
    finally:
        _ss._os_conf = orig


def test_exhausted_budget_never_touches_the_network():
    calls = []
    orig_conf, orig_spent = _ss._os_conf, _ss.os_spent_today
    _ss._os_conf = lambda: ("key", "user", "pass", 10)
    _ss.os_spent_today = lambda: 10          # budget already used up
    import httpx
    orig_client = httpx.AsyncClient

    class _Tripwire(orig_client):
        def __init__(self, *a, **k):
            calls.append(1)
            super().__init__(*a, **k)

    httpx.AsyncClient = _Tripwire
    try:
        assert _run(_ss.fetch_opensubtitles("tt0000001")) is None
        assert not calls, "budget gate must stop BEFORE opening a connection"
    finally:
        _ss._os_conf, _ss.os_spent_today = orig_conf, orig_spent
        httpx.AsyncClient = orig_client


def test_non_numeric_imdb_id_is_definitive_not_transient():
    orig = _ss._os_conf
    _ss._os_conf = lambda: ("key", "user", "pass", 400)
    try:
        # No usable id to ask with — asking again tomorrow cannot help.
        assert _run(_ss.fetch_opensubtitles("")) == ""
        assert _run(_ss.fetch_opensubtitles("not-an-id")) == ""
    finally:
        _ss._os_conf = orig


def test_budget_counter_is_day_scoped():
    # The key carries the date, so yesterday's spend can never block today.
    from datetime import datetime, timezone
    assert datetime.now(timezone.utc).strftime("%Y%m%d") in _ss._os_budget_key()


# -- the level-2 transcript: sampled, capped, and out of the batch path ------

def test_transcript_samples_rather_than_truncates():
    # A blind head-cut hides a late shift in register, which is often exactly
    # what a discussion turns on.
    src = _SIGNALS.split("async def fetch_subtitle_transcript")[1][:1600]
    assert "max_chars" in src
    assert "[…]" in src or "\\u2026" in src
    assert "n // 2" in src, "middle third must be sampled, not just head+tail"


def test_transcript_reaches_only_the_discussion():
    chat = _chat_and_discuss()
    # The raw transcript never enters a prompt beside other context: the
    # discussion gets the separate read's findings (services/dialogue_findings).
    assert "fetch_subtitle_transcript" not in chat
    # Never the batch judge: one feature is ~13k tokens against a 16k context.
    assert "fetch_subtitle_transcript" not in _PILLARS
    assert "fetch_subtitle_transcript" not in _ENGINE
    # ...and only behind the explicit "look deeper" gate.
    gate = chat.index('if getattr(ctx, "reevaluate", False):')
    assert chat.index("dialogue_findings") > gate


def test_dialogue_findings_declare_what_they_are():
    chat = _chat_and_discuss()
    seg = " ".join(chat.split("DIALOGUE FINDINGS")[1][:300].split())
    assert "possibly a translation" in seg
    assert "not what happens" in seg


def test_sidecar_is_preferred_over_the_paid_fallback():
    # The local file is free, instant, and matches the cut on disk — the
    # download is only for what Plex cannot give us.
    src = _SIGNALS.split("async def acquire_subtitle_text")[1]
    assert "pick_subtitle_stream" in src and "fetch_opensubtitles" in src
    assert src.index("pick_subtitle_stream") < src.index("fetch_opensubtitles")


# -- ASS/SSA: the format anime actually ships in -----------------------------
# Not "SRT with different punctuation": field ORDER is declared per file,
# timestamps are centiseconds, and one file carries parallel tracks — the
# dialogue plus translated signs plus opening karaoke. Measuring the signs
# track reports a talkative episode as nearly silent, the same damage a
# forced track does.

ASS = r"""[Script Info]
Title: Fansub

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Arial,20
Style: Signs,Arial,20

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:38.62,0:00:40.24,Default,,0,0,0,,Hello there, old friend.
Dialogue: 0,0:00:41.00,0:00:43.50,Default,Ken,0,0,0,,{\i1}You look well.{\i0}
Dialogue: 0,0:00:44.00,0:00:46.00,Default,,0,0,0,,Line one\NLine two
Comment: 0,0:00:47.00,0:00:48.00,Default,,0,0,0,,translator note, ignore me
Dialogue: 0,0:00:50.00,0:00:52.00,Signs,,0,0,0,,{\pos(120,50)}TOKYO STATION
Dialogue: 0,0:00:53.00,0:00:55.00,OP-Karaoke,,0,0,0,,{\k30}na{\k22}mi
Dialogue: 0,0:00:56.00,0:00:58.00,Default,,0,0,0,,{\p1}m 0 0 l 100 0 100 100{\p0}
"""


def test_ass_is_recognised_and_timed_in_centiseconds():
    cues = parse_cues(ASS)
    assert cues, "ASS must not fall through to the SRT path"
    # 0:00:38.62 is 38.62 seconds — reading .62 as milliseconds would give
    # 38.00062 and every duration would collapse.
    assert abs(cues[0][0] - 38.62) < 0.01, cues[0]
    assert abs(cues[0][1] - 40.24) < 0.01


def test_ass_skips_comments_signs_and_karaoke():
    texts = " ".join(c[2] for c in parse_cues(ASS))
    assert "ignore me" not in texts, "Comment: events are not rendered"
    assert "TOKYO" not in texts, "a signs style is not dialogue"
    assert "{\\k30}" not in texts, "karaoke styles are not dialogue"
    assert "old friend" in texts and "You look well" in texts


def test_ass_line_breaks_and_drawings():
    cues = parse_cues(ASS)
    joined = " ".join(c[2] for c in cues)
    assert "Line one Line two" in joined, "\\N is a line break, not a word"
    # A cue that was only a vector drawing must not count as speech.
    assert all(strip_non_dialogue(c[2]).strip() for c in cues)


def test_ass_reads_its_own_field_order():
    # Groups do reorder the Format line; a hardcoded index would read the
    # style name as a timestamp and silently drop everything.
    reordered = ("[Events]\n"
                 "Format: Start, End, Style, Text\n"
                 "Dialogue: 0:01:00.00,0:01:02.00,Default,Reordered works.\n")
    cues = parse_cues(reordered)
    assert len(cues) == 1 and abs(cues[0][0] - 60.0) < 0.01
    assert "Reordered works." in cues[0][2]


def test_ass_commas_inside_dialogue_survive():
    # The text field is the last one, so the split must be bounded — an
    # unbounded split would truncate at the first comma in the line.
    one = ("[Events]\n"
           "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
           "MarginV, Effect, Text\n"
           "Dialogue: 0,0:00:10.00,0:00:12.00,Default,,0,0,0,,"
           "Wait, stop, listen to me.\n")
    cues = parse_cues(one)
    assert len(cues) == 1
    assert cues[0][2] == "Wait, stop, listen to me.", cues[0][2]


def test_ass_metrics_run_end_to_end():
    # Same pipeline the judge uses, on an ASS source.
    body = ["[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
            "MarginV, Effect, Text"]
    for i in range(400):
        t = i * 6
        body.append(f"Dialogue: 0,0:{t // 60:02d}:{t % 60:02d}.00,"
                    f"0:{(t + 2) // 60:02d}:{(t + 2) % 60:02d}.00,"
                    f"Default,,0,0,0,,some spoken words here now")
    m = subtitle_metrics(parse_cues("\n".join(body)), 40.0)
    assert m and m["words_per_min"] > 0 and m["cue_count"] == 400


def test_style_filter_never_eats_a_dialogue_style():
    """The bug that would have cost the most, caught on the serving side.

    "Subtitles" is the commonest name a dialogue style carries. An unbounded
    "title" alternative matches inside it, so every line of the file would be
    dropped, the cue count would fall under the forced-track threshold, and a
    talkative episode would be reported as having no usable subtitles — with
    no error anywhere.
    """
    from src.services.subtitle_signals import _ASS_NON_DIALOGUE as R
    for keep in ("Default", "Main", "Dialog", "Deutsch", "Subtitle",
                 "Subtitles", "Sub-Default", "Design", "Italics"):
        assert not R.search(keep), f"{keep!r} is dialogue and must be kept"
    for drop in ("Signs", "Sign-Top", "OP-Karaoke", "ED", "Songs", "Lyrics",
                 "Credits", "Title", "Typesetting", "Notes", "Staff"):
        assert R.search(drop), f"{drop!r} is not dialogue and must be dropped"


def test_dialogue_style_named_subtitles_survives_end_to_end():
    body = ["[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
            "MarginV, Effect, Text"]
    for i in range(300):
        t = i * 8
        body.append(f"Dialogue: 0,0:{t // 60:02d}:{t % 60:02d}.00,"
                    f"0:{(t + 2) // 60:02d}:{(t + 2) % 60:02d}.00,"
                    f"Subtitles,,0,0,0,,they are still talking here")
    cues = parse_cues("\n".join(body))
    assert len(cues) == 300, f"lost dialogue to the style filter: {len(cues)}"
    assert subtitle_metrics(cues, 40.0), "metrics must not refuse a real track"


# -- the optional self-hosted provider ---------------------------------------
# It must be genuinely optional: this repo ships no provider, and the one the
# author runs is private. Somebody cloning Curatarr has no such service, so an
# unset provider has to be silent, free, and above all must never be recorded
# as "this title has no subtitles" — otherwise a stranger's install would
# permanently stamp its whole anime library on the strength of a service it
# was never going to have.

from src.services import subtitle_provider as _prov


def test_provider_is_inert_when_unconfigured():
    orig = _prov._conf
    _prov._conf = lambda: ("", "")
    try:
        assert _prov.configured() is False
        # transient, NOT a verdict — nothing may be stamped from this
        assert _run(_prov.fetch_best(anidb_id=1001)) is None
    finally:
        _prov._conf = orig


def test_provider_never_opens_a_connection_when_unset():
    import httpx
    calls = []
    orig_conf, orig_client = _prov._conf, httpx.AsyncClient
    _prov._conf = lambda: ("", "")

    class _Tripwire(orig_client):
        def __init__(self, *a, **k):
            calls.append(1)
            super().__init__(*a, **k)

    httpx.AsyncClient = _Tripwire
    try:
        _run(_prov.fetch_best(anidb_id=1001))
        assert not calls, "an unset provider must cost nothing at all"
    finally:
        _prov._conf, httpx.AsyncClient = orig_conf, orig_client


def test_provider_without_any_id_is_definitive_not_transient():
    orig = _prov._conf
    _prov._conf = lambda: ("http://example.invalid", "k")
    try:
        # No id to ask with — asking again later cannot help.
        assert _run(_prov.fetch_best()) == ""
    finally:
        _prov._conf = orig


def test_provider_sends_one_id_and_the_bearer_key():
    src = (_SRC / "services" / "subtitle_provider.py").read_text(encoding="utf-8")
    assert 'f"Bearer {key}"' in src
    assert "anidb_id" in src and "anilist_id" in src and "tvdb_id" in src
    assert "break" in src, "one id is enough; the service resolves the rest"
    # episode stays optional: we measure ONE representative episode anyway
    assert "episode: Optional[int] = None" in src


def test_provider_names_no_particular_service():
    # The repo must not read as a client for anyone's archive: it documents an
    # HTTP contract an operator may implement, nothing more.
    src = (_SRC / "services" / "subtitle_provider.py").read_text(encoding="utf-8").lower()
    for forbidden in ("animetosho", "tosho", "nyaa", "anidb.net/api",
                      "opensubtitles.org"):
        assert forbidden not in src, f"{forbidden!r} must not appear here"


def test_local_file_still_outranks_every_remote_source():
    src = _SIGNALS.split("async def acquire_subtitle_text")[1]
    sidecar = src.index("pick_subtitle_stream")
    provider = src.index("subtitle_provider")
    public = src.index("fetch_opensubtitles")
    assert sidecar < provider < public, (
        "order must be: local file, then the operator's own service, then the "
        "public one — the local file is free, instant and matches the cut on "
        "disk; the public one costs quota")


# -- bitmap subtitles are pictures of words, not words -----------------------
# VobSub and PGS carry images: megabytes each, nothing to parse, and they
# travel under the same file names and stream types as text tracks. On a real
# service these were the 18 MB responses that dominated download time.

def test_binary_subtitle_is_recognised_not_parsed():
    from src.services.subtitle_signals import looks_binary
    vobsub = "\x00\x00\x01\xba" + "\x00" * 400          # MPEG program stream
    pgs = "PG" + "\x00\x12\x34" * 300
    assert looks_binary(vobsub)
    assert looks_binary(pgs)
    assert looks_binary("")
    # ...and real subtitles are not mistaken for binary
    assert not looks_binary(SRT)
    assert not looks_binary(ASS)


def test_binary_input_yields_no_cues_instead_of_garbage():
    assert parse_cues("\x00\x00\x01\xba" + "\x00" * 500) == []


def test_only_text_codecs_are_downloadable_candidates():
    from src.services.subtitle_signals import pick_subtitle_stream
    streams = [
        {"streamType": 3, "key": "/x/1", "codec": "pgs", "title": "English"},
        {"streamType": 3, "key": "/x/2", "codec": "vobsub", "title": "German"},
        {"streamType": 3, "key": "/x/3", "codec": "srt", "title": "English"},
    ]
    picked = pick_subtitle_stream(streams)
    assert picked and picked["codec"] == "srt", picked
    # nothing but bitmaps on offer -> refuse rather than download megabytes
    assert pick_subtitle_stream(streams[:2]) is None


def test_provider_believes_an_explicit_permanent_flag():
    """A service that distinguishes 'never ask again' from 'ask later' is more
    trustworthy than a status code, and the distinction decides whether a
    title is stamped or retried forever."""
    src = (_SRC / "services" / "subtitle_provider.py").read_text(encoding="utf-8")
    assert '"permanent" in err' in src
    assert 'if err.get("permanent"):' in src
    # permanent -> settled (empty), retryable -> None, and in that order
    perm_at = src.index('if err.get("permanent"):')
    assert src.index('return ""', perm_at) < src.index("return None", perm_at)


def test_a_subtitle_longer_than_its_runtime_is_refused():
    """The one-sided check that let a wrong file through.

    A 22-minute episode can come back with a subtitle spanning far longer —
    someone else's file. Every word in it was divided by the episode's
    runtime, producing an absurd words/min rate.
    Too little coverage was already refused; too much was not.
    """
    # 740 cues spread across 52 minutes, measured against a 22-minute episode
    overlong = [(i * 4.2, i * 4.2 + 2.0, "words") for i in range(740)]
    assert looks_forced(overlong, duration_min=22.4)
    assert subtitle_metrics(overlong, 22.4) == {}
    # a normal track running slightly past the last frame is still fine
    ok = [(i * 2.0, i * 2.0 + 1.5, "words") for i in range(700)]
    assert not looks_forced(ok, duration_min=22.4)


def test_coverage_is_reported_unclamped():
    # Capping at 1.0 made a 2.3x mismatch look like a perfect fit.
    cues = [(i * 3.0, i * 3.0 + 1.0, "a word") for i in range(600)]
    m = subtitle_metrics(cues, 40.0)
    assert m, "this one should be measurable"
    assert m["coverage"] <= 1.31
    src = (_SRC / "services" / "subtitle_signals.py").read_text(encoding="utf-8")
    assert 'round(min(1.0, span_min / duration_min), 3)' not in src


def test_scripts_without_word_spacing_are_all_refused():
    """Thai can come back as a track with hundreds of cues carrying a few
    whitespace "words" — an almost silent episode, purely as an artifact of
    the writing system. CJK was handled from the start; the others were not."""
    from src.services.subtitle_signals import script_of
    assert script_of("こんにちは、元気ですか") == "unspaced"          # Japanese
    assert script_of("สวัสดีครับ สบายดีไหมครับ") == "unspaced"   # Thai
    assert script_of("ສະບາຍດີ ເຈົ້າສະບາຍດີບໍ") == "unspaced"          # Lao
    assert script_of("សួស្តី តើអ្នកសុខសប្បាយទេ") == "unspaced"        # Khmer
    assert script_of("Hello there, old friend") == "latin"


def test_unspaced_track_produces_no_metrics():
    cues = _synthetic_cues(600, step=10.0, text="สวัสดีครับสบายดีไหมครับ")
    assert subtitle_metrics(cues, 100.0) == {}


def test_a_track_with_no_words_per_cue_is_refused():
    # The backstop for scripts the detector does not know: many cues, almost
    # no tokens. A real dialogue track runs 4-8 words per cue.
    sparse = [(i * 3.0, i * 3.0 + 1.0, "-") for i in range(400)]
    assert subtitle_metrics(sparse, 24.0) == {}
    real = [(i * 3.0, i * 3.0 + 1.0, "four whole words here") for i in range(400)]
    assert subtitle_metrics(real, 24.0)


def test_the_discussion_carries_the_measured_numbers_not_just_the_transcript():
    """A title with a stored words/min rate must not be discussed as if it had
    "no subtitle word rates", with the pacing deduced from mood tags (wrongly:
    a murmuring show is not a static one). The chat path only ever attempted the
    full transcript, which is reevaluate-gated, quota-bound and 45s-capped;
    the derived numbers are a pure DB read and must ride on EVERY discussion
    turn, exactly as they ride on every batch verdict."""
    chat = _chat_and_discuss()
    # (read off the event loop: ``await run_read(subtitle_facts, ...)``)
    assert "run_read(subtitle_facts," in chat, "discussion must attach the DIALOGUE line"
    # ...unconditionally, not inside the reevaluate-only transcript block:
    attach = chat.index("run_read(subtitle_facts,")
    reeval = chat.index('if getattr(ctx, "reevaluate", False):')
    assert attach < reeval, "the numbers line must not be reevaluate-gated"
    # and the judge's own path keeps it too
    assert "subtitle_facts(item, media_type)" in (
        _SRC / "services" / "pillars.py").read_text(encoding="utf-8")


def test_a_refused_download_link_is_transient_not_a_crash():
    """_bounded_text caught ``httpx.HTTPError`` in a module that never
    imported httpx: a 404 or 5xx on the download link raised NameError
    (swallowed upstream as a misleading "OpenSubtitles failed" warning)
    instead of the documented None."""
    import asyncio
    import httpx
    from src.services import setup_icons
    from src.services.subtitle_signals import _bounded_text

    async def _public(host):
        return ["93.184.216.34"]

    setup_icons._resolve = _public

    async def _go(status):
        transport = httpx.MockTransport(lambda req: httpx.Response(status, request=req))
        async with httpx.AsyncClient(transport=transport) as c:
            return await _bounded_text(c, "https://cdn.example/x.srt", {})

    assert asyncio.run(_go(404)) is None
    assert asyncio.run(_go(503)) is None
