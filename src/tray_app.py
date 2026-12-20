"""
Curatarr — system-tray launcher (Windows, no console).

Entry: double-click ``curatarr_tray.pyw`` in the repo root (runs under
pythonw.exe via the .pyw file association) or the "Start with Windows"
shortcut the tray menu can create. start.bat remains the DEV entry
(console + hot reload); this launcher never uses --reload.

Thread layout (deliberate):
  - MAIN thread: pystray ``icon.run()`` — the Win32 notification-area icon
    wants a stable message-pump-owning thread.
  - WORKER thread: uvicorn ``Server.serve()`` on its own asyncio loop.
    uvicorn >= 0.48 skips signal-handler installation automatically when
    not on the main thread; stopping is done via ``server.should_exit``
    (thread-safe plain bool polled by uvicorn's tick), never via signals.

Shutdown paths all converge on ``_initiate_stop()``:
  tray menu Shutdown / Restart, the web UI's /api/system/shutdown via
  ``shutdown_bridge.register``, and a Windows logoff / shutdown via the
  hidden session window (``_install_endsession_hook``, which also holds the
  session open until the teardown is done) — each sets the SSE-release event
  (loop.call_soon_threadsafe) and flips ``server.should_exit``. uvicorn then
  drains connections and runs the FULL lifespan teardown (memory flush,
  scheduler stop, sync-guard release) before serve() returns; the worker's
  ``finally`` stops the tray icon and main exits (or re-execs on Restart).
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from src.paths import DATA_DIR, LOG_DIR, ROOT
from src.services.i18n import pick_language, t, word

def _windows_language() -> str:
    """The Windows display language the tray speaks (en where the UI has no
    dictionary for it): the tray runs before any user signs in."""
    try:
        import locale
        return pick_language(locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), ""))
    except Exception:  # noqa: BLE001 - not Windows, or no answer: English
        return "en"


LANG = _windows_language()


def _tr(key: str, **values) -> str:
    """``key`` in the tray's language (frontend/i18n, tray.*)."""
    return t(key, LANG, **values)


logger = logging.getLogger("curatarr.tray")

_MUTEX_NAME = "Local\\CuratarrTray"
_STARTUP_LNK = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows"
                / "Start Menu" / "Programs" / "Startup" / "Curatarr.lnk")
_CREATE_NO_WINDOW = 0x08000000


# ── brand icon ────────────────────────────────────────────────────────────────

_TRAY_PREFS = DATA_DIR / "tray.json"


def _classic_icon(_item=None) -> bool:
    """The tray's own icon choice (its menu), apart from the browser's."""
    try:
        return json.loads(_TRAY_PREFS.read_text(encoding="utf-8")).get("icon") == "classic"
    except (OSError, ValueError, AttributeError):
        return False


def _toggle_classic_icon(icon, _item):
    classic = not _classic_icon()
    try:
        _TRAY_PREFS.parent.mkdir(parents=True, exist_ok=True)
        _TRAY_PREFS.write_text(json.dumps({"icon": "classic" if classic else "modern"}), encoding="utf-8")
    except OSError as e:
        logger.warning("Tray icon choice not saved: %s", e)
    icon.icon = _brand_icon(64)


# The brand's colours (frontend/css/app.css --brand-*): the web logo's
# diamond flares ruby while a model is at work, and so does the tray's. The
# modern mark's diamond is the pale one; the classic mark draws its C body
# pale and its diamond white.
_AMBER, _DIAMOND, _SPARK, _RUBY = (239, 176, 44), (255, 227, 164), (255, 255, 255), (230, 44, 51)


def _ruby_diamond(img, target=_DIAMOND):
    """The mark with its diamond in ruby: every pixel nearer ``target`` (the
    diamond's colour) than any other brand colour, its alpha kept."""
    def d(a, b):
        return sum((x - y) ** 2 for x, y in zip(a, b))
    others = [c for c in (_AMBER, _DIAMOND, _SPARK) if c != target]
    img = img.copy()
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if a and all(d((r, g, b), target) < d((r, g, b), o) for o in others):
                px[x, y] = (*_RUBY, a)
    return img


def _grey(img):
    """The mark in grey, its alpha kept: the node is paused."""
    alpha = img.getchannel("A")
    grey = img.convert("L").convert("RGBA")
    grey.putalpha(alpha)
    return grey


def _brand_icon(size: int = 64, working: bool = False, paused: bool = False):
    """The Curatarr mark (assets/brand/curatarr-mark.png, or the classic one
    when the tray menu says so) as a PIL image; ``working``: its diamond in
    ruby; ``paused``: all grey ("Stop working"). A missing file falls back to
    a flat amber (ruby, grey) disc, so the tray still starts."""
    from PIL import Image, ImageDraw

    src = ROOT / "assets" / "brand" / ("curatarr-mark-classic.png" if _classic_icon()
                                       else "curatarr-mark.png")
    try:
        img = Image.open(src).convert("RGBA").resize((size, size), Image.LANCZOS)
        if paused:
            return _grey(img)
        return (_ruby_diamond(img, _SPARK if _classic_icon() else _DIAMOND)
                if working else img)
    except OSError:
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        fill = (128, 128, 128) if paused else (_RUBY if working else _AMBER)
        ImageDraw.Draw(img).ellipse([2, 2, size - 3, size - 3], fill=(*fill, 255))
        return img


# ── single-instance guards ────────────────────────────────────────────────────

def _acquire_mutex():
    """Named mutex; returns handle or None when another tray instance owns it."""
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if ctypes.windll.kernel32.GetLastError() == 183:   # ERROR_ALREADY_EXISTS
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
        return None
    return handle


def _port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.75):
            return True
    except OSError:
        return False


# ── preflight ─────────────────────────────────────────────────────────────────

def _preflight_deps() -> bool:
    """Bring the interpreter up to requirements.txt BEFORE anything is
    imported: the tray serves in-process, so a half-installed package is a
    crash a minute later, not a warning. A missing or drifted pin runs pip
    for this interpreter (the tray pulls, like
    start.bat does). The import probe below stays as the last word."""
    try:
        from src.deps_check import check, install
        rep = check()
        if not rep.clean:
            logger.warning("Dependencies off: %s — running pip.", "; ".join(rep.lines()))
            if install():
                logger.info("pip done: %s", check().summary())
            else:
                logger.error("pip failed; continuing with what is installed.")
    except Exception as e:  # noqa: BLE001
        logger.warning("Dependency check skipped: %s", e)
    # The tested install (lock/requirements.txt): raise what fell below it,
    # let the lock follow this interpreter. Never lowers anything.
    try:
        from src.deps_lock import apply as _lock_apply
        _lock_apply(log=logger.info)
    except Exception as e:  # noqa: BLE001
        logger.warning("Lock step skipped: %s", e)
    try:
        import importlib
        for mod in (
            "fastapi", "uvicorn", "sqlalchemy", "chromadb",
            "pydantic_settings", "apscheduler", "psutil",
            "PIL", "pystray", "jwt",
        ):
            importlib.import_module(mod)
        return True
    except Exception as e:
        logger.error("Dependency preflight failed on %s: %s", sys.executable, e)
        ctypes.windll.user32.MessageBoxW(
            None, _tr("tray.deps_missing", error=e, interpreter=sys.executable,
                      python=sys.version.split()[0]),
            "Curatarr", 0x10)
        return False


def _preflight_ollama() -> dict | None:
    """Returns a warning (a spec: i18n.word reads it) when models are missing
    (server still starts).
    The list and the probe live in src/services/model_check.py, shared with
    build_models.py --check and, through it, start.bat."""
    from src.services.model_check import missing_models
    missing = missing_models(creationflags=_CREATE_NO_WINDOW)
    if missing is None:
        return {"i18n": "tray.ollama_down"}
    if missing:
        return {"i18n": "tray.models_missing", "vars": {"models": ", ".join(missing)}}
    return None


# ── Windows logoff / shutdown ─────────────────────────────────────────────────
#
# pystray's window never answers WM_QUERYENDSESSION / WM_ENDSESSION, so a
# Windows logoff, shutdown or update restart simply terminated pythonw: no
# lifespan teardown, no WAL checkpoint, no Chroma pool shutdown — on an
# install that starts with Windows. A hidden TOP-LEVEL
# window (a message-only window never receives the session broadcasts) on
# its own thread takes the same graceful path as the tray's Shutdown item and
# holds the session open with a visible reason until the teardown is done.

WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
_ENDSESSION_BUDGET_S = 20.0
_ENDSESSION_REASON = _tr("tray.saving_db")


def _on_session_message(msg: int, wparam: int, *, stop, wait, block, unblock):
    """What the hidden window does with a message; None = not ours (the
    caller hands it to DefWindowProc). Pure, so it is testable off Windows.

    QUERYENDSESSION: register the block reason, start the graceful stop,
    and say yes — refusing would only make Windows nag the user.
    ENDSESSION(wparam=TRUE): the session really ends once we return, so
    wait (bounded) for the teardown first. ENDSESSION(FALSE): it was
    cancelled; the stop already began, the tray winds down as from its menu.
    """
    if msg == WM_QUERYENDSESSION:
        try:
            block()
        finally:
            stop()
        return 1
    if msg == WM_ENDSESSION:
        try:
            if wparam:
                wait()
        finally:
            unblock()
        return 0
    return None


def _install_endsession_hook(initiate_stop, server_thread,
                             budget_s: float = _ENDSESSION_BUDGET_S):
    """Start the hidden session window's thread. Never raises: without it
    the tray still works, it only loses the graceful logoff."""
    try:
        from ctypes import wintypes as W

        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                        ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                        ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]

        u32.DefWindowProcW.restype = LRESULT
        u32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u32.RegisterClassW.restype = W.ATOM
        u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u32.CreateWindowExW.restype = W.HWND
        u32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        u32.ShutdownBlockReasonCreate.restype = W.BOOL
        u32.ShutdownBlockReasonCreate.argtypes = [W.HWND, W.LPCWSTR]
        u32.ShutdownBlockReasonDestroy.restype = W.BOOL
        u32.ShutdownBlockReasonDestroy.argtypes = [W.HWND]
        u32.GetMessageW.restype = W.BOOL
        u32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        u32.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
        u32.DispatchMessageW.restype = LRESULT
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
        k32.GetModuleHandleW.restype = W.HMODULE
        k32.GetModuleHandleW.argtypes = [W.LPCWSTR]
        k32.SetProcessShutdownParameters.restype = W.BOOL
        k32.SetProcessShutdownParameters.argtypes = [W.DWORD, W.DWORD]
    except Exception as e:  # noqa: BLE001 - not Windows, or an odd user32
        logger.debug("Session hook unavailable: %s", e)
        return None

    def pump():
        def wndproc(hwnd, msg, wparam, lparam):
            try:
                r = _on_session_message(
                    msg, wparam,
                    stop=initiate_stop,
                    wait=lambda: server_thread.join(timeout=budget_s),
                    block=lambda: u32.ShutdownBlockReasonCreate(hwnd, _ENDSESSION_REASON),
                    unblock=lambda: u32.ShutdownBlockReasonDestroy(hwnd))
                if r is not None:
                    if msg == WM_QUERYENDSESSION:
                        logger.info("Windows is ending the session — stopping gracefully.")
                    return r
            except Exception as e:  # noqa: BLE001 - never let an exception cross into Win32
                logger.warning("Session message handling failed: %s", e)
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        callback = WNDPROC(wndproc)          # referenced for the thread's lifetime
        try:
            # Asked early (0x3FF = first of the application range), so the
            # teardown starts before the processes it talks to are gone.
            k32.SetProcessShutdownParameters(0x3FF, 0)
            hinst = k32.GetModuleHandleW(None)
            wc = WNDCLASSW(lpfnWndProc=callback, hInstance=hinst,
                           lpszClassName="CuratarrSessionWatch")
            if not u32.RegisterClassW(ctypes.byref(wc)):
                raise OSError(ctypes.get_last_error(), "RegisterClassW failed")
            hwnd = u32.CreateWindowExW(0, wc.lpszClassName, "Curatarr", 0,
                                       0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
            msg = W.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:  # noqa: BLE001
            logger.warning("Session hook failed — a Windows logoff will not stop "
                           "Curatarr gracefully: %s", e)
        finally:
            del callback

    t = threading.Thread(target=pump, name="curatarr-session-watch", daemon=True)
    t.start()
    return t


# ── autostart shortcut ────────────────────────────────────────────────────────

def _pythonw() -> str:
    exe = Path(sys.executable)
    return str(exe if exe.name.lower() == "pythonw.exe"
               else exe.with_name("pythonw.exe"))


def _autostart_enabled(_item=None) -> bool:
    return _STARTUP_LNK.exists()


def _toggle_autostart(icon, _item):
    try:
        if _STARTUP_LNK.exists():
            _STARTUP_LNK.unlink()
            icon.notify(_tr("tray.autostart_off"), "Curatarr")
            return
        ico = ROOT / "assets" / "curatarr.ico"
        ps = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
            "$s.TargetPath='{target}';$s.Arguments='\"{args}\"';"
            "$s.WorkingDirectory='{wd}';{icon_line}$s.Save()"
        ).format(
            lnk=str(_STARTUP_LNK).replace("'", "''"),
            target=_pythonw().replace("'", "''"),
            args=str(ROOT / "curatarr_tray.pyw").replace("'", "''"),
            wd=str(ROOT).replace("'", "''"),
            icon_line=(f"$s.IconLocation='{str(ico).replace(chr(39), chr(39)*2)}';"
                       if ico.exists() else ""),
        )
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, timeout=30,
                              creationflags=_CREATE_NO_WINDOW)
        # The exit code was never read: a blocked COM call or policy denial
        # still said "will start with Windows". The shortcut must exist.
        if proc.returncode != 0 or not _STARTUP_LNK.exists():
            err = (proc.stderr or proc.stdout or b"").decode(errors="replace").strip()
            logger.warning("Autostart shortcut not created (PowerShell exit %s): %s",
                           proc.returncode, err[:300])
            icon.notify(_tr("tray.autostart_failed"), "Curatarr")
            return
        icon.notify(_tr("tray.autostart_on"), "Curatarr")
    except Exception as e:
        logger.warning("Autostart toggle failed: %s", e)


# ── updates (src/self_update) ────────────────────────────────────────────────

def _reason(st: dict) -> str:
    """Why an update cannot go on, in the tray's language (src/self_update)."""
    return word(st.get("reason_i18n"), LANG) if st.get("reason_i18n") else str(st.get("reason") or "")


def _check_text(st: dict) -> str:
    """The toast for "Check for updates"."""
    behind = st.get("behind") or 0
    if behind and st.get("reason"):
        return _tr("tray.update_blocked", n=behind, reason=_reason(st))
    if st.get("reason"):
        return _tr("tray.update_check_failed", reason=_reason(st))
    if behind:
        return _tr("tray.update_available", n=behind)
    return _tr("tray.up_to_date")


def _update_items(restart):
    """The tray's two update entries. ``restart(result)`` runs after a
    fast-forward. Both work in a thread: a fetch takes seconds."""
    import pystray
    from src import self_update

    def _notify(icon, text):
        try:
            icon.notify(text, "Curatarr")
        except Exception as e:  # noqa: BLE001 - toast only; the log has it too
            logger.warning("%s (tray notification failed: %s)", text, e)

    def _check(icon, _item):
        def run():
            st = self_update.check()
            logger.info("[update] check: %s", {k: st.get(k) for k in ("behind", "ahead", "reason")})
            _notify(icon, _check_text(st))
        threading.Thread(target=run, name="curatarr-update-check", daemon=True).start()

    def _apply(icon, _item):
        def run():
            res = self_update.apply()
            if res.get("updated"):
                _notify(icon, _tr("tray.updated", sha=(res.get("to") or "")[:7]))
                restart(res)
            elif res.get("ok"):
                _notify(icon, _tr("tray.up_to_date"))
            else:
                logger.warning("[update] not updated: %s", res.get("reason"))
                _notify(icon, _tr("tray.not_updated", reason=_reason(res)))
        threading.Thread(target=run, name="curatarr-update", daemon=True).start()

    return [pystray.MenuItem(_tr("tray.check_updates"), _check),
            pystray.MenuItem(_tr("tray.update_now"), _apply)]


# The tray's "Stop working" choices: minutes, then the two open-ended kinds.
PAUSE_MINUTES = (15, 30, 60, 120, 240)


def _pause_label(kind) -> str:
    from src.pc_agent import PAUSE_RESTART, PAUSE_RESUME
    if kind == PAUSE_RESTART:
        return _tr("tray.pause_restart")
    if kind == PAUSE_RESUME:
        return _tr("tray.pause_resume")
    if kind == 60:
        return _tr("tray.pause_one_hour")
    return _tr("tray.pause_hours", n=kind // 60) if kind > 60 else _tr("tray.pause_minutes", n=kind)


def _pause_items(agent, on_change):
    """"Stop working" (a submenu: how long) and "Resume working". The node
    takes no work while paused; Curatarr unloads its models from the card.
    ``on_change()`` redraws the icon at once."""
    import pystray
    from src.pc_agent import PAUSE_RESTART, PAUSE_RESUME

    def _choose(kind):
        def run(_icon, _item):
            agent.pause(kind)
            on_change()
        return run

    def _resume(_icon, _item):
        agent.resume()
        on_change()

    def _is(kind):
        return lambda _item: (agent.paused() or {}).get("kind") == kind

    choices = [*PAUSE_MINUTES, PAUSE_RESTART, PAUSE_RESUME]
    return [pystray.MenuItem(_tr("tray.stop_working"), pystray.Menu(
                *(pystray.MenuItem(_pause_label(k), _choose(k), checked=_is(k), radio=True)
                  for k in choices))),
            pystray.MenuItem(_tr("tray.resume_working"), _resume,
                             enabled=lambda _item: agent.paused() is not None)]


def _paused_title(pause: dict) -> str:
    if pause.get("until"):
        import time as _time
        return _tr("tray.agent_paused_until",
                   time=_time.strftime("%H:%M", _time.localtime(pause["until"])))
    return _tr("tray.agent_paused")


def _reexec() -> None:
    logger.info("Restarting tray launcher (re-exec).")
    subprocess.Popen([_pythonw(), str(ROOT / "curatarr_tray.pyw")],
                     cwd=str(ROOT), creationflags=_CREATE_NO_WINDOW)


# ── main ──────────────────────────────────────────────────────────────────────

def _agent_only(settings, mutex) -> None:
    """PC_AGENT_ONLY: this PC no longer runs Curatarr - another server does - and
    lends it its card. The tray keeps only the PC agent (src/pc_agent.py):
    no server, no database, no scheduler. "Open Curatarr" opens the server's
    address (PC_AGENT_NOTIFY_URL); a logoff, a shutdown or Quit tells the
    server first, so nothing more is sent to this card."""
    import pystray
    from src import pc_agent
    from src.services.model_check import ollama_answers

    restart = threading.Event()
    icon = None

    def _restart_after_update(_res=None):
        # The server hears a goodbye first, so nothing new is sent to the card
        # during the few seconds the agent is away.
        restart.set()
        _stop_for_good()

    agent = pc_agent.start_from_settings(settings, on_updated=_restart_after_update)
    if agent is None:
        logger.error("PC_AGENT_ONLY is set but the agent did not start "
                     "(PC_AGENT_TOKEN missing or shorter than 16, or the port is taken).")
        if mutex:
            ctypes.windll.kernel32.CloseHandle(mutex)
        sys.exit(1)
    nas = (settings.PC_AGENT_NOTIFY_URL or "").strip().rstrip("/")
    warning = None if ollama_answers(creationflags=_CREATE_NO_WINDOW) else {"i18n": "tray.agent_ollama_down"}

    def _stop_for_good():
        agent.announce_shutdown()
        if icon is not None:
            icon.stop()

    icon = pystray.Icon(
        "curatarr", _brand_icon(64), _tr("tray.agent_title"),
        menu=pystray.Menu(
            pystray.MenuItem(_tr("tray.open"), lambda: webbrowser.open(nas),
                             default=True, enabled=bool(nas)),
            pystray.MenuItem(_tr("tray.open_logs"), lambda: os.startfile(LOG_DIR)),
            pystray.Menu.SEPARATOR,
            *_pause_items(agent, lambda: redraw.set()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_tr("tray.autostart"), _toggle_autostart,
                             checked=_autostart_enabled),
            pystray.MenuItem(_tr("tray.classic_icon"), _toggle_classic_icon, checked=_classic_icon),
            *_update_items(_restart_after_update),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_tr("tray.quit_agent"), lambda: _stop_for_good()),
        ),
    )
    # The diamond turns ruby while Curatarr works on this card (the agent
    # hears it with each poll), as the web logo does; the whole mark turns
    # grey while paused. Checked once a second (at once after a menu
    # choice), and a switch to the classic icon is followed too.
    def _watch_working():
        shown = None
        while not done.is_set():
            redraw.wait(1.0)
            redraw.clear()
            pause = agent.paused()
            want = (agent.working() and pause is None, _classic_icon(), pause and pause.get("until"),
                    pause is not None)
            if want == shown:
                continue
            try:
                icon.icon = _brand_icon(64, working=want[0], paused=want[3])
                icon.title = (_paused_title(pause) if pause is not None
                              else _tr("tray.agent_working" if want[0] else "tray.agent_title"))
                icon.update_menu()
                shown = want
            except Exception as e:  # noqa: BLE001 - a colour; the agent keeps reporting
                logger.debug("tray icon not updated: %s", e)

    done = threading.Event()
    redraw = threading.Event()
    threading.Thread(target=_watch_working, name="curatarr-tray-working", daemon=True).start()
    # The session hook joins a "server" before Windows may end the session;
    # there is none here, so a thread that has already finished.
    nothing = threading.Thread(target=lambda: None, name="curatarr-no-server")
    nothing.start()
    nothing.join()
    _install_endsession_hook(_stop_for_good, nothing)
    logger.info("Agent-only mode: reporting to %s", nas or "(no PC_AGENT_NOTIFY_URL)")
    if warning:
        def _late_notify(i):
            i.visible = True
            try:
                i.notify(word(warning, LANG), "Curatarr")
            except Exception as e:  # noqa: BLE001 - toast only; the warning is logged too
                logger.warning("%s (tray notification failed: %s)", word(warning, "en"), e)
        logger.warning(word(warning, "en"))
        icon.run(setup=_late_notify)
    else:
        icon.run()
    done.set()
    agent.stop()
    if mutex:
        ctypes.windll.kernel32.CloseHandle(mutex)   # BEFORE the re-exec
    if restart.is_set():
        _reexec()
    logger.info("Agent-only tray exiting.")


def main() -> None:
    os.chdir(ROOT)   # belt-and-braces on top of src/paths anchoring

    from src.log_setup import init_logging
    init_logging("INFO")
    logger.info("Tray launcher starting (pid %d).", os.getpid())

    if not _preflight_deps():
        sys.exit(1)

    from src.config import settings

    mutex = _acquire_mutex()
    if getattr(settings, "PC_AGENT_ONLY", False) and mutex is not None:
        return _agent_only(settings, mutex)
    if mutex is None or _port_in_use(settings.PORT):
        # Another tray instance or a dev console already serves — focus that.
        logger.info("Curatarr already running — opening browser instead.")
        # agent-only: Curatarr runs on the other server, not here
        nas = (settings.PC_AGENT_NOTIFY_URL or "").strip().rstrip("/")
        agent_only = getattr(settings, "PC_AGENT_ONLY", False)
        webbrowser.open(nas if agent_only and nas else f"http://localhost:{settings.PORT}")
        if mutex:
            ctypes.windll.kernel32.CloseHandle(mutex)
        sys.exit(0)

    ollama_warning = _preflight_ollama()

    import pystray
    import uvicorn
    import src.main as app_main
    from src.services import shutdown_bridge
    from src.services.task_monitor import shutdown_event

    config = uvicorn.Config(
        app_main.app, host=settings.HOST, port=settings.PORT,
        log_config=None, access_log=False, timeout_graceful_shutdown=8,
        server_header=False,   # no "server: uvicorn" banner on a LAN port
    )
    server = uvicorn.Server(config)
    server_loop: asyncio.AbstractEventLoop | None = None
    restart_requested = threading.Event()

    def _initiate_stop():
        try:
            if server_loop is not None:
                server_loop.call_soon_threadsafe(shutdown_event.set)
        except Exception:  # noqa: BLE001 - loop may be closed; should_exit still stops it
            pass
        server.should_exit = True

    shutdown_bridge.register(_initiate_stop)

    # The PC agent (src/pc_agent.py): reports this PC's processes and GPU to
    # a Curatarr on another server. Only with PC_AGENT_TOKEN set; None otherwise.
    from src import pc_agent

    def _restart_after_update(_res=None):
        restart_requested.set()
        _initiate_stop()

    agent = pc_agent.start_from_settings(settings, on_updated=_restart_after_update)

    def _stop_for_good():
        """The PC (or the tray) is going away, not restarting: tell the server
        first, then stop."""
        if agent is not None:
            agent.announce_shutdown()
        _initiate_stop()

    icon = pystray.Icon(
        "curatarr", _brand_icon(64), "Curatarr",
        menu=pystray.Menu(
            pystray.MenuItem(
                _tr("tray.open"),
                lambda: webbrowser.open(f"http://localhost:{settings.PORT}"),
                default=True),
            pystray.MenuItem(_tr("tray.open_logs"), lambda: os.startfile(LOG_DIR)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_tr("tray.autostart"), _toggle_autostart,
                             checked=_autostart_enabled),
            pystray.MenuItem(_tr("tray.classic_icon"), _toggle_classic_icon, checked=_classic_icon),
            *_update_items(_restart_after_update),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_tr("tray.restart"),
                             lambda: (restart_requested.set(), _initiate_stop())),
            pystray.MenuItem(_tr("tray.shutdown"), lambda: _stop_for_good()),
        ),
    )

    def _serve():
        nonlocal server_loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server_loop = loop
        try:
            loop.run_until_complete(server.serve())
            logger.info("Server stopped cleanly.")
        except Exception as e:
            logger.error("Server crashed: %s", e, exc_info=True)
            try:
                icon.notify(_tr("tray.failed_to_start"), "Curatarr")
            except Exception:  # noqa: BLE001 - toast only; the crash is logged above
                pass
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001 - teardown after the server stopped
                pass
            icon.stop()

    server_thread = threading.Thread(target=_serve, name="curatarr-uvicorn")
    server_thread.start()
    _install_endsession_hook(_stop_for_good, server_thread)

    if ollama_warning:
        # notify shortly after the icon is up (setup runs on icon.run)
        def _late_notify(i):
            i.visible = True
            try:
                i.notify(word(ollama_warning, LANG), "Curatarr")
            except Exception as e:
                # The toast was the only place this warning surfaced.
                logger.warning("%s (tray notification failed: %s)", word(ollama_warning, "en"), e)
        icon.run(setup=_late_notify)
    else:
        icon.run()

    # icon stopped (worker finally / user quit) → wind down
    server.should_exit = True
    server_thread.join(timeout=25)
    if agent is not None:
        agent.stop()
    if mutex:
        ctypes.windll.kernel32.CloseHandle(mutex)   # BEFORE any re-exec

    if restart_requested.is_set():
        _reexec()
    logger.info("Tray launcher exiting.")
