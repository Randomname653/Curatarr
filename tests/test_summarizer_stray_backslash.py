"""A stray backslash in the summariser's answer does not lose the profile.

A model that escapes an apostrophe (``\\'``) or copies a backslash from a
title writes JSON that json.loads rejects ("Invalid \\escape"); the item then
fell back to the rule-based profile on every run. Fakes only: no Ollama.

    python tests/test_summarizer_stray_backslash.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from src.services import media_enricher as me  # noqa: E402


class _Resp:
    status_code = 200

    def __init__(self, content):
        self._c = content

    def json(self):
        return {"message": {"content": self._c}}


ANSWER = ('{"title": "x", "year": 1987, "media_type": "movie", '
          '"plot_summary": "It\\\'s a tale of A\\B", '
          '"embedding_text": "e \\n second line", "genres": [], "themes": [], '
          '"mood": [], "keywords": []}')


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        return _Resp(ANSWER)


me.ollama_client = lambda timeout=None: _Client()
p = asyncio.run(me.summarize_with_small_llm(
    {"title": "Movie A", "media_type": "movie", "overview": "o", "source": "tmdb"}))
check("the model's profile is kept, not the rule-based fallback",
      str(p.get("source", "")).endswith("+llm"))
check("the stray backslashes survive as text",
      p.get("plot_summary") == "It\\'s a tale of A\\B")
check("a valid escape in the same answer still means what it says",
      p.get("embedding_text") == "e \n second line")
check.done()
