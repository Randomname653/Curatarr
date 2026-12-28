"""The curator's fallback model is the one on the host the call goes to, and
only a missing model moves on to it.

    python tests/test_curator_fallback.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

import src.services.recommendations_engine as re_mod
from src.config import settings
from src.services.ollama_hosts import OllamaHost, base_curator_model

settings.OLLAMA_PC_ENDPOINT = "http://pc.test:11434"
settings.CURATOR_MODEL = "curator-bake"
settings.BASE_CURATOR_MODEL = "main-base"
settings.PC_BASE_CURATOR_MODEL = "pc-base"

check("the PC's base model on the PC", base_curator_model("http://pc.test:11434") == "pc-base")
check("the main base model elsewhere", base_curator_model("http://nas.test:11434") == "main-base")
settings.PC_BASE_CURATOR_MODEL = ""
check("...and on the PC when it names none", base_curator_model("http://pc.test:11434") == "main-base")
settings.PC_BASE_CURATOR_MODEL = "pc-base"

asked: list = []
limits: list = []
answer: dict = {}


def _handler(req: httpx.Request) -> httpx.Response:
    import json
    model = json.loads(req.content)["model"]
    asked.append(model)
    got = answer.get(model, 404)
    if isinstance(got, Exception):
        raise got
    if got == 200:
        return httpx.Response(200, json={"message": {"content": f"from {model}"}})
    return httpx.Response(got)


def _client(timeout, **kw):
    limits.append(timeout)
    return httpx.AsyncClient(transport=httpx.MockTransport(_handler), timeout=timeout)


re_mod.ollama_client = _client
pc = OllamaHost(url="http://pc.test:11434", profile="large", num_ctx=8192)


def call() -> object:
    asked.clear()
    return asyncio.run(re_mod._call_llm("hi", skip_priority=True, host=pc))


answer.update({"curator-bake": 404, "pc-base": 200})
out = call()
check("a missing bake falls back to the PC's own base model",
      out == "from pc-base" and asked == ["curator-bake", "pc-base"], (out, asked))

check("a cold start on the server plus a full answer fits the time limit", set(limits) == {300}, limits)

answer.update({"curator-bake": httpx.ReadTimeout("slow")})
out = call()
check("a timeout does not load a second model on the same host",
      out is None and asked == ["curator-bake"], (out, asked))

answer.update({"curator-bake": httpx.ConnectError("gone")})
out = call()
check("a lost host is not asked again for the base model",
      out is None and asked == ["curator-bake"], (out, asked))

answer.update({"curator-bake": 500})
out = call()
check("a server error ends the chain too", out is None and asked == ["curator-bake"], (out, asked))

check.done()
