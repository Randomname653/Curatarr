"""Every outside service in one list (src/services/external_services.py),
and the code may not reach past it.

* every host the backend names in a URL, and every host the image proxy
  lets through, belongs to a listed service (or is on the short list of
  links that are no service: below, each with its reason);
* docs/EXTERNAL_SERVICES.md is the list rendered - regenerate with
  ``python tests/test_external_services.py --update``;
* every entry says what it is for and what it sends, and links only https.

    python tests/test_external_services.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
import re
import sys
from pathlib import Path

from src.routers.image_proxy import _ALLOWED_HOST_SUFFIXES, _ALLOWED_HOSTS_EXACT
from src.services import external_services as es

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/EXTERNAL_SERVICES.md"

# Hosts named in the code that are no service Curatarr talks to.
NOT_A_SERVICE = {
    "docs.python.org": "a link in a code comment string",
    "pypi.org": "src/deps_lock.py: dependency-lock tooling a developer runs, never the app",
}
# Hosts no literal names: their addresses come from a service's own answer
# and are checked against a pattern before Curatarr fetches them.
FROM_AN_ANSWER = {
    "v.animethemes.moe": "video links in animethemes' answer (wrapup_openings.OPENING_URL)",
    "video.internetvideoarchive.net": "Plex's trailer redirect (PlexAdapter.trailer_location)",
    "cloudfront.net": "the trailer service's redirect (PlexAdapter.trailer_location)",
}
# Files whose URLs are covered by an entry as a whole.
COVERED_FILES = {
    "src/services/external_services.py": "the list itself (its links)",
    "src/services/setup_icons.py": "the 'logos' entry: each service's own website, setup only",
}

if "--update" in sys.argv:
    DOC.write_text(es.markdown(), encoding="utf-8", newline="\n")
    print(f"  wrote {DOC.relative_to(ROOT)}")


def code_hosts() -> dict:
    out: dict = {}
    for p in (ROOT / "src").rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if rel in COVERED_FILES:
            continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            vals = []
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                vals = [n.value]
            elif isinstance(n, ast.JoinedStr):
                vals = [v.value for v in n.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            for v in vals:
                for m in re.finditer(r"https?://([A-Za-z0-9.-]+[.][A-Za-z]{2,})", v):
                    out.setdefault(m.group(1).lower(), set()).add(rel)
    return out


def listed(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for s in es.SERVICES for h in s["hosts"])


found = code_hosts()
unlisted = {h: sorted(f) for h, f in found.items() if not listed(h) and h not in NOT_A_SERVICE}
check("every host the code reaches belongs to a listed service", not unlisted, unlisted)
proxy = set(_ALLOWED_HOSTS_EXACT) | {s.lstrip(".") for s in _ALLOWED_HOST_SUFFIXES}
check("...and so does every host the image proxy lets through",
      all(listed(h) for h in proxy), sorted(h for h in proxy if not listed(h)))
check("no listed host is a leftover nothing reaches any more",
      all(any(h == fh or fh.endswith("." + h) for fh in set(found) | proxy) or h in FROM_AN_ANSWER
          for s in es.SERVICES for h in s["hosts"]),
      sorted(h for s in es.SERVICES for h in s["hosts"]
             if not any(h == fh or fh.endswith("." + h) for fh in set(found) | proxy) and h not in FROM_AN_ANSWER))

ids = [s["id"] for s in es.SERVICES]
check("ids are unique", len(ids) == len(set(ids)), ids)
check("every entry says what it is for and exactly what it sends, in its group",
      all(s["purpose"] and s["sends"] and s["group"] in es.GROUPS for s in es.SERVICES))
check("...and has its place in Settings -> Integrations, where its switch and key are",
      all(s.get("area") in es.AREAS for s in es.SERVICES),
      [s["id"] for s in es.SERVICES if s.get("area") not in es.AREAS])
links = [u for s in es.SERVICES for u in (s["site"], s.get("key_url"), s.get("terms_url"), s.get("support_url")) if u]
check("every link is https", all(u.startswith("https://") for u in links), [u for u in links if not u.startswith("https://")])
check("an entry with a key says where to get it", all(s.get("key_url") for s in es.SERVICES if s.get("key")))
check("TMDB carries the notice its terms ask for",
      "not endorsed or certified by TMDB" in (es.by_id("tmdb") or {}).get("attribution", ""))
import json  # noqa: E402
EN = json.loads((ROOT / "frontend/i18n/en.json").read_text(encoding="utf-8"))
DE = json.loads((ROOT / "frontend/i18n/de.json").read_text(encoding="utf-8"))
check("the notes speak the UI's languages: English as the list says it, German beside it",
      all(EN.get(f"ext.{s['id']}.{f}") == s[f] and DE.get(f"ext.{s['id']}.{f}") for s in es.SERVICES
          for f in ("purpose", "sends")),
      [s["id"] for s in es.SERVICES if EN.get(f"ext.{s['id']}.purpose") != s["purpose"]
       or EN.get(f"ext.{s['id']}.sends") != s["sends"] or not DE.get(f"ext.{s['id']}.purpose")])
check("every member can open the credits: TMDB's notice word for word, Last.fm, Wikipedia (CC BY-SA) and MyAnimeList named",
      EN.get("credits.tmdb") == "This product uses the TMDB API but is not endorsed or certified by TMDB."
      and "Last.fm" in EN.get("credits.lastfm", "") and "CC BY-SA 4.0" in EN.get("credits.wikipedia", "")
      and "MyAnimeList" in EN.get("credits.mal", "") and all(DE.get(k) for k in EN if k.startswith("credits.")))
sys.path.insert(0, str(ROOT / "tests"))
import frontend_files as ff  # noqa: E402  - the page's markup and script: a frontend string has no runtime to call
check("...a sidebar button opens them, wired like the update notice",
      'data-action="showCredits"' in ff.markup() and "  showCredits,\n" in ff.script()
      and "export function showCredits" in ff.script())
check("docs/EXTERNAL_SERVICES.md is the list rendered (regenerate with --update)",
      DOC.exists() and DOC.read_text(encoding="utf-8") == es.markdown())

check.done()
