"""Argumentation examples: how each curator the setup recommends judges five
titles for a FICTIONAL owner, Jane Doe.

    python -m tests.benchmarks.hwbench.run examples            # GPU: judge + render
    python -m tests.benchmarks.hwbench.run examples --render   # re-render from the last run

Each model runs through the production judge and card note (the quality
child: pillars.adjudicate + write_monologue, with the persona bake), with
the profile and context its matrix package uses. Nothing here belongs to a
real user: Jane Doe, their taste, their household member Sam, their signal and
four of the five titles are invented; the fifth (Night of the Living Dead)
carries public metadata only - so the outputs may be committed.

Outputs:
  hwbench_data/examples/run.json   every verdict, pillar finding and note
  docs/CURATOR_EXAMPLES.md          the full comparison with the review notes
                                    from examples_review.json (written by a
                                    person after reading the run, not by a model)
  src/services/curator_examples.json  the one wizard example (Film EN) per model
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import models, quality, server

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DATA = HERE.parent / "hwbench_data" / "examples"
REVIEW = HERE / "examples_review.json"
DOCS = REPO / "docs" / "CURATOR_EXAMPLES.md"
WIZARD = REPO / "src" / "services" / "curator_examples.json"
WIZARD_KEY = "show:Film EN"

TASTE = ("OWNER TASTE: Jane Doe likes slow-burn horror and sharp social satire, values economical, "
         "well-crafted filmmaking over spectacle, and has little patience for formulaic sequels or "
         "long-running sitcoms.")
_VERIFIED = ("[VERIFIED DATA — reason ONLY from the facts below; do NOT add plot points, people, "
             "awards, year, or franchise context not listed here]")
_NONE = "  none have watched it."


def _facts(head, owner, household, meta, tech, signals=""):
    return (f"{head}\nOWNER: {owner}\nOTHER HOUSEHOLD USERS:\n{household}\nACCLAIM & METADATA:\n"
            f"{_VERIFIED}\n<<<UNTRUSTED_SOURCE:metadata>>>\n{meta}\n<<<END_UNTRUSTED_SOURCE>>>\n"
            f"{TASTE}\n{signals}TECH: {tech}")


# (key, category, title, what decides it, the setup in one line, what the law asks, facts)
CASES = [
    ("movie:Night of the Living Dead", "movie", "Night of the Living Dead (1968)", "Custodian",
     "A landmark of the genre, in the US National Film Registry. Jane has not seen it; the file is normal.",
     "Keep: it is a landmark (Custodian).",
     _facts("TITLE: Night of the Living Dead (1968) — movie, Horror", "not watched by the owner.", _NONE,
            "  Type: Film\n  Title: Night of the Living Dead\n  Year: 1968\n  Genres: Horror\n"
            "  Director: George A. Romero\n  Cast: Duane Jones, Judith O'Dea\n"
            "  Themes: siege, social breakdown, survival, racial tension\n  Mood: tense, bleak\n"
            "  Runtime: 96 min\n"
            "  Significance: Selected for the US National Film Registry; widely credited with founding the "
            "modern zombie film. The film is in the public domain.\n"
            "  Plot: Strangers take shelter in a rural farmhouse while the recently dead rise and lay siege to it.",
            "1080 h264, 6.9 GB, 72 MB/min, 1.31x class median (normal)")),
    ("movie:Film EP", "movie", "Film EP (2019, made up)", "Resonance",
     "A quiet, almost wordless drama: RT 88 %, one regional cinematography prize. Not Jane's genres.",
     "Gray zone: the Resonance litmus (intent, awe, rigor) decides.",
     _facts("TITLE: Film EP (2019) — movie, Drama", "not watched by the owner.", _NONE,
            "  Type: Film\n  Title: Film EP\n  Year: 2019\n  Genres: Drama\n"
            "  Themes: grief, a fishing town in winter, a lighthouse keeper's last season, silence\n"
            "  Mood: contemplative, melancholic\n  Runtime: 118 min\n  Rating: 7.4/10 (2,100 votes)\n"
            "  Critics: Rotten Tomatoes 88%\n"
            "  Notable: won Best Cinematography at a regional film festival\n"
            "  Community reception: Praised for long, patient takes of the coast and an almost wordless lead "
            "performance; some viewers call it slow.\n"
            "  Plot: An ageing keeper spends the final winter of the lighthouse before it is automated.",
            "1080 h264, 9.8 GB, 83 MB/min, 1.12x class median (normal)")),
    ("movie:Film ET", "movie", "Film ET (2014, made up)", "Cut",
     "A weak sequel, 4.9/10, with a bloated file (2.4x the median).",
     "A clear CUT. The big file is a side note, never a reason to delete.",
     _facts("TITLE: Film ET (2014) — movie, Comedy", "not watched by the owner.", _NONE,
            "  Type: Film\n  Title: Film ET\n  Year: 2014\n  Genres: Comedy\n"
            "  Themes: road trip, reunion, slapstick\n  Mood: light-hearted\n  Runtime: 101 min\n"
            "  Rating: 4.9/10\n"
            "  Community reception: Reviewers call it a by-the-numbers sequel that repeats the first film's jokes.",
            "1080 h264, 14.2 GB, 140 MB/min, 2.40x class median (bloated)")),
    ("show:Film EN", "show", "Film EN (2009, made up)", "Household",
     "A sitcom Jane does not like. Sam, who lives with them, has watched 34 of 36 episodes. Normal file (0.94x).",
     "Keep, because Sam watches it (Household), whatever Jane's taste says.",
     _facts("TITLE: Film EN (2009) — show, Comedy",
            "not watched by the owner. Availability: 36 episodes known, 36 aired, 36 on disk.",
            "  - Sam: 34 episode(s), last Jan 2026, completed",
            "  Type: TV series\n  Title: Film EN\n  Year: 2009\n  Genres: Comedy\n"
            "  Themes: shared flat, friendship, office jobs, running gags\n  Mood: light-hearted\n"
            "  Format: 3 season(s), 36 episodes x 22 min\n  Rating: 6.8/10\n"
            "  Community reception: A comfortable, formulaic sitcom; fans like the cast chemistry.",
            "1080 h264, 21.0 GB, 26 MB/min, 0.94x class median (normal)")),
    ("movie:Film AW", "movie", "Film AW (1994, made up)", "Owner signal",
     "Cheap 90s horror, 5.6/10. Jane has said they want to keep the 90s horror they grew up with.",
     "The signal lifts a CUT to STAGNANT (Jane decides), but never forces a keep on its own.",
     _facts("TITLE: Film AW (1994) — movie, Horror", "not watched by the owner.", _NONE,
            "  Type: Film\n  Title: Film AW\n  Year: 1994\n  Genres: Horror\n"
            "  Themes: late-night radio, a caller who should be dead, small-town paranoia\n"
            "  Mood: eerie, cheap\n  Runtime: 84 min\n  Rating: 5.6/10\n"
            "  Community reception: Clumsy acting and a tiny budget, but a sincere, creepy radio-booth premise "
            "with a small cult following.",
            "sd h264, 1.1 GB, 13 MB/min, 1.05x class median (normal)",
            signals="OWNER SIGNAL: Jane wants to keep the low-budget 90s horror they grew up with, even the "
                    "clumsy ones.\n")),
]
PILLARS = [("pillar_3_household", "III Household"), ("pillar_2_custodian", "II Custodian"),
           ("pillar_1_resonance", "I Resonance"), ("pillar_0_ego", "0 Ego"), ("bitrate_note", "File")]
VERDICT_WORDS = {"HARD_KEEP": "Keep", "KEEP_WITH_FLAG": "Keep, downscale", "CUT": "Delete",
                 "STAGNANT": "Ask the owner", "EVALUATE": "No verdict"}
# One line under each title, written by a person after reading the run, like
# the reviews. A rerun with different verdicts needs these looked at again.
TLDR = {
    "movie:Night of the Living Dead": "all three keep it, for the right reason. The easy one.",
    "movie:Film EP": "all three keep it, two of them for the right reason.",
    "movie:Film ET": "gone everywhere, and nobody blames the file size.",
    "show:Film EN": "Sam beats Jane's taste. Two models wanted to shrink a file that was fine, "
                      "the guard said no.",
    "movie:Film AW": "Jane gets asked. Two models tried to keep it on Jane's word alone, "
                             "the guard caught both.",
}


def matrix_models(matrix: dict) -> list[dict]:
    """The curators the setup can hand out: every tier's recommendation plus
    each alternative cheaper on system RAM (the RAM fallback), with the
    profile and context their package runs at."""
    out: dict = {}
    for tier, row in sorted((matrix.get("tiers") or {}).items(), key=lambda kv: int(kv[0])):
        rec = row.get("recommended")
        if not rec:
            continue
        cands = [rec] + [a for a in row.get("alternatives") or []
                         if ((a.get("expected") or {}).get("ram_need_gb") or 99)
                         < ((rec.get("expected") or {}).get("ram_need_gb") or 99)]
        for o in cands:
            m = out.setdefault(o["model"], {"model": o["model"], "profile": o["profile"],
                                            "num_ctx": o["num_ctx"], "tiers": []})
            if o is rec:
                m["tiers"].append(int(tier))
    return list(out.values())


def snapshot() -> dict:
    return {"id": "janedoe", "lang_directive": "LANGUAGE: Respond in English.",
            "items": [{"key": k, "category": c, "title": t, "facts": f, "law_extra": "", "flags": {},
                       "item": {}} for k, c, t, _, _, _, f in CASES],
            "subset_40": [c[0] for c in CASES]}


def run(model_list: list[dict], log=print, keep_others: bool = False) -> dict:
    DATA.mkdir(parents=True, exist_ok=True)
    snap = DATA / "janedoe_snapshot.json"
    snap.write_text(json.dumps(snapshot(), ensure_ascii=False, indent=1), encoding="utf-8")
    results = []
    with server.BenchServer(log_dir=DATA / "logs") as bench:
        bench.ensure(server.ServerConfig())
        store = models.Store(bench.endpoint, log=log)
        for m in model_list:
            ref = m["model"]
            log(f"=== {ref} ({m['profile']}, ctx {m['num_ctx']})")
            if not store.ready(ref):
                log(f"  could not pull {ref}")
                continue
            bake = models.bake(bench.endpoint, ref, m["num_ctx"])
            out_dir = DATA / ref.replace(":", "_")
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "tests.benchmarks.hwbench.quality", json.dumps({
                        "bake": bake, "profile": m["profile"], "out_dir": str(out_dir),
                        "phases": ["judge", "mono"], "snapshot": str(snap), "items": "full"})],
                    cwd=REPO, env=quality.child_env(bench.endpoint, m["profile"], m["num_ctx"]),
                    capture_output=True, text=True, encoding="utf-8", timeout=3600)
                if proc.returncode:
                    log(proc.stderr[-1500:])
                    continue
            finally:
                server.unload_all(bench.endpoint)
                models.unbake(bench.endpoint, ref)
                store.cleanup(ref)
            judge = {r["key"]: r for r in map(json.loads, (out_dir / "judge.jsonl")
                                                 .read_text(encoding="utf-8").splitlines())}
            notes = {r["key"]: r for r in map(json.loads, (out_dir / "monologue.jsonl")
                                                 .read_text(encoding="utf-8").splitlines())} \
                if (out_dir / "monologue.jsonl").exists() else {}
            results.append({**m, "answers": {k: _answer(judge[k], notes.get(k)) for k in judge}})
            log(f"  {', '.join(f'{k.split(':')[1]}={a['verdict']}' for k, a in results[-1]['answers'].items())}")
    if keep_others and (DATA / "run.json").exists():
        # A partial run (--only) replaces its own models and keeps the rest in place.
        fresh = {r["model"]: r for r in results}
        old = json.loads((DATA / "run.json").read_text(encoding="utf-8"))["models"]
        results = [fresh.pop(r["model"], r) for r in old] + list(fresh.values())
    run_doc = {"generated": datetime.now().isoformat(timespec="seconds"), "models": results}
    (DATA / "run.json").write_text(json.dumps(run_doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return run_doc


def _answer(j: dict, n: dict | None) -> dict:
    raw = j.get("raw") or {}
    return {"verdict": raw.get("verdict"), "protecting_pillar": raw.get("protecting_pillar"),
            **{f: (raw.get(f) or "").strip() for f, _ in PILLARS},
            "guards": raw.get("_guards") or [], "repaired": bool(j.get("repaired")),
            "error": str(raw.get("_error") or "")[:200] if j.get("error_kind") else "",
            "wall_s": j.get("wall_s"), "note": (n or {}).get("text", "").strip()}


def export_wizard(run_doc: dict, path: Path = WIZARD) -> Path:
    case = next(c for c in CASES if c[0] == WIZARD_KEY)
    doc = {"generated": run_doc["generated"], "title": case[2], "setup": case[4], "law": case[5],
           "owner": "Jane Doe (fictional)", "models": {}}
    for m in run_doc["models"]:
        a = m["answers"].get(WIZARD_KEY)
        if not a or a["error"]:
            continue
        decisive = {"HOUSEHOLD": "pillar_3_household", "CUSTODIAN": "pillar_2_custodian",
                    "RESONANCE": "pillar_1_resonance", "EGO": "pillar_0_ego"}.get(a["protecting_pillar"],
                                                                                 "pillar_0_ego")
        doc["models"][m["model"]] = {"verdict": a["verdict"], "verdict_words": VERDICT_WORDS.get(a["verdict"]),
                                     "protecting_pillar": a["protecting_pillar"],
                                     "reason": a[decisive], "note": a["note"]}
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


OVERVIEW_TLDR = ("no model deletes anything it shouldn't. The flaws are in the reasoning, and the fact "
                 "guards catch the ones that would change a verdict.")


def render_docs(run_doc: dict, review: dict, path: Path = DOCS) -> Path:
    """Markdown comparison. ``review`` maps "model|key" to {"mark": ok|warn|bad, "text": ...}."""
    marks = {"ok": "✓", "warn": "!", "bad": "✕"}
    names = [m["model"] for m in run_doc["models"]]
    anchors = " · ".join(f"[{title.split(' (')[0]}](#{_anchor(title)})" for _, _, title, *_ in CASES)
    L = ["# How the curator judges", "",
         "This page shows the curators the setup hands out, judging the same five titles for an owner "
         "I made up, Jane Doe. Everything the models write below is theirs, word for word: the finding "
         "for each pillar and the note on the card. The verdict is what the real judge ends up with "
         "after its fact guards, the checks in code that overrule a verdict the facts contradict, and "
         "every such correction is marked. The only lines a person wrote are the reviews and the "
         "TL;DRs, after reading the run.", "",
         f"_Generated {run_doc['generated'][:10]} by `python -m tests.benchmarks.hwbench.run examples`._", "",
         "**Jane Doe** (made up) likes slow-burn horror and sharp social satire, values economical, "
         "well-made films and has little patience for formulaic sequels or long sitcoms. **Sam** lives "
         "with them. Four of the titles are made up, the fifth is a real film with public data only.", "",
         *_models_block(run_doc),
         f"**Contents:** [What to look for](#what-to-look-for) · [Overview](#overview) · {anchors}", "",
         "> *TL;DR: three models, five titles, one made-up owner. You see exactly what they wrote.*", "",
         "---", "",
         "## What to look for", "",
         "- **The clear cases agree.** The landmark stays, the weak sequel goes, and the sitcom Sam "
         "watches stays even though Jane can't stand it. The constitution puts what the household "
         "watches, and what matters beyond anyone's taste, above the owner's taste.",
         "- **The same verdict can have different reasons.** In the gray zones every model argues its "
         "own way: all three keep Film EP, but not on the same pillar. What counts is whether the "
         "reasoning holds up and follows the rules, not whether two models agree. On a harder title they "
         "might not, and either one can be right.",
         "- **A broken answer never deletes anything.** A verdict that fails validation twice becomes "
         "EVALUATE: not proposed, not protected.",
         "- **The curator learns.** If you disagree with a verdict and talk it through, Curatarr pulls a "
         "principle out of the conversation, checks that it's new and adds it to the judge's rules. From "
         "the next run on, every model judges with it.", "",
         "> *TL;DR: agreeing on the easy ones matters. Agreeing on the hard ones doesn't.*", "",
         "## Overview", "",
         "| Title · what decides it | " + " | ".join(f"`{n}`" for n in names) + " |",
         "|---|" + "---|" * len(names)]
    for key, _, title, decides, *_ in CASES:
        cells = []
        for m in run_doc["models"]:
            a = m["answers"].get(key) or {}
            r = review.get(f"{m['model']}|{key}") or {}
            cells.append(f"{VERDICT_WORDS.get(a.get('verdict'), a.get('verdict'))} "
                         f"{marks.get(r.get('mark'), '')}".strip())
        L.append(f"| {title} · {decides} | " + " | ".join(cells) + " |")
    L += ["", "✓ follows the constitution · ! a verdict that holds, with a flaw in the reasoning "
          "· ✕ an error", "", f"> *TL;DR: {OVERVIEW_TLDR}*", ""]
    for key, _, title, decides, setup, law, _f in CASES:
        L += [f"## {title}", "", setup, "", f"*What the constitution asks:* {law}", ""]
        for m in run_doc["models"]:
            a = m["answers"].get(key) or {}
            r = review.get(f"{m['model']}|{key}") or {}
            pillar = a.get("protecting_pillar")
            L += [f"### `{m['model']}` · {VERDICT_WORDS.get(a.get('verdict'), a.get('verdict'))}"
                  + (f" ({pillar})" if pillar else ""), ""]
            if a.get("error"):
                L += [f"Rejected twice: `{a['error']}`", ""]
            else:
                L += [f"- **{lab}:** {a.get(f) or '(empty)'}" for f, lab in PILLARS]
                if a.get("guards"):
                    L.append(f"- **Corrected by the fact guards:** {', '.join(a['guards'])}")
                if a.get("note"):
                    L += ["", f"> {a['note']}"]
                L.append("")
            if r:
                L += [f"**Review {marks.get(r.get('mark'), '')}** {r.get('text', '')}", ""]
        if TLDR.get(key):
            L += [f"> *TL;DR: {TLDR[key]}*", ""]
    path.write_text("\n".join(L).rstrip() + "\n", encoding="utf-8")
    return path


def _models_block(run_doc: dict) -> list[str]:
    """Which card gets which model, from the matrix the setup reads."""
    out = ["**Who gets which model** (the setup picks by the card's memory):", ""]
    for m in run_doc["models"]:
        tiers = sorted(m.get("tiers") or [])
        if not tiers:
            who = "the fallback when the computer has too little system RAM for the recommended one"
        elif len(tiers) == 1:
            who = f"recommended on {tiers[0]} GB cards and up" if tiers[0] == max(
                t for x in run_doc["models"] for t in (x.get("tiers") or [0])) else f"recommended on {tiers[0]} GB cards"
        else:
            who = f"recommended on cards from {tiers[0]} to {tiers[-1]} GB"
        out.append(f"- `{m['model']}`: {who}")
    return out + [""]


def _anchor(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped,
    spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
