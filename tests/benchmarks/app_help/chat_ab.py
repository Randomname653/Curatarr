"""Chat A/B for services/app_help: the curator answers the same messages with
the whole manual in the prompt (A, what every turn used to carry) and with
the short map plus only the picked sections (B).

    python tests/benchmarks/app_help/chat_ab.py CASES.json OUT.jsonl [--model M] [--host URL]

Per answer: prompt tokens and prompt time from Ollama, the sections B
picked, and whether the answer names the page the question is about (its
UI name, in the UI language). The answers are written out for reading;
the page check is only a first filter.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from src.services import app_help  # noqa: E402
from src.services.app_context import APP_HELP_TEMPLATES, keys_in, render  # noqa: E402
from src.services.chat_prompt import build_system_prompt  # noqa: E402

TASTE = "TASTE PROFILE: likes slow science fiction, dry comedy and post-rock."


def page_names(section: str, lang: str) -> list[str]:
    tmpl = APP_HELP_TEMPLATES[section]
    keys = [k for k in keys_in(tmpl) if k.startswith(("nav.", "cur.view", "set", "kb.view"))] or keys_in(tmpl)[:1]
    names = [render(f"⟦{k}⟧", lang) for k in keys]
    if section == "report":
        names.append("Report")
    if section == "plex_shelves":
        names += ["Curatarr Recommended", "Curatarr ·", "Plex"]
    return [n for n in names if n]


def ask(host, model, system, q):
    t = time.time()
    r = httpx.post(f"{host}/api/chat", timeout=600, json={
        "model": model, "stream": False, "think": False, "keep_alive": "30m",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": q}],
        "options": {"temperature": 0, "num_predict": 500, "num_ctx": 16384}})
    r.raise_for_status()
    d = r.json()
    return {"answer": d["message"]["content"], "prompt_tokens": d.get("prompt_eval_count"),
            "prompt_s": (d.get("prompt_eval_duration") or 0) / 1e9, "wall_s": round(time.time() - t, 1)}


async def picked(q, lang):
    """What the chat would attach: the curator's page question, the vector
    match as its fallback (pinned to the live embedding model)."""
    from src.services import embed_service
    embed_service.get_profile = lambda: {"model": "embeddinggemma", "prefixes": True, "num_ctx": 512}
    return await app_help.sections_for(q)


def main():
    import asyncio
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("out")
    ap.add_argument("--model", default="curatarr-curator")
    ap.add_argument("--host", default="http://localhost:11434")
    a = ap.parse_args()
    cases = json.loads(Path(a.cases).read_text(encoding="utf-8"))["cases"]
    everything = "".join(APP_HELP_TEMPLATES.values())
    with open(a.out, "w", encoding="utf-8") as f:
        for c in cases:
            lang = "de" if c.get("lang") == "de" else "en"
            secs = asyncio.run(picked(c["q"], lang))
            sys_a = build_system_prompt(voice="neutral", user_lang=lang, ui_lang=lang, taste_context=TASTE,
                                        app_help=render(everything, lang))
            sys_b = build_system_prompt(voice="neutral", user_lang=lang, ui_lang=lang, taste_context=TASTE,
                                        app_help="".join(render(APP_HELP_TEMPLATES[s], lang) for s in secs))
            row = {"q": c["q"], "want": c["want"], "lang": lang, "picked": secs,
                   "sys_chars": [len(sys_a), len(sys_b)]}
            for tag, system in (("A", sys_a), ("B", sys_b)):
                res = ask(a.host, a.model, system, c["q"])
                names = [n for s in c["want"] for n in page_names(s, lang)]
                res["names_page"] = bool(names) and any(n.lower() in res["answer"].lower() for n in names)
                row[tag] = res
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"{c['q'][:50]!r:55} picked={secs} A={row['A']['names_page']} B={row['B']['names_page']} "
                  f"tok {row['A']['prompt_tokens']}/{row['B']['prompt_tokens']}", flush=True)


if __name__ == "__main__":
    main()
