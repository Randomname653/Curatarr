"""Activity texts by key: a run names its name, its log lines
and its summary as dictionary specs (services/i18n.spec); the server keeps
the English for the log, the no-op test and the custodian, and the browser
draws the spec in the UI language (activity.js localiseRun, i18n.js word).

    python tests/test_activity_i18n.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import re
import shutil
import subprocess
from pathlib import Path

from _i18n_js import i18n_js

from src.services.i18n import category, dictionary, joined, num, spec, t, word
from src.services.task_monitor import TaskMonitor

ROOT = Path(__file__).resolve().parents[1]

# ── word(): the shape both sides read ───────────────────────────────────────
s = spec("task.arr.cat_done", cat=category("movie"), n=3, count=num(3), done=num(5000), total=num(12000))
check("a spec reads in English with its values filled, counts grouped",
      word(s, "en") == "Movies done (3 proposals) — 5,000/12,000", word(s, "en"))
check("... and in German, counts grouped the German way",
      word(s, "de") == "Filme fertig (3 Vorschläge) – 5.000/12.000", word(s, "de"))
check("n picks the plural form",
      word(spec("task.orphans.found", n=1), "en") == "1 orphaned section found"
      and word(spec("task.orphans.found", n=2), "en") == "2 orphaned sections found")
check("a list is parts in a row, plain text passes through",
      word([spec("task.complete"), "|", "x.db: ok"], "en") == "Complete | x.db: ok")
check("an unknown category stays as it came", category("podcast") == "podcast")

# ── task_monitor keeps English and hands out the spec ───────────────────────
tm = TaskMonitor()
tm.persist = False
a = tm.create(spec("job.db_backup"), "maintenance")
tm.start(a)
tm.update(a, message=spec("task.upgrade.running", n=4, count=num(4)))
tm.update(a, message="plain English from an exception")
tm.done(a, spec("task.complete"))
d = a.to_dict()
check("the name is English, its spec rides along",
      d["name"] == "DB backup" and d["name_i18n"] == {"i18n": "job.db_backup"}, d["name"])
check("a log line keeps its spec; plain text has none",
      d["logs"][0]["msg"] == "Upgrading 4 provisional rows" and d["logs"][0]["i18n"]["i18n"] == "task.upgrade.running"
      and "i18n" not in d["logs"][1], d["logs"])
check("a generic done hands the summary to the last informative line, spec and all",
      d["summary"] == "plain English from an exception" and d["summary_i18n"] is None, d)

b = tm.create("English name", "maintenance")
tm.start(b)
tm.update(b, message=spec("task.upgrade.running", n=2, count=num(2)))
tm.done(b, spec("task.partial"), partial=True)
db = b.to_dict()
check("a generic partial picks the earlier line WITH its spec",
      db["summary"] == "Upgrading 2 provisional rows"
      and db["summary_i18n"]["i18n"] == "task.upgrade.running" and db["outcome"] == "partial", db)
check("a plain-text name has no spec", db["name_i18n"] is None)

c = tm.create("x", "maintenance")
tm.start(c)
tm.done(c, spec("task.upgrade.none"))
check("the no-op test reads the English of a spec", c.is_noop)

e = tm.create("x", "maintenance")
tm.start(e)
tm.error(e, spec("task.backup.bad_snapshot"))
de = e.to_dict()
check("a worded failure: error and summary English, summary spec set",
      de["error"] == de["summary"] == t("task.backup.bad_snapshot")
      and de["summary_i18n"] == {"i18n": "task.backup.bad_snapshot"}, de)

f = tm.create("x", "maintenance")
tm.start(f)
tm.cancel(f.id)
tm.done(f, spec("task.orphans.found", n=3))
df = f.to_dict()
check("a cancel says so by key, and a done after it keeps the cancel in front",
      df["summary"] == "Cancelled — 3 orphaned sections found"
      and df["summary_i18n"]["i18n"] == "task.cancelled_with"
      and any(l.get("i18n", {}).get("i18n") == "task.cancelled" for l in df["logs"]), df)

entry = tm._entry(a)
check("a history entry carries the specs (stored with the run)",
      entry["name_i18n"] == {"i18n": "job.db_backup"} and "summary_i18n" in entry
      and json.loads(json.dumps(entry)) == entry)

g = tm.create(spec("task.taste.vector", cat=category("movie")), "taste")
tm.rename(g, spec("task.taste.vector_embedding", cat=category("movie")))
check("a renamed card keeps English and spec in step",
      g.name == "Taste vector: Movies — embedding"
      and g.to_dict()["name_i18n"]["i18n"] == "task.taste.vector_embedding", g.name)
cats = joined([category("movie"), category("show")])
check("a joined list reads item by item, in each language",
      word(cats, "en") == "Movies, TV Shows" and word(cats, "de") == "Filme, Serien",
      (word(cats, "en"), word(cats, "de")))

old = tm.create("y", "maintenance")
tm.start(old)
tm.done(old, "Partial — continues next tick")
check("the older partial wording still counts as partial", old.partial)

# ── job names: the dictionary says what the code calls them ────────────────
from src.services import data_custodian as dc  # noqa: E402
from src.services.activity import job_name  # noqa: E402

reg = dc._registry()
off = [(x.job_id, x.label, word(dc.label_spec(x), "en")) for x in reg if word(dc.label_spec(x), "en") != x.label]
check("every maintenance task has job.<id> and its English is the task's label", not off, off)
sched_ids = set(re.findall(r'\bid="([a-z_]+)"', (ROOT / "src/services/scheduler.py").read_text(encoding="utf-8")))
missing = sorted(i for i in sched_ids if f"job.{i}" not in dictionary("en"))
check("every scheduler job has job.<id>", len(sched_ids) > 8 and not missing, missing)
check("a scheduler job's English name comes from the dictionary",
      job_name("data_custodian", "Data custodian tick (debt-based maintenance)") == "Maintenance run"
      and job_name("no_such_job", "Registered") == "Registered")
keys = [k for k in dictionary("en") if k.startswith(("job.", "task."))]
check("every job./task. key is in the German dictionary too",
      len(keys) > 100 and all(k in dictionary("de") for k in keys),
      [k for k in keys if k not in dictionary("de")])

# ── the browser draws the same words ────────────────────────────────────────
node = shutil.which("node")
if node:
    # the function itself, run under node (not a grep: nothing is asserted on its text)
    act = (ROOT / "frontend/js/activity.js").read_text(encoding="utf-8")
    body = re.search(r"export function localiseRun\(r\) \{.*?\n\}\n", act, re.S).group(0).replace("export ", "")
    sample = {"name": "DB backup", "name_i18n": {"i18n": "job.db_backup"},
              "summary": "x", "error": "x", "summary_i18n": spec("task.backup.bad_snapshot"),
              "logs": [{"msg": "a", "i18n": s}, {"msg": "plain"}, {"msg": "b", "i18n": joined([category("movie"), category("show")])}],
              "steps": [{"name": "s", "name_i18n": spec("job.plex_sync", server="Plex")}]}
    harness = i18n_js("de") + "const loc = () => 'de-DE';\n" + body + "\nconst r = localiseRun(%s);\nconsole.log(JSON.stringify(r));\n" % json.dumps(sample)
    out = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8")
    r = json.loads(out.stdout or "{}")
    check("localiseRun draws name, summary, error, log lines and steps in German",
          r.get("name") == "Datenbank-Backup" and r.get("summary") == word(spec("task.backup.bad_snapshot"), "de")
          and r.get("error") == r.get("summary") and r["logs"][0]["msg"] == word(s, "de")
          and r["logs"][1]["msg"] == "plain" and r["logs"][2]["msg"] == word(joined([category("movie"), category("show")]), "de")
          and r["steps"][0]["name"] == "Plex-Abgleich", out.stdout + out.stderr)
else:
    print("  (node not installed - the browser half unchecked)")

check.done()
