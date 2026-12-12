"""The GUI data-import path, and the setup wizard's three-headed schema.

    python tests/test_gui_import.py

Offline — file handling runs against a temp directory, nothing touches the
database or the network.

Why the schema block exists: the wizard's fields live in THREE places
(SETUP_FIELDS in the backend, SetupCompleteRequest for /complete, and the
hand-written frontend forms). OMDb sat in two of the three from the start —
pydantic silently dropped the value, so the wizard never actually saved an
OMDb key, and nothing anywhere errored.
"""
from _harness import check  # noqa: I001 - first: temp stores

import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from tests.frontend_files import everything as _frontend_everything  # index.html + js/app.js

ROOT = Path(__file__).resolve().parents[1]


from src.services import spotify_import as si  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="curatarr-import-test-"))

# ── file classification ─────────────────────────────────────────────────────

check("the extended history is usable",
      si._classify("Streaming_History_Audio_2023_4.json") == "usable"
      and si._classify("endsong_0.json") == "usable")
check("the basic export is recognised and refused — it lacks the completion "
      "signal replay counting needs",
      si._classify("StreamingHistory0.json") == "basic")
check("anything else is neither", si._classify("notes.txt") == "other")

# ── uploads ─────────────────────────────────────────────────────────────────

r = si.save_upload("Streaming_History_Audio_2024_1.json", b"[]", TMP)
check("a usable file is stored", r["saved"] == ["Streaming_History_Audio_2024_1.json"])

r = si.save_upload("StreamingHistory0.json", b"[]", TMP)
check("the basic export is rejected with an explanation",
      not r["saved"] and "EXTENDED" in r["rejected"][0][1])

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as zf:
    zf.writestr("MyData/Streaming_History_Audio_2022.json", "[]")
    zf.writestr("MyData/Read_Me_First.pdf", "x")
    zf.writestr("MyData/StreamingHistory1.json", "[]")
r = si.save_upload("my_spotify_data.zip", buf.getvalue(), TMP)
check("a whole export zip is unpacked to just the usable members",
      r["saved"] == ["Streaming_History_Audio_2022.json"]
      and len(r["rejected"]) == 2)

check("garbage bytes with a .zip name do not crash the upload",
      si.save_upload("fake.zip", b"not a zip", TMP)["rejected"][0][1]
      == "not a readable zip archive")

check("pending lists exactly the usable files",
      sorted(p["name"] for p in si.pending_files(TMP))
      == ["Streaming_History_Audio_2022.json",
          "Streaming_History_Audio_2024_1.json"])

# path traversal: a hostile zip member name must not escape the import dir
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as zf:
    zf.writestr("../../evil_Streaming_History_Audio_1.json", "[]")
r = si.save_upload("evil.zip", buf.getvalue(), TMP)
escaped = (TMP.parent / "evil_Streaming_History_Audio_1.json").exists()
check("a zip member cannot climb out of the import directory", not escaped)

check("clear removes them", si.clear_pending(TMP) >= 2
      and si.pending_files(TMP) == [])

# ── what a stored export keeps ──────────────────────────────────────────────

# An extended-history entry also names the Spotify account, the IP address
# and the client of every play. The file stays in imported/ after the import,
# so only what the importer reads may be written to disk.
EXPORT = [
    {"ts": "2024-05-01T20:00:00Z", "username": "marker-account", "platform": "ios",
     "ms_played": 200_000, "conn_country": "ZZ", "ip_addr": "192.0.2.77",
     "user_agent_decrypted": "marker-agent", "master_metadata_track_name": "Track A",
     "master_metadata_album_artist_name": "Artist B",
     "master_metadata_album_album_name": "Album C", "spotify_track_uri": "spotify:track:a",
     "episode_name": None, "audiobook_title": None, "reason_start": "clickrow",
     "reason_end": "trackdone", "shuffle": False, "skipped": None, "offline": False,
     "offline_timestamp": 1714593600, "incognito_mode": False},
    {"ts": "2024-05-01T20:05:00Z", "username": "marker-account", "platform": "android",
     "ms_played": 9_000, "ip_addr": "192.0.2.77", "master_metadata_track_name": "Track D",
     "master_metadata_album_artist_name": "Artist B", "spotify_track_uri": "spotify:track:d",
     "reason_end": "fwdbtn", "shuffle": True, "skipped": True},
    {"ts": "2024-05-01T20:10:00Z", "username": "marker-account", "ip_addr": "192.0.2.77",
     "episode_name": "A podcast", "ms_played": 900_000},
]
raw = json.dumps(EXPORT).encode("utf-8")
r = si.save_upload("Streaming_History_Audio_2024_5.json", raw, TMP)
stored_bytes = (TMP / "Streaming_History_Audio_2024_5.json").read_bytes()
stored = json.loads(stored_bytes)
check("a stored export keeps no account name, IP address or client string",
      r["saved"] == ["Streaming_History_Audio_2024_5.json"]
      and not any(m in stored_bytes for m in (b"marker-account", b"192.0.2.77",
                                               b"marker-agent", b"conn_country")))
check("the stored export reads exactly as the upload did",
      len(stored) == len(EXPORT)
      and [si._entry(e) for e in stored] == [si._entry(e) for e in EXPORT])

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as zf:
    zf.writestr("Spotify Extended Streaming History/Streaming_History_Audio_2024_6.json", raw)
si.save_upload("my_spotify_data.zip", buf.getvalue(), TMP)
check("a file unpacked from the zip is trimmed the same way",
      b"192.0.2.77" not in (TMP / "Streaming_History_Audio_2024_6.json").read_bytes())

si.save_upload("Streaming_History_Audio_2024_7.json", b"{not json", TMP)
check("a file that is not JSON is stored as it came, for the import to report",
      (TMP / "Streaming_History_Audio_2024_7.json").read_bytes() == b"{not json")
si.clear_pending(TMP)

# ── the completion rule matches the Plex path ───────────────────────────────

# A bad timestamp is None (the row is skipped and counted), not utcnow():
# a faked "now" made old plays look recent and broke dedup on re-import.
check("timestamps parse and bad ones do not crash",
      si._parse_ts("2024-01-02T03:04:05Z").year == 2024
      and si._parse_ts("garbage") is None)

# ── wiring ──────────────────────────────────────────────────────────────────

_r = (ROOT / "src/routers/imports.py").read_text(encoding="utf-8")
check("upload is allowed during first-run setup",
      "require_admin_or_first_run" in _r)
check("running an import is admin-only",
      'Depends(require_admin)' in _r)
check("the import runs off the event loop with an Activity card",
      "asyncio.to_thread" in _r and "task_monitor.create" in _r)
check("only one import at a time",
      'raise UserError(409, "err.imports.running")' in _r)

_m = (ROOT / "src/main.py").read_text(encoding="utf-8")
check("the router is registered", '"/api/import"' in _m)

_f = _frontend_everything()
check("the setup wizard has an Import step",
      "'import','done'" in _f and "spotifyDropZone('su-sp'" in _f)
check("the admin view has the same drop zone with a user picker",
      "adm-sp-zone" in _f and 'id="adm-sp-user"' in _f)
check("the CLI wrapper survives for headless boxes",
      "run_import" in (ROOT / "import_spotify.py").read_text(encoding="utf-8"))

# ── the wizard schema agrees with itself in all three places ────────────────

from src.routers.setup import SetupCompleteRequest
from src.services.setup_wizard import SETUP_FIELDS

model_fields = set(SetupCompleteRequest.model_fields
                   if hasattr(SetupCompleteRequest, "model_fields")
                   else SetupCompleteRequest.__fields__)
for f in SETUP_FIELDS:
    check(f"SETUP_FIELDS['{f['id']}'] survives /complete",
          f["id"] in model_fields)
    if f["id"].endswith(("_url", "_api_key", "_model")) or f["id"] in (
            "tmdb_api_key", "plex_token"):
        check(f"...and the frontend has an input for it",
              f["id"] in _f or f["id"].replace("_api_key", "-key") in _f
              or f["id"].replace("_", "-") in _f
              or f"s-{f['id'].split('_')[0]}" in _f)

check("no stale model generation left in the frontend", "qwen2.5" not in _f)
check("the frontend fallback matches the benchmarked default",
      "gemma4:31b (${th('setup.recommended_docs')})" in _f)

shutil.rmtree(TMP, ignore_errors=True)
check.done()
