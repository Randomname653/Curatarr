"""What the owner said about other titles, for the Reconsider verdict.

A comment on a deletion or something said in a chat can hold for this title
too ("too many courtroom films"). This module picks the statements nearest to
a title; the model then copies the lines where a statement and the title name
the same thing, and services/scan_verdict checks both quotes.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from src.database.connection import get_db_session
from src.database.models import DeletionProposal, EpisodicMemory
from src.database.runner import run_read
from src.services.title_vectors import title_profile, title_vectors

logger = logging.getLogger(__name__)

TOP = 6
_TEXT_MAX = 260
# Other titles a statement's nearness is compared with: some statements sit
# near every title. With fewer titles the plain nearness decides.
_REFERENCE, _REFERENCE_MIN = 60, 30
_BUDGET_S = 10.0

FIELDS = ("said_against_line", "against_trait_line", "said_for_line", "for_trait_line")
SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {f: {"type": "string", "maxLength": 300} for f in FIELDS},
          "required": list(FIELDS)}
TASK = """You copy lines into fields. You do not judge. Each field holds ONE exact excerpt, or the word none. Copy, never paraphrase.
- said_against_line: an excerpt of OWNER SAID where the owner rejects a genre, subject, style, maker or franchise that this title has.
- against_trait_line: the line of the FACTS that names that same thing.
- said_for_line: an excerpt of OWNER SAID where the owner likes or keeps a genre, subject, style, maker or franchise that this title has.
- for_trait_line: the line of the FACTS that names that same thing.
Both lines must name the same thing. A similar mood is none. An opinion on another title counts only through the reason it names. Most titles have none."""

_COMMENT = re.compile(r"The user (agreed to delete|decided to keep) (.*?)\. Reason:\s*(.*)$", re.S)
_AUTO_PREFIX = re.compile(r"^(?:deleted|keeping):\s*", re.I)
# Written by the app or about a talk, no opinion on a work.
_NO_OPINION = re.compile(r"^(?:user (?:deleted|keeping|kept|agreed)|auto|deleted (?:after|via|following)|asked about)"
                         r"|deletion decided|removed following|already discussed|discussion|assistant|\brule "
                         r"|downscal|does not provide", re.I)


@dataclass(frozen=True)
class Said:
    date: str
    about: str      # the other title it was said about, "" for a general one
    text: str
    quote: bool     # the owner's own words, not a summary
    kept: bool = False

    @property
    def line(self) -> str:
        head = f"{'Kept' if self.kept else 'Deleted'} '{self.about}': " if self.about else ""
        return f"{self.date}: {head}{self.text}"


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def _bare(title: str) -> str:
    return re.sub(r"\s*\(\d{4}\)$", "", _plain(title))


def _said(mem, meta: dict, comments: set):
    """The statement a memory holds, or None."""
    titles = [str(t) for t in (meta.get("titles") or [meta.get("title")]) if t]
    date = mem.created_at.strftime("%Y-%m-%d") if mem.created_at else "earlier"
    if meta.get("source") == "deletion_comment":
        m = _COMMENT.match(mem.content or "")
        text = re.sub(r"\s+", " ", m.group(3)).strip() if m else ""
        if len(text) < 12 or not titles or _NO_OPINION.search(text):
            return None
        return Said(date, titles[0], text[:_TEXT_MAX], _plain(text) in comments,
                    m.group(1) == "decided to keep"), titles
    text = re.sub(r"\s+", " ", mem.content or "").strip()
    if len(text) < 12 or _NO_OPINION.search(text):
        return None
    return Said(date, "", text[:_TEXT_MAX], False), titles


def _load(user_id: int, title: str, category: str) -> tuple:
    """([(statement, vector)], [reference title profiles]). Blocking."""
    import numpy as np  # here, not at the top: the web process starts without it
    base = _bare(title)
    with get_db_session() as db:
        comments = {_plain(_AUTO_PREFIX.sub("", c)) for (c,) in db.query(DeletionProposal.user_comment).filter(
            DeletionProposal.user_id == user_id, DeletionProposal.user_comment.isnot(None))}
        out = []
        for mem in db.query(EpisodicMemory).filter(
                EpisodicMemory.user_id == user_id, EpisodicMemory.embedding_json.isnot(None),
                (EpisodicMemory.media_category == category) | (EpisodicMemory.media_category.is_(None))):
            try:
                meta = json.loads(mem.metadata_json or "{}") or {}
                vec = np.asarray(json.loads(mem.embedding_json), dtype=np.float32)
            except (TypeError, ValueError):
                continue
            found = None if meta.get("superseded_by") else _said(mem, meta, comments)
            if not found:
                continue
            said, titles = found
            # What was said about this very title already stands in the facts.
            if base in _plain(said.text) or any(base in _bare(t) or _bare(t) in base for t in titles):
                continue
            out.append((said, vec))
        rows = db.query(DeletionProposal.title, DeletionProposal.genres, DeletionProposal.synopsis).filter(
            DeletionProposal.user_id == user_id, DeletionProposal.category == category,
        ).order_by(DeletionProposal.id.desc()).limit(_REFERENCE).all()
    return out, list(dict.fromkeys(title_profile({"title": t, "genres": g, "overview": s}) for t, g, s in rows))


def _rank(item: list, reference: list, vectors: list) -> list:
    """The positions of the nearest statements, nearest first."""
    import numpy as np  # here, not at the top: the web process starts without it
    pos = [i for i, v in enumerate(vectors) if v.shape == (len(item),)]
    if not pos:
        return []
    m = np.stack([vectors[i] for i in pos])
    m = m / np.maximum(np.linalg.norm(m, axis=1), 1e-9)[:, None]

    def near(v):
        v = np.asarray(v, dtype=np.float32)
        return m @ (v / max(float(np.linalg.norm(v)), 1e-9))
    score = near(item)
    ref = [near(v) for v in reference if v and len(v) == len(item)]
    if len(ref) >= _REFERENCE_MIN:
        r = np.stack(ref)
        score = (score - r.mean(0)) / np.maximum(r.std(0), 1e-6)
    return [pos[i] for i in np.argsort(-score, kind="stable")[:TOP]]


async def statements(user_id: int, item: dict, category: str) -> list:
    """The owner's statements nearest to this title, at most TOP."""
    found, reference = await run_read(_load, user_id, item.get("title") or "", category)
    if not found:
        return []
    vecs = await title_vectors([title_profile(item), *reference], budget_s=_BUDGET_S)
    if not vecs or not vecs[0]:
        return []
    return [found[i][0] for i in _rank(vecs[0], vecs[1:], [v for _, v in found])]
