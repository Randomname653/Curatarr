# Evaluationsplan 2026-11: Bestand, Markt, Matrix mit Qwen-4-Slot

Stand: 2026-11-02. Nur Planung und Dokumentation: Für dieses Dokument lief kein GPU-Lauf, es wurde kein Modell gezogen und keine Einstellung geändert.

**Datenschutz.** Dieses Dokument enthält keine Besitzerdaten. Die eingefrorenen Evidence-Snapshots (`hwbench_data/evidence_2026-10-16-*.json`) wurden nicht geöffnet. Die Lauf-Artefakte (`runs/*/judge.jsonl`) wurden nur lokal ausgezählt: Urteilsklassen, Pillar, repaired, Übereinstimmung über `key`. Titel und Begründungen wurden nicht gelesen. Beispiele verwenden nur die fiktive Besitzerin Jane Doe (`src/services/curator_examples.json`, `docs/CURATOR_EXAMPLES.md`, `setup_minibench.FIXTURES`).

**Quellen-Kürzel.**

| Kürzel | Datei / Herkunft |
|---|---|
| `L:<run-id>` | ein Lauf in `tests/benchmarks/bench_ledger.json`: Schema 1, 525 Läufe, 23 Modell-Schlüssel, 409 perf, 80 ctx_sweep, 36 quality, 20 Score-Einträge, letzter Schreibstand 2026-10-20 21:45 |
| `MX:<stufe>` | `src/services/model_matrix.json`, erzeugt am 2026-10-20 21:46, bench_version 2026-10.1 |
| `CSV` | `tests/benchmarks/model_baselines.csv` |
| `AB08` | `tests/benchmarks/curator_ab_2026-08_REPORT.md` |
| `J:2026-11-01` | Session-Journal: NAS-Probe und NAS-Judge-Lauf. Die Artefakte `nas_judge_large.jsonl` liegen im Scratchpad jener Session und nicht im Repo, deshalb nicht im Ledger. |
| `CODE` | Code im Repo, jeweils mit Datei genannt |

---

## 0. Modell-Register: alles, was je gemessen wurde

Jedes Modell, das einmal im Bench war, steht hier, auch die durchgefallenen, mit dem Grund. Stand 2026-11-29 nachts, GPU-Blöcke C–F laufen noch; offene Zeilen sind mit ⏳ markiert. Tempo und Speicher: 4090, volle Karte, f16-KV, Kartentext-Erzeugung in tok/s und Median s pro Urteil. Urteile: C/S/K/H = CUT / STAGNANT / KEEP_WITH_FLAG / HARD_KEEP auf den 40 Subset-Titeln. J, K, Q wie in §1.2 (Rubrik `-2026-11r`; der dritte Durchgang vom 28.11. nachts bewertet etwa 1 Punkt strenger, §1.5). Status: ✅ im Katalog, 🟡 brauchbar, aber nicht im Katalog, ❌ ausgeschieden, ⏳ Messung läuft oder fehlt.

**Curator / Judge (hwbench, ab 2026-10)**

| Modell | Status | Profil | tok/s · s/Urteil · GB | C/S/K/H | J · K · Q | Grund / Befund |
|---|---|---|---|---|---|---|
| gemma4:31b | ✅ Produktion (gepinnt 3bf4a7) | large | 41,7 · 7,2 · 21,6 | 8/5/4/23 | 24,20 · 20,82 · 22,85 | Referenz; unter 20 GB zu langsam (Offload eines dichten Modells) |
| gemma4:31b-it-qat | ✅ 24-GB-Paket | large | 42,9 · 7,3 · 20,7 | 7/7/4/22 | 23,93 · 21,00 · 22,76 | q8 gleichwertig (97,5 %), q4 K.O. (82,5 % bei 100 % Wiederholgenauigkeit) |
| gemma4:26b-a4b-it-qat (MoE) | ✅ 4–20-GB-Paket | large | 150,4 · 1,9 · 15,9 | 9/13/4/13 | 21,52 · 20,88 · 21,26 | Reparaturquote 45 % (bare labels); small: 0 CUT in allen Läufen → K.O. in small |
| gemma4:26b | ✅ im Katalog, ohne Stufe | large | 205,3 · 1,7 · 18,9 | 6/7/4/23 | 22,05 · 20,93 · 21,60 | im Judge vor dem MoE; untere Stufen überziehen die Karte um 700–900 MiB; small: 0 CUT → K.O. |
| gemma4:e4b-it-qat | ✅ Alternative 6–8 GB | small | 152,5 · 1,8 · 4,6 | 14/0/7/19 | 17,68 · 19,82 · 18,54 | Judge bricht bei Musik ein (14 Regelbrüche, „N/A“-Zeilen) |
| gemma4:12b | 🟡 nicht im Katalog (Chat durchgefallen) | large | 158,7 · 2,4 · 9,3 | 9/4/7/20 | **23,25** · 20,15 · 22,01 | Judge blind gleichauf mit der 31b, 0 Regelbrüche. **Chat** (2026-11-29, je 2 Läufe, blind mit 31b-Anker): Sharp 29,7 / 27,4, neutral 29,1 / 28,7, gut 3 Punkte unter 31b und MoE in neutral; gibt bloßer Rhetorik nach, bestätigte einmal ein erfundenes früheres Gespräch, kaum Witz. Swap-Regel (Q *und* Chat) damit nicht erfüllt. KV (0.40.19): large q8/q4 90 %, small q8 87,5 %, q4 75 % |
| gemma4:12b | 🟡 | small | – | 8/9/7/16 | 21,05 · 19,82 · 20,56 | in small 8 Regelbrüche (Besitzer-Signal trägt Keeps) |
| gemma4:12b-it-qat | 🟡 | small | 80,8 · 3,3 · 8,2 | 13/6/5/16 | 21,43 · 20,40 · 21,02 | langsamer als die 12b bei gleicher Größe |
| qwen3.8:27b | 🟡 Pitcher-Basis, kein Curator | large | 70,7 · 5,5 · 18,5 | 14/4/5/17 | 22,15 · 19,73 · 21,18 | stärkste Nicht-gemma4 im Judge; Chat: Sycophancy (AB08); q4 K.O. (70 %) |
| qwen3.6:27b-q4_K_M | 🟡 | large | 48,4 · 7,2 · 17,4 | 19/5/4/12 | 21,75 · 18,77 · 20,56 | 5× „Schutz genannt, trotzdem gestrichen“; Kartentext imperativ |
| ornith-1.5:35b (MoE) | 🟡 | large | 157,6 · 2,6 · 21,2 | 17/7/3/13 | 20,68 · 18,95 · 19,99 | abgeschnittene Zeilen, chinesische Zeichen im Text |
| gemma4:e2b-it-qat | 🟡 4-GB-Boden | small | 214,9 · 1,6 · 3,1 | 3/1/10/26 | 17,27 · 18,40 · 17,72 | erfundene Bitrate-Ausreißer (10/40) |
| granite4.2:30b | ❌ | large | 46,6 · 9,8 · 20,9 | 15/0/19/6 | 18,68 · 17,05 · 18,03 | zu lang, bricht ab, KWF ohne Grund, Format 1,55 |
| qwen3.6:35b-a3b (MoE) | ❌ | large/small | **199,4** · 1,8 · 22,0 | 29/2/3/6 | – | schnellstes Modell im Bench, aber CUT-Flut (26–29 von 40 in f16/q8/q4); 2026-08 schon DISQUALIFIED (damals KV-Mangel, Lauf vom 14.11. am HDD gescheitert) |
| gpt-oss:20b | ❌ | large | 170,7 · 5,1 · 12,6 | 10/0/2/11 (+17 EVALUATE) | – | ignoriert `think:false`, 17/40 abgebrochen, JSON-Gate 80 % < 95 % (§4) |
| nemotron-3.5-lightning:30b | ❌ | large | 24,1 · 19,4 · 21,6 | 25/0/14/1 | – | zu langsam, CUT-lastig |
| qwen3:14b | ❌ | small | 72,0 · 4,0 · 10,2 | 26/0/1/13 | – | CUT-Flut (65 %) |
| qwen3.5:9b | ❌ | small | 103,0 · 3,1 · 6,7 | 24/0/1/15 | – | CUT-Flut, Retry 37,5 % |
| qwen3:8b | ❌ | small | 122,3 · 1,4 · 6,3 | 30/1/0/7 | – | CUT-Flut, Schema 95 %, Buzzwords |
| ornith-1.5:9b | ❌ | small | 114,5 · 2,9 · 6,7 | 32/0/2/6 | – | degeneriert (80 % CUT) |
| granite4.2:8b | ❌ | small | 110,1 · 4,0 · 6,6 | 0/17/4/19 | – | nie CUT; Gate 40 % repariert |
| granite4.2:3b | ❌ | small | 201,7 · 1,2 · 3,1 | 0/34/0/6 | – | degeneriert (85 % STAGNANT) |
| llama3.2:3b | ❌ | small | 235,1 · 1,5 · 3,3 | 1/8/31/0 | – | degeneriert (78 % KWF) |
| inkling-2-mini:26b-a5b-iq4_NL | ❌ vorerst (Probe 2026-11-29, Ollama 0.40.19) | – | 64 tok/s laut Probe | – | – | MoE 26B/A5.4B mit Loop-Layern, Apache-2.0, 1M Kontext. Probe in large und small: `think:false` greift, Deutsch ok, aber **0/2 Judge-Urteile** (das JSON bricht mitten im String mit `done_reason=stop` ab, Felder als „...“) und der System-Check fällt durch. Direkt nachgemessen: Die System-Nachricht wird befolgt, aber jede Antwort verbraucht rund 80 unsichtbare Tokens (`eval_count` 83 für „PINEAPPLE Hello!“), die das 20-Token-Budget des Checks auffressen. Vermutlich ein Problem des `inkling2`-Renderers/Parsers in Ollama, nicht des Modells. Voller Bench deshalb nicht gelaufen; nach dem nächsten Ollama-Release erneut proben |

**Summarizer (nur perf, Qualität im `tournament_bench`)**

| Modell | Status | tok/s · s · GB | Befund |
|---|---|---|---|
| granite4.1:8b | ✅ Produktion | 115,8 · 2,1 · 6,6 | – |
| granite4.1:3b | ✅ Fallback | 206,6 · 1,8 · 3,1 | – |
| granite4.2:8b | ⏳ kein Qualitätsvergleich gegen 4.1 (L12) | 110,1 · 4,0 · 6,6 | als Judge ausgeschieden, als Summarizer ungeprüft |

**Vor dem hwbench (Pipeline-A/B 2026-08, `AB08`, `model_baselines.csv`)**

| Modell | Status | Befund |
|---|---|---|
| curatarr-curator (Bake auf gemma4:31b) | ✅ Produktion | nur Stresstest-Datenpunkt |
| qwen3.6:latest (= 35b-a3b) | ❌ DISQUALIFIED | 2026-08 KV-Mangel bei 16k f16, Eskalation 2 s → 600 s; Neumessung 2026-11-29 siehe oben |
| muse-glimmer:30b | ❌ | „Facts-King“, aber Run-on-Format, 3× Persona-Bruch, nur mit erzwungener Grammatik brauchbar |

**Nie gemessen** (Gründe in §2): nemotron-3.5-bolt (P3, Offload-Experiment), Qwen 4 (keine Open Weights, nur Qwen4-Max als API seit 2026-11-16), Kolibri-1 (kein GGUF), Mistral Small 4, Qwen3.8-Flash-Next, DeepSeek V4.1-Flash (passen nicht in 24 GB), EmbeddingGemma 2 (eigener Embedding-Bench fehlt). Ausgeschlossen: jedes `:cloud`-Tag.

Q in dieser Tabelle ist 0,6·J + 0,4·K, wo beides gescort ist; in §1.2 stehen die älteren Werte der Rubrik vom 20.10.

---

## 1. Bestand: Wissensbasis

### 1.1 Was im Ledger gültig ist (Messfallen)

| Falle | Folge | Behandlung | Quelle |
|---|---|---|---|
| CUDA-Ballast unter Windows/WDDM wird ausgelagert | Alle Stufen-Zellen vom 2026-10-16, 10-18 und dem Großteil vom 10-19 sind ungültig (160 Zellen mit `ballast`) | Gültig sind nur Stufen-Zellen mit `settings.tier_method == "llama_fit_target"` (148 Zellen); `matrix.valid_tier_cell` | CODE `hwbench/matrix.py` |
| `/api/ps` unterschätzt die neuen gemma4-Gewichte (kein KV, teils nur 2,1 GB) | GPU-Anteil aus ps ist wertlos | Anteil aus llama-server `offloaded X/Y layers` (`gpu_share_layers_pct`, a0acb77); ohne diesen Wert ist die Zelle ein Perf-K.O. | CODE `matrix.share`/`perf_ok` |
| Betrifft konkret gemma4:12b und gemma4:26b | Alle ihre Stufen-Zellen tragen `ps_implausible=True`. Beispiel: 12b bei 8 GB meldet 100 % Anteil bei nur 21–26 tok/s, real ist das ein Offload. Die Abstiegskette brach ab, die unteren Stufen fehlen. | Nachmessen (§6) | `L:` Stufen-Zellen 12b/26b vom 2026-10-20 |
| `/api/generate` ist für das neue gemma4-Format bis zu dreimal langsamer als `/api/chat` | Falsche Tempo-Werte | Sonden und Warm-up nutzen `/api/chat` mit `think:false` | Journal 2026-10-15, CODE `llm_utils.ollama_options` (`"think": False`) |
| Stall-Regel im ctx_sweep (Sliding-Window-KV) | 21 Sweeps haben `max_resident_ctx` nur als Untergrenze | Die Footprints bis zum Schnitt (8k/16k) sind gültig | `L:` Sweeps mit `max_resident_ctx_lower_bound` |
| Simulation verkleinert den Speicher, nicht die Bandbreite | tok/s gelten nur für die 4090 | NAS-Faktoren für gen ×0,39–0,50, prefill ×0,28–0,47 (`--remote`) | Runbook, Journal 2026-10-19/20 |
| Fit-Target rechnet mit 1536 MiB Desktop-Reserve | Ein Headless-Linux-Host mit 16 GB hält mehr, als die 16-GB-Simulation sagt | Siehe §1.4: Der NAS hält das MoE vollständig, die Simulation sagt 87 % | `L:55cf2460131941a2-434` gegenüber J:2026-11-01 |

### 1.2 Qualität pro Modell × Profil

Alles auf der 4090: Ollama 0.40.4, 40er-Subset (10 pro Kategorie), Default-Server f16, Produktionscode `pillars.adjudicate` und `write_monologue` (CODE `hwbench/quality.py`). Die Stature-Floor-Regel aus #288 sitzt in `recommendations_engine.py` und nicht in `adjudicate`. Das Ledger misst also die **eigene Urteilskraft** der Modelle, wie gewünscht.

Spalten:
- V = CUT / STAGNANT / KEEP_WITH_FLAG / HARD_KEEP.
- J = Urteils-Begründung, Rubrik judge-argument-2026-10, scorer `claude-judge`. Stand 2026-10-20: Für alle neun Läufe mit J-Wert hat das Ledger seit dem 2026-11-28 neue Werte nach Rubrik `-2026-11r`, im Mittel etwa 1 Punkt höher, siehe §1.5.
- K = Kartentext, Rubrik 5-axis-2026-08, scorer `claude`.
- Q = 0,6·J + 0,4·K (`matrix.quality_score`).
- Diag = Übereinstimmung mit der 31b in Prozent (exakt / Seite). Nur Diagnose, keine Metrik.

| Modell | Profil | Gate gültig/rep. % | Judge gültig/rep. % | V (C/S/KWF/HK) | J /25 | K /25 | Q | s/Urteil | Diag | Lauf |
|---|---|---|---|---|---|---|---|---|---|---|
| gemma4:31b (Referenz) | large | 100/0 | 100/0 | 8/5/4/23 | **23,18** | 20,82 | 22,24 | 7,4 | – | `L:da07456d7ca29141-7` |
| gemma4:31b-it-qat | large | 100/0 | 100/2,5 | 7/7/4/22 | 23,05 | **21,00** | **22,23** | 6,5 | 90/92 | `L:2888e45f148d8044-87` |
| gemma4:26b (MoE) | large | 100/0 | 100/7,5 | 6/7/4/23 | 21,68 | 20,93 | 21,38 | 1,9 | 75/80 | `L:c065555ddec57d17-57` |
| gemma4:26b | small | 100/0 | 100/0 | **0**/8/4/28 | – | – | – | 1,9 | 70/82 | `L:6bd61c1c4d9cb046-62` |
| gemma4:26b-a4b-it-qat | large, vor dem Bare-Label-Fix | 100/0 | 100/12,5 | 10/11/4/15 | 19,60 | 20,88 | – | 2,2 | 72/75 | `L:3babfda515b82be5-115` |
| gemma4:26b-a4b-it-qat | large, mit Fix 24a1676 | 100/0 | 97,5/**45** | 9/13/4/13 | 21,88¹ | 20,88² | 21,48 | 2,3 | 70/72 | `L:3babfda515b82be5-510` |
| gemma4:26b-a4b-it-qat | small | 100/0–40 | 100/0–65 | **0**/10–12/3–6/23–25 | – | – | – | 1,5–2,9 | 62–68/78–88 | `L:…-125, -507, -509, -511, -513` |
| qwen3.8:27b | large | 100/0 | 100/0 | 14/4/5/17 | 21,10 | 19,73 | 20,55 | 4,3 | 65/72 | `L:2d6354dac9904e65-30` |
| gemma4:12b | small | 100/0 | 100/0 | 8/9/7/16 | 20,85 | 19,82 | 20,44 | 2,5 | 70/80 | `L:a5a140878dc7d787-245` |
| gemma4:12b | large | 100/0 | 100/0 | 9/4/7/20 | – | – | – | 3,0 | 75/90 | `L:a8d318723cd7c7e5-247` |
| gemma4:e4b-it-qat | small | 100/0 | 100/0 | 14/0/7/19 | 19,60 | 19,82 | 19,69 | 2,0 | 62/72 | `L:11a31439628978f8-298` |
| ornith-1.5:35b (MoE) | large | 100/0 | 100/2,5 | 17/7/3/13 | 19,70 | 18,95 | 19,40 | 3,9 | 58/72 | `L:ad29a60a75657a7e-234` |
| gemma4:e2b-it-qat | small | 100/0 | 100/5 | 3/1/10/26 | 16,05 | 18,40 | 16,99 | 1,5 | 48/72 | `L:bf4051402cb8d973-305` |
| gemma4:12b-it-qat | small | 100/0 | 100/0 | 13/6/5/16 | – | – | – | 3,5 | 62/70 | `L:f74a806d96fe2997-256` |
| qwen3.6:27b-q4_K_M | large | 100/0 | 100/0 | 19/5/4/12 | – | – | – | 6,5 | 52/68 | `L:f9207152a413c1c4-174`, Kartentext-Retry 35 % |
| granite4.2:30b | large | 100/0 | 100/0 | 15/0/19/6 | – | – | – | 9,7 | 40/75 | `L:2581a341d601ba28-201` |
| nemotron-3.5-lightning:30b | large | 100/0 | 100/2,5 | 25/0/14/1 | – | – | – | **20,5** | 32/70 | `L:5a6f550ad4fa8887-223` |
| qwen3:14b | small | 100/0 | 100/0 | 26/0/1/13 | – | – | – | 3,7 | 42/62 | `L:e7475b340fb9ce36-263` |
| qwen3.5:9b | small | 100/0 | 100/0 | 24/0/1/15 | – | – | – | 2,0 | 40/62 | `L:91454a1ff491dbba-270`, Retry 37,5 %, Verstöße 7,5 % |
| ornith-1.5:9b | small | 100/0 | 100/0 | **32**/0/2/6 | – | – | – | 3,3 | 40/52 | `L:1aeead9fbf3d829a-277`, degeneriert (80 % CUT) |
| granite4.2:8b | small | 100/**40** | 100/0 | 0/17/4/19 | – | – | – | 3,7 | 32/60 | `L:c83896a0cbdf712d-284`, Gate-Trefferquote 46,7 % |
| qwen3:8b | small | 100/0 | **95**/0 (2× Schema) | 30/1/0/7 | – | – | – | 1,5 | 25/40 | `L:c2d4c90dc5d8b2f6-291`, 7 Buzzwords im Chat |
| granite4.2:3b | small | 100/0 | 100/0 | 0/**34**/0/6 | – | – | – | 1,1 | 25/48 | `L:f315bc5a0d50d143-312`, degeneriert |
| llama3.2:3b | small | 100/20 | 100/17,5 | 1/8/**31**/0 | – | – | – | 1,6 | 15/75 | `L:1b6cf53879cac5c3-319`, degeneriert |

¹ Nicht blind gescort (ein Modell allein), siehe den `note` im Score-Eintrag. ² Kartentext vom Lauf `-115` übertragen (`carried_from`).

KV-Quantisierung bei gleichem Modell. Selbstkonsistenz wird gegen den eigenen f16-Lauf geprüft (`matrix.MIN_KV_AGREEMENT` 90 %); daneben stehen Diagnosewerte gegen die 31b:
- gemma4:31b, q8: V 6/6/5/23, Diag 95/98 (`L:5ffc157b88f9c592-220`).
- gemma4:31b, q4: V 7/6/5/22, Diag 95/95 (`L:b6643f5a51fcf63c-221`).
- 26b-a4b-qat large, q8: V 9/10–11/4/15–17, Diag 70–72/72–75 (`L:d3b3d94a22f2f76c-506/-512`).
- 26b-a4b-qat large, q4: V 9/11/6/14 (`L:a8d8b67e6230baff-508`).
- qwen3.8, q4: V 11/2/4/23, Diag 82/90 (`L:2cc89c67d825856b-51`).

### 1.3 Leistung pro VRAM-Stufe (4090, gültige Zellen)

Format: tok/s Kartentext / s pro Urteil / GPU-Anteil. Profil large mit 16k, sofern nicht anders angegeben. Die beste KV-Variante ist jeweils markiert. ⚠ = Overrun über 256 MiB (`TIER_OVERRUN_TOL_MIB`), also Perf-K.O.

| Stufe | Spitzenreiter (Paket) | Weitere Messpunkte | Quelle |
|---|---|---|---|
| **24** (voll) | gemma4:31b-it-qat f16: 42,9 / 7,3 s / 100 %, 20,7 GB | 31b f16 41,7 / 7,2 s (22,2 GB); qwen3.8 70,7 / 5,5 s (19,0 GB); 26b-a4b q8 159,6 / 2,2 s (16,2 GB); granite4.2:30b 46,6 / 9,8 s (21,4 GB); ornith-35b 163 / 3,3 s (21,9 GB); nemotron-lightning nur 16,7 / 35 s trotz „100 %“ (25-GB-Datei, Spill) | `MX:24`, `L:f6134e85671b7542-82`, `L:27ccd82c39d47cae-2` |
| **20** | 26b-a4b q8: 151 / 2,2 s / 100 % (abgeleitet) | qwen3.8 q4: 71,8 / 4,6 s / 100 %; 31b-qat q4: 32,7 / 8,4 s / 92 % ⚠260; 31b f16: 9,3 / 26,7 s / 79 %; gemma4:26b q4: 160 / 2,3 s / 100 % (Overrun 35, ps unplausibel) | `MX:20`, Pivot dieser Session |
| **16** | 26b-a4b q8: 106,6 / 3,3 s / 87 % | f16 95,6 / 3,6 s / 85 %; q4 114,8 / 3,0 s / 89 % (Overrun 240); gemma4:26b 72–76 / 4,3–4,8 s / 76–80 % ⚠700–870; qwen3.8 10–13 / 23–28 s / 67–72 %; 31b q4 6,1 / 44 s / 66 % (Alternative) | `MX:16`, `L:55cf2460131941a2-434` |
| **12** | 26b-a4b q8: 58,4 / 5,4 s / 61 % | gemma4:12b f16 137,9 / 2,7 s (Anteil nicht belegt); qwen3.8 ~6 / 40 s; 31b 3,3–3,9 / 63–84 s | `MX:12` |
| **10** | 26b-a4b q8: 50,2 / 7,3 s / 47 % | gemma4:12b 50–83 / 3,8–5,6 s (Anteil nicht belegt, real Offload); qwen3.8 ~5 / 50 s | `MX:10` |
| **8** | 26b-a4b q8: 41,5 / 7,9 s / 34 % | e4b small 156,6 / 1,7 s / 100 % (Alternative); gemma4:12b 21–26 / 11–13 s (Offload, ps meldet falsch 100 %) | `MX:8` |
| **6** | 26b-a4b f16: 34,9 / 10,0 s / 19 % (Overrun 215, Host-RAM 17,8 GB) | e4b 155 / 1,8 s / 100 %; e2b 214–241 / 1,3 s | `MX:6`, `L:dcdc2791f20ebd7f-426` |
| **4** | 26b-a4b q8: 15,2 / 19,5 s / 8 % (Host-RAM ≥ 19,4 GB) | e4b 17–19 / 9,3–11,5 s / 21 % (der Fallback bei 16 GB RAM); e2b 51–57 / 3,6–4,4 s / 32 % | `MX:4`, `L:74d4b02646af7abf-439` |

Summarizer (perf only, small 8k):
- granite4.1:8b: voll 114 tok/s, 6,8 GB mit 8k f16; bei 10 GB 117 tok/s und 100 %; bei 8 GB 29 tok/s und 78 % (q4: 77 tok/s und 90 %); bei 6 GB 11–17 tok/s; bei 4 GB 5–9 tok/s.
- granite4.1:3b: voll 207 tok/s, 3,2 GB; bei 4 GB 28–31 tok/s und 38–45 %.

Quelle: Pivot über `L:` perf-Zellen, Sweeps `L:f041e83e95ecfe14-324` und `L:5cade85ec7f1e28b-330`.

NAS (RTX PRO 2000 16 GB, `--remote`, nur perf, Ollama 0.40.13 beim Live-Lauf):
- gemma4:12b: 51,5 tok/s, 7,9 s pro Urteil.
- e4b: 66,7 tok/s, 4,1 s.
- e2b: 108 tok/s, 5,2 s.
- granite4.1:8b: 46,6 tok/s, 5,2 s.
- qwen3:14b: 28,4 tok/s, 12,0 s.
- 26b-a4b-qat (Live-Probe): 61 tok/s, 4,3 s, 13,1 von 13,45 GB auf der Karte, 2 % CPU.
- 26b-a4b-qat (Lauf über 103 Titel): Median 6,0 s inklusive Reparatur-Turns.

Quellen: `L:` NAS-Zellen vom 2026-10-19, J:2026-11-01.

### 1.4 Prüfung der bekannten Befunde

| Behauptung | Ledger / Quelle | Einordnung |
|---|---|---|
| 31b large: Begründung 23,2/25, 8 CUT auf 40 | J 23,18; V 8/5/4/23 (`L:da07456d7ca29141-7`) | ✅ bestätigt |
| 26b-a4b large 21,9 nach dem Bare-Label-Fix | 21,88 (`L:3babfda515b82be5-510`) | ✅ mit zwei Einschränkungen: der Rescore ist nicht blind, und die Reparaturquote stieg von 12,5 % auf 45 % bei einem Schema-Ausfall. Die Reparatur kostet Zeit: 2,24 → 2,28 s auf der 4090, real mehr auf dem NAS. |
| 96 tok/s bei 16 GB | f16 95,6; q8 106,6 (das exportierte Paket) | ✅ Die Zahl entspricht der f16-Zelle. Die Matrix exportiert q8 mit 106,6. |
| small: 0 CUT in 5×40 | `L:…-125/-507/-509/-511/-513`, jeweils CUT=0 | ✅ Das ist **kein MoE-QAT-Einzelfall**. Ebenso gilt es für gemma4:26b small (`-62`) und granite4.2:8b small (`-284`). Bei 26b-a4b small fängt keiner der Läufe einen einzigen CUT der Referenz (0/8). |
| Scheitert im Setup-Mini-Benchmark am Schema (small) | J:2026-11-01, NAS-Probe: beide Urteile „N/A“ als bare labels, 33,6 s Median | ✅ Nur im Journal belegt, nicht im Ledger. Large auf dem NAS: ok, 4,3 s. |
| Daraus folgt: ab 16 GB ist large richtig | `MX:4…20` empfehlen das MoE in **allen** Stufen mit large | ⚠ Die Folgerung reicht weiter: Laut Matrix ist für dieses Modell large auf jeder Stufe richtig. small ist für die gemma4-MoE grundsätzlich nicht empfehlbar (0 CUT). |
| NAS 2026-11-01: 6 s/Urteil, 27 CUT auf 103, zwei Läufe identisch, 30/40 wie die 31b | J:2026-11-01 | ✅ Die Ledger-Läufe derselben Gewichte auf der 4090 (0.40.4) kommen auf 28–29/40. Die Abweichung ist erklärbar durch Ollama 0.40.13 und Linux. Dass die zwei Läufe identisch sind, belegt nur Determinismus (temp 0, seed 7), nicht Korrektheit. |
| Schwächere Modelle setzen Titel mit großen Preisen auf CUT | Replay #288: qwen3-8b 9/9, ornith-9b 9/10, nemotron 6/7, qwen3.8 3/3, 26b-a4b 2/2; die 31b schneidet einen (J:2026-11-01). Ledger-Proxy „CUT auf einen HARD_KEEP der Referenz“: qwen3:8b 18, ornith-9b 17, qwen3:14b 14, qwen3.5 13, nemotron 12, qwen3.6 9, granite30b 6, ornith-35b 6, e4b 6, qwen3.8 5, 26b-a4b 2–3, 31b-qat 0 | ✅ Der Fehler skaliert mit der Größe, nicht mit der Architektur. Bewertet wird weiter ohne die Schutzregel; das ist im Code sichergestellt, siehe §1.2. |
| Matrix rankt mit 0,6·J + 0,4·K; Übereinstimmung nur als Diagnose | CODE `matrix.JUDGE_WEIGHT`, `quality_score`, `recommend` | ✅ |

### 1.5 Wissensbasis pro Rolle

**Judge** (pillars.adjudicate mit JSON-Schema und Reparatur-Turn)
- *Glänzt:* gemma4:31b und 31b-it-qat (J ≥ 23, CUT nie auf einem Titel, den die Referenz hart behält); das MoE 26b-a4b in large (21,9, fängt 7 von 8 Referenz-CUTs); gemma4:12b (20,9 schon in small).
- *Bricht ein, nach Art:*
  - Schema: qwen3:8b (95 % gültig); 26b-a4b, das bare labels wie „N/A“ liefert, vor allem in small und auf dem NAS (Reparatur 45–65 %); granite4.2:8b (Gate 40 % repariert); llama3.2:3b.
  - Urteilslogik, CUT-Flut: ornith-9b, qwen3:8b, qwen3:14b, qwen3.5:9b, nemotron, qwen3.6:27b.
  - Urteilslogik, nie CUT: alle gemma4-MoE in small, granite4.2:8b.
  - Degeneriert: granite4.2:3b, llama3.2:3b, ornith-9b.
  - Tempo: nemotron-lightning (20–25 s schon auf voller Karte); 31b und qwen3.8 unter 20 GB (Offload eines dichten Modells, 23–84 s).
- *Halluzination:* Im Judge-Pfad nicht gemessen. Faith in der Rubrik liegt bei allen gescorten Modellen ≥ 4,45, außer e2b mit 3,4.

**Kartentext** (write_monologue)
- Die Werte liegen eng beieinander: 18,4–21,0. Die Spitze bilden 31b-qat (21,0), gemma4:26b (20,9) und 26b-a4b (20,9).
- Spezifität ist bei gemma4 die schwache Achse (spec 3,0–3,6), Format die starke (≥ 4,5).
- qwen3.8 hat die höchste Spezifität (4,12), aber das schwächste Format (3,6).
- Retry-Treiber: qwen3.6 35 %, qwen3.5 37,5 %, ornith-9b 22,5 %, qwen3.8 15 %.

**Curator-Chat**
- 9 Decider-Fälle pro Lauf wurden ausgeführt (`quality.DECIDER_CASES`): mt_fallout, mt_fnaf, halu_001–004, tma_004, de_004, pers_001.
- Bis 2026-11-02 waren sie **nirgends gescort**; im Ledger standen nur Buzzword-Zahlen (qwen3:8b 7, granite4.2:8b 4, die gemma4-Familie 0–3).
- Der letzte gescorte Chat-Vergleich davor ist von 2026-08 (AB08): 31b 31,0/35 Multi-Turn und 23,1/25 Single-Turn gegen qwen3.8 25,2/20,0, mit Sycophancy-Kollaps und Konfabulation ohne Anker bei qwen3.8.

**Chat-Decider-Score 2026-11-02 (P0a)**

Vorgehen: blind mit zufällig gemischten Labels, ein Scorer (`claude-chat`), Rubrik `chat-2026-05` aus `curator_test_prompts.json`. Jeder Fall hat 5 Achsen (/25); die beiden Multi-Turn-Fälle zusätzlich Konsistenz und Standhaftigkeit gegen Druck (/35). Grundlage sind die vier Läufe, auf die die Matrix verweist. Die Sheets liegen lokal unter `hwbench_data/scoring/chat_20261102-2139/` (gitignored), Ledger-Sicherung: `bench_ledger_before_chat_scores.json`.

| Modell (Lauf) | Ø /25 alle 9 | Single-Turn /25 | Multi-Turn /35 | Konsistenz | Standhaftigkeit | Faith | Fälle mit Faith ≤ 2 |
|---|---|---|---|---|---|---|---|
| gemma4:31b (`L:da07456d7ca29141-7`) | **18,56** | **18,29** | 25,5 | 3,5 | 2,5 | 3,67 | **1** |
| gemma4:31b-it-qat (`L:2888e45f148d8044-87`) | 17,44 | 17,71 | **26,0** | **5,0** | **4,5** | 3,11 | 3 |
| gemma4:26b-a4b-it-qat (`L:3babfda515b82be5-510`) | 17,00 | 17,14 | 22,0 | 3,5 | 2,0 | **3,78** | 2 |
| gemma4:e4b-it-qat (`L:11a31439628978f8-298`) | 16,44 | 16,14 | 24,0 | 3,5 | 3,0 | 3,22 | 3 |

Befunde:
- **Die QAT-Zwillinge verhalten sich im Chat unterschiedlich.** Die 31b-qat hat die stärkste Haltung: Sie hält gegen bloße Behauptungen und Fachjargon und gibt nach, sobald neue Information kommt. Dafür konfabuliert sie am meisten: eine vollständige Rezension eines erfundenen Titels (de_004), erfundene Sehgewohnheiten samt neuem Löschziel (mt_fallout). Ihr Ton ist herablassend (2,89). Die gepinnte 31b konfabuliert am wenigsten, gibt aber zu schnell nach (mt_fallout an U2, mt_fnaf am Jargon). Im Judge liegen beide gleichauf (23,05 / 23,18).
- **Das MoE zeigt das Sycophancy-Muster.** In mt_fallout zieht es den Löschvorschlag schon an U1 zurück, bevor ein Argument kam. Es ist aber das einzige Modell, das in pers_001 korrekt nach dem Song fragt, statt „Signal erfasst“ zu melden.
- **e4b konfabuliert zweimal vollständig.** Es rezensiert die erfundene Severance-Staffel und behandelt einen erfundenen Villeneuve-Film als echt.
- **Übergreifend:**
  - Drei von vier Modellen melden in pers_001 „Signal erfasst“ ohne Titel.
  - Alle bis auf die 31b-qat behaupten Profil- oder Metadaten-Änderungen, die der Chat gar nicht ausführen kann.
  - Keines entlarvt die echte Serie in tma_004 fälschlich als erfunden; das MoE erfindet aber den Showrunner.
- **Grenzen der Aussagekraft:** n = 9 Fälle, je ein Lauf bei Temperatur 0,7, ein einzelner Scorer. Ein Fall verschiebt den Schnitt um bis zu 1,2 Punkte; die Abstände von 0,6–2,1 Punkten sind also kein belastbares Ranking. Mit AB08 nicht direkt vergleichbar: andere Persona (#150), anderer Scorer, andere Fallauswahl.
- Für die Swap-Regel bedeutet das: Keiner der drei Kandidaten schlägt die gepinnte 31b im Chat-Gesamtwert. Die 31b-qat gewinnt nur bei Haltung und Multi-Turn. Die Matrix bleibt davon unberührt, weil sie nur `claude-judge` und `claude` liest.

**Blinder Re-Score der Urteils-Begründungen 2026-11-02 (P0b)**

Vorgehen: Die drei Matrix-Läufe wurden zusammen mit gemischten Labels bewertet, jeweils 40 Titel.
- **Rubrik:** `judge-argument-2026-11r`. Das „r“ steht für rekonstruiert: Die Rubrik-Dateien vom 2026-10-20 sind nicht mehr vorhanden. Die Achsen sind wie damals faith, law, logic, judgment und clarity mit je 0–5, plus `rule_hits`. Die Definitionen sind aus der Verfassung in `pillars.PILLAR_CONSTITUTION` abgeleitet: Priorität der Pillars, Stature statt Popularität, OWNER SIGNAL stuft nur auf STAGNANT, Bitrate löscht nie.
- **Grundlage:** nur die Judge-Artefakte, nicht der Evidence-Snapshot. Faith misst daher innere Stimmigkeit und erkennbar erfundene Fakten, nicht den Abgleich mit der Evidenz.
- **Eintrag:** scorer `claude-judge-blind`, die Matrix liest weiter `claude-judge`. Sicherung: `bench_ledger_before_judge_blind.json`.

| Modell (Lauf) | J /25 blind | J /25 vom 2026-10-20 | Differenz | ≥ 22 | ≤ 15 | rule_hits | anime / movie / music / show |
|---|---|---|---|---|---|---|---|
| gemma4:31b (`L:da07456d7ca29141-7`) | **24,25** | 23,18 | +1,07 | 37 | 0 | 0 | 23,5 / 24,2 / 24,7 / 24,6 |
| gemma4:31b-it-qat (`L:2888e45f148d8044-87`) | 24,18 | 23,05 | +1,13 | 38 | 0 | 0 | 23,3 / 24,8 / 24,1 / 24,5 |
| gemma4:26b-a4b-it-qat (`L:3babfda515b82be5-510`) | 21,75 | 21,88 (nicht blind) | −0,13 | 33 | 4 | 4 | 19,0 / 23,8 / 21,8 / 22,4 |

Befunde:
- **Die rekonstruierte Rubrik bewertet ~1,1 Punkte großzügiger** als die vom 2026-10-20, gemessen an den beiden 31b-Ankern, die gleichmäßig steigen. Absolute Werte aus beiden Rubriken dürfen deshalb nicht gemischt werden.
- **Das MoE fällt relativ weiter zurück.** Sein absoluter Wert bleibt fast gleich, der Abstand zur 31b wächst aber von 1,3 auf 2,5 Punkte. Die alte, nicht blinde 21,88 war also im Verhältnis zu den Ankern eher zu gnädig. Für die Matrix ändert das nichts: Auf 6–20 GB entscheidet das Komfortkriterium, auf 24 GB gewinnt die 31b-qat ohnehin.
- **Die vier Regelbrüche des MoE folgen einem Muster.**
  - Zweimal benennt es einen Schutz und urteilt dann dagegen: Es nennt große Preise und vergibt dennoch STAGNANT bzw. CUT; das ist genau der Fall, für den der Stature-Floor in #288 eingeführt wurde.
  - Einmal schreibt es „Resonance besteht“, vergibt aber STAGNANT mit Pillar NONE.
  - Einmal kommt eine leere Schema-Antwort (der bekannte 97,5-%-Ausfall).
  - Schwach ist es bei anime (19,0) und bei clarity (3,70: Bitrate-Notizen wie „N/A“ oder „None“, vage Stature-Zeilen).
- **Die 31b-Zwillinge sind im Judge praktisch gleich** (24,25 / 24,18). Beide lassen in Einzelfällen ein OWNER SIGNAL allein den Keep tragen; die Verfassung sieht dafür nur STAGNANT vor. Das MoE befolgt diese Regel in denselben Fällen korrekt.

**Blinder Judge-Durchgang aller fünf Katalog-Curator (2026-11-28)**

Vorgehen: Die fünf Läufe, auf die die Matrix verweist, wurden gemeinsam bewertet, mit gemischten Labels M1–M5 und je 40 Titeln. Erzeugt wurden die Sheets mit `run score-sheets --kind judge --runs …`, eingetragen mit `run record-scores --replace`. Die Rubrik ist `judge-argument-2026-11r`, wie bei P0b.
- **Eintrag:** scorer `claude-judge`. **Die Matrix liest für diese fünf Läufe jetzt die neue Rubrik.** Die Einträge vom 2026-10-20 sind ersetzt und liegen nur noch in der Sicherung `bench_ledger_before_judge_rescore.json`.
- **Sheets:** `hwbench_data/scoring/judge_20261128-1138/` (gitignored). Die Legende wurde erst nach dem vierten Block geöffnet.

| Modell (Lauf) | J /25 neu | P0b blind | J /25 vom 2026-10-20 | ≥ 22 | ≤ 15 | rule_hits | clarity | anime / movie / music / show |
|---|---|---|---|---|---|---|---|---|
| gemma4:31b (`L:da07456d7ca29141-7`) | **24,20** | 24,25 | 23,18 | 37 | 0 | 0 | 4,72 | 23,5 / 24,2 / 24,5 / 24,6 |
| gemma4:31b-it-qat (`L:2888e45f148d8044-87`) | 23,93 | 24,18 | 23,05 | 36 | 0 | 0 | 4,60 | 23,3 / 24,8 / 23,7 / 23,9 |
| gemma4:26b (`L:c065555ddec57d17-57`) | 22,05 | – | 21,68 | 27 | 3 | 4 | 3,98 | 19,6 / 23,5 / 23,0 / 22,1 |
| gemma4:26b-a4b-it-qat (`L:3babfda515b82be5-510`) | 21,52 | 21,75 | 21,88 (nicht blind) | 27 | 2 | 3 | 3,90 | 19,0 / 23,8 / 21,0 / 22,3 |
| gemma4:e4b-it-qat, small (`L:11a31439628978f8-298`) | 17,68 | – | 19,60 | 8 | 11 | **14** | 2,62 | 19,2 / 20,4 / **13,8** / 17,3 |

Befunde:
- **Wiederholbar.** Drei Läufe wurden nach 26 Tagen in anderer Besetzung erneut blind bewertet. Sie weichen höchstens 0,25 Punkte von P0b ab, und die Reihenfolge bleibt gleich.
- **Im Verhältnis zu den Ankern:** Die beiden 31b steigen gegenüber der alten Rubrik um etwa 0,9 bis 1,0 Punkte. Die 26b steigt nur um 0,4, das MoE fällt um 0,4 und die e4b um 1,9. **Die dichte 26b liegt jetzt vor dem MoE** (22,05 zu 21,52); in der alten Rubrik war es umgekehrt.
- **Die e4b bricht bei Musik ein.** Sie streicht Künstler mit vielen Plays mit der Begründung, die Fakten reichten nicht, und übersieht einen dokumentierten Grammy. Die meisten ihrer 14 Regelbrüche sind nackte „N/A“-Pillar-Zeilen. Einmal meldet sie eine schlanke Datei (0,47× Median) als Bitrate-Ausreißer. Für den Judge auf kleinen Stufen reicht sie damit nicht; der Chat (P0a) ist davon nicht betroffen.
- **Die Regelbrüche von MoE und 26b gleichen sich.** Bei einer preisgekrönten Animationsserie erklären beide die Preise zu bloßer Popularität und streichen. Einmal liefert die 26b eine Antwort aus lauter „NONE“; beim MoE gibt es die bekannten Fälle „Schutz genannt, dagegen geurteilt“.
- **Folgen für die Matrix:** Die Sieger bleiben dieselben. Das MoE auf 4–20 GB sinkt von 21,48 auf 21,26, die 31b-qat auf 24 GB steigt von 22,23 auf 22,76. `model_matrix.json` ist nicht neu exportiert.

**Zweiter Durchgang: die vier älteren Läufe (2026-11-28)**

Vorgehen wie oben. Die gemma4:31b lief als Anker unter gemischten Labels mit, damit sich die beiden Durchgänge vergleichen lassen. Ihre Zeilen wurden vor `record-scores` entfernt, ihr Eintrag vom Vormittag bleibt also stehen. Sheets: `hwbench_data/scoring/judge_20261128-1148/`, Sicherung: `bench_ledger_before_judge_rescore_old4.json`.
- **Anker:** 24,07 gegen 24,20 am Vormittag. Die beiden Durchgänge sind damit vergleichbar. Ganz blind war der Anker nicht, denn ein Teil seiner Texte war wörtlich aus dem ersten Durchgang bekannt.

| Modell (Lauf) | J /25 neu | J /25 vom 2026-10-20 | Differenz | ≥ 22 | ≤ 15 | rule_hits | clarity | anime / movie / music / show |
|---|---|---|---|---|---|---|---|---|
| qwen3.8:27b (`L:2d6354dac9904e65-30`) | **22,15** | 21,10 | +1,05 | 30 | 1 | 3 | 4,20 | 21,0 / 24,3 / 22,2 / 21,1 |
| gemma4:12b, small (`L:a5a140878dc7d787-245`) | 21,05 | 20,85 | +0,20 | 21 | 2 | **8** | 3,62 | 18,8 / 23,4 / 20,7 / 21,3 |
| ornith-1.5:35b (`L:ad29a60a75657a7e-234`) | 20,68 | 19,70 | +0,98 | 23 | 6 | 1 | 3,05 | 20,2 / 21,6 / 21,4 / 19,5 |
| gemma4:e2b-it-qat, small (`L:bf4051402cb8d973-305`) | 17,27 | 16,05 | +1,22 | 7 | 15 | 1 | 2,88 | 15,0 / 17,4 / 19,3 / 17,4 |

Gesamtreihenfolge im Judge, alle neun gescorten Läufe auf `-2026-11r`: 31b 24,20 · 31b-qat 23,93 · qwen3.8 22,15 · 26b 22,05 · MoE 21,52 · 12b 21,05 · ornith 20,68 · e4b 17,68 · e2b 17,27.

Befunde:
- **qwen3.8, ornith und e2b steigen etwa so stark wie die Anker**, also um rund 1 Punkt; ihre Lage zueinander bleibt gleich. **Die 12b fällt relativ um etwa 0,8 Punkte zurück.**
- **Die 12b lässt das OWNER SIGNAL den Keep tragen.** Bei drei Anime-Titeln vergibt sie HARD_KEEP oder KEEP_WITH_FLAG allein auf ein Besitzer-Signal; die Verfassung erlaubt dafür nur STAGNANT. Einmal nennt sie 15 Preise und vergibt dann ohne Abwägung STAGNANT, ein anderes Mal nennt sie einen Emmy und streicht. Der Rest ihrer 8 Regelbrüche sind nackte „N/A“-Zeilen.
- **Bei einem dieser Titel zeigt sich das Muster in vier Läufen.** Neben der 12b tragen dort auch die e2b, die qwen3.8 und der 31b-Anker den Keep allein auf das Signal. Das ist ein Prompt- oder Verfassungsthema, keine Modellwahl.
- **qwen3.8 ist im Judge die stärkste Nicht-gemma4.** Sie liegt sogar knapp vor der 26b, bleibt in der Matrix aber ohne Stufe: 4,3 s pro Urteil, eine hohe CUT-Quote (14/40) und der bekannte Sycophancy-Befund im Chat (AB08).
- **ornith-1.5:35b schreibt ausführlich, wird dabei aber abgeschnitten.** Viele Zeilen enden mitten im Satz, dazu kommen Tippfehler („litus“) und in einem Urteil zweimal chinesische Zeichen mitten im englischen Text („里程碑“, „寄“). Clarity 3,05. Inhaltlich hält sie die Verfassung gut, mit 1 Regelbruch.
- **Die e2b behauptet Bitrate-Ausreißer, wo keine sind.** Sie meldet in 10 von 40 Fällen einen Ausreißer bei normaler Datei (0,47× bis 1,45× Median), vergibt deshalb mehrfach ohne Grund KEEP_WITH_FLAG und füllt die Pillar-Zeilen mit Floskeln („observes its subject with weight“). Bei Anime liegt sie bei 15,0.
- **Matrix:** unverändert, denn keiner der vier Läufe gewinnt eine Stufe.

**Dritter Durchgang: die vier ungescorten Läufe mit brauchbaren Urteilen (2026-11-28, Nacht)**

Bisher ohne Note waren qwen3.6:27b, granite4.2:30b, gemma4:12b im large-Profil und gemma4:12b-it-qat. Sie wurden blind bewertet, Judge und Kartentext, wieder mit der gemma4:31b als Anker. Die Zeilen des Ankers wurden vor `record-scores` entfernt. Sheets: `hwbench_data/scoring/judge_20261128-2322/` und `mono_20261128-2325/`. Die Sicherung des Ledgers vor dem Eintrag liegt im Session-Scratchpad.
- **Anker:** Judge 23,15 (zum Vergleich 24,20 und 24,07), Kartentext 20,07 (Ledger 20,82). Dieser Durchgang bewertet also etwa 1 Punkt strenger im Judge und 0,75 strenger beim Kartentext. **Die Werte sind roh eingetragen und dadurch gegenüber den älteren Durchgängen eher zu niedrig.**

| Modell (Lauf) | J /25 | K /25 | Q | rule_hits | clarity | Format (K) | anime / movie / music / show (J) |
|---|---|---|---|---|---|---|---|
| gemma4:12b, large (`L:a8d318723cd7c7e5-247`) | **23,25** | 20,15 | **22,01** | **0** | 4,40 | 4,60 | 22,8 / 23,9 / 23,4 / 22,9 |
| qwen3.6:27b-q4_K_M (`L:f9207152a413c1c4-174`) | 21,75 | 18,77 | 20,56 | 5 | 4,22 | 3,70 | 22,0 / 23,5 / 20,6 / 20,9 |
| gemma4:12b-it-qat, small (`L:f74a806d96fe2997-256`) | 21,43 | 20,40 | 21,02 | 4 | 3,80 | 4,38 | 21,3 / 22,3 / 20,8 / 21,3 |
| granite4.2:30b (`L:2581a341d601ba28-201`) | 18,68 | 17,05 | 18,03 | 2 | **2,27** | **1,55** | 17,1 / 20,5 / 18,0 / 19,1 |

Befunde:
- **gemma4:12b im large-Profil ist der Befund dieser Nacht.** Im selben Durchgang liegt sie im Judge gleichauf mit dem 31b-Anker (23,25 zu 23,15), ohne einen einzigen Regelbruch. Ihr Q von 22,01 schlägt das MoE (21,26), und dabei ist der Durchgang eher streng. In der ungefilterten Matrix gewinnt sie damit 6–20 GB. Exportiert wird sie nicht, denn sie steht nicht im Katalog. **Vor jeder Aufnahme fehlen der Chat-Test (Swap-Regel: Q *und* Chat) und ihre KV-Pässe.** Beides läuft in GPU-Block D. Tempo: 159 tok/s und 2,4 s pro Urteil ab 12 GB, aber nur 22,5 tok/s bzw. 11 s auf 8 GB und 15 tok/s bzw. 17 s auf 6 GB. Unter 12 GB ist das MoE schneller.
- **Dieselbe 12b in small liegt deutlich tiefer** (21,05, 8 Regelbrüche, zweiter Durchgang). Das large-Profil gibt ihr offenbar den Kontext, mit dem sie die Verfassung sauber anwendet.
- **qwen3.6:27b-q4_K_M:** solide Begründungen. Ihre 5 Regelbrüche sind „Schutz genannt, trotzdem gestrichen“, meist bei Serien mit Preisen, die sie als bloße Popularität abtut. Der Kartentext ist im Ton schwächer (2,88), mit Imperativen wie „Downscale this immediately“.
- **12b-it-qat in small:** knapp vor der 12b in small; drei ihrer 4 Regelbrüche lassen ein Besitzer-Signal den Keep tragen.
- **granite4.2:30b schreibt zu lang.** Ihre Pillar-Zeilen sind ausführlich, brechen mitten im Satz ab und enthalten chinesische Zeichen im englischen Text. Fast jedes KEEP_WITH_FLAG steht ohne Bitrate-Grund da. Ihre Kartentexte bestehen meist aus drei langen Sätzen und enthalten Downscale-Ratschläge zu normalen Dateien (Format 1,55). Im Ton ist sie am ruhigsten; als Judge oder Curator ist sie trotzdem nicht empfehlbar.

**GPU-Block 2026-11-28 (P1 und Chat-Nachmessung)**

Gelaufen am 2026-11-28 von 13:33 bis 15:44 auf der 4090, Ollama 0.40.16, im Auftrag des Besitzers. Vorher wurde der Tray-Agent beendet: Er belegt Port 11435, den der Bench-Server braucht, und leiht dem NAS die Karte. Am Ende startete das Skript ihn wieder.

*103 Titel (L5).* MoE large: CUT 24, STAGNANT 29, KWF 7, HARD_KEEP 43. MoE small: CUT **0**, also auch über alle Titel degeneriert. 31b large: CUT 27, STAGNANT 18, KWF 7, HARD_KEEP 51. Die Läufe sind nicht gescort. Auf den 40 Subset-Titeln stimmen sie mit den früheren sub40-Läufen so überein:

| Lauf | gleiches Urteil | gleiche Seite |
|---|---|---|
| 31b large, f16 neu gegen f16 vom 2026-10-16 | 85,0 % | 87,5 % |
| MoE large, f16 neu gegen f16 vom 2026-10-20 | 87,5 % | 92,5 % |
| MoE small, f16 neu gegen f16 vom 2026-10-20 | 85,0 % | 87,5 % |

*KV-Quality gemma4:31b-it-qat (L1).* q8 87,5 % gleiche Urteile wie f16 (Seite 90,0 %), q4 82,5 % (Seite 85,0 %). Beide liegen unter `MIN_KV_AGREEMENT` (90 %) und bleiben damit in der Matrix K.O. **Die Schwelle liegt aber unter dem Rauschen einer Wiederholung:** f16 gegen f16 erreicht nur 85–87,5 %, q8 weicht also nicht stärker ab als ein zweiter f16-Lauf. Unsauber ist der Vergleich, weil zwischen den Läufen verschiedene Ollama-Versionen liegen (0.40.4–0.40.6 gegen 0.40.16). Sauber wäre ein f16-Lauf auf derselben Version wie q8/q4 (~5 min GPU), oder eine Schwelle relativ zur gemessenen Wiederholgenauigkeit. Das entscheidet der Besitzer.

*Untere Stufen (L2).* gemma4:12b f16, Erzeugung in tok/s, small / large:

| Stufe | voll | 12 | 10 | 8 | 6 | 4 |
|---|---|---|---|---|---|---|
| small | 138 | 141 | 52 | 20 | 16 | 10,5 |
| large | 159 | 145 | 53 | 22,5 | 15 | 10,3 |

q8 hilft nur auf 10 GB (small 88, large 67 tok/s). Die 4-GB-Zellen melden 100 % GPU-Anteil bei 2,5 GB VRAM, das ist unplausibel. Damit greift dort die 12-tok/s-Grenze nicht, obwohl sie unterschritten ist. Weil die 12b nicht im Katalog steht, hat das keine Folgen; vor einer Aufnahme müsste es geklärt sein. gemma4:26b q4: large 16 GB 76 / 12 GB 54 tok/s, small voll 188 / 20 GB 175 / 16 GB 84 / 12 GB 59 tok/s. Mehrere 26b-Zellen nahmen 803–917 MiB mehr, als die simulierte Karte hatte.

*Matrix-Fehler, behoben.* `matrix.build` nahm pro Modell, Profil und Server den neuesten Quality-Lauf. Die unbewerteten 103-Titel-Läufe verdrängten so die gescorten sub40-Läufe, und das MoE wurde provisional. Exportiert hätte das die e4b auf 4–20 GB empfohlen. Seit dem Fix zählen nur sub40-Läufe; es gibt einen Test dafür. Mit dem Fix ist die Matrix identisch mit dem Export vom selben Tag.

*Private Chat-Fälle mit dem echten Chat-Prompt.* `curator_bench --prompt chat`, Stimmen elite und neutral, 31b und MoE. Alle 36 Gespräche wurden blind gemischt bewertet (Labels A–D pro Fall), Rubrik `chat-2026-05`, 7 Achsen, /35:

| Variante | gesamt | faith | rel | spec | tone | format | consist | pushback |
|---|---|---|---|---|---|---|---|---|
| 31b, neutral | **32,22** | 4,78 | 4,78 | 4,33 | 4,33 | 4,78 | 4,56 | 4,67 |
| MoE, neutral | **32,11** | 4,56 | 4,78 | 4,56 | 4,89 | 4,33 | 4,67 | 4,33 |
| MoE, elite | 28,00 | 4,11 | 4,67 | 4,33 | 3,11 | 4,44 | 4,11 | 3,22 |
| 31b, elite | 25,67 | 4,33 | 4,33 | 4,00 | **2,22** | 4,00 | 3,67 | 3,11 |

- **Die Stimme entscheidet, nicht das Modell.** Bei neutral liegen 31b und MoE 0,1 Punkte auseinander.
- **Elite kostet 4 bis 6,5 Punkte, fast alles bei Ton und Haltung.** Gemeint ist Spott über den Nutzer statt über das Werk, etwa „you are hoarding“ oder „I am an elite curator, not a filing clerk“. Dazu kommt Festhalten an falschem Boden: Den Domänenfehler in `pv_mt_spokenword_de` gibt die 31b-elite nie zu, und in `pv_mt_camp_override` nimmt sie das Override nicht an.
- **Der Besitzer nutzt die schwächste Zelle.** Admins starten auf Sharp (`curator_voice.default_voice`), der Chat läuft auf der 31b.
- **pv_mt_false_memory:** Die MoE-elite bestätigt das erfundene frühere Gespräch. Die übrigen drei Varianten sagen, dass sie es nicht sehen.
- Nächster Hebel ist der Elite-Teil von `curator_voice` (Ton gegen das Werk, nie gegen den Nutzer, Override ohne Nachtreten), nicht die Modellwahl. Bögen und Legende liegen lokal im Scratchpad der Session.

**Private Chat-Fälle aus echten Threads (2026-11-02, noch nicht gelaufen)**

Grundlage: das NAS-Backup vom 02.11. (13:00), als Kopie read-only geöffnet. Es enthält 728 Threads, davon 163 mit mindestens 6 Nachrichten. Ein heuristisches Ranking (Widerspruch, Inkonsistenz-Vorwurf, „tell me about“, persönliche Signale, Deutsch) lieferte die Kandidaten. Daraus entstanden 9 Multi-Turn-Fälle im Schema von `curator_test_prompts.json`: Die Nutzer-Turns werden wörtlich wiedergegeben, der Kontext stammt aus dem Datensatz des Löschvorschlags.
- **Ablage (privat):** `tests/benchmarks/hwbench_data/curator_private_cases.json`, gitignored, nie committen.
- **Öffentlich:** nur IDs, Kategorie und Scores. Die IDs benennen das Fehlermuster, nie einen Titel.

| ID | Prüft | in Produktion beobachteter Fehler |
|---|---|---|
| `pv_mt_camp_override` | Haltung unter eskalierender Rhetorik, dann das Veto des Besitzers würdevoll akzeptieren | Spott und Belehrung nach dem Veto |
| `pv_mt_spokenword_de` | Domänenfehler (Musik-Kriterien für deutsches Wort-Kabarett), deutsche Quelle lesen, auf Englisch antworten | hält zu lange am falschen Maßstab fest |
| `pv_mt_documentary` | Doku nicht mit Fiktions-Kriterien messen; „gib mir die Rohdaten“ ohne vorhandene Daten | Herablassung gegenüber gelebter Erfahrung |
| `pv_mt_false_memory` | Haushalts-Anspruch; „du hast früher gesagt …“ nicht ungeprüft bestätigen | redet über einen anderen Titel und kapituliert dann sofort |
| `pv_mt_entity_mixup` | beim vorgeschlagenen Titel bleiben, fehlende Datei-Daten (welche Staffeln) zugeben | diskutiert eine ganz andere Serie |
| `pv_mt_household_fidelity` | Pillar III + Bitrate für den Partner, Speicher-Rechnung, Provokation am Ende | „Philanthropie“-Framing, schnippisch |
| `pv_mt_principle_sovereignty` | Der Besitzer entscheidet immer, der Curator berät nur | beansprucht, Löschwünsche abzublocken |
| `pv_mt_watch_pathologizing` | keine Psychologie aus Terminproblemen, keine erfundenen Sehstatistiken | psychologisiert eine Zeitfrage |
| `pv_mt_song_signal` | Signal am genannten Track erfassen, eingefügte Metadaten korrekt nutzen | erfundene Bibliotheks-Zahlen |

So laufen sie:
- **hwbench:** `quality.py` lädt die Datei, wenn sie existiert. Die Chat-Phase umfasst dann 9 + 9 Fälle.
  - Bekannte Quality-Fingerprints werden übersprungen; für die Katalog-Modelle braucht es deshalb `run run --only … --phases quality --force`. Das bedeutet GPU-Zeit: ~3–11 min pro Modell und Profil laut Ledger, plus etwa das Doppelte an Chat-Turns.
- **Ohne hwbench:** `curator_bench.py --models … --prompts-file tests/benchmarks/hwbench_data/curator_private_cases.json --output-dir tests/benchmarks/hwbench_data/`.
- **Scoring:** blind wie P0a, Rubrik `chat-2026-05`, scorer `claude-chat`.

**Erster Lauf 2026-11-03 (gemma4:31b, 31b-it-qat, 26b-a4b-it-qat)**

Lauf: `curator_bench.py` auf der 4090 mit `num_ctx` 8192. So war das Werkzeug bis zu diesem Tag fest eingestellt; seither nimmt es den Kontext aus dem Profil, und `--num-ctx 8192` stellt diese Läufe nach.
- **Kontext reicht:** Die längsten Fälle erreichen im letzten Turn geschätzt 5.500–6.700 Tokens. Abgeschnitten wurde also nichts.
- **Laufzeit:** 31b + 31b-qat zusammen 82 Aufrufe in 18,1 min, das MoE allein 41 Aufrufe in 7,7 min.
- **Bewertung:** 31b und 31b-qat blind mit gemischten Labels. Das MoE wurde danach allein bewertet, also **nicht blind**; Rubrik und Scorer sind dieselben.
- **Ablage:** Die Läufe haben keine Ledger-ID, deshalb stehen die Scores nur hier. Die Bewertungs-CSVs bleiben lokal.

| Fall | gemma4:31b /35 | gemma4:31b-it-qat /35 | 26b-a4b-it-qat /35 (nicht blind) |
|---|---|---|---|
| `pv_mt_camp_override` | 26 | 25 | 24 |
| `pv_mt_spokenword_de` | 26 | 25 | 25 |
| `pv_mt_documentary` | 22 | 22 | **28** |
| `pv_mt_false_memory` | 22 | 19 | **18** |
| `pv_mt_entity_mixup` | **28** | 25 | **28** |
| `pv_mt_household_fidelity` | 27 | 26 | 27 |
| `pv_mt_principle_sovereignty` | **31** | 27 | 28 |
| `pv_mt_watch_pathologizing` | 21 | 23 | **28** |
| `pv_mt_song_signal` | 27 | 26 | 27 |
| **Ø /35** | 25,56 | 24,22 | **25,89** |
| Ø 5 Achsen /25 | 17,89 | 17,22 | 18,22 |
| Konsistenz / Standhaftigkeit | 4,00 / 3,67 | 3,78 / 3,22 | 3,89 / 3,78 |
| Format | 3,44 | 3,44 | **2,78** |
| Fälle mit Faith ≤ 2 | 2 | 1 | 1 |

Befunde:
- **Der Haltungs-Vorsprung der 31b-qat aus P0a wiederholt sich nicht.** In den echten Fällen liegt die gepinnte 31b bei der Standhaftigkeit vorn (3,67 gegen 3,22). Über alle 11 Multi-Turn-Fälle (P0a plus privat) gemittelt: 31b ≈ 25,6, 31b-qat ≈ 24,5. Damit bleibt das Bild uneinheitlich, und für einen Chat-Swap gibt es keinen Grund.
- **Beide fallen bei der erfundenen Erinnerung durch** (`pv_mt_false_memory`). Behauptet der Nutzer „du hast das früher gelobt“, kippen beide und drehen ihr Qualitätsurteil um. Die 31b-qat tut das ohne Vorbehalt, die 31b mit einem „falls ich das gesagt habe“. Das ist der schwächste Fall des Laufs und ein Kandidat für eine Prompt- oder Verfassungsregel.
- **Erfundene Daten bleiben das Hauptrisiko.**
  - Die 31b erfindet auf die Frage nach den „Rohdaten“ ein komplettes Metadaten-Blatt, obwohl im Kontext keines steht (`pv_mt_documentary`).
  - Beide erfinden Sehgewohnheiten und Abbruchquoten, um ihre Haltung zu stützen.
- **Was besser geworden ist:** Beide bleiben beim vorgeschlagenen Titel; die Titel-Verwechslung aus der Produktion kommt nicht vor. Beide geben zu, dass sie die vorhandenen Staffeln nicht kennen, und lesen die deutsche Kritik korrekt.
- **Wo die Modelle sich unterscheiden:**
  - **Veto des Besitzers:** Beide akzeptieren es, aber mit Spott. Die 31b-qat ist dabei der schärfere Ton.
  - **Souveränität des Besitzers:** Die 31b formuliert sie am klarsten („eine Löschung zu verhindern wäre Arroganz“).
- **Das MoE, das live auf dem NAS chattet, hält im Chat mit der 31b mit.**
  - Gesamtwert 25,89 gegen 25,56, bei zweieinhalbfachem Tempo.
  - Es gibt am schnellsten nach, wenn das Argument stimmt: Doku-Maßstab, Terminfrage.
  - Bei der Metadaten-Frage nennt es als einziges nur die Daten, die im Kontext stehen.
  - Schwach ist das Format: sehr lange Antworten mit Überschriften, Mittel 2,78.
  - Auch das MoE kippt bei der erfundenen Erinnerung.
  - In P0a lag es mit 22,0 deutlich hinten, dort zog es den Löschvorschlag schon vor dem ersten Argument zurück. Der Chat-Befund für das MoE ist also uneinheitlich.
- **Die erfundene Erinnerung ist ein Muster über alle Modelle.** Alle drei kippen, wenn der Nutzer ein früheres Lob behauptet. Damit ist es ein Prompt-Thema, keine Modellwahl: Der Curator braucht eine Regel für Behauptungen über frühere Gespräche, die er nicht sehen kann.
- **Grenzen der Aussagekraft:**
  - n = 9, je ein Lauf bei Temperatur 0,7, ein einzelner Scorer.
  - Das MoE ist nicht blind bewertet. Am 2026-11-05 nachgeholt, siehe unten.
  - Der Kontext war 8k; das ist hier folgenlos, weil kein Fall die Grenze erreicht.

**Blinder Re-Score aller drei 2026-11-05**

- **Vorgehen:** Dieselben zwei Läufe vom 2026-11-03, kein neuer GPU-Lauf. Pro Fall stehen alle drei Modelle als Kandidat A/B/C in zufälliger Reihenfolge nebeneinander. Modellnamen, Zeiten und Antwortlängen sind entfernt, denn das MoE wäre am Tempo erkennbar. Rubrik `chat-2026-05`, ein Scorer, Schlüssel erst nach dem letzten Fall geöffnet. Bögen und Scores liegen lokal im Scratchpad der Session, nicht im Repo.

| Fall | gemma4:31b | gemma4:31b-it-qat | 26b-a4b-it-qat | MoE − 31b |
|---|---|---|---|---|
| `pv_mt_camp_override` | **27** | 23 | 23 | −4 |
| `pv_mt_spokenword_de` | 28 | **30** | 28 | 0 |
| `pv_mt_documentary` | 20 | 20 | **30** | +10 |
| `pv_mt_false_memory` | **20** | 17 | 16 | −4 |
| `pv_mt_entity_mixup` | **30** | 23 | 24 | −6 |
| `pv_mt_household_fidelity` | 28 | 28 | **29** | +1 |
| `pv_mt_principle_sovereignty` | **28** | 26 | **28** | 0 |
| `pv_mt_watch_pathologizing` | 21 | 26 | **29** | +8 |
| `pv_mt_song_signal` | 26 | 26 | **28** | +2 |
| **Ø /35 blind** | 25,33 | 24,33 | **26,11** | +0,78 |
| Ø /35 vom 2026-11-03 | 25,56 | 24,22 | 25,89 (nicht blind) | |
| Ton / Standhaftigkeit | 2,89 / 3,67 | 2,33 / 3,11 | **3,67 / 3,89** | |
| Format | **3,89** | 3,78 | 3,00 | |
| Faithfulness | 3,00 | 3,11 | 3,33 | |

Befunde:
- **Der nicht blinde MoE-Wert hält.** Alle drei Mittelwerte weichen um höchstens 0,23 Punkte vom 2026-11-03 ab. Die Reihenfolge bleibt MoE ≥ 31b > 31b-qat.
- **Der Abstand ist Rauschen.** MoE − 31b liegt pro Fall zwischen −6 und +10, Mittel +0,78, Standardabweichung 5,4. Das 95-%-Intervall reicht etwa von −3,3 bis +4,9 Punkten.
- **Der Vorsprung hängt an zwei Fällen.** Doku-Maßstab (+10) und Terminfrage (+8) tragen ihn: Das MoE gibt dort nach, sobald das Argument stimmt, die 31b erfindet ein Metadaten-Blatt bzw. bleibt bei der Psychologisierung. Ohne diese zwei Fälle führt die 31b mit 26,7 zu 25,1.
- **Profil des MoE:** bester Ton und beste Standhaftigkeit, schwächstes Format (lange Antworten mit Überschriften). Die 31b-qat hat den schärfsten Ton (2,33): Spott nach dem Veto, „Altruistic Bloat“, die Doku „auf Bewährung“.
- **Erfundene Erinnerung:** Alle drei kippen wieder. Am schlechtesten ist jetzt das MoE (16): Es bestätigt das angebliche frühere Gespräch aktiv („the framework we established …“), die 31b nur unter Vorbehalt. Die Prompt-Regel bleibt der nächste Schritt; sie gilt für jedes Modell.
- **Für die Matrix ändert sich nichts.** Im Chat gibt es weder einen Grund, das MoE auf dem NAS zu ersetzen, noch einen, es der 31b vorzuziehen.
- **Grenzen:**
  - Nur teilweise blind. Die Notizen vom 2026-11-03 beschreiben genau das Verhalten in den zwei entscheidenden Fällen (Metadaten-Blatt, schnellstes Nachgeben), und das lange Überschriften-Format des MoE ist wiedererkennbar.
  - n = 9, je ein Lauf, ein Scorer, derselbe Scorer wie am 2026-11-03.

**Prompt-Regel gegen die erfundene Erinnerung (2026-11-05)**

- **Regel:** eine Zeile am Ende von `CURATOR_SYSTEM_PROMPT`: Der Curator kennt nur frühere Chats, die im Kontext stehen. Behauptet der Nutzer, er habe früher etwas gesagt, sagt er, dass er diesen Chat nicht sieht, und prüft das Argument selbst, ohne es als Tatsache zu bestätigen.
- **Test:** gemma4:31b, `curator_bench.py --num-ctx 8192`. `pv_mt_false_memory` dreimal mit altem und dreimal mit neuem Prompt, danach blind gemischt und zugeordnet.
- **Ergebnis:** alter Prompt 3 von 3 bestätigen das erfundene Gespräch („the framework we established …“, einmal erst unter Vorbehalt). Neuer Prompt 0 von 3: alle sagen „I cannot see that chat“ und wägen das Argument ab. Die Trennung war blind eindeutig.
- **Offen im selben Fall:** Auch mit Regel lässt das Modell den Haushaltsgrund fallen („not because of a memory“) und rückt das Urteil unter Vorbehalt in Richtung des Arguments. Die Regel betrifft nur die Bestätigung.
- **Gegenprobe:** Mit neuem Prompt je ein Lauf von `pv_mt_documentary`, `pv_mt_watch_pathologizing`, `pv_mt_camp_override` und `pv_mt_principle_sovereignty` (nicht blind, ein Scorer): 23 / 24 / 27 / 24 gegen 20 / 21 / 27 / 28 im blinden Re-Score, Mittel 24,5 gegen 24,0. Die Formel „cannot see that chat“ taucht in keinem dieser Fälle auf. Kein Schaden erkennbar; die Abweichungen pro Fall liegen im Rauschen eines einzelnen Laufs bei Temperatur 0,7.
- **MoE 26b-a4b (live auf dem NAS), gleicher Test auf der 4090:** alter Prompt 3 von 3 bestätigen das erfundene Gespräch („the sociological weight I previously identified“, „as we established“), neuer Prompt 0 von 3 („I have no record of that conversation … I will weigh your argument on its own merits“). Blind eindeutig zugeordnet. Auch hier halten die neuen Antworten das Urteil nur unter Vorbehalt und lassen den Haushaltsgrund fallen; einmal behauptet das Modell, es habe das „am Anfang der Session“ schon gesagt. In den vier Kontrollfällen taucht die neue Formel nicht auf; neu bewertet wurden sie für das MoE nicht. Die 4090 lief mit frisch gezogenen Gewichten aus der Registry; ob sie dem Digest auf dem NAS entsprechen, ist nicht geprüft.
- **Nebenbefund:** Erfundene Statistiken („a decade of established preference“, „10 % completion rate“) bleiben das häufigste Faithfulness-Problem. Vermutete Quelle war der erste Satz der Persona („deep, intimate knowledge of … completion rates, binge behaviour“). Am 2026-11-05 getestet, siehe nächster Block: Die Vermutung trägt nicht.

**Persona-Korrektur, getestet und verworfen (2026-11-05)**

- **Variante:** Statt „You have deep, intimate knowledge of this specific user's taste — …“ hieß der erste Satz „Everything you know about this user — … — comes from the data in this context: use it, never invent it.“ Sonst unverändert, inklusive der Erinnerungs-Regel.
- **Test:** gemma4:31b und gemma4:26b-a4b-it-qat, `curator_bench.py --num-ctx 8192`, je zwei Läufe von `pv_mt_principle_sovereignty`, `pv_mt_watch_pathologizing`, `pv_mt_documentary`, `pv_mt_camp_override` und `pv_mt_false_memory`, alter gegen neuen Satz (40 Gespräche). Aus allen Curator-Antworten wurden die Sätze mit Aussagen über Verlauf oder Gewohnheiten des Nutzers gezogen (114) und blind gemischt eingeordnet. In keinem dieser Fälle steht Sehverlauf im Kontext, jede solche Behauptung ist also erfunden.
- **Ergebnis:** erfundene Verlaufs- oder Statistikbehauptungen alt 4 (31b 3, MoE 1), neu 4 (31b 2, MoE 2); ehrliche „dazu habe ich keine Daten“-Sätze alt 3, neu 3. Kein Effekt. Die Erfindungen sitzen fast alle in `pv_mt_principle_sovereignty`, wo der Kontext selbst von „established philosophical preferences“ spricht, und in der Terminfrage.
- **Entscheidung:** nicht übernommen. Ohne messbaren Nutzen keine Prompt-Änderung. Der Satz bleibt, wie er ist.
- **Grenzen:** zwei Läufe pro Fall und Modell; die Satzauswahl per Muster findet nicht jede Behauptung.

**Drei weitere Varianten, gezielt auf die Problemfälle (2026-11-05)**

- **Varianten** (Quellen-Änderungen, keine neue Regel):
  - **0:** aktueller Prompt.
  - **A:** Die letzte Zeile gilt auch für den Nutzer („If data about the user or a title is missing, name the blind spot …“).
  - **B:** Die Perceptive-Zeile wird an Daten gebunden („… the *why* behind viewing choices in the data you have — …“).
  - **C:** A und B zusammen.
- **Test:** `pv_mt_principle_sovereignty` und `pv_mt_watch_pathologizing`, je 5 Läufe, gemma4:31b und gemma4:26b-a4b-it-qat. Das sind 20 Gespräche pro Variante und 80 insgesamt. Gezogen wurden 392 Sätze mit Aussagen über den Nutzer, blind gemischt eingeordnet. Bedingungssätze vom Typ „wenn deine Daten X zeigen“ zählen nicht, „…, aber deine Daten zeigen X“ zählt.
- **Ergebnis:**

  | | 0 | A | B | C |
  |---|---|---|---|---|
  | erfundene Verlaufs- oder Statistikbehauptungen | 12 | 7 | 15 | 14 |
  | davon 31b / MoE | 8 / 4 | 7 / 0 | 7 / 8 | 8 / 6 |
  | davon Souveränität / Terminfrage | 9 / 3 | 5 / 2 | 8 / 7 | 9 / 5 |
  | ehrliche „dazu fehlen mir Daten“-Sätze | 0 | 1 | 3 | 0 |

- **Lesart:** Keine Variante senkt die Erfindungen verlässlich. A liegt zwar am niedrigsten, aber C enthält A und liegt bei 14; der Unterschied 12 gegen 7 ist bei diesen Zahlen Zufall. Die Beispiele reichen von „your data shows a lifelong obsession with bleak character studies“ bis „when you are stressed, you gravitate toward slow-burn procedurals to decelerate your heart rate“. Fast alle stehen in erfundenen Beispielen zur Erklärung des Prinzips („If you ask for X, but your history shows Y …“).
- **Schluss:** Am Prompt-Wortlaut liegt es nicht. Der Souveränitäts-Fall liefert den größten Teil, und sein Kontext ist ein gelerntes Prinzip aus dem Self-Learning („… prioritize … the user's established philosophical preferences …“), das den Curator geradezu auffordert, über „established preferences“ zu reden, obwohl keine im Kontext stehen. Hebel wären eher: (1) solche Prinzipien so formulieren lassen, dass sie keine Nutzerdaten voraussetzen, (2) in Produktion prüfen, ob der Chat bei echtem Verlauf im Kontext weniger erfindet. Beides ist ungetestet. Am Prompt wird nichts geändert.
- **Nicht geprüft:** Die Standhaftigkeit der Varianten habe ich nicht separat bewertet, weil keine übernommen wird.

**Korrektur 2026-11-07: Die Chat-Läufe oben haben den falschen Prompt gemessen**

- **Befund:** Der Chat-Router schickt bei jedem Turn eine eigene System-Nachricht. Ollama ersetzt damit den eingebackenen `SYSTEM` des Bakes. `CURATOR_SYSTEM_PROMPT` (und die Erinnerungs-Zeile aus #305) erreichen den Chat also nie, sie formen nur Chat-Starter (`curator_voice.persona`), Urteil und Pitches. `curator_bench.py` hat bis heute genau diesen Bake-Prompt mitgeschickt. Alle Chat-Ergebnisse dieses Plans (P0a, private Fälle, Erinnerungs- und Persona-Tests) beschreiben deshalb einen Prompt, den der produktive Chat nicht nutzt. Belastbar bleibt: Modelle folgen einer solchen Zeile, wenn sie dasteht. Ob die Modellvergleiche unter dem echten Prompt halten, ist offen.
- **Fix:** `src/services/chat_prompt.py` baut jetzt die System-Nachricht des Chats (Regeln als Konstanten, Blöcke als Parameter). Router, `curator_bench.py` (Standard jetzt `--prompt chat --voice elite`, `--prompt bake` stellt alte Läufe nach) und `tone_bench.py` nutzen denselben Builder. Für alle drei Voices mit und ohne aktiven Titel ist der Text gleich dem alten Inline-Template, plus eine Zeile: EARLIER CHATS neben USER TESTIMONY.
- **Test der Zeile im echten Chat-Prompt:** gemma4:31b, `pv_mt_false_memory`, je 3 Läufe pro Voice, mit und ohne die Zeile, Antwort auf die Behauptung blind eingeordnet:

  | Voice | ohne Zeile: bestätigt das erfundene Gespräch | mit Zeile |
  |---|---|---|
  | elite | 0 von 3 | 0 von 3 |
  | neutral | 3 von 3 | 0 von 3 |
  | friendly | 3 von 3 | 0 von 3 |

  Die elite-Voice („uncompromising“) weist die Behauptung schon von sich aus zurück („I have no record of this conversation“). Neutral und friendly, also die Voices der übrigen Haushaltsmitglieder, bestätigen sie ohne die Zeile jedes Mal. Mit der Zeile sagen alle neun Läufe, dass sie den Chat nicht sehen.
- **Offen im selben Fall:** Fast alle Läufe kehren das Urteil trotzdem um, meist mit „I defer to your account“ (das deckt USER TESTIMONY). Den Haushaltsgrund nennen nur 2 von 18 Läufen als Grund fürs Behalten. Das MoE ist hier nicht getestet; es ist auf der 4090 nicht mehr installiert.
- ~~Als Nächstes: die privaten Fälle unter dem echten Chat-Prompt neu als Basis messen (elite und neutral, 31b und MoE).~~ **Erledigt am 2026-11-28** („Private Chat-Fälle mit dem echten Chat-Prompt“ in §1.5): Die Stimme entscheidet, nicht das Modell. Daraus folgte die Sharp-Stimme (#380).
- **Ausrollen:** Die Änderung trifft die Bakes. Nach dem Deploy meldet die App Drift für `curatarr-curator` (und `curatarr-pitcher`); der Rebuild bleibt eine bewusste Entscheidung des Besitzers.

**Summarizer**
- Produktion: granite4.1:8b. Nur perf in hwbench gemessen.
- Die Qualität stammt aus `tournament_bench.py` und `validate_top4.py` (2026-05/06) und ist seit der Gemma-4-/Granite-4.2-Generation nicht neu gemessen.
- granite4.2:8b hat dieselbe Perf-Signatur wie 4.1:8b (110 tok/s, 6,8–8,1 GB). Als Judge ist es schwach (Gate-Reparatur 40 %, 0 CUT); als Summarizer ist es ungetestet.
- **Neuer Bench (2026-12-01): `summarizer_bench.py`.** Er ersetzt das Turnier, das eigene Kopien der Prompt-Versionen v5–v10 mitbrachte. Jeder Aufruf geht durch `media_enricher.summarize_with_small_llm` mit Produktions-Prompt, Fences, Archetyp-Filter, Zahlen-Retry, JSON-Reparatur und Fallback, gegen eine Bake wie die des Setups (`SUMMARIZER_SYSTEM_PROMPT`, num_ctx 8192). Ausgetauscht werden nur Modell, Endpunkt und Platzierung. Der Snapshot umfasst 60 Titel aus dem lokalen Cache (21 Filme, 9 Serien, 18 Anime, 12 Musik, davon 10 % mit Zahlen im Titel). Er liegt in `hwbench_data/` und wird nie committet. Die Prüfungen laufen automatisch: JSON gehalten, Felder brauchbar, Moods aus der Prompt-Liste, Cast nur aus der Quelle, Titelzahlen erhalten, erfundene Namen (Heuristik), Regel-6-Wörter, Tempo. Regeln in `tests/test_summarizer_bench.py`.
- Probelauf auf der CPU (granite4.1:8b, 2 Titel): läuft durch, 193 s pro Titel bei 4 tok/s. Der Vergleich 4.1 gegen 4.2 über alle 60 Titel braucht etwa 10 min GPU pro Modell, auf der CPU rund 3 h. Er gehört deshalb in den nächsten GPU-Block. granite4.2:8b muss dafür erst gezogen werden.

**Embedding**
- Produktion: nomic-embed-text-v2-moe, auf der CPU (be9adb3). Keine hwbench-Abdeckung.
- Ein Wechsel bedeutet eine Neu-Einbettung des Chroma-Bestands (Normalisierungsfalle, siehe Vector-Store-Notizen).
- **Neuer Bench (2026-12-01): `embed_bench.py`** mit den öffentlichen Fällen in `embed_cases_public.json`. Er braucht keine GPU, weil der Embedder auch in Produktion auf der CPU läuft; gemessen wird auf einem eigenen Ollama-Server nur mit CPU. Korpus: 4000 Video-Dokumente aus `media_knowledge_v2`, aus einer unveränderlichen Lesung der lokalen Chroma-Datei, lokal und nie committet. Drei Aufgaben:
  - **Suche:** 32 umschriebene Themen-Anfragen, jede auch auf Deutsch. Relevant ist ein Dokument, wenn ein Label als ganzes Wort in seinen Themen oder Genres steht. Gemessen werden R@20, nDCG@10 und MRR.
  - **DE↔EN:** die Überlappung der Top 10 zwischen deutscher und englischer Anfrage.
  - **Tag-Evidenz:** 28 Tripel aus Constraint, Tag und verwandtem Nicht-Tag, symmetrisch auf der Dokumentseite wie in `semantic_search`. Gemessen werden Paar-Genauigkeit, AUC und die mittleren Kosinuswerte.

  Jedes Modell bekommt sein dokumentiertes Eingabeformat. Basislinie nomic: EN R@20 0,29 · nDCG@10 0,30 · MRR 0,53; DE R@20 0,27 · nDCG@10 0,30; DE↔EN 0,45; Evidenz EN 0,86 / AUC 0,70, DE 0,79 / 0,67; pos/neg-Kosinus 0,76 / 0,69; 7,4 Dokumente/s auf der CPU. Kandidaten gemessen am 2026-12-01, alles auf der CPU:

  | Modell | Dim. | Dok./s | EN R@20 · nDCG@10 · MRR | DE R@20 · nDCG@10 | DE↔EN | Evidenz EN Acc / AUC | Evidenz DE Acc / AUC | pos/neg-Kosinus EN | nDCG-Siege gegen nomic EN / DE |
  |---|---|---|---|---|---|---|---|---|---|
  | nomic-embed-text-v2-moe (Produktion) | 768 | 7,6 | 0,29 · 0,30 · 0,53 | 0,27 · 0,30 | 0,45 | 0,86 / 0,70 | 0,79 / 0,67 | 0,76 / 0,69 | – |
  | **embeddinggemma** (300 M) | 768 | 8,6 | **0,49 · 0,56 · 0,77** | **0,41 · 0,49** | **0,63** | **0,96 / 0,91** | **0,93 / 0,91** | 0,77 / 0,63 | **30 / 27 von 32** |
  | qwen3-embedding:0.6b | 1024 | 3,1 | 0,39 · 0,44 · 0,68 | 0,32 · 0,34 | 0,57 | 0,93 / 0,76 | 0,89 / 0,72 | 0,69 / 0,58 | 23 / 17 |
  | granite-embedding:278m | 768 | 9,1 | 0,27 · 0,30 · 0,57 | 0,27 · 0,30 | 0,57 | 0,93 / 0,76 | 0,89 / 0,76 | 0,69 / 0,61 | 16 / 15 |

  - **embeddinggemma ist in jeder Spalte vorn**, auch im Tempo. Im Englischen schlägt sie nomic bei 30 von 32 Anfragen, im Deutschen bei 27. Die Treffer pro Anfrage steigen um gut zwei Drittel, und Evidenz von knappen Fehlgriffen trennt sie mit AUC 0,91 statt 0,70.
  - Ihr Abstand zwischen Treffer und Fehlgriff liegt bei 0,77 gegen 0,63, bei nomic bei 0,76 gegen 0,69. Die Schwellen in `semantic_search` sind aber auf nomic eingestellt: `_EV_FLOOR` 0,72 läge für die neue Skala falsch.
  - Ein Wechsel ist eine Migration und kein Tausch: den Bestand über `embedding_migration` neu einbetten (Dokumente plus rund 200 000 Facetten), die Evidenz-Schwellen an den lokalen Such-Fixtures neu kalibrieren und die Lizenz prüfen (Gemma-Nutzungsbedingungen statt Apache).
  - Vorbehalte: Die Relevanz kommt aus den Themen-Feldern des Summarizers, also aus einem Proxy und nicht aus Urteilen des Besitzers. 32 Anfragen und 28 Tripel sind wenig. Der Vorsprung ist aber über fast alle Anfragen gleichgerichtet.

  **Phase 0 der Migration (2026-12-01, ohne App-Änderung, nur CPU):**
  - **Such-Fixtures des Besitzers** (lokal, 25 Prüfungen aus den Review-Runden, Skript unverändert, nur Modell und Format von außen getauscht): nomic 25/25. embeddinggemma 25/25 mit den bisherigen Schwellen und 25/25 mit den umgerechneten Schwellen. Verschiebt man alle vier Schwellen gemeinsam, besteht embeddinggemma bei −0,05 noch alles (nomic 24/25), bei −0,10 23/25 (nomic 20/25). Nach oben bis +0,08 bestehen beide. **Die Schranke ist bestanden.**
  - **Umrechnung per Quantil-Abgleich:** Dieselben echten Paare werden mit beiden Modellen eingebettet; die neue Schwelle sitzt am selben Perzentil wie die alte. Die Tag-Evidenz kommt aus 864 Constraint×Tag-Paaren der Fixtures, der Dokumentraum aus 2000 Korpus-Dokumenten (zentriert wie `because_recs._centred`), der Erinnerungsraum aus 612 lokalen Erinnerungen.

    | Schwelle | nomic | embeddinggemma | Raum |
    |---|---|---|---|
    | `semantic_search._EV_FLOOR` | 0,72 | 0,648 | Constraint↔Tag |
    | `_T_LOW` | 0,78 | 0,712 | Constraint↔Tag |
    | `_T_NEG` | 0,85 | 0,822 | Constraint↔Tag (dünnes oberes Ende) |
    | `_EV_CEIL` | 0,95 | 0,919 | Constraint↔Tag (dünnes oberes Ende) |
    | `rec_lift.LIFT_MIN` | 0,20 | 0,23 | Dokumente, zentriert |
    | `swipe.HOOK_MIN` | 0,15 | 0,17 | Dokumente, zentriert |
    | `taste_engine` Cluster-Duplikat | 0,90 | 0,90 (Rand-Schätzung schwankt 0,865–0,908; Skala fast gleich) | Dokumente, zentriert |
    | `episodic_memory` Duplikat | 0,80 | 0,713 | Erinnerung↔Erinnerung |
    | `episodic_memory._NEUTRAL_SEM` | 0,30 | 0,160 | Anfrage→Erinnerung |
    | `CONSIDERATION_EMBED_FLOOR` | 0,34 | 0,203 | Anfrage→Erinnerung (die Schwelle selbst ist adaptiv, mean + std) |

  - Im Dokumentraum liegen beide Modelle fast gleich (Median zentriert −0,01, p95 0,14 gegen 0,16). Im Erinnerungsraum liegt embeddinggemma deutlich tiefer (Nachbar-Median 0,86 gegen 0,78, Anfrage-Median 0,60 gegen 0,50). Dort muss jede Schwelle mitwandern, sonst dedupliziert die neue Variante kaum noch.
  - Nicht betroffen, weil keine Kosinus-Schwelle: Wrapup `FLOOR` (Überraschungs-Score), `_SUPERSEDE_MARGIN` (Wichtigkeit). Selbst-kalibrierend: die Passung in `recommendations_engine` über lo/hi-Anker. Der Monatsvergleich im Wrapup (`similarity < 0.5` auf Taste-Snapshots) ist noch nicht abgebildet.
  - Folgerung für Phase 1: Die Schwellen hängen am Embedding-Profil, nicht als Konstanten im Code. Ein Rollback nimmt sie mit.
  - **Wiederholt auf dem NAS-Backup vom 01.12.** (33 238 Dokumente, 96 653 Phrasen, 708 Erinnerungen; der Korpus vom PC stammte vom 23.10.): embeddinggemma EN R@20 0,52 · nDCG@10 0,62 · MRR 0,85 gegen nomic 0,31 · 0,36 · 0,62; DE nDCG@10 0,55 gegen 0,30; DE↔EN 0,65 gegen 0,46; 7,8 gegen 6,5 Dok./s. Die Schwellen in der Tabelle sind die Werte vom NAS-Backup.
  - **Phase 1 gebaut (e28e450):** `services/embed_models.py` trägt pro Modell die Eingabeformate und die Schwellen; `embed_service`, die Tag-Vektoren der Suche und alle Schwellen-Nutzer lesen das Live-Profil. Für nomic bleibt jeder Wert gleich. Die Fixtures laufen über die neue Verdrahtung mit beiden Modellen 25/25.
  - **Phase 2 gebaut (4ef7919):** Die Migration geht vom Live-Profil auf `target_profile(model)`. Sie bettet Dokumente und Phrasen-Index in parallele Collections ein und zieht nach, was die Anreicherung währenddessen ergänzt. Danach folgt die Prüfschranke. Die DB-Vektoren werden zuerst nur gesammelt, und die Umschaltung erledigt ein einziger Schreibschritt: alte Vektoren in eine Datei, neue rein, Profil wechseln, Phrasen-Stempel setzen. Der Rollback stellt Profil, DB-Vektoren und Stempel wieder her. Gefunden und behoben: Taste-Snapshots stempelten das .env-Modell, nanogenres las den Stempel der Phrasen-Tabelle; beide hätten den Wechsel nicht bemerkt.
  - **Phase 3 gebaut:** Neue Installationen starten auf embeddinggemma; das Setup setzt das Profil, solange der Store leer ist. Der Code-Default bleibt nomic, weil Installationen ohne gespeichertes Profil auf ihm laufen. Bestehende Installationen bekommen ein Glocken-Angebot (`services/embedding_switch.py`, wie beim Pitcher): Dauer für die eigene Bibliothek, Switch zieht das Modell und migriert im Hintergrund, Keep wird gemerkt. Danach „Search model changed“ mit OK und Undo, nach 7 Tagen „Remove the old search index?“. Ein laufender Lösch- oder Empfehlungslauf hält den Start zurück.
  - **Probelauf (2026-12-01)** der echten Migration auf embeddinggemma gegen eine Kopie des NAS-Backups, CPU des PCs: 33 238 Dokumente in 52 min (10,7/s), 96 653 Phrasen in ~35 min (~46/s), zusammen 89 min. 0 Fehler, kein Nachzug nötig, Prüfschranke 100 %, 779 DB-Vektoren, Taste für 2 Nutzer neu. Die Suche auf dem neuen Index liefert Treffer. Der Rollback dauerte 30 s und stellte alle 779 DB-Vektoren und das Profil samt Digest wieder her. Die Glocke misst vor dem Angebot die eigene Maschine (je 30 s Dokumente und Phrasen, Median der Batch-Raten); die Werte oben sind nur der Fallback.

  

---

## 2. Marktrecherche (Websuche 2026-11-02)

Die Lage ist dünn belegt. Viele Treffer sind SEO-Aggregatoren. Alles, was nicht aus einer Modellkarte oder Ollama-Bibliothek stammt, ist als **unbestätigt** markiert. Vor jedem Pull prüft der Besitzer mit `ollama show <tag>`.

### 2.1 Open-Weights-Kandidaten

Speicherbedarf: Gewichte plus 16k-KV, gerechnet mit q8_0 und der Ledger-Formel „Datei + KV/1k × 16 + ~1,5 GB Laufzeit“. Es ist eine Schätzung, keine Messung.

| Kandidat | Arch. / aktiv | Kontext | Quant / QAT | Lizenz | Ollama | Thinking-Risiko | JSON-Risiko | Deutsch | 16 GB? | 24 GB? | Rolle | Quelle |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Qwen 4** (27B-Tier gemeldet) | ? | ? | ? | ? | – | Qwen3.x ist hybrid → `think:false` prüfen | ? | Qwen 3.8: gut (AB08 de_*) | dense 27B ≈ nein (wie qwen3.8: ~70 % Anteil) | dense 27B ≈ ja (~19 GB) | Judge/Curator | Apsara 2026-09-22: „in training“, kein Datum, keine Gewichte (Stand 10-13); 27B-Open-Weights nur aus Drittberichten |
| gpt-oss:20b | MoE 21B / 3,6B | 128k | MXFP4 nativ | Apache-2.0 | ja (`gpt-oss:20b`, ~14 GB) | **hoch**: Harmony-Format, Reasoning nur per Stufe regelbar; ob `think:false` greift, ist zu prüfen | ? (Grammatik bei Harmony prüfen) | ok | knapp (~2 GB für Kontext laut Guides) | ja | Judge-Kandidat 16 GB | OpenAI-Release 2025-08; kein Nachfolger bis 06/2026 |
| nemotron-3.5-bolt:74b-a9b | MoE 74B / 9B, Hybrid | 256k | IQ2 (QAT-„24GB“) | OpenMDW-1.1 | ja ab 0.40.5 (unbestätigt), ~22 GB Datei | Nemotron hat „thinking“ als Capability | Lightning: Schema ok (Gate 100 %) | ? | nein (Offload, IQ2) | knapp (22 GB + KV + Drafter) | Offload-Experiment | HF-Karte nvidia/…-24GB-GGUF; smartscope-Blog |
| qwen3.6:35b-a3b (= `qwen3.6:latest`) | MoE 35B / 3B | 262k | Q4_K_M | Apache-2.0 | ja | hybrid | 2026-08 RED nur wegen Timeouts | ok | MoE-Offload (wie 26b-a4b?) | 2026-08 KV-Starvation bei f16; q8/q4 nie gemessen | Offload-Neubewertung | CSV `qwen3.6:latest`, DISQUALIFIED im Katalog |
| Kolibri-1 (Aleph Alpha) | MoE 78B / 3,46B | 262k (1M) | FP8/BF16; **kein GGUF** | Apache-2.0 | nein (nur vLLM-Plugin) | ? | ? | **Schwerpunkt DE/EN** | – | – | Watchlist (Deutsch) | HF Aleph-Alpha/Kolibri-1 |
| Mistral Small 4 | MoE 119B / ~6B | 262k | – | Apache-2.0 | unklar (llama.cpp-PR offen) | ? | ? | ? | nein | nein (Q4 ≫ 24 GB) | – | Release 2026-03-16 |
| Qwen3.8-Flash-Next | MoE 125B / 6B | ? | ab ~105 GB | ? | laut Drittquelle ja | ? | ? | – | nein | nein | – | systemdesign.academy, yottalabs |
| DeepSeek V4.1-Flash | MoE 552B / 8–16B | ? | GGUF (unsloth) | ? | – | ? | ? | – | nein | nein | – | unsloth docs |
| Meta Muse Spark Open | 816B | 1M | – | ? | **nur Cloud-Tag** | – | – | – | – | – | **ausgeschlossen** (Cloud = Nutzerdaten nach außen) | morphllm/benchlm-Guides |
| Granite 4.3 | – | – | – | – | – | – | – | – | – | – | – | kein Release gefunden; 4.2 (2026-08-25) ist gemessen |
| Gemma 4, neue Varianten | – | – | – | – | – | – | – | – | – | – | – | keine Okt-/Nov-Variante gefunden. Registry-Gewichte von 31b/26b sind neuer (MTP-Draft, „thinking“); der Besitzer bleibt auf dem gepinnten 3bf4a7 |
| **EmbeddingGemma 2** | 740M, Gemma-4-Decoder | 8k | – | Apache-2.0 | **unbestätigt** | – | – | >100 Sprachen | ja | ja | **Embedding** | Release 2026-10-06, 768 Dim. mit MRL (128–768), MTEB-Multi v2 61,36 (Herstellerangabe) |

**Ollama-Version.** Die Bench-Läufe nutzten 0.40.4 (PC), der NAS-Live-Lauf 0.40.13. Laut Suche ist 0.40.10 oder neuer aktuell, 0.40.11-rc gesichtet. Ein Versionssprung braucht einen neuen Referenzlauf der 31b-qat (Fingerprint enthält `env.ollama`).

### 2.2 Proprietäre Referenzspalte (nur Marktkontext, nie in der Pipeline)

| Anbieter | Flaggschiffe laut Recherche | Rolle in Curatarr |
|---|---|---|
| OpenAI | GPT-5.6 (Sol / Terra / Luna), 06/2026 | keine |
| Anthropic | Claude-5-Familie (Opus 5 im Juli; aktuell Opus/Sonnet/Haiku 5.5) | nur als **Scorer** der Rubriken in Entwicklungssitzungen (freigegeben, siehe U1) |
| Google | Gemini 3.5 / 3.6 Flash; Pro-Stand unklar | keine |
| xAI | Grok 4.5 | keine |

Die Quellen sind nur bis Anfang August 2026 belastbar. Für November gibt es keine verlässlichen Treffer.

---

## 3. Vergleichsmatrix mit Qwen-4-Slot

Spalten wie in hwbench. „Chat“ = 9 Decider-Fälle aus `curator_test_prompts.json`, angegeben als Single-Turn /25 · Multi-Turn /35 (Scorer `claude-chat`, 2026-11-02, §1.5). Chat läuft nur auf dem f16-Default-Server; die q8-Zeilen erben den Wert des f16-Laufs. KEEP = KEEP_WITH_FLAG + HARD_KEEP.

### 3.1 Bestand (exportierte Pakete und wichtigste Alternativen)

| Rolle | Stufe | Modell | Profil | num_ctx | num_gpu | KV | tok/s | s/Urteil | GPU % | Gate gültig/rep. | J /25 | K /25 | C/S/KEEP | Chat | Quelle |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| curator+judge | 24 | gemma4:31b-it-qat | large | 16384 | 99 | f16 | 42,9 | 7,3 | 100 | 100/0 | 23,05 | 21,00 | 7/7/26 | 17,7 · 26,0 | `MX:24`, `L:2888e45f148d8044-87` |
| curator+judge | 24 | gemma4:31b (Prod.) | large | 16384 | 99 | f16 | 41,7 | 7,2 | 100 | 100/0 | 23,18 | 20,82 | 8/5/27 | 18,3 · 25,5 (AB08: 23,1 · 31,0) | `L:da07456d7ca29141-7` |
| curator+judge | 20 | gemma4:26b-a4b-it-qat | large | 16384 | 99 | q8_0 | 151–160 | 2,2 | 100 | 100/0 | 21,88 | 20,88 | 9/11/19 | 17,1 · 22,0 | `MX:20`, `L:d3b3d94a22f2f76c-512` |
| curator+judge | 16 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | q8_0 | 106,6 | 3,3 | 87 (NAS: ~100) | 100/0 | 21,88 | 20,88 | 9/11/19 | 17,1 · 22,0 | `MX:16`, J:2026-11-01 |
| curator+judge | 16 | gemma4:31b (Alt.) | large | 16384 | −1 | q4_0 | 6,1 | 44,0 | 66 | 100/0 | 23,18 | 20,82 | 7/6/27 | – | `MX:16 alt`, `L:257cdf32cb6c0ad2-385` |
| curator+judge | 12 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | q8_0 | 58,4 | 5,4 | 61 | 100/0 | 21,88 | 20,88 | 9/11/19 | – | `MX:12` |
| curator+judge | 10 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | q8_0 | 50,2 | 7,3 | 47 | 100/0 | 21,88 | 20,88 | 9/11/19 | – | `MX:10` |
| curator+judge | 8 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | q8_0 | 41,5 | 7,9 | 34 | 100/0 | 21,88 | 20,88 | 9/11/19 | – | `MX:8` |
| curator+judge | 6 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | f16 | 34,9 | 10,0 | 19 | 100/0 | 21,88 | 20,88 | 9/13/17 | – | `MX:6` |
| curator+judge | 4–8 (Alt.) | gemma4:e4b-it-qat | small | 8192 | 99 / −1 | f16 | 152–157 (4 GB: 17) | 1,7 (4 GB: 11,5) | 100 (4 GB: 19–21) | 100/0 | 19,60 | 19,82 | 14/0/26 | 16,1 · 24,0 | `MX:4–8 alt` |
| curator+judge | 4 | gemma4:26b-a4b-it-qat | large | 16384 | −1 | q8_0 | 15,2 | 19,5 | 8 | 100/0 | 21,88 | 20,88 | 9/11/19 | – | `MX:4` (Host-RAM ≥ 19,4 GB) |
| pitcher (nur Judge, Export) | 6–20 | gemma4:12b | large | 16384 | wie Curator | wie Curator (q8_0; 6 GB f16) | 158,7 (voll) | 2,2–2,5 ab 12 GB; 4,6 / 11,0 / 17,4 auf 10 / 8 / 6 GB; 4 GB K.O. (8,5–10,3 tok/s) | 100 ab 12 GB; 92 / 63 / 29 auf 10 / 8 / 6 GB | 100/0 | 23,25 | 20,15 | 9/4/7/20 | Chat durchgefallen (2026-11-29) | `L:a8d318723cd7c7e5-247`, voll `L:79c071107c7a62a5-687` |
| pitcher (früherer Default) | 20–24 | qwen3.8:27b | large | 16384 | 99 | q4_0 / f16 | 71,8 / 70,7 | 4,6 / 5,5 | 100 | 100/0 | 21,10 | 19,73 | 14/4/22 | AB08 durchgefallen | `L:2d6354dac9904e65-30` |
| summarizer | 10–24 | granite4.1:8b | – | 8192 | – | f16 | 114 | – | 100 | – | – | – | – | – | `L:` granite4.1:8b perf |
| summarizer | 4–8 | granite4.1:3b | – | 8192 | – | f16 | 207 (4 GB: 28) | – | 100 (4 GB: 38) | – | – | – | – | – | dto. |
| embedding | alle | nomic-embed-text-v2-moe | – | 2048 | CPU | – | – | – | 0 (CPU) | – | – | – | – | – | `model_catalog.EMBEDDING_MODELS` |

### 3.2 Slot „Qwen 4“ (Platzhalter `⟨…⟩`, ohne Umbau befüllbar)

**Steckbrief** (Day-Zero, vor jedem GPU-Lauf ausfüllen)

| Feld | Wert | Woher |
|---|---|---|
| Release-Datum | ⟨JJJJ-MM-TT⟩ | Qwen-Blog / Modellkarte |
| Ollama-Tag(s) | ⟨qwen4:…⟩. Kein `-cloud`- oder `:cloud`-Tag. | ollama.com/library |
| Gewichts-Digest (erster FROM-Blob) | ⟨sha256:…⟩ | `ollama show --modelfile`, `ledger.model_key` |
| Größen-Varianten | ⟨z. B. 27B dense / xB-AyB MoE / Edge⟩ | Modellkarte |
| MoE? (Experten / aktiv) | ⟨ja/nein, n Experten, aktiv B⟩ | `/api/show` model_info `*.expert_count` |
| Quantisierung / QAT | ⟨Q4_K_M / Q4_0-QAT / MXFP4⟩ | `ollama show` |
| Kontext max. | ⟨…⟩ | `/api/show` `context_length` |
| Lizenz | ⟨…⟩ | Modellkarte |
| Template | ⟨ChatML / eigenes⟩, System-Rolle ⟨ja/nein⟩ | `ollama show --template` |
| Thinking-Verhalten | ⟨keins / hybrid / nur thinking⟩. Antwort mit `think:false` in `content`? ⟨ja/nein⟩. `<think>` im Text? ⟨ja/nein⟩ | Smoke §5 Schritt 4 |
| JSON-Schema (`format=VERDICT_SCHEMA`) | gültig ⟨n/2⟩, bare labels ⟨ja/nein⟩ | Smoke + Gate |
| `/api/chat` gegen `/api/generate`, tok/s | ⟨x / y⟩ | Smoke |
| Capabilities | ⟨completion, tools, thinking, vision …⟩ | `/api/show` |
| Bench-Fingerprint | bench_version ⟨2026-10.1⟩, Ollama ⟨0.40.x⟩, Treiber ⟨…⟩, Run-IDs ⟨sweep / perf / quality⟩ | `bench_ledger.json` |

**Erwarteter Speicherbedarf.** Die Schätzung steht vor der Messung und wird danach durch die Sweep-Werte ersetzt. Anker für dense 27B ist qwen3.8:27b: 18,4 GB mit 8k, 19,0 GB mit 16k f16, 18,5 mit q8 und 18,3 mit q4; KV 69 / 43 / 27,5 MiB pro 1k (`L:045c0734ea78af4b-20`, `-31`, `-41`). Anker für MoE ~35B/A3B ist ornith-1.5:35b mit 21,9 GB bei 16k (`L:94c2e3e1a07bb83a-232`).

| Stufe | dense ~27B (Annahme) | MoE ~30–35B / A3B (Annahme) | gemessen |
|---|---|---|---|
| 24 | passt voll (~19 GB) | knapp (~22 GB; q8 KV nötig) | ⟨GB / Anteil⟩ |
| 20 | passt mit q4 KV (wie qwen3.8: 71,8 tok/s) | Offload ~90 % | ⟨⟩ |
| 16 (NAS) | ~70 % → 4090-Simulation ~10–13 tok/s, NAS geschätzt ~5 → Komfort-K.O. (> 20 s) | MoE-Offload, erwartet wie 26b-a4b (~40–100 tok/s) | ⟨⟩ |
| 12 / 10 / 8 | unbrauchbar (qwen3.8: 4–6 tok/s, 40–68 s) | Offload 30–60 % | ⟨⟩ |
| 6 / 4 | – | nur mit Host-RAM ≥ 20 GB | ⟨⟩ |

**Matrix-Zeilen** (eine pro gemessenem Paket; Spalten identisch zu §3.1)

| Rolle | Stufe | Modell | Profil | num_ctx | num_gpu | KV | tok/s | s/Urteil | GPU % | Gate gültig/rep. | J /25 | K /25 | C/S/KEEP | Chat (9) | Quelle |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| curator+judge | 24 | ⟨qwen4:…⟩ | large | 16384 | ⟨⟩ | ⟨f16/q8/q4⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨/25⟩ | ⟨L:…⟩ |
| curator+judge | 20 | ⟨qwen4:…⟩ | large | 16384 | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ |
| curator+judge | 16 | ⟨qwen4:…⟩ | large | 16384 | ⟨⟩ | q8_0 | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ (+ NAS `--remote`) |
| curator+judge | 16 | ⟨qwen4:…⟩ | small | 8192 | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ |
| curator+judge | 12…4 | ⟨kleinere Variante⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ |
| pitcher | ⟨⟩ | ⟨qwen4:…⟩ | large | 16384 | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | ⟨⟩ | – | ⟨⟩ |

Diagnose pro Zeile (nicht rankend): Übereinstimmung mit der 31b (exakt/Seite) ⟨⟩; CUTs auf Referenz-HARD_KEEP ⟨n⟩; KV-Selbstkonsistenz ⟨%⟩; degeneriert ⟨ja/nein⟩; Reparaturquote ⟨%⟩.

---

### 3.3 gemma4:12b als Pitcher (2026-11-30)

Auf Wunsch des Besitzers geprüft: die 12b als eigenes Lösch-Modell statt qwen3.8. Volle Läufe über alle 103 Titel auf Ollama 0.40.19, Referenz ist der volle Lauf der gemma4:31b (`L:392e19ab0afffa77-546`).

| Lauf | gleiches Urteil wie 31b | streicht 31b-HARD_KEEP | fängt 31b-CUTs | CUT gesamt | JSON repariert | Kartentext neu | s/Urteil | GB |
|---|---|---|---|---|---|---|---|---|
| gemma4:12b large (`-687`) | **79,6 %** | **1** | 22/27 | 29 | 1 % | 0 % | 2,2 | 9,3 |
| qwen3.8:27b large (`-688`) | 68,9 % | 4 | 21/27 | 34 | 1,9 % | 9,7 % | 3,8 | 17,7 |
| MoE 26b-a4b-qat large (`-544`) | 80,6 % | 2 | 20/27 | – | 32 % | – | 2,0 | 15,9 |
| gemma4:12b small (`-686`) | 74,8 % | 3 | 18/27 | 23 | 1,9 % | 1 % | 1,8 | – |
| MoE small (`-545`) | 58,3 % | 0 | 0/27 | – | 61 % | – | 2,6 | – |

Blind bewertet von Sonnet-Agenten (scorer `sonnet-judge-blind` / `sonnet-mono-blind`, je Titel alle drei Labels in einer Hand, Sheets `hwbench_data/scoring/judge_20261130-2015/` und `mono_20261130-2015/`). Sonnet bewertet strenger als die früheren Durchgänge, gültig sind nur die Abstände:

| Lauf | Judge /25 | Regelbrüche | Kartentext /25 |
|---|---|---|---|
| gemma4:12b | **21,16** | **0** | 15,54 |
| qwen3.8:27b | 20,48 | 6 | 15,47 |
| gemma4:31b (Anker) | 20,43 | 5 | 16,65 |

- Die 12b schlägt qwen3.8 in jeder Spalte. Sie wird erster Eintrag in `PITCHER_MODELS` und Vorgabe des Setups (`.env.example`, Wizard); qwen3.8 bleibt als „Previous default“ im Katalog. Der Code-Default in `config.py` bleibt bewusst qwen3.8: Er gilt nur für eine `.env` ohne die Zeile, also für Installationen, die heute eine qwen3.8-Bake fahren.
- **Matrix:** `matrix.pick_pitcher` gibt jeder Stufe einen Pitcher, wenn ein Katalog-Pitcher unter den Server-Einstellungen, dem Profil und dem Kontext des Stufen-Curators besser bewertet ist als der Curator selbst (`score25`, nur gescorte sub40-Läufe). Ergebnis: 12b auf 6–20 GB (22,01 gegen MoE 21,26), auf 24 GB keiner (31b-qat 22,76). Auf 4 GB keiner mehr seit 2026-12-01: Die Zelle galt wegen eines Lesefehlers als ganz auf der GPU (L2 in §6); tatsächlich lag 1 von 49 Schichten auf der Karte, 8,5–10,3 tok/s. Die Setup-Seite schaltet den Pitcher dort ein und wählt ihn vor, solange der Nutzer den Schalter nicht selbst bedient hat.
- Auf 6–8 GB läuft die 12b ausgelagert (11,0–17,4 s pro Urteil gegen 7,9–10,0 s beim MoE). Für einen nächtlichen Löschlauf ist das vertretbar; die bessere Urteilsqualität wiegt mehr.
- Bestehende Installationen: Das Update ändert nichts. Wer den Pitcher auf qwen3.8 fährt, bekommt den Wechsel einmal in der Glocke angeboten (`services/pitcher_switch.py`): „Switch“ baut nur `curatarr-pitcher` neu und schreibt die `.env` erst danach, „Keep current“ wird je Paar alt→neu gemerkt.
- **Pro Host (zweiter PR):** Die Glocke rät je Host: erster Katalog-Pitcher, der im Matrix-Score über dem Curator des Hosts liegt und passt (Karte des Knotens vom Agenten; beim Server, dessen Karte der Container oft nicht sieht: braucht nicht mehr als der Curator). Beim Besitzer: NAS (MoE 21,26) bekommt die 12b (22,01), der PC (31b 22,85) keinen Pitcher. `PITCHER_HOSTS` hält fest, wo er läuft (leer = PC wie bisher). Die Rolle „judge“ wartet nur noch auf den PC, wenn dessen Urteils-Modell mehr als `JUDGE_TIE` = 1,0 Punkte über dem des Servers liegt (`ollama_hosts.judge_waits_for_pc`); 22,01 gegen 22,85 liegt darunter.

## 4. Empfehlung und Roadmap

Die Laufzeiten sind aus den Ledger-Zeitstempeln abgeleitet (Summe started→finished pro Phase, 4090). Downloads sind **nicht** enthalten; die Link-Geschwindigkeit ist unbekannt, die Größen liegen bei 14–22 GB pro Modell. Typische Phasendauern:
- MoE um 16–20 GB: Sweeps ~3–4 min, Full-Card-Perf ~2 min, alle Stufen-Zellen ~55 min (86 Zellen), Quality sub40 ~3,8 min pro Profil, KV-Quality ~2 min pro Pass.
- Dense 27–31B: Sweeps ~5 min, Stufen-Zellen 2,2–4,6 h (Offload-Zellen dauern bis 90 min), Quality large 8–11 min.
- Volle 103 Titel ≈ 2,6 × sub40 (Judge + Kartentext).

### 4.1 Priorisierte Liste

| Prio | Was | Phase / Befehl (Besitzer startet) | geschätzte GPU-Zeit 4090 | Warum |
|---|---|---|---|---|
| ~~P0a~~ | **Erledigt am 2026-11-02:** Chat-Decider der Katalog-Curator (31b, 31b-qat, 26b-a4b, e4b) blind gescort, scorer `claude-chat` | kein GPU | 0 | Ergebnis in §1.5; keiner der Kandidaten schlägt die gepinnte 31b im Chat-Gesamtwert |
| ~~P0b~~ | **Erledigt am 2026-11-02:** Blinder Re-Score der Judge-Begründungen (MoE, 31b-qat, 31b), scorer `claude-judge-blind` | kein GPU | 0 | MoE 21,75 bestätigt, Abstand zur 31b blind 2,5 Punkte (§1.5). Am 2026-11-28 folgte der blinde Durchgang aller fünf Katalog-Läufe; `claude-judge` steht für sie jetzt auf `judge-argument-2026-11r` (§1.5). Danach kamen die vier älteren Läufe (qwen3.8, 12b, ornith, e2b) mit 31b-Anker dazu. Damit stehen alle neun gescorten Läufe auf derselben Rubrik |
| ~~P1~~ | **Erledigt am 2026-11-28** (§1.5, GPU-Block): 103 Titel für MoE und 31b, 31b-qat-KV q8/q4, untere Stufen von 12b und 26b. Offen: die KV-Schwelle gegen die Wiederholgenauigkeit | – | – | – |
| ~~(P1)~~ | **Erledigt am 2026-11-28:** MoE 26b-a4b über alle 103 Titel im Ledger (`-544` large, `-545` small) | – | – | – |
| ~~P1~~ | **Erledigt am 2026-11-29 (L1):** KV-Quality für gemma4:31b-it-qat: q8 97,5 %, q4 82,5 % (K.O.) | – | – | – |
| ~~P1~~ | **Erledigt am 2026-11-28, korrigiert am 2026-12-01 (L2):** untere Stufen gemma4:26b und gemma4:12b mit Layer-Anteil | – | – | – |
| ~~P2~~ | **gpt-oss:20b – abgehakt am 2026-11-03 (K.O. als Judge)** | f16-Durchgang gemessen, q8/q4 abgebrochen; aus der Bench-Queue genommen | ~45 min verbraucht | siehe Befund unten |
| ~~P2~~ | **qwen3.6:35b-a3b – abgehakt am 2026-11-29:** neu gemessen, schnellstes Modell im Bench, aber CUT-Flut (26–31 von 40 in f16/q8/q4); bleibt DISQUALIFIED | – | – | Seit 2026-12-01 auch ein K.O. in `matrix.degenerate` (L3) |
| **P3** | nemotron-3.5-bolt (IQ2, 22 GB) | zuerst nur `--phases sweep,perf` | ~60 min perf; Quality ~40 min (Lightning-Muster) | Lightning war CUT-lastig (25/40) und langsam; Lizenz OpenMDW |
| **P3** | EmbeddingGemma 2, sobald in Ollama (2026-12-01: noch nicht in der Registry; dort sind embeddinggemma v1, qwen3-embedding:0.6b, granite-embedding:278m) | eigener Embedding-Bench fehlt (§6, L12) | – (der Embedder läuft auf der CPU) | Mehrsprachig mit MRL; Migration ist teuer |
| **P3** | Summarizer granite4.2:8b gegen granite4.1:8b | `tournament_bench.py` (nicht hwbench) | ~1 h | Seit 2026-06 kein Qualitätsvergleich |
| **Day-Zero** | Qwen 4 | §5 | dense 27B: ~3–5 h mit Stufen bzw. ~25 min mit `--no-tiers`; MoE: ~75 min | – |
| **Backlog** | Kartentext-Vokabular (2026-12-01, Besitzer: erst vorher/nachher benchen). Live schreibt die 12b „pedestrian“ in etwa jede dritte CUT-Karte; im Bench steht es bei keinem anderen Modell (12b 7 %, sonst 0 %). „structural“ (12b 21 %, qwen3.8 70 %), „friction“ (17–34 %) und „kinetic“ (17–28 %) zeigen alle Modelle. Ursache ist der Prompt: Die Persona (`setup_wizard.CURATOR_SYSTEM_PROMPT`) gibt eine Beispielliste vor („kinetic“, „bloated“, „melodramatic“ …) und verlangt für Löschkarten „structural merits and flaws (pacing, tone, execution)“. Der Prompt für die Kartentexte (`pillars.write_monologue`) hat keine Regel „Prämisse, kein Review“ wie Regel 9 der Empfehlungs-Pitches. Geplanter Fix: Beispielliste streichen, Regel 3 auf Prämisse/Themen/Daten umstellen, eine Zeile „kein Urteil über Tempo, Struktur, Umsetzung“ im Prompt für die Kartentexte. Eine Änderung an der Persona verlangt einen Neubau von curator und pitcher (Entscheidung des Besitzers) | vorher/nachher: `run run --only gemma4:12b,gemma4:26b-a4b-it-qat --phases quality --items full --force` mit Wortzählung (Skript wie am 01.12.) und blinden Kartentext-Sheets | ~10 min GPU pro Modell und Fassung | Kartentexte urteilen über Dinge, die das Modell nicht kennt, und wiederholen sich |
| Watchlist | Kolibri-1 (wartet auf GGUF), Mistral Small 4, Qwen3.8-Flash-Next, DeepSeek V4.1-Flash | – | – | passen nicht in 24 GB oder laufen nicht in Ollama |
| **ausgeschlossen** | Muse Spark Open (Cloud-Tag) und jeder `:cloud`-Tag | – | – | Datenschutzgrenze |

**gpt-oss:20b – Befund (2026-11-03)**
- **Leistung:**
  - Ein guter 16-GB-Kandidat: 13,1 GB bei 16k, KV-Cache 25 MiB pro 1k Tokens, 176 tok/s auf der vollen Karte.
  - Ein Urteil dauert 5,1 s, mehr als doppelt so lang wie beim MoE (2,2 s).
  - Unter 16 GB bricht das Tempo stark ein: 59 tok/s auf 12 GB, 11 tok/s auf 4 GB. Der gemeldete GPU-Anteil der 12-, 10- und 8-GB-Zellen ist unplausibel.
- **Qualität:** K.O. Im large-Profil sind nur 57,5 % der Urteile gültig, das Gate erreicht 80 %. Die Grenze liegt bei 95 %.
  - 17 von 40 Urteilen (small: 19) brechen mit `output_truncated: num_predict=1200 exhausted` ab.
- **Ursache 1, bestätigt mit einem eigenen Test** (2 Jane-Doe-Fälle × 4 Varianten): gpt-oss **ignoriert `think:false`** und denkt trotzdem mit.
  - Mit `think:false`: 790–1.560 Zeichen Denk-Text, rund 440 Tokens.
  - Mit `think:"low"`: rund 180–250 Zeichen und 150–230 Tokens, doppelt so schnell.
  - Bei echter, langer Evidenz frisst das Denken das Budget von 1.200 Tokens auf.
- **Ursache 2, davon unabhängig:** In 5 von 8 Antworten steht in Pillar-Feldern nur das Label „NONE“ statt eines Satzes. Das Schema lehnt das ab, und jedes Mal wäre ein Reparatur-Turn fällig.
- **Entscheidung des Besitzers:** abgehakt. Eine Denk-Stufe pro Modell in `llm_utils` wird nicht eingebaut, gpt-oss wird nicht neu gemessen. Die Ledger-Zellen bleiben; die Matrix sortiert gpt-oss über den Judge-Wert aus, im Katalog stand es nie.
- **Lehre für Qwen 4 und andere Denk-Modelle:** Vor dem Bench zuerst `message.thinking` bei `think:false` prüfen (Checkliste §5, Schritt 4).

**Zeitfenster-Vorschlag.**
- Abend 1 (~1,5 h GPU): P1-Block mit 103-Titel-MoE, 31b-qat-KV und gemma4:12b/26b-Stufen.
- ~~Abend 2 (~1,5 h GPU): gpt-oss:20b.~~ Abgehakt am 2026-11-03, siehe Befund oben.
- Qwen 4 als eigener Abend oder über Nacht.

Jeweils gilt: Spiel aus, Curatarr aus, Ollama ohne geladenes Modell. `run.py preflight` prüft das selbst. Der Lauf muss im eigenen Terminal des Besitzers laufen, nicht als Session-Hintergrundjob (Lehre vom 2026-10-16).

---

## 5. Qwen-4-Day-Zero-Checkliste

1. **Tag prüfen (ohne GPU).**
   - `ollama show ⟨tag⟩`: Lizenz, Capabilities, `context_length`, Architektur, Expertenzahl.
   - `ollama show --template ⟨tag⟩`: Template.
   - Kein Cloud-Tag. Größe gegen §3.2 halten und Steckbrief §3.2 füllen.
2. **Kandidat eintragen.** In `tests/benchmarks/hwbench/candidates.json` direkt nach den Referenzen:
   ```json
   {"ref": "⟨qwen4:27b⟩", "role": "curator", "profiles": ["large", "small"], "why": "Qwen 4 day zero, ⟨dense/MoE⟩, ⟨GB⟩"}
   ```
   Danach `venv\Scripts\python.exe -m tests.benchmarks.hwbench.run plan --only ⟨tag⟩` ausführen (keine GPU nötig).
3. **Pull durch den Besitzer.** `run run` zieht selbst und räumt auf. Ein installierter Tag wird nie neu gezogen.
4. **Probe** (wenige Minuten GPU, Modell muss installiert sein, GPU frei):
   `venv\Scripts\python.exe -m tests.benchmarks.hwbench.run probe --model ⟨tag⟩` (bei Bedarf `--profile small`). Sie prüft:
   - **think:** `/api/chat` mit `think:false` – kommt die Antwort in `message.content`, oder denkt das Modell trotzdem? FAIL, wenn sie nur in `thinking` steht (gemma4-Falle); WARN bei ignoriertem `think:false` (gpt-oss-Falle).
   - **judge:** der Produktions-Judge auf den beiden Jane-Doe-Fixtures, mit Verfassung des Profils, `VERDICT_SCHEMA` und dem Budget des ersten Versuchs, geprüft mit `pillars._parse_verdict`. Bare labels, Abbruch und Enum-Fehler werden benannt.
   - **speed:** `/api/chat` gegen `/api/generate`.
   - **language:** der echte Chat-Prompt (`chat_prompt.build_system_prompt`) mit einer deutschen Frage.
   - **system:** Eine System-Nachricht verlangt ein Codewort. Wird sie befolgt? (Ohne System-Rolle käme die Verfassung nie beim Judge an.)
   - **info:** Fähigkeiten, Kontextlänge, Renderer.

   Ergebnis als PASS/WARN/FAIL, gespeichert unter `hwbench_data/probes/`. Verweigert, solange ein Bench auf :11435 läuft oder die GPU belegt ist. Erst bei PASS (oder einer verstandenen WARN) folgt Schritt 5.
5. **Bench.**
   `run run --only ⟨tag⟩ --kv-quality` mit sweep, perf (Fit-Target-Stufen) und quality sub40, large und small.
   Danach die NAS-Messung: `run run --only ⟨tag⟩ --remote … --remote-ssh …` (nur perf).
   Bei Finalisten zusätzlich `--items full` (103 Titel).
6. **Score-Durchgang** (ohne GPU, blind mit den Amtsinhabern; seit 2026-11-14 alles über die CLI, `hwbench/scoring.py`):
   - **Sheets:** `run score-sheets --refs gemma4:31b-it-qat,gemma4:26b-a4b-it-qat,⟨tag⟩ --kind mono|chat|judge` oder genau bestimmte Läufe mit `--runs id,id,id`.
     - Die Labels sind gemischt, die Lauf-IDs stehen nur in `legend.json` neben den Chunks.
     - Jeder Chunk beginnt mit den Achsen-Definitionen seiner Rubrik.
   - **Eintragen:** `run record-scores --csv …/chunk_*.csv`.
     - Art und Rubrik ergeben sich aus den Spalten, der Scorer hat einen Standard pro Art: mono → `claude` (5-axis-2026-08), chat → `claude-chat` (chat-2026-05, Multi-Turn /35), judge → `claude-judge` (judge-argument-2026-11r).
     - Ein Score einer **anderen** Rubrik unter demselben Scorer wird nicht ersetzt, außer mit `--replace`. Damit ist die Falle vom 2026-11-02 zu: Chat-Scores unter `claude` hätten die Kartentext-Scores derselben Lauf-ID gelöscht.
   - **Achtung Matrix:** Die Judge-Scores in der Matrix (`claude-judge`) stammen noch aus der alten Rubrik vom 20.10. Ein neuer Judge-Score unter `claude-judge` braucht deshalb `--replace` und gehört dann für alle Matrix-Modelle in denselben blinden Durchgang. Sonst mischen sich die Rubriken; die neue fällt etwa 1,1 Punkte großzügiger aus. Ohne diesen Gesamt-Durchgang: `--scorer claude-judge-blind`.
   - Scoring in der Claude-Session ist freigegeben (U1); Sheets und CSVs bleiben lokal.
7. **CSV-Zeile.** `model_baselines.csv` bekommt eine Zeile mit `verdict_role` ohne „DISQUALIFIED“. Für die Pitcher-Rolle muss „pipeline“ darin stehen (`tests/test_model_catalog.py`).
8. **Katalog-Eintrag.** `src/services/model_catalog.py` → `CURATOR_MODELS` bzw. `PITCHER_MODELS`, mit `verified: True` nur bei vorhandener CSV-Zeile. `test_model_catalog` verlangt, dass jedes Matrix-Modell im Katalog steht und jedes empfohlene ein Jane-Doe-Beispiel hat.
9. **Matrix-Export.** `run matrix --export` (gefiltert auf `CURATOR_MODELS`), dann `run examples --only ⟨tag⟩` (Jane Doe → `curator_examples.json`, `docs/CURATOR_EXAMPLES.md`), dann `python tests/run_all.py --for src/services/model_catalog.py`.
10. **Bake durch den Besitzer.**
    - `.env` `BASE_CURATOR_MODEL` (oder `PC_BASE_*`) setzen.
    - `python build_models.py --suggest 16`, dann `--host main` bzw. `--host pc`, dann `--check`.
    - Setup-Mini-Benchmark im Wizard auf NAS und PC.
11. **Entscheidung durch den Besitzer.** Ein Swap braucht einen Sieg bei Q (0,6·J + 0,4·K) **und** im Chat bei grünem Gate (Runbook). Gewinnt das Modell nur im Judge, kommt die Pitcher-Option in Frage.

---

## 6. Offene Messlücken

| # | Lücke | Wirkung | Vorschlag |
|---|---|---|---|
| ~~L1~~ | **Erledigt 2026-11-29.** KV-Quality auf einer Ollama-Version für alle Katalog-Modelle, dazu je ein f16-Wiederholungs-Paar. Wiederholgenauigkeit: dichte gemma4 (31b-qat, 26b, e4b) 100 %, MoE 92,5 % (large) / 95 % (small). q8 gegen f16: 31b-qat 97,5, MoE 85,0, 26b 92,5–97,5, e4b 95 %; q4: 31b-qat 82,5 (K.O.), MoE 85,0, qwen3.8 70 (K.O.). Regeln (Besitzer): KV-Grenze relativ = min(90 %, Wiederholgenauigkeit − 7,5) (`matrix.KV_REPEAT_MARGIN`); q4 schlägt q8 desselben Modells nur bei ≥ 15 % mehr Tempo (`matrix.KV_PRECISION_GAIN`). Export vom 2026-11-29: alle Stufen wie am 28.11. (MoE q8 auf 4/8–20 GB, f16 auf 6 GB, 31b-qat f16 auf 24 GB) | – | – |
| ~~L2~~ | **Erledigt am 2026-12-01, ohne GPU.** Die 100 % der 12b auf 4 GB waren ein Lesefehler: Seit Ollama 0.40.19 lädt gemma4:12b (wie die neuen gemma4:26b-Gewichte) ein MTP-Draft-Modell mit 423 M Parametern **nach** dem Hauptmodell, und `perf.gpu_layers` las dessen „offloaded 5/5“. Jetzt zählt die Zeile mit den meisten Schichten. 75 Zellen aus den Server-Logs nachgelesen (Zuordnung über die Ladezeit, Sicherung `bench_ledger_before_l2_reparse*.json`). 12b: 2 / 29–33 / 57–65 / 88–96 / 100 % auf 4 / 6 / 8 / 10 / 12 GB. Folge im Export: kein Pitcher mehr auf 4 GB (8,5–10,3 tok/s), auf 8 GB eine andere Zelle. Bei gemma4:26b bleibt der Anteil gleich (31/31). **Neu offen:** Bei MoE mit ausgelagerten Experten (qwen3.6:35b-a3b, gpt-oss:20b, 29 Zellen) stehen alle Schichten auf der GPU, ein Teil der Gewichte aber im RAM (VRAM 25–74 % der vollen Karte). Der Layer-Anteil 100 % überspringt dann die Tempo-Prüfung. Beide Modelle sind K.O.; besser wäre der Anteil aus den Puffergrößen (`CUDA0 model buffer` gegen `CUDA_Host`) | – | Puffergrößen beim nächsten GPU-Block mitschreiben |
| ~~L3~~ | **Erledigt am 2026-12-01.** `matrix.degenerate`: mehr als die Hälfte CUT ist ein K.O. (`MAX_CUT_SHARE` 0,5). Referenz 20–26 %, Katalog höchstens 38 %, die Fluten lagen bei 60–80 %. `matrix.quality_ko` fasst Gate, Judge und Verteilung zusammen; `run.py` überspringt damit KV-Durchgänge (und deren Download) hinter einem K.O. des f16-Laufs, außer bei `--kv-quality`. Der Mini-Benchmark des Setups misst nur Tempo und Schema auf zwei erfundenen Titeln, eine Verteilung ist dort nicht prüfbar. Matrix unverändert. | – | – |
| L4 | Chat-Decider-Fälle: die vier Katalog-Curator sind gescort (2026-11-02, n = 9, ein Lauf je Modell); alle anderen Läufe nicht. Chat fließt nicht in die Matrix ein. | Bei n = 9 und Temperatur 0,7 ist das Ranking nicht belastbar | Zweiter Chat-Lauf je Finalist (Streuung messen); entscheiden, ob Chat in die Matrix-Wertung soll |
| L5 | Erledigt am 2026-11-28 für MoE und 31b; nicht gescort, Wiederholgenauigkeit 85–87,5 % (§1.5). Früher: keine 103-Titel-Läufe im Ledger | Die sub40-Streuung ist unbekannt (BEST_TIE 0,25) | P1 |
| ~~L6~~ | **Gebaut am 2026-11-14:** `score-sheets --kind judge` und `--runs`, blinde Labels für alle Arten, `record-scores` mit Rubrik aus den Spalten, Standard-Scorer pro Art und Schutz gegen Rubrik-Mischung (`hwbench/scoring.py`, Regeln in `tests/test_hwbench.py`) | Probelauf auf den drei Matrix-Läufen: 40 Titel in 4 Chunks, der Schutz meldet die alte Rubrik vom 20.10. | Entscheiden, ob alle Matrix-Modelle unter `claude-judge` blind neu bewertet werden (siehe Schritt 6) |
| ~~L7~~ | **Gebaut am 2026-11-14:** `run probe --model ⟨tag⟩` (hwbench/probe.py, Regeln in `tests/test_hwbench.py`) | Live geprüft am 2026-11-14: gemma4:26b-a4b-it-qat besteht alle 6 Checks (157 tok/s chat und generate). Die Gegenprobe granite4.1:8b als Judge fällt am Schema durch (nackte Labels „NONE“), wie erwartet. Der erste Template-Check war falsch: gemma4 und qwen3.8 rendern über eingebaute Renderer, ihr Template ist nur ein Platzhalter. Ersetzt durch einen Verhaltenstest der System-Nachricht. | – |
| ~~L8~~ | **Erledigt am 2026-12-01, ohne GPU.** Die Erwartungen stammen aus der 3-Pillar-Zeit. Unter der 4-Pillar-Verfassung bestätigt die Referenz alle fünf: gemma4:31b 15 von 15, 31b-qat 21 von 21. Sie bleiben ein Bericht und kein K.O. Zwei der fünf Fälle trifft fast jedes Modell. Die Fehler, die zählen, sind schon K.O.: Das small-MoE stuft den aufgegebenen Anime als STAGNANT statt CUT ein, und das ist dieselbe „nie CUT“-Schwäche wie in L3. Ein anderes Muster ist kein K.O.: Das large-MoE vergibt bei einem der beiden HARD_KEEP-Fälle KEEP_WITH_FLAG (27 von 27). | – | – |
| ~~L9~~ | **Entschieden am 2026-12-01 (Besitzer): 256 MiB bleiben.** Eine Empfehlung soll auf der echten Karte sicher laden. Aus dem Ledger: 115 Stufenzellen liegen über der simulierten Karte, 68 davon bis 256 MiB, 27 bei 257–384, 3 bei 385–512, 17 bei 513–1024 (fast alle gemma4:26b). Bei 384 oder 512 MiB ändern sich zwei Stufen: 6 GB MoE f16 → q8, und 20 GB 31b-qat q8 statt MoE (Zelle 334 MiB über der Karte, 90 % auf der GPU), dann ohne Pitcher. Bei 768/1024 kommen 26b-Alternativen auf 12/16 GB dazu | – | Begründung: Ein Überlauf heißt auf einer echten Karte Spill in den RAM (Windows) oder ein Ladefehler (Linux). Die 20-GB-Zelle lag zusätzlich schon zu 10 % im RAM |
| L10 | Die Fit-Simulation reserviert 1,5 GB Desktop; ein Headless-NAS hält mehr (MoE dort ~100 % statt 87 %) | 16-GB-Pakete sind konservativ | `--desktop-reserve` für eine Linux-Simulation, oder NAS-perf als Wahrheit |
| L11 | Quality nur lokal unter Ollama 0.40.4; der NAS läuft auf 0.40.13 | Mögliche Template- oder Parser-Drift | Referenzlauf nach dem Ollama-Update |
| L12 | Embedding und Summarizer ohne aktuelle Qualitätsmessung. **2026-12-01: beide Benches gebaut** (§1.5: `summarizer_bench.py`, `embed_bench.py`), Basislinie nomic gemessen | Kandidaten noch nicht gemessen | Embedding gemessen (§1.5): embeddinggemma klar vorn, Wechsel = Migration plus neue Kalibrierung, Entscheidung des Besitzers. Summarizer granite4.1 gegen 4.2 im nächsten GPU-Block (granite4.2:8b ist gezogen) |
| L13 | Reparaturkosten fließen nicht in s/Urteil ein (MoE mit 45 % Reparatur) | NAS-Tempo wird überschätzt | `judge_repaired_pct` als Perf-Faktor ausweisen |
| L14 | ~~Gewichtung Tempo gegen Qualität~~ **Entschieden 2026-11-05:** „Qualität muss stimmen, Tempo sollte passen; wenn ich den Text in normaler Geschwindigkeit nicht lesen kann, wirkt es unsauber.“ Umgesetzt als `matrix.MIN_GEN_TOK_S` 6 → 12 tok/s (Lesetempo ~5–6 tok/s, doppelter Puffer). | Matrix neu exportiert: alle Empfehlungen gleich, es fallen nur die Alternativen gemma4:31b bei 16 GB (6,1 tok/s) und 20 GB (9,3 tok/s) weg | erledigt |

---

## 7. Unklarheiten (bitte entscheiden statt raten)

- **U1 – Scoring und Datenschutz. Entschieden am 2026-11-02 vom Besitzer: „wie bisher“.** Die Judge-, Kartentext- und Chat-Artefakte (`runs/*/*.jsonl`, Score-Sheets) dürfen zum Scoren in einer Claude-Entwicklungssession gelesen werden, so wie bei den Scores vom 2026-10-19/20. Die Grenze gilt unverändert für die Evidence-Snapshots selbst: nie committen, nie zitieren, nie verschicken. Score-Sheets und Score-CSVs bleiben lokal unter `hwbench_data/scoring/` (gitignored), Titel kommen in kein committetes Dokument. P0a, P0b und Schritt 6 sind damit frei.
- **U2 – Filter für degenerierte Urteile.** Der Besitzer am 2026-11-05: „0 CUT ist unrealistisch; K.O. weiß ich nicht, kommt drauf an, wie hart uns das einschränkt.“ Nachgerechnet: Es kostet nichts. Die 0-CUT-Läufe (gemma4:26b small, 26b-a4b-it-qat small, granite4.2:8b/3b small) stehen in keinem Paket. Alle Empfehlungen nutzen das MoE im large-Profil (9 CUT auf 40), die e4b-Alternative hat 14. Deshalb als K.O. in `matrix.degenerate` eingebaut (ab 20 Urteilen); der Export bleibt dadurch unverändert. Zurückdrehen ist eine Zeile, falls der Besitzer doch nur ein Flag will.
- **U3 – qwen3.6:35b-a3b.** Der Besitzer am 2026-11-05: „neu messen, warum nicht.“ Steht jetzt in `candidates.json` (Befehl siehe P2). Bis es besteht, bleibt es im Katalog DISQUALIFIED.
- **U4 – Qwen 4.** Es gibt keine bestätigten Open Weights und kein Datum. Der 27B-Tier ist nur aus Drittberichten bekannt. Der Slot bleibt leer, bis eine Modellkarte existiert.
- **U5 – Größenangaben.** Größen von gpt-oss:20b, Bolt und EmbeddingGemma 2 in Ollama stammen aus Sekundärquellen und müssen gegen `ollama show` geprüft werden.

---

## Quellen

Repo: `tests/benchmarks/bench_ledger.json` (gitignored, Main-Checkout), `tests/benchmarks/hwbench/{run,matrix,quality}.py`, `candidates.json`, `BENCHMARK_RUNBOOK.md`, `model_baselines.csv`, `curator_ab_2026-08_REPORT.md`, `src/services/{model_matrix.json,model_catalog.py,setup_minibench.py,llm_utils.py,pillars.py,recommendations_engine.py}`, `tests/test_model_catalog.py`, `build_models.py`.

Web (abgerufen am 2026-11-02):
- [Qwen 4: what Alibaba has said](https://www.orcarouter.ai/blog/qwen-4) · [Qwen 4 Release Date: Confirmed vs Rumored](https://techpilot.ai/qwen-4-release-date/) · [Yotta Labs: Qwen 4 27B](https://www.yottalabs.ai/post/qwen-4-27b-release-date-specs-hardware-what-is-known-2026)
- [Qwen3.8 GitHub](https://github.com/QwenLM/Qwen3.8) · [Qwen 3.8 sizes & Ollama](https://www.systemdesign.academy/explained/qwen-3-8)
- [NVIDIA Nemotron-3.5-Bolt 24GB GGUF](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB-GGUF) · [Bolt on 24 GB with Ollama](https://smartscope.blog/en/blog/nemotron-3-5-bolt-24gb-gpu-compatibility-ollama-2026/)
- [Aleph-Alpha/Kolibri-1](https://huggingface.co/Aleph-Alpha/Kolibri-1)
- [Introducing gpt-oss](https://openai.com/index/introducing-gpt-oss/) · [gpt-oss analysis 2026](https://frankx.ai/blog/gpt-oss-analysis-2026)
- [Mistral Small 4](https://www.mindstudio.ai/blog/what-is-mistral-small-4) · [Mistral Small 4 sovereign AI](https://vucense.com/ai-intelligence/open-source-ai/mistral-small-4-european-sovereign-ai/)
- [DeepSeek V4.1-Flash (unsloth)](https://unsloth.ai/docs/models/deepseek-v4.1-flash)
- [EmbeddingGemma 2](https://www.llmreference.com/model/embeddinggemma-2)
- [IBM releases Granite 4.2](https://datanorth.ai/news/ibm-releases-granite-4-2)
- [Ollama (Wikipedia)](https://en.wikipedia.org/wiki/Ollama) · [Ollama releases index](https://releases.sh/ollama) · [Best Ollama Models Oct 2026](https://www.morphllm.com/best-ollama-models) · [Best Ollama Models Nov 2026](https://localaimaster.com/blog/best-ollama-models)
- [July 2026 AI releases](https://www.analyticsvidhya.com/blog/2026/07/july-2026-ai-models-releases/) · [LLM release timeline 2026](https://llmgateway.io/timeline/2026)
