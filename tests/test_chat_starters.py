"""Starters that don't all sound the same — because code enforces it.

The proactive bubbles taught the lesson: same register, same shapes,
every third one interchangeable, and the same ignored bubble squatting
in the queue for days. The starter pool answers with rules that live at
the output, not in the prompt: one form each, a concrete fact each, no
repeated openings, and decay (TTL + impression cap + click retirement).
These tests pin the enforcement and the decay — the parts a model
cannot sweet-talk its way past.
"""
import _harness  # noqa: F401,I001 - first: temp stores


import asyncio
import httpx
import datetime as dt
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from zoneinfo import ZoneInfo

from src.services import chat_starters as cs

# A fixed member clock: these tests never read the machine's. Berlin, a
# Sunday: 23:30 UTC is already Monday 00:30 for the member.
BERLIN = ZoneInfo("Europe/Berlin")
cs.user_zone_by_id = lambda uid: BERLIN


def _src(rel: str) -> str:
    return (_ROOT / "src" / rel).read_text(encoding="utf-8")


# ── dayparts ───────────────────────────────────────────────────────────────

def test_dayparts_cover_the_clock():
    assert cs.current_daypart(dt.datetime(2026, 9, 1, 7)) == "morning"
    assert cs.current_daypart(dt.datetime(2026, 9, 1, 13)) == "day"
    assert cs.current_daypart(dt.datetime(2026, 9, 1, 20)) == "evening"
    assert cs.current_daypart(dt.datetime(2026, 9, 1, 23)) == "night"
    assert cs.current_daypart(dt.datetime(2026, 9, 1, 3)) == "night"


# ── JSON extraction survives model formatting habits ──────────────────────

def test_json_extraction_strips_fences_and_noise():
    fenced = 'Sure!\n```json\n[{"text": "x", "form": "question"}]\n```'
    assert cs._extract_json_array(fenced)[0]["form"] == "question"
    noisy = 'here: [ {"text": "y"} ] done'
    assert cs._extract_json_array(noisy)[0]["text"] == "y"


# ── the enforcement gate ───────────────────────────────────────────────────

class _FakeResp:
    status_code = 200
    def __init__(self, payload):
        self._p = payload
    def json(self):
        return {"message": {"content": self._p}}


class _FakeClient:
    payload = "[]"
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, *a, **k):
        return _FakeResp(_FakeClient.payload)


class _FakeQuery:
    def __init__(self, rows): self._rows = rows
    def filter(self, *a, **k): return self
    def order_by(self, *a, **k): return self
    def limit(self, n): return self
    def all(self): return self._rows
    def count(self): return len(self._rows)


class _FakeSession:
    added = []
    def __init__(self, rows=None): self._rows = rows or []
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def query(self, *cols): return _FakeQuery(self._rows)
    def add(self, row): _FakeSession.added.append(row)
    def commit(self): pass


def test_the_gate_drops_duplicate_forms_missing_facts_and_repeated_openings():
    import json as _json
    batch = [
        {"text": "Three weeks since you touched Series AI — did it lose you at the harbor arc?",
         "form": "question", "daypart": "any", "fact": "stalled_series Series AI"},
        # duplicate form — must be dropped even though otherwise valid
        {"text": "Still thinking about that Anime C finale you binged?",
         "form": "question", "daypart": "any", "fact": "current_binge"},
        # no anchoring fact — generic, dropped
        {"text": "Fancy watching something new tonight? Anything at all?",
         "form": "tonight_pick", "daypart": "evening", "fact": ""},
        # same opening words as the first — dropped
        {"text": "Three weeks since you finished anything. Explain yourself.",
         "form": "challenge", "daypart": "any", "fact": "stalled_series"},
        # valid, different form
        {"text": "Seven Anime C episodes this week. That is a commitment, not a hobby.",
         "form": "observation", "daypart": "any", "fact": "current_binge 7 plays"},
        # invalid form name — dropped
        {"text": "An evening pick: the quiet one you keep skipping.",
         "form": "poem", "daypart": "evening", "fact": "last_watched"},
    ]
    _FakeClient.payload = _json.dumps(batch)
    _FakeSession.added = []

    orig_client, orig_session = httpx.AsyncClient, cs.get_db_session
    orig_facts = cs.collect_facts
    httpx.AsyncClient = _FakeClient
    cs.get_db_session = lambda: _FakeSession(rows=[])
    cs.collect_facts = lambda uid, now=None, zone=None: [
        {"kind": "stalled_series", "title": "Series AI"},
        {"kind": "now", "weekday": "Monday", "daypart": "evening"}]
    try:
        inserted = asyncio.run(cs.generate_starters(1))
    finally:
        httpx.AsyncClient = orig_client
        cs.get_db_session = orig_session
        cs.collect_facts = orig_facts

    assert inserted == 2, [r.text for r in _FakeSession.added]
    forms = {r.form for r in _FakeSession.added}
    assert forms == {"question", "observation"}
    for r in _FakeSession.added:
        assert r.fact_used
        assert r.expires_at is not None, "every starter must carry a TTL"


def test_an_unparseable_batch_inserts_nothing():
    _FakeClient.payload = "I would rather chat about this in prose."
    _FakeSession.added = []
    orig_client, orig_session = httpx.AsyncClient, cs.get_db_session
    orig_facts = cs.collect_facts
    httpx.AsyncClient = _FakeClient
    cs.get_db_session = lambda: _FakeSession(rows=[])
    cs.collect_facts = lambda uid, now=None, zone=None: [
        {"kind": "last_watched", "title": "X"}, {"kind": "now"}]
    try:
        assert asyncio.run(cs.generate_starters(1)) == 0
        assert _FakeSession.added == []
    finally:
        httpx.AsyncClient = orig_client
        cs.get_db_session = orig_session
        cs.collect_facts = orig_facts


# ── weekday guard: day-named openers die with their day ────────────────────

def test_day_naming_detection_spares_habitual_plurals():
    assert cs._named_day("It is Friday evening. Let me pick.") == "friday"
    assert cs._named_day("Mittwoch also. Zeit fuer was Dichtes.") == "mittwoch"
    assert cs._named_day("You only ever binge on sundays, admit it.") is None
    assert cs._named_day("No day mentioned here at all.") is None


def test_end_of_local_day_is_the_members_midnight():
    now = dt.datetime(2026, 11, 8, 20, 0)                      # 21:00 in Berlin
    assert cs._end_of_local_day_utc(BERLIN, now) == dt.datetime(2026, 11, 8, 23, 0)
    summer = dt.datetime(2026, 7, 14, 20, 0)                   # 22:00, summer time
    assert cs._end_of_local_day_utc(BERLIN, summer) == dt.datetime(2026, 7, 14, 22, 0)
    utc = ZoneInfo("UTC")
    assert cs._end_of_local_day_utc(utc, now) == dt.datetime(2026, 11, 9, 0, 0)


def test_the_gate_scopes_day_named_openers_to_their_day():
    import json as _json
    weekday = cs.local_now(BERLIN).weekday()
    today_en = cs._DAY_NAMES[weekday][0]
    wrong = next(names[0] for wd, names in cs._DAY_NAMES.items() if wd != weekday)
    batch = [
        {"text": f"It is {today_en.capitalize()} evening. Time for something dense.",
         "form": "tonight_pick", "daypart": "evening", "fact": "now"},
        # names a day that is NOT today — hallucinated, must be dropped
        {"text": f"A {wrong.capitalize()} classic: defend your comfort rewatch.",
         "form": "challenge", "daypart": "any", "fact": "rewatch pattern"},
        {"text": "Two shows half-way and a full watchlist. Pick a lane.",
         "form": "observation", "daypart": "any", "fact": "stalled_series"},
    ]
    _FakeClient.payload = _json.dumps(batch)
    _FakeSession.added = []
    orig_client, orig_session = httpx.AsyncClient, cs.get_db_session
    orig_facts = cs.collect_facts
    httpx.AsyncClient = _FakeClient
    cs.get_db_session = lambda: _FakeSession(rows=[])
    cs.collect_facts = lambda uid, now=None, zone=None: [
        {"kind": "stalled_series", "title": "X"},
        {"kind": "now", "weekday": today_en.capitalize(), "daypart": "evening"}]
    try:
        inserted = asyncio.run(cs.generate_starters(1))
    finally:
        httpx.AsyncClient = orig_client
        cs.get_db_session = orig_session
        cs.collect_facts = orig_facts

    texts = [r.text for r in _FakeSession.added]
    assert inserted == 2, texts
    assert not any(wrong in t.lower() for t in texts)
    by_day = {cs._named_day(r.text): r for r in _FakeSession.added}
    # day-named → local midnight, strictly sooner than the 48h default
    assert by_day[today_en].expires_at < dt.datetime.utcnow() + dt.timedelta(hours=25)
    assert by_day[None].expires_at > dt.datetime.utcnow() + dt.timedelta(hours=47)


def test_pick_retires_day_mismatched_leftovers():
    # Sunday 23:30 UTC is Monday 00:30 for a Berlin member: a "Sunday"
    # opener is yesterday's for them, though the UTC date still says Sunday.
    now = dt.datetime(2026, 11, 8, 23, 30)
    stale = cs.ChatStarter(id=1, user_id=1, form="tonight_pick", daypart="any",
                           impressions=0, text="It is Sunday evening.")
    fresh = cs.ChatStarter(id=2, user_id=1, form="challenge", daypart="any",
                           impressions=0, text="Pick a lane tonight.")
    orig_session = cs.get_db_session
    cs.get_db_session = lambda: _FakeSession(rows=[stale, fresh])
    try:
        picked = cs.pick_starters(1, limit=3, now=now, zone=BERLIN)
    finally:
        cs.get_db_session = orig_session
    assert [p["id"] for p in picked] == [2]
    assert stale.expires_at is not None, "must be hard-retired, not just skipped"


# ── decay is wired, on both pools ──────────────────────────────────────────

def test_selection_decays_and_respects_the_daypart():
    src = _src("services/chat_starters.py")
    assert "impressions < MAX_IMPRESSIONS" in src
    assert "ChatStarter.expires_at > now" in src
    assert 'in_((dp, "any"))' in src
    assert "row.impressions = func.coalesce(ChatStarter.impressions, 0) + 1" in src


def test_proactive_messages_gained_the_same_mortality():
    pm = _src("services/proactive_messages.py")
    # the shelf life moved into _expiry_for: a week by default, local noon for a morning line
    assert "expires_at=_expiry_for(trigger, now, zone)" in pm and "return now + timedelta(days=7)" in pm
    # surfacing counts, and ignored-past-cap or expired messages retire
    assert "m.impressions = (m.impressions or 0) + 1" in pm
    from src.services import proactive_messages
    assert proactive_messages._RETIRE_IMPRESSIONS == 40


def test_the_custodian_owns_generation_and_the_gpu_gate():
    from src.services.data_custodian import _registry
    entry = next(t for t in _registry() if t.job_id == "chat_starters")
    assert entry.needs_llm, "starters need the model — must skip during games"
    assert entry.takes_task, "must report progress into the Activity card"
    assert entry.cadence_h == 12.0
    # and the request path never generates inline
    chat = _src("routers/chat.py")
    assert "track_task(_refill(user.id)" in chat      # kept, not a bare create_task
    assert "is_game_running()" in chat


def test_starters_are_curator_openers_not_user_prompts():
    """The design settled on the third try: the chip makes the CURATOR say
    the line and the user replies (like proactive messages) — because
    curator-voiced text sent as the user's message swapped the roles on
    stage, and rewriting the voice to first person wasted the register.
    The prompt writes openers in the curator's voice with an optional
    title anchor; the reply turn re-injects the opener via the `starter`
    discuss context (server-owned row, ownership check, no persisted fake
    assistant turn)."""
    assert "OPENERS" in cs.STARTERS
    assert "Clicking one makes you SAY it" in cs.STARTERS
    assert "anchor_title" in cs.STARTERS

    # the discussion context builder lives in services/chat_discuss
    chat = _src("routers/chat.py") + "\n" + _src("services/chat_discuss.py")
    assert 'return f"starter:{ctx.starter_id}"' in chat
    branch = chat[chat.index("Curator-opened conversation (starter chip)"):]
    branch = branch[:branch.index("Watched-title discussion")]
    # ownership check, opener re-injection, and the role clarification
    assert "ChatStarter.user_id == user_id" in branch
    assert "chat_prompts.starter_opened(srow.text, srow.fact_used)" in branch
    from src.prompts.chat import starter_opened
    said = starter_opened("Line A", None)
    assert 'YOU (the curator) OPENED this conversation with: "Line A"' in said
    assert 'refers to the USER, not to you' in said
    # an anchored opener grounds the discussion like a title click does
    assert "_verified_for_chat(active_title" in branch


def test_anchors_survive_the_gate_and_bad_ones_are_dropped():
    import json as _json
    batch = [
        {"text": "Thirty days since Anime D. Did it lose you?",
         "form": "question", "daypart": "any", "fact": "stalled_series",
         "anchor_title": "Anime D", "anchor_media_type": "anime"},
        {"text": "Artist A, thirty times in a fortnight. We should talk.",
         "form": "observation", "daypart": "any", "fact": "music_rotation",
         "anchor_title": "Artist A", "anchor_media_type": "playlist"},  # bad type -> nulled
    ]
    _FakeClient.payload = _json.dumps(batch)
    _FakeSession.added = []
    orig_client, orig_session = httpx.AsyncClient, cs.get_db_session
    orig_facts = cs.collect_facts
    httpx.AsyncClient = _FakeClient
    cs.get_db_session = lambda: _FakeSession(rows=[])
    cs.collect_facts = lambda uid, now=None, zone=None: [
        {"kind": "stalled_series", "title": "Anime D"}, {"kind": "now"}]
    try:
        assert asyncio.run(cs.generate_starters(1)) == 2
    finally:
        httpx.AsyncClient = orig_client
        cs.get_db_session = orig_session
        cs.collect_facts = orig_facts
    by_title = {r.anchor_title: r for r in _FakeSession.added}
    assert by_title["Anime D"].anchor_media_type == "anime"
    assert by_title["Artist A"].anchor_media_type is None


def test_streamed_status_lines_carry_no_emoji():
    """The frontend's emoji sweep cannot reach strings the BACKEND streams
    into the thinking panel — pre_stream_status lines are user-visible UI."""
    import re
    chat = _src("routers/chat.py")
    emoji = re.compile(r"[\U0001F000-\U0001FAFF✀-➿☀-⛿"
                       r"⬀-⯿←-⇿✔✅]")
    lines = chat.split("\n")
    offenders = []
    for i, line in enumerate(lines):
        window = "\n".join(lines[max(0, i - 2):i + 1])
        if "pre_stream_status.append" in window and emoji.search(line):
            offenders.append(line.strip()[:80])
    assert not offenders, offenders


# ── pauses: the user's own pace is not news ─────────────────

def _play(title, when, ep=1):
    return {"title": title, "series_title": title, "media_type": "anime", "season": 1,
            "episode": ep, "viewed_at": when, "completed": True}


def test_a_pause_at_the_users_own_pace_is_called_normal():
    now = dt.datetime(2026, 10, 29, 3)
    # one episode a fortnight, the latest a week ago, others watched since
    video = [_play("Series B", now - dt.timedelta(days=d), ep=i) for i, d in enumerate((7, 21, 35), 1)]
    video.append(_play("Series A", now - dt.timedelta(days=1)))
    assert cs._pause(video, "Series B", now).startswith("normal for this user: usually every 14 days")


def test_nothing_watched_since_is_a_break_from_everything():
    now = dt.datetime(2026, 11, 5, 20)
    video = [_play("Series A", now - dt.timedelta(days=9), ep=2),
             _play("Series A", now - dt.timedelta(days=9, minutes=25), ep=1)]
    assert cs._pause(video, "Series A", now).startswith("nothing at all watched since")


def test_only_a_real_stall_is_longer_than_usual():
    now = dt.datetime(2026, 10, 29, 3)
    video = [_play("Anime F", now - dt.timedelta(days=60, hours=h), ep=h) for h in range(1, 6)]
    video += [_play("Anime F", now - dt.timedelta(days=62, hours=h), ep=10 + h) for h in range(1, 6)]
    video.append(_play("Film A", now - dt.timedelta(days=6)))
    p = cs._pause(video, "Anime F", now)
    assert p.startswith("longer than usual: 60 days") and "other titles watched since" in p


def test_pace_talk_is_dropped_unless_its_title_really_stalled():
    facts = [{"kind": "last_watched", "title": "SERIES A: Film FK", "pause": "normal: 1 day"},
             {"kind": "active_series", "title": "Series C",
              "pause": "normal for this user: usually every 30 days"},
             {"kind": "stalled_series", "title": "Anime C: Part Two",
              "pause": "longer than usual: 60 days, usually every 1 days, other titles watched since"}]
    # example lines of the kind the curator writes
    assert not cs._pace_ok("Two episodes of Series A and you're already pausing. Is the premise "
                           "too abrasive?", "SERIES A: Film FK", facts)
    assert not cs._pace_ok("Your pace with Series B is methodical, almost cautious.", None, facts)
    assert not cs._pace_ok("Returning to Series B this Friday evening. Is the momentum gone?", None, facts)
    assert cs._pace_ok("Defend the 60-day hiatus on Anime C. Did the bloat win?", None, facts)
    assert cs._pace_ok("Two episodes of Series A in a day. Are you enjoying the satire?", None, facts)


def test_the_filter_runs_on_every_candidate_and_the_prompt_names_the_pause():
    src = _src("services/chat_starters.py")
    assert "if not _pace_ok(text, " in src
    assert '"pause": _pause(video, ' in src and src.count('"pause": _pause(') == 3
    assert "is news only where the fact's \"pause\" says longer than usual" in cs.STARTERS


def test_a_started_episode_is_not_zero_episodes():
    from src.services.viewing_sessions import rhythm
    now = dt.datetime(2026, 10, 29, 3)
    play = {"title": "Series B", "series_title": "Series B", "media_type": "anime", "season": 2,
            "episode": 2, "viewed_at": now - dt.timedelta(days=6), "completed": False,
            "duration_ms": 1_440_000, "view_offset_ms": 60_000}
    r = rhythm([play], now)
    assert "0 episodes" not in r["phrase"] and "not finished yet" in r["phrase"]


# ── a start is no pause; an asked-about stall rests ─────────

def test_a_first_episode_is_a_start_not_a_pause():
    """"One episode before you left it hanging" - a day after the pilot. The
    fact said "normal: 1 day", nothing said the series had just begun."""
    now = dt.datetime(2026, 11, 7, 18)
    pilot = [_play("Artist GH", now - dt.timedelta(days=1), ep=1)]
    assert cs._pause(pilot, "Artist GH", now) == "just started: the first episode, yesterday"
    assert cs._pause(pilot, "Artist GH", now - dt.timedelta(hours=20)).endswith("today")
    later = [{**_play("Artist GH", now - dt.timedelta(days=1), ep=5), "season": 2}]
    assert not cs._pause(later, "Artist GH", now).startswith("just started"), \
        "one play in the window mid-series is a return, not a start"


def test_a_stalled_series_rests_once_an_opener_was_about_it():
    """One stalled series anchored most openers for six weeks: the facts
    offered it to every batch, and every batch asked it again."""
    from src.database.models import ChatStarter, User, WatchHistoryEntry
    conn = _harness.app_db()
    now = dt.datetime(2026, 11, 7, 18)
    with conn.get_db_session() as db:
        db.add(User(id=7, plex_user_id="p7", plex_username="u7"))
        for i, title in enumerate(("Anime F", "Anime E")):
            for ep in range(1, 6):
                db.add(WatchHistoryEntry(user_id=7, plex_user_id="p7", plex_item_id=f"{title}{ep}",
                                         title=f"E{ep}", series_title=title, media_type="anime",
                                         season=1, episode=ep, completed=True,
                                         viewed_at=now - dt.timedelta(days=40 + i, hours=ep)))
        db.commit()
    stalled = lambda: [f["title"] for f in cs.collect_facts(7, now=now) if f["kind"] == "stalled_series"]
    assert stalled() == ["Anime F"] or stalled() == ["Anime E"]
    first = stalled()[0]
    with conn.get_db_session() as db:
        db.add(ChatStarter(user_id=7, text="x", form="question", fact_used="stalled",
                           anchor_title=first, created_at=now - dt.timedelta(days=3)))
        db.commit()
    rest = stalled()
    assert rest and rest[0] != first, "the asked-about stall rests, the next one comes up"
    with conn.get_db_session() as db:
        db.query(ChatStarter).filter(ChatStarter.user_id == 7).update(
            {"created_at": now - dt.timedelta(days=cs.STALLED_REST_DAYS + 1)})
        db.commit()
    assert stalled()[0] == first, "after the rest it may come back"


# ── the member's clock, not the machine's (H5) ───────

def test_the_daypart_and_weekday_are_the_members():
    # 16:30 UTC in November: a Berlin member's evening (17:30), still the
    # afternoon on a UTC clock - the Docker default the starters used to read.
    now = dt.datetime(2026, 11, 8, 16, 30)
    assert cs.current_daypart(cs.local_now(BERLIN, now)) == "evening"
    assert cs.current_daypart(cs.local_now(ZoneInfo("UTC"), now)) == "day"
    # summer time: 03:30 UTC is 05:30 in Berlin - morning, not night
    assert cs.current_daypart(cs.local_now(BERLIN, dt.datetime(2026, 7, 14, 3, 30))) == "morning"


def test_the_now_fact_reads_the_members_clock():
    late = dt.datetime(2026, 11, 8, 23, 30)                     # Monday 00:30 in Berlin
    facts = cs.collect_facts(424242, now=late, zone=BERLIN)
    clock = [f for f in facts if f["kind"] == "now"]
    assert clock == [{"kind": "now", "weekday": "Monday", "daypart": "night"}], clock
    utc = [f for f in cs.collect_facts(424242, now=late, zone=ZoneInfo("UTC")) if f["kind"] == "now"]
    assert utc[0]["weekday"] == "Sunday"


# ── a real session: the rows are gone once the insert commits ─────────────

def test_an_accepted_batch_survives_its_own_commit_and_takes_its_milestone():
    """The conversation-starters job ended in DetachedInstanceError
    after the first member. The insert's commit expired the new rows and
    closed their session, then the milestone check read their text - every
    accepted batch raised, the milestone stayed pending, the next member got
    nothing. The fake session above never expires a row; this one is real."""
    import json as _json
    from src.database.models import ChatStarter, User
    from src.services.app_state import set_state
    conn = _harness.app_db()
    with conn.get_db_session() as db:
        db.add(User(id=31, plex_user_id="p31", plex_username="u31"))
        db.commit()
    reached = dt.datetime.utcnow().isoformat()
    set_state("milestones:user_id=31", _json.dumps({
        "items": [{"kind": "films", "value": 100, "reached_at": reached}],
        "pending": ["films:100"]}))
    _FakeClient.payload = _json.dumps([
        {"text": "That was your 100th film watched. Which one opened the door?",
         "form": "question", "daypart": "any", "fact": "milestone 100th film watched"}])
    orig_client, orig_facts = httpx.AsyncClient, cs.collect_facts
    httpx.AsyncClient = _FakeClient
    cs.collect_facts = lambda uid, now=None, zone=None: [
        {"kind": "milestone", "text": "100th film watched"},
        {"kind": "now", "weekday": "Monday", "daypart": "evening"}]
    try:
        inserted = asyncio.run(cs.generate_starters(31))
    finally:
        httpx.AsyncClient, cs.collect_facts = orig_client, orig_facts
    assert inserted == 1, inserted
    with conn.get_db_session() as db:
        assert db.query(ChatStarter).filter(ChatStarter.user_id == 31).count() == 1
    from src.services.milestones import pending_announcements
    assert pending_announcements(31) == [], "the opener took the milestone: offered once, never again"
