"""What an embedding model needs besides its name: input formats and the
cosine thresholds calibrated in its own space.

Until now both were nomic's, hard-coded: the "search_query: " /
"search_document: " prefixes in embed_service, and every cosine cut-off in
the code (search evidence, memory dedup, swipe hooks ...). Another model
puts the same texts on another scale - embeddinggemma's memory-to-memory
cosines sit ~0.08 lower than nomic's, its query-to-memory ones ~0.10 lower -
so a model switch without its own thresholds would quietly stop merging
duplicate memories. The values here travel with the embedding profile:
whatever the stored vectors were made with decides the formats and the
thresholds, and a rollback takes both back.

The embeddinggemma thresholds are nomic's mapped by quantile on
real data (the embedding bench's "Phase 0", kept out of the repo): the
same pairs embedded with both models, each cut-off moved to the cosine at
the same percentile. The search fixtures pass with them.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Where each threshold is used (the key is what call sites ask for).
THRESHOLD_USES = {
    "ev_floor": "semantic_search: constraint-tag cosine below this is no evidence",
    "ev_ceil": "semantic_search: at or above this is full evidence",
    "t_low": "semantic_search: a positive constraint below this caps the fit at 5",
    "t_neg": "semantic_search: a negated constraint at or above this caps the fit at 2",
    "memory_dup": "episodic_memory: memory-to-memory cosine that counts as a duplicate",
    "memory_neutral": "episodic_memory: the relevance a memory without a usable vector gets",
    "consideration_floor": "episodic_memory: the least cosine an embedding-only consideration match needs",
    "lift_min": "rec_lift: centred cosine below which a pick is no neighbour of the loved title",
    "hook_min": "swipe: centred cosine below which no anchor explains a card",
    "close_title": "own_titles: centred cosine below which a title of the owner's is not named as close",
    "taste_dup": "taste_engine: centred cosine above which two taste clusters are one",
    "aspect_phrase": "keep_aspects: a stated theme/style and one of a title's theme phrases, phrase "
                     "against phrase, at or above this is a match",
}

NOMIC_THRESHOLDS = {
    "ev_floor": 0.72, "ev_ceil": 0.95, "t_low": 0.78, "t_neg": 0.85,
    "memory_dup": 0.80, "memory_neutral": 0.3, "consideration_floor": 0.34,
    "lift_min": 0.2, "hook_min": 0.15, "close_title": 0.22, "taste_dup": 0.9,
    # 0.80: measured on a library backup, a stated theme against
    # the phrase index found the right topic (and only it) from about here
    "aspect_phrase": 0.80,
}

SPECS = {
    "nomic-embed-text-v2-moe": {
        "formats": {"query": "search_query: {}", "document": "search_document: {}",
                    # constraint<->tag evidence compares short phrases on the
                    # document side (semantic_search: asymmetric collapses them)
                    "symmetric": "search_document: {}"},
        "num_ctx": 512,
        "dims": 768,
        "thresholds": NOMIC_THRESHOLDS,
    },
    "embeddinggemma": {
        # The model card's prompts (google/embeddinggemma-300m).
        "formats": {"query": "task: search result | query: {}",
                    "document": "title: none | text: {}",
                    "symmetric": "task: sentence similarity | query: {}"},
        "num_ctx": 512,
        "dims": 768,
        "thresholds": {
            "ev_floor": 0.648, "ev_ceil": 0.919, "t_low": 0.712, "t_neg": 0.822,
            "memory_dup": 0.713, "memory_neutral": 0.16, "consideration_floor": 0.203,
            # Document space: both models sit on nearly the same centred
            # scale (median -0.01, p95 0.15 vs 0.17). taste_dup stays 0.9:
            # its mapped tail moved 0.865-0.908 between two samples.
            "lift_min": 0.23, "hook_min": 0.17, "taste_dup": 0.9,
            # Read off a library copy: below it most pairs had nothing in common.
            "close_title": 0.25,
            # nomic's 0.80 placed linearly in gemma's evidence range (ev_floor
            # to ev_ceil, the same phrase-vs-phrase kind of comparison):
            # 0.72-0.95 -> 0.648-0.919. Not measured on gemma yet.
            "aspect_phrase": 0.742,
        },
    },
}

RAW = {"query": "{}", "document": "{}", "symmetric": "{}"}
_warned: set = set()


def base_name(model: str) -> str:
    """'embeddinggemma:latest' -> 'embeddinggemma'; other tags stay."""
    m = (model or "").strip()
    return m[: -len(":latest")] if m.endswith(":latest") else m


def spec(model: str) -> dict | None:
    return SPECS.get(base_name(model))


def formats(profile: dict) -> dict:
    """The input formats for a profile: its own "formats" when it carries
    them, else its model's. A profile with "prefixes": false embeds raw
    text (the v1 stack). "prefixes": true on a model without a spec keeps
    what the flag always meant: nomic's task prefixes."""
    if isinstance(profile.get("formats"), dict):
        return {**RAW, **profile["formats"]}
    if not profile.get("prefixes", True):
        return dict(RAW)
    s = spec(profile.get("model", "")) or SPECS["nomic-embed-text-v2-moe"]
    return dict(s["formats"])


def thresholds(profile: dict) -> dict:
    """The cosine thresholds for a profile's model. An unknown model gets
    nomic's, said once in the log: nobody has calibrated it."""
    s = spec(profile.get("model", ""))
    if s:
        return {**NOMIC_THRESHOLDS, **s["thresholds"]}
    model = profile.get("model", "")
    if model not in _warned:
        _warned.add(model)
        logger.warning("[embed] %r has no calibrated thresholds - using nomic's", model)
    return dict(NOMIC_THRESHOLDS)


def threshold(key: str) -> float:
    """One threshold for the LIVE embedding profile (what the stored
    vectors were made with)."""
    from src.services.embed_service import get_profile
    return thresholds(get_profile())[key]


async def athreshold(key: str) -> float:
    """threshold() for async code: the profile read can touch the database
    (a cache miss), which never runs on the event loop."""
    import asyncio
    return await asyncio.to_thread(threshold, key)


def apply(fmt: str, text: str) -> str:
    return fmt.replace("{}", text or "")
