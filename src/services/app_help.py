"""
Curatarr - app help on demand for the chat.

Every chat turn carries the short app map (app_context.APP_MAP_TEMPLATE).
The details of a page (app_context.APP_HELP_TEMPLATES) join the system
prompt only when the message is about that page, picked two ways:

- by name: the message names the page or one of its distinctive buttons,
  in English or German (the UI names come from the i18n dictionaries, so
  a renamed button renames its trigger);
- by the curator: one short call names the page the message asks about,
  or none (by_model). It reads paraphrases that name no page, and its
  "none" also overrules a name match: page names are everyday words too;
- by meaning, when that call cannot run (the GPU slot is taken, the model
  does not answer): the message's query vector against the section's
  sentences. The cut-off is per embedding model (cosines are not
  comparable across models); a model without one answers by name only.

At most MAX_SECTIONS sections, best first.
"""

import logging
import re

from src.services.app_context import APP_HELP_TEMPLATES, keys_in, render

logger = logging.getLogger(__name__)

MAX_SECTIONS = 2

# Cosine a section must reach to join by meaning, per embedding model
# (tests/benchmarks/app_help calibrates them on its question set).
VECTOR_CUTOFF: dict[str, float] = {
    "embeddinggemma": 0.35,
    "nomic-embed-text-v2-moe": 0.38,
}

# The keys whose UI name is a word people also use about films and music
# ('Movies', 'Music', 'Delete', 'Keep', 'History & Taste'): they never
# trigger by name. The meaning match still finds the page.
_COMMON_WORD_KEYS = frozenset({
    "nav.movies", "nav.shows", "nav.music", "nav.history", "nav.recs",
    "del.delete", "del.keep", "del.discuss", "del.why", "del.cut",
    "swipe.react.disliked", "swipe.react.meh", "swipe.react.liked",
    "swipe.react.loved", "swipe.react.notseen", "swipe.react.want",
    "recs.lane_discovery", "recs.add", "account.tone_friendly",
    "account.tone_neutral", "account.tone_sharp", "settings.account",
    "kb.ignore", "kb.unignore", "kb.retry_now", "picker.reject",
    "picker.pin_this", "admin.disable", "settings.users",
})

# Words that name a page without being one of its labels (EN + DE).
_EXTRA_WORDS: dict[str, tuple[str, ...]] = {
    "recs": ("semantic search", "semantische suche", "add button"),
    "swipe": ("swipe", "swipen", "wischen"),
    "deletions": ("deletion proposal", "deletion proposals", "löschvorschlag",
                  "löschvorschläge", "bulk delete", "fix match"),
    "curation": ("downscale", "verkleinern", "protection", "protections",
                 "geschützt", "principle", "principles", "grundsatz",
                 "grundsätze", "redundancy", "duplicate", "duplikat", "upgrade"),
    "report": ("curation report", "kurationsbericht", "stubbornness",
               "sturheit", "yearly review", "jahresrückblick"),
    "plex_shelves": ("playlist", "playlists", "collection", "collections",
                     "kollektion", "kollektionen", "shelf", "shelves", "regal"),
    "kb": ("enrichment", "anreicherung", "backfill", "not found",
           "nicht gefunden", "100 %", "100%", "backoff"),
    "library": ("reclassify", "umklassifizieren", "library browser"),
    "activity": ("background job", "hintergrundjob", "progress", "fortschritt"),
    "settings": ("setting", "settings", "einstellung", "einstellungen",
                 "jellyfin", "shoko", "sonarr", "radarr", "lidarr", "spotify import",
                 "netflix import", "node", "nodes"),
}


# What each page is for, in the user's words (EN + DE): embedded next to
# the section's own sentences, since the sections are English prose and
# people ask in either language and rarely in the UI's terms.
_ABOUT: dict[str, tuple[str, ...]] = {
    "recs": ("search my own library by mood or by a similar title",
             "in der eigenen Bibliothek nach Stimmung oder ähnlichem Titel suchen",
             "einen empfohlenen Titel zu Sonarr oder Radarr hinzufügen"),
    "swipe": ("rate titles I saw somewhere else so my taste learns them",
              "Titel bewerten, die ich woanders gesehen habe, damit mein Geschmack sie kennt"),
    "deletions": ("which titles the curator wants to delete and how to delete or keep them",
                  "welche Titel gelöscht werden sollen und wie ich löschen oder behalten kann",
                  "ein gelöschter Titel ist wieder in der Bibliothek"),
    "curation": ("titles that are never proposed for deletion, protected titles",
                 "Titel, die nie zum Löschen vorgeschlagen werden, geschützte Titel",
                 "doppelte Dateien und Kopien, die Platz verschwenden",
                 "die Regeln, die der Curator gelernt hat"),
    "report": ("how much space was freed and what was decided each month",
               "wie viel Speicher frei wurde und was jeden Monat entschieden wurde"),
    "plex_shelves": ("the playlists and collections Curatarr puts into Plex",
                     "die Playlists und Sammlungen, die Curatarr in Plex anlegt"),
    "kb": ("why metadata is missing for some titles and when it is retried",
           "warum für manche Titel Daten fehlen und wann es neu versucht wird",
           "den richtigen Eintrag für einen Titel festlegen"),
    "library": ("browse all my shows, movies or music",
                "alle Serien, Filme oder Musik durchblättern"),
    "activity": ("what is running in the background and how far it is",
                 "was gerade im Hintergrund läuft und wie weit es ist"),
    "settings": ("change the curator's tone, connect services, import history, manage members",
                 "den Ton des Curators ändern, Dienste verbinden, Verlauf importieren, Mitglieder verwalten",
                 "den Rechner mit der Grafikkarte umbenennen oder aktualisieren"),
}


def _norm(text: str) -> str:
    return " " + re.sub(r"[^\w%]+", " ", (text or "").lower()).strip() + " "


def _triggers() -> dict[str, set[str]]:
    """Section -> the normalised words and labels that name it by name."""
    out: dict[str, set[str]] = {}
    for sec, tmpl in APP_HELP_TEMPLATES.items():
        words = {w for w in _EXTRA_WORDS.get(sec, ())}
        for key in keys_in(tmpl):
            if key in _COMMON_WORD_KEYS:
                continue
            for lang in ("en", "de"):
                label = render("⟦" + key + "⟧", lang)
                if label and label != key:
                    words.add(label)
        out[sec] = {_norm(w).strip() for w in words if _norm(w).strip()}
    return out


_TRIGGERS: dict[str, set[str]] = {}


def by_name(message: str) -> list[str]:
    """The sections the message names by a page name or button, most
    named first."""
    if not _TRIGGERS:
        _TRIGGERS.update(_triggers())
    text = _norm(message)
    hits = []
    for sec, words in _TRIGGERS.items():
        n = sum(1 for w in words if f" {w} " in text)
        if n:
            hits.append((n, sec))
    return [sec for _, sec in sorted(hits, key=lambda h: -h[0])]


def _pieces(section: str) -> list[str]:
    """A section as its sentences, each led by the page it is on: a
    question names one detail, and a whole section's vector blurs it."""
    text = render(APP_HELP_TEMPLATES[section]).replace("APP HELP — ", "").strip()
    page = text.split(":", 1)[0]
    parts = [p.strip() for p in re.split(r"(?<=[.;])\s+", text) if len(p.strip()) > 20]
    return ([text] + [p if p.startswith(page) else f"{page}: {p}" for p in parts]
            + [f"{page}: {a}" for a in _ABOUT.get(section, ())])


_VECS: dict[str, dict[str, list]] = {}


async def _section_vectors(profile: dict) -> dict[str, list]:
    """Section -> the vectors of its pieces, per embedding model."""
    model = profile.get("model", "")
    if model not in _VECS:
        from src.services.embed_service import embed_documents
        owners, texts = [], []
        for k in APP_HELP_TEMPLATES:
            for p in _pieces(k):
                owners.append(k)
                texts.append(p)
        vecs = await embed_documents(texts, profile=profile)
        if any(v is None for v in vecs):
            return {}
        out: dict[str, list] = {}
        for k, v in zip(owners, vecs):
            out.setdefault(k, []).append(v)
        _VECS[model] = out
    return _VECS[model]


async def by_meaning(message: str, profile: dict | None = None) -> list[tuple[str, float]]:
    """(section, cosine) for every section, best first; [] when the
    embedder does not answer."""
    from src.database.runner import run_read
    from src.services.embed_service import embed_query, get_profile
    prof = profile or await run_read(get_profile)
    try:
        sections = await _section_vectors(prof)
        q = await embed_query(message, profile=prof) if sections else None
    except Exception as e:  # noqa: BLE001 - the name match still answers
        logger.debug("[app_help] embedding failed: %s", e)
        return []
    if not q:
        return []
    scored = [(k, max(sum(a * b for a, b in zip(q, v)) for v in vs)) for k, vs in sections.items()]
    return sorted(scored, key=lambda s: -s[1])


def pick(named: list[str], scored: list[tuple[str, float]], cutoff: float | None) -> list[str]:
    """Named sections first, then the ones above the cut-off by meaning."""
    out = list(named[:MAX_SECTIONS])
    if cutoff is not None:
        for sec, cos in scored:
            if len(out) >= MAX_SECTIONS or cos < cutoff:
                break
            if sec not in out:
                out.append(sec)
    return out


# What each page is for, as the curator's page question lists them.
PAGE_PURPOSE: dict[str, str] = {
    "recs": "recommendations, searching the own library by mood or a similar title, adding a recommended title",
    "swipe": "rating titles one by one, including ones seen elsewhere, so the taste profile learns them",
    "deletions": "deletion proposals: why a title is proposed, deleting, keeping or pausing a title, "
                 "a wrong match on a card, deleted titles that came back",
    "curation": "protected titles, downscale (kept but too big), upgrades, duplicates, the rules the curator learned",
    "report": "the curation report: space freed, monthly and yearly review, stubbornness index",
    "plex_shelves": "the Curatarr playlists and collection shelves inside Plex",
    "kb": "metadata coverage, missing data, a wrong year or wrong match of a title, retries",
    "library": "browsing all shows, movies or music, reclassifying anime",
    "activity": "background jobs, syncs and their progress",
    "settings": "the curator's tone, connections (arr apps, media server, integrations), members, "
                "history imports, maintenance, nodes",
}
_PAGE_SYSTEM = (
    "Say which page of the Curatarr app the message asks about, if it asks how to do "
    "something in the app or where something is in it: "
    + "; ".join(f"{k} = {v}" for k, v in PAGE_PURPOSE.items())
    + ". Use an empty string when the message is not about using the app (opinions, "
    "recommendations, plot, music talk). Answer with JSON only.")
_PAGE_SCHEMA = {"type": "object",
                "properties": {"app_page": {"type": "string", "enum": [""] + list(PAGE_PURPOSE)}},
                "required": ["app_page"]}
# The answer is a dozen tokens: 1-5 s in my logs when it came at all. The
# chat waits for it before the curator writes, and holding the curator's
# gate for 30 s on a hang cost the member 30 s of a blank reply for a hint
# the vector match gives too. Past this the page question is dropped.
_PAGE_TIMEOUT_S = 8.0


async def by_model(message: str):
    """The page the curator says the message asks about, "" for none, or
    None when it could not be asked: the GPU slot is taken (never queued
    behind background work, like the title recognition) or the call failed."""
    import asyncio
    import json

    from src.services.llm_priority import INTERACTIVE, curator_busy, curator_priority
    from src.services.llm_utils import curator_payload
    from src.services.ollama_hosts import host_for
    from src.services.pc_guard import ollama_client
    if curator_busy():
        return None
    try:
        async with curator_priority("chat: which app page", priority=INTERACTIVE):
            host = host_for("chat")
            async with ollama_client(timeout=_PAGE_TIMEOUT_S) as client:
                # A deadline for the whole call: the client's timeout is per
                # step (connect, each read), not the total.
                r = await asyncio.wait_for(client.post(f"{host.url}/api/chat", json=curator_payload(
                    [{"role": "system", "content": _PAGE_SYSTEM},
                     {"role": "user", "content": message[:1000]}],
                    temperature=0.0, num_predict=24, fmt=_PAGE_SCHEMA, host=host)), _PAGE_TIMEOUT_S)
        if r.status_code != 200:
            return None
        page = json.loads(r.json().get("message", {}).get("content") or "{}").get("app_page")
    except Exception as e:  # noqa: BLE001 - the vector match answers instead
        # A timeout's text is empty: the line said "failed:" and nothing else.
        logger.info("[app_help] page question failed (%s): %s", type(e).__name__, e)
        return None
    return page if page in PAGE_PURPOSE or page == "" else None


async def sections_for(message: str) -> list[str]:
    """The help sections for ``message``, best first, at most MAX_SECTIONS."""
    named = by_name(message)
    page = await by_model(message)
    if page == "":
        # The curator read the whole message as not about the app: a page
        # name in it is the everyday word ("the setting", "an upgrade",
        # "a collection"), not the page.
        return []
    if page is not None:
        secs = [page] + [s for s in named if s != page]
        secs = secs[:MAX_SECTIONS]
    else:
        from src.database.runner import run_read
        from src.services.embed_service import get_profile
        prof = await run_read(get_profile)
        cutoff = VECTOR_CUTOFF.get(str(prof.get("model", "")).removesuffix(":latest"))
        scored = await by_meaning(message, prof) if cutoff is not None else []
        secs = pick(named, scored, cutoff)
    return secs


async def help_for(message: str, ui_lang: str = "en") -> str:
    """The APP HELP sections for ``message``, rendered in the UI's
    language; "" when it is not about the app."""
    secs = await sections_for(message)
    if secs:
        logger.info("[chat] app help attached: %s", ", ".join(secs))
    return "".join(render(APP_HELP_TEMPLATES[s], ui_lang) for s in secs)
