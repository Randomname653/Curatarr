"""A service's refusal reaches the UI in its language.

Routers handed ``str(e)`` of a service's ValueError / RuntimeError straight
into an English HTTPException (the model switches in the bell,
the media server switch, setup, model updates, Shoko pins, the arr add).
Now a service raises ``i18n.keyed(ValueError, "err.x")``: the same type
and the same English text for its callers and the log, plus the key, and
the router answers ``UserError.of(status, e, "err.frame")`` - the
service's own key, or the frame with the technical text inside it.

    python tests/test_i18n_router_errors.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

from src.services import i18n  # noqa: E402
from src.services.i18n import UserError, keyed, said_text  # noqa: E402

# ── keyed exceptions and texts ──────────────────────────────────────────────
e = keyed(ValueError, "err.shoko.pin_episode")
check("a keyed refusal is still the type its callers catch", isinstance(e, ValueError))
check("and reads in English for them and the log", str(e) == i18n.t("err.shoko.pin_episode"))
u = UserError.of(422, e, "err.shoko.pin_refused")
check("the router answers with the service's own key", u.key == "err.shoko.pin_episode")
check("in the reader's language", u.body("de")["detail"] == i18n.t("err.shoko.pin_episode", "de")
      and u.body("de")["detail"] != u.body("en")["detail"])
check("with the status the router picked", u.status_code == 422)

u = UserError.of(502, RuntimeError("bake x: HTTP 500"), "err.modelupd.failed")
check("an exception without a key: the frame, the technical text inside it",
      u.key == "err.modelupd.failed" and u.values == {"error": "bake x: HTTP 500"})
check("the frame is translated, the detail stays",
      u.body("de")["detail"] == i18n.t("err.modelupd.failed", "de", error="bake x: HTTP 500"))
u = UserError.of(502, RuntimeError(), "err.modelupd.failed")
check("an empty exception text: its type name", u.values["error"] == "RuntimeError")

w = keyed(RuntimeError, "err.switch.node_busy", host="Desktop")
check("values fill the English text", str(w) == i18n.t("err.switch.node_busy", host="Desktop")
      and "Desktop" in str(w))
check("and travel with the key", UserError.of(409, w, "err.switch.refused").values == {"host": "Desktop"})
job = i18n.spec("task.search_model.name", model="m")
w = keyed(RuntimeError, "err.switch.job_busy", job=job)
check("a value may be a spec: read in the reader's language",
      UserError.of(409, w, "err.switch.refused").body("de")["detail"]
      == i18n.word(i18n.spec("err.switch.job_busy", job=job), "de"))

s = said_text("err.setup.resolve_timeout", host="nas.example")
check("a keyed reason is still a string", isinstance(s, str) and "nas.example" in s and bool(s))
u = UserError.of(422, s, "err.setup.address_refused", field="sonarr_url")
check("a keyed reason answers by its own key", u.key == "err.setup.resolve_timeout")
u = UserError.of(422, "plain words", "err.setup.address_refused", field="sonarr_url")
check("a plain reason: the frame with the field",
      u.values == {"error": "plain words", "field": "sonarr_url"})

# ── the services raise by key ───────────────────────────────────────────────
from src.services import shoko_pins  # noqa: E402

for kwargs, key in (({"series_title": ""}, "err.shoko.pin_title"),
                    ({"action": "nope"}, "err.shoko.pin_action"),
                    ({"action": "link", "anidb_id": None}, "err.shoko.need_anidb"),
                    ({"from_episode": -1}, "err.shoko.pin_episode")):
    args = {"series_title": "Series A", "season": 1, "action": "skip", **kwargs}
    try:
        shoko_pins.set_pin(args.pop("series_title"), args.pop("season"), args.pop("action"), **args)
        got = None
    except ValueError as err:
        got = getattr(err, "i18n", {}).get("i18n")
    check(f"a Shoko pin refusal names {key}", got == key, got)

# ── an arr's "no" to an add ─────────────────────────────────────────────────
from src.routers.library import _add_error  # noqa: E402
from src.services.arr_client import ArrHTTPError  # noqa: E402

check.table("an arr's refusal of an add, by key", [
    ("already there", 400, '[{"errorMessage": "This movie has already been added"}]',
     (409, "err.arr.add_exists")),
    ("a refused key", 401, "", (502, "err.arr.add_key_rejected")),
    ("unknown title", 404, "", (404, "err.arr.add_unknown")),
    ("refused with a reason", 400, '[{"errorMessage": "Root folder is missing"}]', (422, "err.arr.add_refused")),
    ("refused without one", 400, "", (422, "err.arr.add_refused_http")),
    ("an outage", 503, "", (502, "err.arr.add_failed_http")),
], lambda status, body: (lambda u: (u.status_code, u.key))(_add_error("radarr", ArrHTTPError(status, body))))
check("the service name is written the way the UI shows it",
      _add_error("radarr", ArrHTTPError(404, "")).values == {"service": "Radarr"})

# ── the search model's undo, and a job that cannot run now ──────────────────
from src.routers.setup import _undo_refusal  # noqa: E402

check.table("why an undo could not", [
    ("nothing recorded", "no_previous_profile_recorded", "err.switch.undo_no_previous"),
    ("already back", "already_on_previous_profile", "err.switch.undo_already"),
    ("anything else", "eval_gate", "err.switch.undo_failed"),
    ("no reason", None, "err.switch.undo_failed"),
], lambda r: _undo_refusal(r).key)

for code in ("already_running", "not_runnable", "job_not_found", "job_paused"):
    check(f"the run-now refusal {code} has its text in every language",
          all(f"err.tasks.{code}" in i18n.dictionary(lang) for lang in i18n.LANGUAGES))

check.done()
