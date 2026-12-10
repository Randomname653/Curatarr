"""The manifest and the offline page in the browser's language
(services/app_shell): both are read where no script translates.

    python tests/test_app_shell.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient  # noqa: E402

from src.main import app  # noqa: E402
from src.services import app_shell  # noqa: E402
from src.services.i18n import dictionary  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# ── the manifest ────────────────────────────────────────────────────────────
en, de = app_shell.manifest("en"), app_shell.manifest("de")
check("English: the names and description the static file had",
      [s["name"] for s in en["shortcuts"]] == ["Chat", "Swipe", "Recommendations", "Activity"]
      and en["description"] == "Your personal AI media curator for Plex and Jellyfin." and en["lang"] == "en",
      en)
check("German: shortcuts and description from the dictionary, the brand stays",
      [s["name"] for s in de["shortcuts"]] == ["Chat", "Swipe", "Empfehlungen", "Aktivität"]
      and "Curator" in de["description"] and de["name"] == "Curatarr", de)
check("no template field reaches the browser",
      not any("name_key" in s for s in de["shortcuts"]))
static = json.loads((ROOT / "frontend/manifest.json").read_text(encoding="utf-8"))
check("every shortcut in the template names a dictionary key",
      all(s.get("name_key") in dictionary("en") and s["name_key"] in dictionary("de") for s in static["shortcuts"]))

# ── the offline page ────────────────────────────────────────────────────────
page_de = app_shell.offline_page("de")
check("German page: lang, heading and button from the dictionary",
      '<html lang="de">' in page_de and "Curatarr ist nicht erreichbar" in page_de and "Erneut versuchen" in page_de)
check("...and no English text left in a marked element",
      "out of reach" not in page_de and "Try again" not in page_de)
marked = re.findall(r'data-i18n="([\w.]+)"', (ROOT / "frontend/offline.html").read_text(encoding="utf-8"))
check("every marked text has both languages", marked and all(k in dictionary("en") and k in dictionary("de")
                                                                for k in marked), marked)
check("still no script on the page (the CSP allows none inline)", "<script" not in page_de)

# ── served in the request's language ────────────────────────────────────────
client = TestClient(app)
r = client.get("/manifest.json", headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"})
check("/manifest.json answers in the browser's language, as a manifest, not cached stale",
      r.status_code == 200 and r.json()["shortcuts"][2]["name"] == "Empfehlungen"
      and r.headers["content-type"].startswith("application/manifest+json")
      and r.headers.get("cache-control") == "no-cache" and "Accept-Language" in r.headers.get("vary", ""),
      (r.status_code, r.headers))
r = client.get("/offline.html", headers={"Accept-Language": "en-US"})
check("/offline.html in English for an English browser", r.status_code == 200 and "out of reach" in r.text)

check.done()
