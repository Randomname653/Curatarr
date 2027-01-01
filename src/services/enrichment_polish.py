"""
Curatarr - Enrichment polish

One fetched title at the summariser: it waits for its turn on the GPU, is
summarised and saved, and the sources still under way are merged in after.
While a game holds the GPU its data is only kept for a later run.
"""

from src.services import bg_tasks, llm_lane, llm_priority, media_enricher, process_monitor
from src.services.enrichment_write import _write_enrichment_db, save_raw_for_later


def _llm_yields() -> bool:
    """True while a title's data may only be kept. A GPU held by another
    program does not mean that: the summariser goes on on the CPU lane,
    slower, but the library stays current. A real game parks everything."""
    return process_monitor.is_game_running() and llm_lane.lane("summarizer") != llm_lane.CPU


def _give_up(sources) -> None:
    """Cancel the fetches still under way: nobody will await them."""
    for task in (sources.values() if isinstance(sources, dict) else sources):
        try:
            task.cancel()
        except Exception:  # noqa: BLE001 - the task is abandoned anyway
            pass


async def polish_title(item: dict, cat: str, raw: dict) -> bool:
    """Summarise and save one fetched title. False when a game holds the GPU
    and its data was only kept."""
    # What only the merge needs leaves ``raw`` first: it belongs neither in
    # the prompt nor in the kept data.
    remaining = raw.pop("_remaining_tasks", None)
    live_ref = raw.pop("_live_raw_ref", None)
    raw.pop("_live_sources_state", None)
    media_type = raw.pop("_finalize_media_type", cat)
    id_key = raw.pop("_finalize_id_key", None)
    is_anime = raw.pop("_finalize_is_anime", False)

    if _llm_yields():
        await save_raw_for_later(item, cat, raw)
        if remaining:
            _give_up(remaining)
        return False

    # Yields to the curator (chat) and to a re-enrich the user asked for.
    await llm_priority.wait_for_enrichment_slot()
    # That gate only closes while a curator call runs. Between two chat turns
    # it is open, and loading the summariser would push the idle curator out
    # of VRAM under the user's next message: wait for a quiet window.
    await llm_priority.make_room_for_summarizer()
    profile = await media_enricher.process_and_save(raw)
    # A fresh attempt, but only a not-found profile counts as one; None (the
    # summariser failed) leaves the title due.
    await _write_enrichment_db(item, profile, cat, fresh_attempt=True)
    # Only after that write, which saves the title as provisional: the merge
    # commits the full tier, and if it came first the title would never show
    # as provisional.
    if remaining and live_ref is not None:
        # Not a bare create_task: the garbage collector could take the merge
        # and leave the title provisional forever.
        bg_tasks.track_task(media_enricher._finalize_streaming_merge(
            item["plex_rating_key"], live_ref, remaining, media_type, id_key, is_anime))
    return True
