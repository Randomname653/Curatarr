"""An answer that is not Jellyfin's is no answer.

Something in front of the server (a proxy, a login gate) can answer 200 with
a page, or with JSON that is no item list. The adapter read the latter as
"the list is empty", and empty means things here: a limbo deletion went
through, a music library lost its tags, half a library's profiles were
pruned, a playlist did not exist yet and was made a second time, the plugin's
history was imported and never asked for again. Jellyfin
itself always sends ``Items``, for an empty result too.

    python tests/test_jellyfin_unreadable_answer.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import httpx

import src.database.connection as conn_mod
from src.database.models import (AppState, CuratorResolutionLog, DeletionProposal, LibraryConfig,
                                 MediaTechProfile, MusicTag, User)
app_db()

from media_server_fixtures import JellyfinWriteServer
from src.config import settings
from src.services import limbo_reconcile
import src.services.media_server as ms
from src.services.media_server import jellyfin_adapter as jfa, jellyfin_history, jellyfin_music, jellyfin_tech
from src.services.media_server.base import ServerUser

JANE = "b0c1d2e3f405162738495a6b7c8d9e0f"
FILM_A, HOME = "4b1d2f3e5a6c7b8d9e0f1a2b3c4d5e6f", "5c2e3f4a6b7d8c9e0f1a2b3c4d5e6f70"
ARTIST_E = "6d7e8f90a1b2c3d4e5f60718293a4b5c"
LIB_MOV, LIB_MUS = "f137a2dd21bbc1b99aa5c0f6bf02a805", "7e64e319657a9516ec78490da03edccb"
run = asyncio.run

with conn_mod.get_db_session() as db:
    db.add(User(id=1, plex_user_id=JANE, plex_username="jane", is_admin=True))
    db.commit()
    db.add_all([LibraryConfig(plex_section_key=LIB_MOV, plex_section_title="Movies",
                              plex_section_type="movie", media_category="movie"),
                DeletionProposal(id=1, user_id=1, title="Film A", service="jellyfin", media_id=FILM_A,
                                 reason="pitch", confidence=0.8, storage_mb=1024, status="limbo",
                                 category="movie")])
    db.commit()

SRV = JellyfinWriteServer()
real = SRV.transport().handler
broken = None                # (which requests, the answer they get instead)


def handler(request: httpx.Request) -> httpx.Response:
    if broken and broken[0](request):
        return broken[1]()
    # The recorded walks are whole files: cut the page the adapter asks for.
    r, q = real(request), request.url.params
    if r.status_code == 200 and request.url.path == "/Items" and q.get("StartIndex"):
        body, at = r.json(), int(q["StartIndex"])
        return httpx.Response(200, json={**body, "Items": body["Items"][at:at + int(q["Limit"])]})
    return r


settings.MEDIA_SERVER_TYPE = "jellyfin"
settings.JELLYFIN_URL = "http://jf:8096"
A = jfa.JellyfinAdapter("http://jf:8096", "jf-key", transport=httpx.MockTransport(handler))
ms.get_adapter = lambda *a, **kw: A

ANSWERS = [("JSON without a list", lambda: httpx.Response(200, json={"error": "blocked"})),
           ("a JSON list", lambda: httpx.Response(200, json=[])),
           ("a web page", lambda: httpx.Response(200, text="<html>sign in</html>")),
           ("an empty body", lambda: httpx.Response(200))]


def items_get(request):
    return request.method == "GET" and (request.url.path.endswith("/Items")
                                        or request.url.path == "/Artists/AlbumArtists")


def outcome(coro):
    """The call's result, or the exception it ended with."""
    try:
        return run(coro)
    except Exception as e:  # noqa: BLE001 - the kind is what the checks look at
        return e


def proposal():
    with conn_mod.get_db_session() as db:
        return db.get(DeletionProposal, 1).status, db.query(CuratorResolutionLog).count()


def tags():
    with conn_mod.get_db_session() as db:
        return sorted(t for (t,) in db.query(MusicTag.tag))


def profiles():
    with conn_mod.get_db_session() as db:
        return {k for (k,) in db.query(MediaTechProfile.plex_rating_key)}


run(jellyfin_music.run_music_tags(adapter=A))
run(jellyfin_tech.sync_tech_profiles(force=True))
jane = ServerUser(key=JANE, name="jane")
run(A.upsert_playlist(jane, "Mine", [FILM_A]))
run(A.upsert_collection(None, "Shelf", [FILM_A]))
had_tags, had_profiles = tags(), profiles()
check("the healthy server fills tags and profiles", bool(had_tags) and {FILM_A, HOME} <= had_profiles)

for name, answer in ANSWERS:
    print(f"\n-- {name} --")
    broken = (items_get, answer)
    stats = run(limbo_reconcile.reconcile_limbo())
    check(f"{name}: a waiting deletion stays waiting, nothing is recorded as deleted",
          stats["unanswered"] == 1 and proposal() == ("limbo", 0))
    check(f"{name}: a delete that cannot be read back is no success",
          outcome(A.delete_item(HOME)) is not True)
    SRV.deleted.clear()
    check(f"{name}: an artist whose albums cannot be listed is not 'deleted'",
          outcome(A.delete_artist(ARTIST_E)) is not True)
    check(f"{name}: the music tags are kept and the walk says it is not done",
          outcome(jellyfin_music.run_music_tags(adapter=A)) is False and tags() == had_tags)
    outcome(A.upsert_playlist(jane, "Mine", [FILM_A]))
    outcome(A.upsert_collection(None, "Shelf", [FILM_A]))
    check(f"{name}: no second copy of a playlist or a shelf",
          len(SRV.playlists) == 1 and len(SRV.collections) == 1)
    check(f"{name}: a search is a failure, not 'not in the library'",
          isinstance(outcome(A.search("Film A", "movie")), jfa.JellyfinError))

    # The Playback Reporting plugin's plays are imported once per member.
    broken = (lambda r: r.url.path.startswith("/user_usage_stats/"), answer)
    outcome(jellyfin_history.import_report(A, 1, JANE))
    broken = None
    again = run(jellyfin_history.import_report(A, 1, JANE))
    check(f"{name}: the plugin's history is not ticked off as imported", again.get("plugin") is True)
    with conn_mod.get_db_session() as db:
        db.query(AppState).filter(AppState.key.like("jellyfin_report%")).delete()
        db.commit()

    # The first page is fine, the second is not: a part is not the library.
    page, jfa._PAGE = jfa._PAGE, 1
    broken = (lambda r: r.url.path == "/Items" and r.url.params.get("StartIndex") == "1", answer)
    outcome(jellyfin_tech.sync_tech_profiles(force=True))
    check(f"{name} on page two: no profile is pruned", profiles() == had_profiles)
    check(f"{name} on page two: the orphan cleanup gets no key list",
          "keys" not in run(jellyfin_history.live_item_keys()))
    jfa._PAGE = page

    for d in (SRV.playlists, SRV.collections):      # each round starts from one copy
        for k in list(d)[1:]:
            d.pop(k)
    broken = None
    run(jellyfin_music.run_music_tags(adapter=A))
    run(jellyfin_tech.sync_tech_profiles(force=True))
    with conn_mod.get_db_session() as db:
        db.query(CuratorResolutionLog).delete()
        db.query(DeletionProposal).update({"status": "limbo"})
        db.commit()

print("\n-- Jellyfin's own empty list --")
SRV.deleted.add(FILM_A)
check("a title Jellyfin no longer has still counts as gone", run(A.key_exists(FILM_A)) is False)
stats = run(limbo_reconcile.reconcile_limbo())
check("...and its waiting deletion is recorded", stats["resolved"] == 1 and proposal()[0] not in ("limbo", "pending"))
check("a search without a hit is still None", run(A.search("No Such Film", "movie")) is None)
check.done()
