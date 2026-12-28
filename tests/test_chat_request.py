"""The request for one reply: what goes over the wire, loading the model ahead
of it, the beats until Ollama answers, leaving in the middle of that, and the one move to another host.
Only Ollama is faked (httpx.MockTransport).

    python tests/test_chat_request.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
import types
from contextlib import aclosing

import httpx

import src.services.chat_request as chat_request
import src.services.llm_priority as llm_priority
from src.services.chat_request import ReplyRequest, answer_room
from src.services.llm_utils import CURATOR_KEEP_ALIVE
from src.services.prompt_budget import budget_for, fit_messages

logs = []
_grab = logging.Handler(logging.INFO)
_grab.emit = lambda record: logs.append(record.getMessage())
chat_request.logger.addHandler(_grab)
chat_request.logger.setLevel(logging.INFO)

BEAT = 0.03
NEVER = 1000.0


def host(url, num_ctx=16384, **gpu):
    return types.SimpleNamespace(url=url, num_ctx=num_ctx, gpu=gpu)


NODE, MAIN = host("http://node:1", num_gpu=99), host("http://main:2", 4096)
TALK = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]


class Body(httpx.AsyncByteStream):
    closed = 0

    async def __aiter__(self):
        yield b"line\n"

    async def aclose(self):
        Body.closed += 1


class Ollama:
    """Answers after ``delay`` seconds, or raises ``error`` then."""

    def __init__(self, delay=0.0, error=None):
        self.delay, self.error = delay, error
        self.sent, self.cancelled, self.timeouts, self.clients = [], 0, [], []
        Body.closed = 0

    async def answer(self, request):
        self.sent.append((str(request.url), json.loads(request.content)))
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if self.error:
            raise self.error
        return httpx.Response(200, stream=Body())

    def client(self, timeout):
        self.timeouts.append(timeout)
        self.clients.append(httpx.AsyncClient(transport=httpx.MockTransport(self.answer)))
        return self.clients[-1]


def run(ollama, scenario):
    saved, chat_request.ollama_client = chat_request.ollama_client, ollama.client
    try:
        return asyncio.run(asyncio.wait_for(scenario(), 10))
    finally:
        chat_request.ollama_client = saved


async def wait(request, say_every=NEVER, every=BEAT):
    async with aclosing(request.send(every, say_every)) as beats:
        return [b async for b in beats]


check.table("room for the answer: a quarter of the window, 4096 at most", [
    ("a small window", 8192, 2048), ("the edge", 16384, 4096), ("a large one", 65536, 4096),
], lambda num_ctx: answer_room(host("http://x", num_ctx)))

# ── over the wire ───────────────────────────────────────────────────────────


def sent():
    ollama = Ollama()
    request = ReplyRequest("curator-x", TALK, NODE)

    async def scenario():
        before = asyncio.get_running_loop().time()
        async with request.connection():
            beats = await wait(request)
            status, open_ = request.response.status_code, Body.closed
        return beats, status, open_, before <= request.sent_at <= asyncio.get_running_loop().time()
    result = run(ollama, scenario)
    check("an answer at once: no beat, the response is open until the connection ends",
          result == ([], 200, 0, True) and Body.closed == 1 and ollama.clients[0].is_closed, (result, Body.closed))
    url, body = ollama.sent[0]
    options = body.pop("options")
    check("sent once, to the host's chat address", (len(ollama.sent), url) == (1, "http://node:1/api/chat"), url)
    check("the model, the messages, streamed, kept loaded",
          (body["model"], body["messages"], body["stream"], body["keep_alive"])
          == ("curator-x", TALK, True, CURATOR_KEEP_ALIVE), body)
    check("the host's window and card, the room for the answer",
          (options["num_ctx"], options["num_predict"], options["num_gpu"], options["temperature"])
          == (16384, 4096, 99, 0.7), options)
    check("a silent Ollama gets ten minutes", ollama.timeouts == [600], ollama.timeouts)


sent()

# ── loading ahead ───────────────────────────────────────────────────────────


def unloaded(loaded, model="curator:x"):
    asked = []

    async def loaded_models(url=None):
        asked.append(url)
        return loaded
    saved, llm_priority.loaded_models = llm_priority.loaded_models, loaded_models
    try:
        return asyncio.run(ReplyRequest(model, TALK, NODE).unloaded()), asked
    finally:
        llm_priority.loaded_models = saved


for name, loaded, expected in (
        ("nothing is loaded", [], True),
        ("Ollama does not say", None, False),
        ("it is", [{"name": "other:1"}, {"name": "curator:x"}], False),
        ("it is, named in the other field", [{"name": "", "model": "curator:x"}], False),
        ("another size of it is", [{"name": "curator:y"}, {}], True)):
    result = unloaded(loaded)
    check(f"is it unloaded? {name}: {expected}, by the host's own list", result == (expected, [NODE.url]), result)


def loaded_ahead(delay=0.0, error=None, leave=False):
    ollama = Ollama(delay, error)
    request = ReplyRequest("curator-x", TALK, NODE)

    async def scenario():
        beats = []
        async with aclosing(request.load(BEAT)) as waiting:
            async for beat in waiting:
                beats.append(beat)
                if leave:
                    break
        left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.cancelling()]
        await asyncio.sleep(BEAT)
        return beats, left
    logs.clear()
    beats, left = run(ollama, scenario)
    return types.SimpleNamespace(beats=beats, left=left, ollama=ollama, request=request, logs=list(logs))


done = loaded_ahead()
url, body = done.ollama.sent[0]
options = body.pop("options")
check("loading: sent once, to the host's chat address",
      (len(done.ollama.sent), url, done.beats, done.logs) == (1, "http://node:1/api/chat", [], []), done.ollama.sent)
check("loading: the model, no messages, not streamed, kept loaded",
      (body["model"], body["messages"], body["stream"], body["keep_alive"])
      == ("curator-x", [], False, CURATOR_KEEP_ALIVE), body)
check("loading: the reply's own options, or Ollama loads it a second time",
      (options["num_ctx"], options["num_predict"], options["num_gpu"], options["temperature"])
      == (16384, 4096, 99, 0.7), options)
check("loading: ten minutes at most, on a connection of its own that is closed",
      done.ollama.timeouts == [600] and done.ollama.clients[0].is_closed and done.request.response is None)
done = loaded_ahead(BEAT * 4.5)
check("loading: a beat each interval", 2 <= len(done.beats) <= 4, done.beats)
done = loaded_ahead(BEAT * 1.5, httpx.ReadTimeout("silent"))
check("loading fails: quiet for the turn, a line in the log",
      done.logs == ["[chat] preload of curator-x failed (silent); the reply loads it"], done.logs)
done = loaded_ahead(5.0, leave=True)
check("left while it loads: taken back at once",
      (len(done.beats), done.left, done.ollama.cancelled, done.ollama.clients[0].is_closed) == (1, [], 1, True),
      (done.beats, done.left, done.ollama.cancelled))

# ── the wait ────────────────────────────────────────────────────────────────


def waited(delay, say_every, clock=1.0):
    """The beats of a wait; ``clock`` makes the loop's seconds that much longer."""
    async def scenario():
        loop = asyncio.get_running_loop()
        real, start = loop.time, loop.time()
        asked = types.SimpleNamespace(time=lambda: start + (real() - start) * clock)
        fake = types.SimpleNamespace(**{n: getattr(asyncio, n) for n in ("ensure_future", "wait")},
                                     get_running_loop=lambda: asked)
        request = ReplyRequest("curator-x", TALK, NODE)
        async with request.connection():
            chat_request.asyncio = fake
            try:
                return await wait(request, say_every)
            finally:
                chat_request.asyncio = asyncio
    return run(Ollama(delay), scenario)


beats = waited(BEAT * 4.5, NEVER)
check("a wait: a beat each interval, none of them says how long",
      2 <= len(beats) <= 4 and set(beats) == {None}, beats)
beats = waited(0.5, 0.12)
said = [b for b in beats if b is not None]
check("a long wait is said once per interval, under a minute as one",
      3 <= len(said) <= 4 and set(said) == {1} and len(beats) >= 2 * len(said), beats)
beats = [b for b in waited(0.5, 60.0, clock=600.0) if b is not None]
check("...and in whole minutes after that",
      len(beats) >= 3 and beats == sorted(set(beats)) and beats[0] in (1, 2) and 3 <= beats[-1] <= 5, beats)

# ── leaving, failing ────────────────────────────────────────────────────────


def left(delay, linger=0.0):
    """The client goes at the first beat, ``linger`` seconds after it."""
    ollama = Ollama(delay)
    request = ReplyRequest("curator-x", TALK, NODE)

    async def scenario():
        async with request.connection():
            async with aclosing(request.send(BEAT, NEVER)) as beats:
                async for _ in beats:
                    await asyncio.sleep(linger)
                    break
            at_once = Body.closed
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            return at_once, ollama.cancelled, request.response
    return run(ollama, scenario), Body.closed, ollama.clients[0].is_closed


result = left(5.0)
check("left before an answer: the request is taken back", result == ((0, 1, None), 0, True), result)
result = left(BEAT * 1.5, linger=BEAT * 2)
check("left with the answer just in: it is closed, once", result == ((1, 0, None), 1, True), result)


def fails(error, linger=None):
    ollama = Ollama(BEAT * 1.5, error)

    async def scenario():
        request = ReplyRequest("curator-x", TALK, NODE)
        async with request.connection():
            if linger is None:
                await wait(request)
            async with aclosing(request.send(BEAT, NEVER)) as beats:
                async for _ in beats:
                    await asyncio.sleep(linger)
                    break
    try:
        run(ollama, scenario)
        return "quiet", ollama.clients[0].is_closed
    except httpx.HTTPError as e:
        return repr(e), ollama.clients[0].is_closed


check("a failure reaches the turn, the connection is closed",
      fails(httpx.ReadTimeout("silent")) == ("ReadTimeout('silent')", True))
for error in (httpx.ReadTimeout("silent"), asyncio.CancelledError()):
    check(f"left as the request ends with {type(error).__name__}: quiet", fails(error, BEAT * 2) == ("quiet", True))


def cancelled(waiting):
    ollama = Ollama(5.0)

    async def scenario():
        request = ReplyRequest("curator-x", TALK, NODE)

        async def turn():
            await waiting(request)
        task = asyncio.create_task(turn())
        await asyncio.sleep(BEAT * 1.5)
        task.cancel()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        return type(result), ollama.cancelled
    return run(ollama, scenario)


async def sending(request):
    async with request.connection():
        await wait(request)


async def loading(request):
    async with aclosing(request.load(BEAT)) as beats:
        async for _ in beats:
            pass


for waiting in (sending, loading):
    result = cancelled(waiting)
    check(f"cancelled while {waiting.__name__}: so is the request, and the turn ends",
          result == (asyncio.CancelledError, 1), result)

# ── the move ────────────────────────────────────────────────────────────────
roles = []
logs.clear()


def answers(where):
    def host_for(role):
        roles.append(role)
        return where
    chat_request.host_for = host_for


LONG = [TALK[0], *({"role": role, "content": f"{role}-{i} " + "w" * 1400}
                   for i, role in enumerate(["user", "assistant"] * 8)), TALK[1]]
real_host_for = chat_request.host_for
try:
    request = ReplyRequest("curator-x", LONG, NODE)
    answers(host(NODE.url, 4096))
    check("no other host to go to: it stays, nothing is logged",
          (request.move(), request.host, request.predict, logs) == (False, NODE, 4096, []), logs)
    answers(MAIN)
    ollama = Ollama()

    async def twice():
        async with request.connection():
            await wait(request)
        moved = request.move()
        async with request.connection():
            fresh = request.response
            await wait(request)
        return moved, fresh
    result = run(ollama, twice)
    check("another host takes the chat: it moves, the old response is gone",
          result == (True, None) and Body.closed == 2, (result, Body.closed))
    check("asked who takes the chat", set(roles) == {"chat"}, roles)
    check("the log names the new host",
          len(logs) == 1 and logs[0].endswith(" went away before the reply started - answering on http://main:2"), logs)
    (_, first), (url, second) = ollama.sent
    check("sent again to that host, with its window and its room",
          (url, second["options"]["num_ctx"], second["options"]["num_predict"], request.url, request.host,
           request.predict) == ("http://main:2/api/chat", 4096, 1024, "http://main:2", MAIN, 1024), (url, second["options"]))
    kept = second["messages"]
    check("the messages are fitted to it: the system text and the newest stay",
          first["messages"] == LONG and 2 < len(kept) < len(LONG)
          and kept == [LONG[0], *LONG[len(LONG) - len(kept) + 1:]], len(kept))
    check("...with the answer's room left free",
          kept == fit_messages(LONG, budget_for(4096, 1024))[0] != fit_messages(LONG, budget_for(4096, 0))[0], len(kept))
    answers(host("http://third:3"))
    check("only once: a third host is not asked",
          (request.move(), request.url, len(logs)) == (False, "http://main:2", 1), logs)
finally:
    chat_request.host_for = real_host_for

check.done()
