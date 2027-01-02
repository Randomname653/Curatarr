"""The messages a chat turn sends to the model: the system prompt around the
turn's blocks, the conversation so far and the member's words, fitted to the
host's window (``messages_for``).
"""
import logging
from typing import Callable, Optional

from src.config import settings
from src.services import chat_prompt
from src.services.chat_background import Background
from src.services.chat_timing import mark
from src.services.ollama_hosts import OllamaHost
from src.services.prompt_budget import budget_for, fit_chat

logger = logging.getLogger(__name__)

# What goes when the window is too small for the model's own last answer:
# the library items, then the memories with them.
_SHEDS = ({"rag_context": ""}, {"rag_context": "", "memory_context": ""})


def messages_for(text: str, back: Background, *, title: str, discussion: str, record: str,
                 app_help: str, ui_lang: str, host: OllamaHost, predict: int,
                 count: Optional[Callable[[str], int]]) -> list:
    """The turn as ``host`` gets it, with ``predict`` tokens kept free for the answer.

    ``title``: what the turn is about, "" for none; ``discussion`` and
    ``record``: the blocks about it. ``ui_lang`` is the language of the pages
    the curator points to, the answer's own is ``back.language``. ``count``:
    the model's own token counter, None to estimate.

    Fitted here because Ollama cuts an over-long prompt from the front, which
    is the system prompt."""
    layout = settings.CHAT_PROMPT_LAYOUT if settings.CHAT_PROMPT_LAYOUT in chat_prompt.LAYOUTS else "classic"

    def parts(**left_out) -> tuple[str, str]:
        blocks = {"memory_context": back.memories, "rag_context": back.library, **left_out}
        return chat_prompt.build_prompt_parts(
            voice=back.voice, user_lang=back.language, ui_lang=ui_lang, taste_context=back.taste,
            discuss_block=discussion, active_title=title, pillar_framework=back.pillars,
            hidden_metadata_context=record, tonight_context=back.tonight, app_help=app_help,
            layout=layout, deletion_talk=back.deletion_talk, **blocks)

    def whole(**left_out) -> str:
        # The "cache" layout moves the context into the user turn after the
        # fitting; it takes the same room there.
        system, context = parts(**left_out)
        return f"{system}\n\n{context}" if context else system

    said = chat_prompt.with_context(back.note, text)
    messages, dropped, left_out = fit_chat(
        whole, back.conversation, said, budget_for(host.num_ctx, predict), sheds=_SHEDS, count=count)
    if left_out:
        logger.info("[chat] left out %s to keep the last answer in the %d-token window",
                    " and ".join(sorted(left_out)), host.num_ctx)
    if dropped:
        logger.info("[chat] dropped the %d oldest history message(s) to fit the "
                    "%d-token window", dropped, host.num_ctx)
    if layout == "cache":
        system, context = parts(**{k: "" for k in left_out})
        own = messages[-1]["content"]
        if back.note:       # one context in front of the words, the note last in it
            context, own = f"{context}\n\n{back.note}", text
        messages = [{**messages[0], "content": system}, *messages[1:-1],
                    {**messages[-1], "content": chat_prompt.with_context(context, own)}]
    mark("fit")
    return messages
