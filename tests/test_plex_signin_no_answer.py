"""plex.tv out of reach, or a proxy's page in its place, during a sign-in.

The sign-in routes read only plex.tv's own refusals. A timeout, or a 200 that
is not plex.tv's JSON, left them as a bare 500: the login button said
"Internal Server Error", and the setup wizard's last step - the settings
already saved - reported a failed setup and never built the models, because
a background task only runs after an answer.

    python tests/test_plex_signin_no_answer.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import httpx

conn = app_db()

from fastapi.testclient import TestClient  # noqa: E402
from pydantic import SecretStr  # noqa: E402

import src.routers.auth as auth  # noqa: E402
import src.routers.setup as st  # noqa: E402
import src.services.media_server.plex_connect as pc  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import User  # noqa: E402
from src.main import app  # noqa: E402
from src.services import rate_limit  # noqa: E402

settings.JWT_SECRET = SecretStr("test-only-secret-never-shipped-32-bytes-min-per-rfc7518")
settings.PLEX_LOGIN_REQUIRE_MEMBERSHIP = False
app.dependency_overrides[auth.require_admin_or_first_run] = lambda: None
web = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)

PIN = {"id": 4242, "code": "ABCD1234", "authToken": "tok"}
ACCOUNT = {"id": 2002, "username": "Member A"}


def timeout(request):
    raise httpx.ConnectTimeout("", request=request)


BROKEN = {"a timeout": timeout,
          "a proxy's page": lambda r: httpx.Response(201 if r.method == "POST" else 200,
                                                     text="<html>blocked</html>"),
          "a JSON list": lambda r: httpx.Response(201 if r.method == "POST" else 200, json=[]),
          "a JSON object of something else": lambda r: httpx.Response(
              201 if r.method == "POST" else 200, json={"error": "blocked"})}
plex = {"pins": None, "user": None}     # a broken answer per part of plex.tv, None = it works


def plex_tv(request):
    part = "user" if request.url.path.endswith("/user") else "pins"
    if plex[part]:
        return plex[part](request)
    return httpx.Response(201 if request.method == "POST" else 200,
                          json=ACCOUNT if part == "user" else PIN)


_Real = httpx.AsyncClient
httpx.AsyncClient = lambda **kw: _Real(transport=httpx.MockTransport(plex_tv))


def said_so(r):
    """A 502 with a text the UI has in its own language."""
    return r.status_code == 502 and "plex.tv" in r.json()["detail"] and bool(r.json()["key"])


def fresh():
    auth._pin_create_rate_limit.clear()
    auth.poll_rate_limit.clear()
    rate_limit.reset("plex-poll-ip")
    rate_limit.reset("plex-setup-poll-ip")


def users():
    with conn.get_db_session() as db:
        return db.query(User).count()


def poll(pin):
    return web.get(f"/api/auth/plex/poll/{pin['pin_id']}", headers={"X-Plex-Pin-Nonce": pin["nonce"]})


built = []


async def _build(*a, **kw):
    built.append(a)


st._write_env_or_400 = lambda cfg: None
st._reload_after_setup = lambda: None
st.build_ollama_models = _build


def finish_setup():
    built.clear()
    server = pc.Server("srv", "Server A", "1", "server-token", url="http://192.168.1.2:32400")
    return web.post("/api/setup/complete",
                    json={"plex_ticket": pc.hold("tok", "cid", [server]), "plex_server_id": "srv"})


for name, broken in BROKEN.items():
    print(f"-- {name} --")
    fresh()
    plex.update(pins=broken, user=None)
    r = web.post("/api/auth/plex/pin")
    check(f"the login button says plex.tv did not answer: {name}", said_so(r), (r.status_code, r.text[:80]))
    r = web.post("/api/setup/plex/connect")
    check(f"so does the wizard's: {name}", said_so(r), (r.status_code, r.text[:80]))

    plex.update(pins=None, user=broken)
    pin = web.post("/api/auth/plex/pin").json()
    r = poll(pin)
    check(f"the account lookup says so too: {name}", said_so(r), (r.status_code, r.text[:80]))
    r = finish_setup()
    check(f"setup is finished, with a note about the sign-in: {name}",
          r.status_code == 200 and "plex.tv" in r.json().get("login_error", ""), (r.status_code, r.text[:80]))
    check(f"...and the models are built: {name}", len(built) == 1, built)
    check(f"no account is made: {name}", users() == 0, users())

for name in ("a timeout", "a proxy's page", "a JSON list"):
    fresh()
    plex.update(pins=None, user=None)
    pin = web.post("/api/auth/plex/pin").json()
    wizard = web.post("/api/setup/plex/connect").json()
    plex.update(pins=BROKEN[name])
    r = poll(pin)
    check(f"the poll says so: {name}", said_so(r), (r.status_code, r.text[:80]))
    r = web.get(f"/api/setup/plex/connect/{wizard['login_id']}", headers={"X-Plex-Login-Nonce": wizard["nonce"]})
    check(f"so does the wizard's: {name}", said_so(r), (r.status_code, r.text[:80]))

print("-- plex.tv is back --")
fresh()
plex.update(pins=None, user=None)
r = poll(pin)       # the PIN of the last round
check("the same PIN still signs in once plex.tv answers",
      r.status_code == 200 and r.json()["user"]["username"] == "Member A" and users() == 1, r.text[:80])
r = finish_setup()
check("a setup with plex.tv there signs the owner in",
      r.status_code == 200 and bool(r.json()["login"]["token"]) and "login_error" not in r.json(), r.text[:80])

httpx.AsyncClient = _Real
app.dependency_overrides.clear()
check.done()
