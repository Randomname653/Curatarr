"""The request for one reply of the curator (``ReplyRequest``): what goes to
which Ollama, loading the model ahead of it, the wait until it answers, and
the one move to another host.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional

import httpx

from src.services import llm_priority, pc_host
from src.services.llm_utils import CURATOR_KEEP_ALIVE, curator_options
from src.services.ollama_hosts import host_for
from src.services.pc_guard import ollama_client
from src.services.prompt_budget import budget_for, fit_messages

logger = logging.getLogger(__name__)

# How long a turn waits on a silent Ollama: a cold load on a host that runs
# the model partly on the CPU can take minutes before the first word.
READ_TIMEOUT_S = 600


def answer_room(host) -> int:
    """Tokens kept for the answer: a quarter of a small window, so the prompt
    keeps the rest. Per host: two hosts can run different windows."""
    return min(4096, host.num_ctx // 4)


class ReplyRequest:
    """``load`` the model if it is ``unloaded``, ``send`` the request inside
    ``connection``, then read ``response``. When the node goes away
    before the reply has a word, ``move`` and send it again."""

    def __init__(self, model: str, messages: list[dict], host) -> None:
        self.response: Optional[httpx.Response] = None
        self.sent_at = 0.0          # on the loop's clock
        self._model = model
        self._all = messages
        self._moved = False
        self._client: Optional[httpx.AsyncClient] = None
        self._aim(host, messages)

    def _aim(self, host, messages: list[dict]) -> None:
        self.host, self.url, self.predict = host, host.url, answer_room(host)
        self._messages = messages

    def _body(self, messages: list[dict], stream: bool) -> dict:
        return {
            "model": self._model,
            "messages": messages,
            "stream": stream,
            "keep_alive": CURATOR_KEEP_ALIVE,
            **curator_options(temperature=0.7, num_predict=self.predict, host=self.host),
        }

    async def unloaded(self) -> bool:
        """The host says the model is not loaded; False when it says nothing."""
        loaded = await llm_priority.loaded_models(self.url)
        return loaded is not None and not any(
            llm_priority._is_model(self._model, m.get("name") or m.get("model") or "")
            for m in loaded)

    async def load(self, every: float) -> AsyncGenerator[None, None]:
        """Load the model, with a beat every ``every`` seconds: Ollama tells
        nothing while it loads. Left early (close it, see ``aclosing``) the
        load is taken back."""
        loading = asyncio.ensure_future(self._load())
        try:
            while not loading.done():
                await asyncio.wait({loading}, timeout=every)
                if not loading.done():
                    yield
        except BaseException:
            loading.cancel()
            raise

    async def _load(self) -> None:
        """The reply's own options and no messages: Ollama loads and returns.
        A failure is no error here, the reply loads it then."""
        try:
            async with ollama_client(timeout=READ_TIMEOUT_S) as client:
                await client.post(f"{self.url}/api/chat", json=self._body([], stream=False))
        except Exception as e:  # noqa: BLE001 - the reply's own request loads it
            logger.info("[chat] preload of %s failed (%s); the reply loads it", self._model, e)

    @asynccontextmanager
    async def connection(self) -> AsyncGenerator[None, None]:
        """The connection to the host; the response is closed with it."""
        self.response = None
        async with ollama_client(timeout=READ_TIMEOUT_S) as self._client:
            try:
                yield
            finally:
                if self.response is not None:
                    await self.response.aclose()

    async def send(self, every: float, say_every: float) -> AsyncGenerator[Optional[int], None]:
        """Send it and wait for ``response``, with a beat every ``every``
        seconds: Ollama sends its headers with the first token, so a cold load
        or a long prompt is silent until then. A beat is None, or the minutes
        waited so far once per ``say_every`` seconds. Left early (close it, see
        ``aclosing``) the request is taken back."""
        assert self._client is not None, "not connected"
        loop = asyncio.get_running_loop()
        request = self._client.build_request("POST", f"{self.url}/api/chat",
                                             json=self._body(self._messages, stream=True))
        sending = asyncio.ensure_future(self._client.send(request, stream=True))
        self.sent_at = loop.time()
        told = 0
        try:
            while not sending.done():
                await asyncio.wait({sending}, timeout=every)
                if not sending.done():
                    waited = loop.time() - self.sent_at
                    if int(waited // say_every) > told:
                        told = int(waited // say_every)
                        yield max(1, round(waited / 60))
                    else:
                        yield None
        except BaseException:
            if not sending.done():
                sending.cancel()
            elif not sending.cancelled() and sending.exception() is None:
                await sending.result().aclose()
            raise
        self.response = sending.result()

    def move(self) -> bool:
        """The node went away: aim at the host that takes the chat now, the
        messages fitted to its window. Once, and only to another host."""
        host = host_for("chat")
        if self._moved or host.url == self.url:
            return False
        logger.info("[chat] %s went away before the reply started - answering on %s",
                    pc_host.node_name(), host.url)
        self._moved = True
        self._aim(host, fit_messages(self._all, budget_for(host.num_ctx, answer_room(host)))[0])
        return True
