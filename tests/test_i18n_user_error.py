"""A refusal answers in the language of the UI that asked.

The front end sends ``X-UI-Language`` with every call (api.authHeaders); a
router raises ``UserError(status, "err.area.name", **values)`` instead of an
English HTTPException, and main.py's handler answers
``{"detail": <text in that language>, "key", "vars"}`` so the front end can
draw the text itself (ui._errMsg). Without the header, Accept-Language
decides, else English.

    python tests/test_i18n_user_error.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import os

os.environ["ALLOWED_HOSTS"] = ""          # a developer's .env must not decide the default
app_db()

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.services import i18n  # noqa: E402

# ── picking the language ────────────────────────────────────────────────────
check("a region tag counts as its language", i18n.pick_language("de-DE") == "de")
check("the first known one wins, unknown ones are skipped", i18n.pick_language(None, "fr", "de", "en") == "de")
check("nothing known: English", i18n.pick_language() == "en" and i18n.pick_language("fr", "") == "en")


class _Req:
    def __init__(self, headers):
        self.headers = headers

check("the UI's header wins over the browser's languages",
      i18n.request_language(_Req({"x-ui-language": "en", "accept-language": "de-DE,de;q=0.9"})) == "en")
check("...without it, Accept-Language decides",
      i18n.request_language(_Req({"accept-language": "fr-FR,de;q=0.8,en;q=0.5"})) == "de")
check("...and without either, English", i18n.request_language(_Req({})) == "en"
      and i18n.request_language(object()) == "en")

# ── the error itself ────────────────────────────────────────────────────────
e = i18n.UserError(409, "err.hosts.away", node="Box")
check("a UserError is an HTTPException with the English text as its detail (logs, tests)",
      isinstance(e, HTTPException) and e.status_code == 409 and e.detail == "Box is not reachable right now")
check("...its body in German: the text, the key and its values",
      e.body("de") == {"detail": "Box ist gerade nicht erreichbar", "key": "err.hosts.away", "vars": {"node": "Box"}})

# ── through the app ─────────────────────────────────────────────────────────
import src.main as main  # noqa: E402

client = TestClient(main.app)
url = "/api/hosts/pc/goodbye"
de = client.post(url, json={}, headers={"X-UI-Language": "de"})
check("a refusal over HTTP answers in the UI's language, with key and values",
      de.status_code == 401 and de.json() == {"detail": "Agent-Token erforderlich", "key": "err.hosts.token",
                                              "vars": {}}, (de.status_code, de.text))
en = client.post(url, json={})
check("...in English when nobody says otherwise", en.status_code == 401 and en.json()["detail"] == "Agent token required")
check("...the browser's language where the UI sent none",
      client.post(url, json={}, headers={"Accept-Language": "de-AT"}).json()["detail"] == "Agent-Token erforderlich")

# ── the routers' refusals ─────────────────────────────────────────────────
me = client.get("/api/users/me", headers={"X-UI-Language": "de"})
check("a signed-out call hears it in the UI's language, by key",
      me.status_code == 401 and me.json()["key"] == "err.auth.no_token"
      and me.json()["detail"] == i18n.t("err.auth.no_token", "de"), (me.status_code, me.text))
lost = client.get("/api/no/such/path", headers={"X-UI-Language": "de"})
check("an unknown API path too", lost.status_code == 404 and lost.json()["detail"] == "Unbekannter API-Pfad",
      (lost.status_code, lost.text))
# ── a failed check in a JSON answer (setup's connection tests, chunk 5) ─────
f = i18n.failed("err.test.no_connect", what="Plex")
check("a failed check: English error for the log and code, its spec for the UI",
      f["ok"] is False and f["error"] == "Could not connect to Plex - check the address and that it is running"
      and i18n.word(f["error_i18n"], "de") == "Keine Verbindung zu Plex – prüf die Adresse und ob es läuft", f)
import asyncio  # noqa: E402

from src.services import setup_wizard as sw  # noqa: E402
r = asyncio.run(sw.test_tmdb("eyJ.a.b"))
check("a real check answers by key (TMDB's long token)", r["error_i18n"] == {"i18n": "err.test.tmdb_token"}
      and "short API Key" in r["error"], r)
check("...a hosted service that cannot be reached says so without an address to check",
      sw._test_failed(None, OSError("x"))["error_i18n"] == {"i18n": "err.test.hosted_no_connect"})
w = sw.endpoint_privacy_note("http://8.8.8.8:8096")
check("the privacy warning is a spec too, with its host",
      w == {"i18n": "setup.privacy_warning", "vars": {"host": "8.8.8.8"}}
      and "8.8.8.8" in i18n.word(w, "de") and sw.endpoint_privacy_note("http://192.168.1.2:8096") is None, w)

h = i18n.UserError(401, "err.auth.session_expired", headers={"WWW-Authenticate": "Bearer"})
check("a UserError carries headers like an HTTPException, and they are no value",
      h.headers == {"WWW-Authenticate": "Bearer"} and h.values == {})
import json  # noqa: E402
x = i18n.UserError(502, "err.arr.add_failed", service="Radarr", error=ValueError("timed out"))
check("a value that is no JSON (an exception) travels as its text",
      x.values["error"] == "timed out" and json.loads(json.dumps(x.body("de")))["vars"]["error"] == "timed out"
      and x.detail == "Adding to Radarr failed: timed out", x.detail)

check.done()
