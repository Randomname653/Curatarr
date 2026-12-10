"""Request bodies are bounded before auth sees them.

    python tests/test_body_size_limit.py

FastAPI reads a route's body (JSON into memory, multipart into temp
files) before the route's dependencies run, so an anonymous POST used to
be taken in whole and only then answered 401. These checks send the
bodies a stranger on the network could send and count how much of each
the server actually pulled.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import datetime as dt

app_db()

import jwt as jose_jwt  # noqa: E402 - PyJWT
import starlette.datastructures as sd  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import src.database.connection as conn_mod  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import User  # noqa: E402
from src.main import app  # noqa: E402
from src.routers import imports  # noqa: E402

MB = 1024 * 1024
db = conn_mod.SessionLocal()
admin = User(plex_user_id="a1", plex_username="a1", is_admin=True, is_active=True)
db.add(admin)
db.commit()
now = dt.datetime.now(dt.timezone.utc)
ADMIN_TOKEN = jose_jwt.encode({"sub": str(admin.id), "admin": True, "iat": now,
                               "exp": now + dt.timedelta(days=1)},
                              settings.effective_jwt_secret, algorithm="HS256")

client = TestClient(app)

spooled = {"bytes": 0}
_write = sd.UploadFile.write


async def _counting_write(self, data):
    spooled["bytes"] += len(data)
    return await _write(self, data)


sd.UploadFile.write = _counting_write


class Body:
    """A body of ``mb`` 1 MB chunks between ``head`` and ``tail``."""

    def __init__(self, head: bytes, mb: int, tail: bytes):
        self.head, self.mb, self.tail = head, mb, tail

    def __iter__(self):
        yield self.head
        chunk = b"A" * MB
        for _ in range(self.mb):
            yield chunk
        yield self.tail


B = "----curatarr"
MULTIPART = {"Content-Type": f"multipart/form-data; boundary={B}"}


def multipart(mb: int, name: str = "Streaming_History_Audio_2024.json") -> Body:
    head = (f'--{B}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
            f"Content-Type: application/json\r\n\r\n").encode()
    return Body(head, mb, f"\r\n--{B}--\r\n".encode())


# ── anonymous JSON ──────────────────────────────────────────────────────────
print("anonymous JSON body")


def asgi_post(path: str, body: Body, content_type: str) -> tuple[int, int]:
    """POST ``body`` straight into the ASGI app in 1 MB messages (the test
    client sends one message, so it cannot show where reading stopped).
    Returns (status, bytes the app pulled)."""
    chunks = iter(body)
    pulled = {"n": 0}
    out = {}

    async def receive():
        try:
            chunk = next(chunks)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        pulled["n"] += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": True}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
             "root_path": "", "query_string": b"", "server": ("testserver", 80),
             "client": ("192.0.2.9", 5000),
             "headers": [(b"host", b"testserver"), (b"content-type", content_type.encode()),
                         (b"transfer-encoding", b"chunked")]}
    asyncio.run(app(scope, receive, send))
    return out.get("status"), pulled["n"]


status, pulled = asgi_post("/api/chat/message", Body(b'{"message":"', 64, b'"}'),
                           "application/json")
check("a 64 MB anonymous chat body is refused as too large", status == 413)
check("...after at most the 16 MB cap was read", pulled <= 17 * MB)

r = client.post("/api/chat/message", content=b"{}",
                headers={"Content-Type": "application/json", "Content-Length": str(64 * MB)})
check("a declared Content-Length past the cap is refused up front", r.status_code == 413)

r = client.post("/api/chat/message", json={"message": "hi"})
check("a small anonymous body still reaches auth (401)", r.status_code == 401)

# ── anonymous upload ────────────────────────────────────────────────────────
print("anonymous upload")
for path in ("/api/import/spotify/files", "/api/import/netflix/files"):
    spooled["bytes"] = 0
    r = client.post(path, content=multipart(32), headers=MULTIPART)
    check(f"{path}: anonymous upload is answered 401", r.status_code == 401)
    check(f"{path}: ...without spooling a byte of it", spooled["bytes"] == 0)

# ── the admin's upload still works ──────────────────────────────────────────
print("admin upload")
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
real_save = imports.spotify_import.save_upload
real_pending = imports.spotify_import.pending_files
seen = []
imports.spotify_import.save_upload = lambda n, c: seen.append((n, len(c))) or {"saved": [n], "rejected": []}
imports.spotify_import.pending_files = lambda: []
try:
    files = [("files", ("Streaming_History_Audio_2024.json", b"[]", "application/json")),
             ("files", ("Streaming_History_Audio_2023.json", b"[1]", "application/json"))]
    r = client.post("/api/import/spotify/files", files=files, headers=AUTH)
    check("an admin's two-file upload is saved", r.status_code == 200
          and r.json()["saved"] == ["Streaming_History_Audio_2024.json",
                                    "Streaming_History_Audio_2023.json"])
    check("...with each file's bytes", seen == [("Streaming_History_Audio_2024.json", 2),
                                                ("Streaming_History_Audio_2023.json", 3)])
    many = [("files", (f"Streaming_History_Audio_{i}.json", b"[]", "application/json"))
            for i in range(imports._MAX_FILES + 1)]
    r = client.post("/api/import/spotify/files", files=many, headers=AUTH)
    check("more than the file limit is still 413", r.status_code == 413)
    r = client.post("/api/import/spotify/files", data={"x": "1"}, headers=AUTH)
    check("an upload without files is 422", r.status_code == 422)
    seen.clear()
    r = client.post("/api/import/spotify/files", content=multipart(24), headers={**MULTIPART, **AUTH})
    check("a 24 MB upload passes the JSON cap (the upload routes have their own)",
          r.status_code == 200 and seen == [("Streaming_History_Audio_2024.json", 24 * MB)])
finally:
    imports.spotify_import.save_upload = real_save
    imports.spotify_import.pending_files = real_pending

check("the upload cap is the documented 20 x 200 MB plus framing",
      imports.UPLOAD_BODY_MAX_BYTES == 20 * 200 * MB + MB)

check.done()
