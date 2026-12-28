"""One reply of the curator, read off the lines of Ollama's stream
(``ReplyReader``): what to show, what to save, and whether it is whole.
"""
import json
import logging
from typing import Optional

from src.config import settings
from src.services.llm_utils import (
    FenceMarkerStreamFilter, ThinkTagStreamFilter, strip_fence_markers, strip_think_tags)

logger = logging.getLogger(__name__)


class ReplyReader:
    """``feed`` it line by line until ``ended``, then ``close`` it once."""

    def __init__(self) -> None:
        self.text = ""                      # as the model wrote it, thoughts and markers included
        self.done: Optional[dict] = None    # Ollama's closing line, with its own counts and times
        self.failed = False                 # not a whole answer: shown, never saved
        self._thoughts = ThinkTagStreamFilter(enabled=settings.LLM_THINK_TAGS)
        self._markers = FenceMarkerStreamFilter()

    @property
    def ended(self) -> bool:
        return self.failed or self.done is not None

    def feed(self, line: str) -> Optional[str]:
        """The words of one line as the reader may see them: "" while the
        filters hold them back, None for a line without any."""
        try:
            chunk = json.loads(line)
        except json.JSONDecodeError:
            return None
        if chunk.get("error"):
            # A runner that crashes or unloads mid-reply says so in a line of
            # its 200 stream, and no closing line follows.
            logger.error("[chat] Ollama stopped mid-reply: %r", str(chunk["error"])[:300])
            self.failed = True
            return None
        if chunk.get("done"):
            self.done = chunk
        raw = chunk.get("message", {}).get("content", "")
        if not raw:
            return None
        self.text += raw
        return self._markers.feed(self._thoughts.feed(raw))

    def close(self) -> str:
        """The stream is over: the words the filters still held. Only now is
        it known whether the reply is whole (``failed``)."""
        if self.done is None:
            if not self.failed:
                logger.warning("[chat] Ollama's stream ended without done (%d chars)", len(self.text))
                self.failed = True
            return ""
        if self.done.get("done_reason") == "length":
            logger.warning("[chat] reply cut at the length limit (%d chars)", len(self.text))
            self.failed = True
        return self._markers.feed(self._thoughts.flush()) + self._markers.flush()

    @property
    def saved(self) -> str:
        """The reply as the conversation keeps it."""
        return strip_fence_markers(strip_think_tags(self.text)).strip()
