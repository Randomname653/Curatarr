"""Music artists after Last.fm: SoulSync, Wikidata, Discogs, and "known by id".

On 2026-12-03 the owner's Last.fm key was gone (its free tier answers "Pro
Required"). The enrichment run still waited for Last.fm, read its empty
answer as "this artist is unknown", and wrote off 356 library artists that
MusicBrainz knew by id but held no tags for: they filled Needs attention.
SoulSync, which aggregates ten providers on the LAN, was never asked by the
run, and its catalogue read timed out at page 1 every day.

Now: Last.fm only with a key; SoulSync and Wikidata (genres and the
Wikipedia intro, joined by the MusicBrainz id) are sources of the run;
an artist with nothing else gets the Discogs styles; an artist known by id
and nothing more gets a profile without the model (which would invent
genres); and each member's 50 most played artists of four weeks get
Wikidata's genres and intro on their existing profiles.

    python tests/test_music_sources.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.orm import sessionmaker

import src.services.media_enricher as me
from src.config import settings
from src.services import soulsync_client as ssc
from src.services import wikidata_music as wm
from src.services.enrichment_state import TRANSIENT

MB1 = "0a0a0a0a-1111-4222-8333-444455556666"
MB2 = "0b0b0b0b-1111-4222-8333-444455556666"


def run(coro):
    return asyncio.run(coro)


# ── which sources a music item waits for ────────────────────────────────────
print("sources")
_lastfm_prop = type(settings).lastfm_key
_ss_conf = ssc._configured
try:
    type(settings).lastfm_key = property(lambda s: "")
    ssc._configured = lambda: True
    got = me._expected_sources_for("music", False, {})
    check("without a Last.fm key Last.fm is not waited for (its empty answer read as \"unknown\")",
          "lastfm" not in got, got)
    check("SoulSync first, MusicBrainz, then Wikidata", got == ["soulsync", "mb", "wikidata"], got)
    type(settings).lastfm_key = property(lambda s: "a-test-key")
    ssc._configured = lambda: False
    got = me._expected_sources_for("music", False, {})
    check("with a key it is; without SoulSync set up, SoulSync is not",
          got == ["mb", "lastfm", "wikidata"], got)
finally:
    type(settings).lastfm_key = _lastfm_prop
    ssc._configured = _ss_conf


# ── the run: sources in parallel, Wikidata by the id another one finds ─────
print("the run")
answers: dict = {}
_fetch, _facts, _styles = me._fetch_source, wm.artist_facts, me._discogs_styles_for


async def fake_fetch(source, ctx):
    if source == "wikidata":
        return await me._wikidata_artist(ctx, None)
    await asyncio.sleep(0.01 if source == "mb" else 0)
    return answers.get(source)


facts_by_mbid: dict = {}


async def fake_facts(mbid):
    return facts_by_mbid.get(mbid, {})

me._fetch_source, wm.artist_facts = fake_fetch, fake_facts
me._discogs_styles_for = lambda raw: []
try:
    mb_hit = {"mbid": MB1, "name": "Harbour Lights", "type": "Group", "country": "NO",
              "disambiguation": "Norwegian dream pop band"}
    answers.update(soulsync=None, mb=mb_hit)
    facts_by_mbid[MB1] = {"qid": "Q1", "genres": ["dream pop"], "intro": "Harbour Lights are a band.",
                          "wikipedia": "Harbour Lights (band)"}
    ctx = {"title": "Harbour Lights", "media_type": "music"}
    raw, remaining, state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("Wikidata waits for MusicBrainz' id and gives the genres and the intro as the bio",
          raw and "dream pop" in raw.get("genres", []) and raw.get("bio") == "Harbour Lights are a band."
          and raw.get("wd_genres") == ["dream pop"], raw)
    check("...each source says what it did", state.get("soulsync", {}).get("status") == "miss"
          and state.get("mb", {}).get("status") == "ok" and state.get("wikidata", {}).get("status") == "ok",
          state)

    ss_view = {"name": "Harbour Lights", "genres": ["Dream Pop"], "lastfm_tags": ["shoegaze"],
               "lastfm_bio": "A band from the coast.", "similar_artists": ["Other Band"],
               "musicbrainz_id": MB2, "external_ids": {"deezer_id": 7}}
    answers.update(soulsync=ss_view, mb=None)
    facts_by_mbid.clear()
    raw, _rem, state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("SoulSync's view is enough for a profile: genres, its Last.fm tags and bio, the id",
          raw and raw.get("genres") == ["Dream Pop"] and raw.get("tags") == ["shoegaze"]
          and raw.get("bio") == "A band from the coast." and raw.get("mbid") == MB2
          and raw.get("deezer_id") == 7, raw)

    # ── nothing about the sound came back ──
    print("a drained artist")
    answers.update(soulsync=None, mb=mb_hit)
    facts_by_mbid.clear()
    me._discogs_styles_for = lambda raw: ["Shoegaze", "Dream Pop"]
    raw, _rem, state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("no genres anywhere: the Discogs styles are its genres, and it is found",
          raw and raw.get("genres") == ["Shoegaze", "Dream Pop"] and not raw.get("thin")
          and state.get("discogs", {}).get("status") == "ok", raw)
    me._discogs_styles_for = lambda raw: []
    raw, _rem, _state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("no styles either, but MusicBrainz knows it by id: found, thin (not \"not found\")",
          raw and raw.get("thin") and raw.get("mbid") == MB1 and not raw.get("genres"), raw)
    answers.update(soulsync=TRANSIENT)
    raw, _rem, state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("...but not while a source did not answer: it stays due for a fuller answer",
          raw is None and state.get("soulsync", {}).get("status") == "transient", state)
    answers.update(soulsync=None)
    wm.artist_facts = lambda mbid: asyncio.sleep(0, result=None)        # Wikidata did not answer
    raw, _rem, state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("Wikidata away holds nothing up: thin, but kept provisional to be asked again",
          raw and raw.get("thin") and state["wikidata"]["status"] == "transient"
          and me._thin_retry(raw), state)
    wm.artist_facts = fake_facts
    check("...a thin profile Wikidata did answer for is final",
          not me._thin_retry({"thin": True, "sources_state": {"wikidata": {"status": "miss"}}}))
    answers.update(soulsync=None, mb=None)
    raw, _rem, _state = run(me._streaming_fetch_runner(ctx, ["soulsync", "mb", "wikidata"]))
    check("no id, no genres, no styles: still not found", raw is None)
    raw, _rem, _state = run(me._streaming_fetch_runner({"title": "A Film", "media_type": "movie"}, []))
    check("films are untouched by the music fallback", raw is None)
finally:
    me._fetch_source, wm.artist_facts, me._discogs_styles_for = _fetch, _facts, _styles


# ── a thin artist gets its profile without the model ────────────────────────
print("the profile of a thin artist")


class NoModel:
    def __init__(self, *a, **k):
        raise AssertionError("the model was asked")

_client = me.ollama_client
me.ollama_client = NoModel
try:
    prof = run(me._summarize_with_small_llm({
        "title": "Harbour Lights", "media_type": "music", "mbid": MB1, "type": "Group", "country": "NO",
        "disambiguation": "Norwegian dream pop band", "source": "mb", "thin": True}))
finally:
    me.ollama_client = _client
check("no model, no invented genres; MusicBrainz' own description is what it is embedded by",
      prof and prof["genres"] == [] and "Norwegian dream pop band" in prof["embedding_text"], prof)
from src.routers.enrichment import _is_rule_based  # noqa: E402
check("...a finished profile, not a fallback waiting for the model (retried every run)",
      prof["source"].endswith("+" + me.ID_ONLY) and not _is_rule_based(prof), prof.get("source"))
check("a rule-based fallback for a model that is away keeps its label",
      _is_rule_based(me._rule_based_profile({"title": "X", "media_type": "music", "genres": ["Rock"],
                                             "source": "mb"})))


# ── Wikidata: an identity join, then the labels and the intro ───────────────
print("wikidata")


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.headers = status, body, {}

    def json(self):
        return self._body


class FakeClient:
    def __init__(self, claimed_mbid):
        self.claimed, self.asked = claimed_mbid, []

    async def get(self, url, params=None):
        p = params or {}
        self.asked.append((url, p.get("action"), p.get("list") or p.get("props") or p.get("prop")))
        if p.get("list") == "search":
            return Resp({"query": {"search": [{"title": "Q42"}]}})
        if p.get("action") == "wbgetentities" and "claims" in p.get("props", ""):
            return Resp({"entities": {"Q42": {
                "claims": {"P434": [{"mainsnak": {"datavalue": {"value": self.claimed}}}],
                           "P136": [{"mainsnak": {"datavalue": {"value": {"id": "Q10"}}}},
                                    {"mainsnak": {"datavalue": {"value": {"id": "Q11"}}}}]},
                "sitelinks": {"enwiki": {"title": "Harbour Lights (band)"}}}}})
        if p.get("action") == "wbgetentities":
            return Resp({"entities": {"Q10": {"labels": {"en": {"value": "dream pop"}}},
                                      "Q11": {"labels": {"en": {"value": "shoegaze"}}}}})
        return Resp({"query": {"pages": {"1": {"extract": "Harbour Lights are a  band\nfrom the coast."}}}})


c = FakeClient(MB1)
got = run(wm._fetch(c, MB1))
check("the entity's genres by their English labels, the article and its intro",
      got == {"qid": "Q42", "genres": ["dream pop", "shoegaze"], "wikipedia": "Harbour Lights (band)",
              "intro": "Harbour Lights are a band from the coast."}, got)
check("...asked of Wikidata by the id, and of Wikipedia by the article", c.asked[0][2] == "search"
      and any(u == wm.WIKI_API for u, _a, _w in c.asked), c.asked)
check("an entity the search found that does not carry the id is not this artist",
      run(wm._fetch(FakeClient(MB2), MB1)) == {})
check("a malformed id asks nothing", run(wm.artist_facts("not-an-mbid")) == {})
check("the run's shape: the genres, the intro as the bio",
      wm.as_source(got)["genres"] == ["dream pop", "shoegaze"] and wm.as_source(got)["bio"].startswith("Harbour")
      and wm.as_source({"genres": [], "intro": ""}) is None)


# ── each member's most played artists of four weeks ─────────────────────────
print("the top artists")
from _checks import memory_engine  # noqa: E402
from src.database.models import Base, EnrichmentStatus as ES, User, WatchHistoryEntry as W  # noqa: E402

eng = memory_engine()
Base.metadata.create_all(bind=eng)
db = sessionmaker(bind=eng)()
db.add_all([User(id=1, plex_user_id="1", plex_username="owner", is_admin=True),
            User(id=2, plex_user_id="2", plex_username="member")])
now = datetime(2026, 12, 3, 20, 0)


def plays(uid, artist, n, days_ago=3):
    for i in range(n):
        db.add(W(user_id=uid, plex_user_id=str(uid), plex_item_id=f"{uid}{artist}{i}", title=f"Song {i}",
                 series_title=artist, media_type="music", viewed_at=now - timedelta(days=days_ago, minutes=i)))

plays(1, "Harbour Lights", 9)
plays(1, "Quiet Engines", 5)
plays(1, "Third Wheel", 2)
plays(1, "Old Love", 30, days_ago=40)          # outside the four weeks
plays(2, "Paper Moons", 6)
plays(2, "Harbour Lights", 4)
db.commit()
top = wm.top_artists(db, now, per_member=2)
check("each member's own top artists of the last four weeks, together, a name once",
      sorted(top) == ["Harbour Lights", "Paper Moons", "Quiet Engines"], top)
db.add_all([ES(plex_rating_key="lidarr:7", title="Harbour Lights", media_category="music"),
            ES(plex_rating_key="m-9", title="Harbour Lights", media_category="movie")])
db.commit()
check("...matched to their music rows", wm._artist_rows(db, ["harbour lights"]) == [("Harbour Lights", "lidarr:7")])
db.close()

from src.cache.metadata_cache import MetadataCache  # noqa: E402
with MetadataCache() as mc:
    mc.set_cache("raw:music:lidarr:7", {"title": "Harbour Lights", "mbid": MB1, "bio": "Old bio."}, days=30)
    mc.set_cache("raw:music:lidarr:8", {"title": "Quiet Engines"}, days=30)
wm.artist_facts = fake_facts
facts_by_mbid[MB1] = {"qid": "Q1", "genres": ["dream pop"], "intro": "Harbour Lights are a band.",
                      "wikipedia": "Harbour Lights (band)"}
try:
    first = run(wm.topup_artist("Harbour Lights", "lidarr:7"))
    with MetadataCache() as mc:
        doc = mc.get_cache("raw:music:lidarr:7")["response"]
    check("a top artist's stored data gets Wikidata's genres and the intro, its own bio kept",
          first is True and doc.get("wd_genres") == ["dream pop"] and doc.get("bio") == "Old bio."
          and doc.get("wiki_intro") == "Harbour Lights are a band." and doc.get("wd_artist_checked"), doc)
    check("...and is not asked again", run(wm.topup_artist("Harbour Lights", "lidarr:7")) is False)
    check("an artist without a MusicBrainz id yet waits, unstamped",
          run(wm.topup_artist("Quiet Engines", "lidarr:8")) is None)
finally:
    wm.artist_facts = _facts

block = me.format_verified_block({"title": "Harbour Lights", "media_type": "music",
                                  "wd_genres": ["dream pop"], "bio": "Old bio.",
                                  "wiki_intro": "Harbour Lights are a band."})
check("the curator reads them: the genres and the intro beside the bio",
      "Genres (Wikidata)" in block and "dream pop" in block and "Wikipedia" in block
      and "Harbour Lights are a band." in block, block)


# ── the artists already written off are due again, once ─────────────────────
print("the migration")
import src.database.connection as conn_mod  # noqa: E402
eng = memory_engine()
conn_mod.engine = eng
Base.metadata.create_all(bind=eng)
with eng.begin() as c:
    c.exec_driver_sql("PRAGMA user_version = 4")
S = sessionmaker(bind=eng)
db = S()
later = datetime.utcnow() + timedelta(days=20)
db.add_all([
    ES(plex_rating_key="lidarr:1", title="Lost Band", media_category="music", error="Not found: no_source_data",
       attempt_count=6, next_retry_at=later),
    ES(plex_rating_key="spotify:artist:x", title="Streamed Only", media_category="music",
       error="Not found: no_source_data", attempt_count=6, next_retry_at=later),
    ES(plex_rating_key="m-1", title="A Film", media_category="movie", error="Not found: no_source_data",
       attempt_count=6, next_retry_at=later)])
db.commit()
db.close()
conn_mod._migrate_columns()
db = S()
lib = db.query(ES).filter_by(plex_rating_key="lidarr:1").one()
check("a library artist written off is due within two days, its tries not counted",
      lib.attempt_count == 1 and lib.next_retry_at <= datetime.utcnow() + timedelta(days=2, minutes=1),
      (lib.attempt_count, lib.next_retry_at))
check("artists only streamed and other media are left alone",
      all(r.attempt_count == 6 for r in db.query(ES).filter(ES.plex_rating_key != "lidarr:1")))
db.close()

check.done()
