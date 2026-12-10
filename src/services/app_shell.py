"""The two shell files no script translates: the web app manifest and the
offline page, written from the dictionaries in the browser's language.

Both are read where no Curatarr page runs. The manifest by the browser when
the app is installed (name, description, the long-press shortcuts); the
offline page by the service worker when the server does not answer, from its
cache, and the page has no script (the CSP allows none inline). So the server
fills them in, in the request's language (``i18n.request_language``: the
Accept-Language a browser and its service worker send). An installed app
keeps the language it was installed in: the browser stores the manifest,
the worker caches the page on install.

frontend/manifest.json and frontend/offline.html stay the templates: the
manifest's shortcuts name their dictionary key (``"name_key"``), the page
marks its texts with ``data-i18n`` like index.html does.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from src.services.i18n import t

_ROOT = Path(__file__).resolve().parents[2] / "frontend"
# <tag ... data-i18n="key" ...>English</tag> - the element's text is replaced.
_MARKED = re.compile(r'(<(\w+)\b[^>]*\bdata-i18n="([\w.]+)"[^>]*>)(.*?)(</\2>)', re.S)


def manifest(lang: str) -> dict:
    """frontend/manifest.json in ``lang``: its description and each
    shortcut's name (``name_key``) from the dictionary."""
    data = json.loads((_ROOT / "manifest.json").read_text(encoding="utf-8"))
    data["lang"] = lang
    data["description"] = t("pwa.description", lang)
    for s in data.get("shortcuts") or []:
        key = s.pop("name_key", None)
        if key:
            s["name"] = t(key, lang)
    return data


def offline_page(lang: str) -> str:
    """frontend/offline.html in ``lang``: every ``data-i18n`` element's text
    from the dictionary, escaped, and the page's ``lang``."""
    page = (_ROOT / "offline.html").read_text(encoding="utf-8")
    page = re.sub(r'<html lang="[\w-]+">', f'<html lang="{html.escape(lang)}">', page, count=1)
    return _MARKED.sub(lambda m: f"{m.group(1)}{html.escape(t(m.group(3), lang))}{m.group(5)}", page)
