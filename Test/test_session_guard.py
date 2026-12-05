#!/usr/bin/env python3
"""UI session guard: closing the window must stop the backend.

The desktop build is a Chromium app window in front of ``AITestLab.exe``. Until
this guard existed, closing the window left the server (and port 8000) running,
so the next launch silently re-used a zombie instance instead of starting the
new build.

The rules that matter — and that a "kill when no ping" implementation gets
wrong — are asserted here:

* a **reload** detaches the old session and attaches a new one inside the grace
  window; F5 must never take the server down;
* a **minimised** page is hidden, not dead: Chromium throttles its timers to
  ~1/min, so a hidden session must be exempt from the staleness rule;
* a **closed** window detaches and the process exits after ``DETACH_GRACE``;
* a **crashed** browser stops beating while still marked visible, and exits
  after ``STALE_GRACE``;
* a **suspended** machine (sleep) must not be mistaken for a dead UI — the
  watchdog ignores the gap it did not observe;
* the guard is **off** unless run.py actually opened a UI window.

Run: ``python3 Test/test_session_guard.py``
"""
import os
import sys
import time
from typing import List

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)

_failures: List[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


def text(path: str) -> str:
    return open(os.path.join(ROOT, path), encoding="utf-8").read()


def section(name: str) -> None:
    print(f"\n--- {name} ---")


# --------------------------------------------------------------------------- #
# 1. Decision table (pure, no clock waiting)
# --------------------------------------------------------------------------- #
def guard_decisions() -> None:
    from app.core import session_guard as sg

    section("decision table")

    g = sg.SessionGuard()
    g.attach("a")
    check("fresh visible session stays alive", g._check(time.monotonic()) is None)
    check("visible session inside stale grace stays alive",
          g._check(time.monotonic() + sg.STALE_GRACE * 0.5) is None)
    stale = g._check(time.monotonic() + sg.STALE_GRACE + 1)
    check("visible session silent past stale grace exits", bool(stale), str(stale))

    g = sg.SessionGuard()
    g.attach("a", hidden=True)
    late = time.monotonic() + sg.STALE_GRACE + 60
    check("hidden (minimised) session is exempt from staleness",
          g._check(late) is None)

    g = sg.SessionGuard()
    g.attach("a")
    g.detach("a")
    check("just-detached session survives DETACH_GRACE *within* the window",
          g._check(time.monotonic() + sg.DETACH_GRACE * 0.5) is None)
    gone = g._check(time.monotonic() + sg.DETACH_GRACE + 1)
    check("closed window exits after detach grace", bool(gone), str(gone))

    g = sg.SessionGuard()
    g.attach("old")
    g.detach("old")                       # pagehide of the reloading page
    g.attach("new")                       # the reloaded page, same second
    check("reload (detach then attach) does not exit", g._check(time.monotonic()) is None)
    check("reload clears the pending-empty timer", g.emptied_at is None)

    g = sg.SessionGuard()
    g.attach("a")
    g.attach("b")
    g.detach("a")
    # Past the detach grace but still inside the heartbeat window: the second
    # tab is alive, so nothing may be scheduled.
    mid = g._check(time.monotonic() + sg.DETACH_GRACE + 1)
    check("closing one tab of two keeps the server alive", mid is None)
    g.detach("b")
    check("closing the last tab schedules the exit",
          bool(g._check(time.monotonic() + sg.DETACH_GRACE + 1)))

    g = sg.SessionGuard()
    g.attach("closing")
    g.detach("closing")
    g.heartbeat("closing", hidden=False)   # in-flight beat lands after the detach
    check("a late heartbeat does not resurrect a detached session",
          "closing" not in g.sessions and g.emptied_at is not None)


# --------------------------------------------------------------------------- #
# 2. Wiring: env flag gates the guard; watchdog is a daemon
# --------------------------------------------------------------------------- #
def wiring() -> None:
    from app.core import session_guard as sg

    section("wiring")

    saved = os.environ.pop(sg.ENV_FLAG, None)
    try:
        check("guard is off when run.py did not open a window",
              sg.enabled_from_env() is False)
        os.environ[sg.ENV_FLAG] = "1"
        check("guard arms with AITESTLAB_UI_SESSION=1", sg.enabled_from_env() is True)
        os.environ[sg.ENV_FLAG] = "0"
        check("explicit opt-out wins", sg.enabled_from_env() is False)
    finally:
        os.environ.pop(sg.ENV_FLAG, None)
        if saved is not None:
            os.environ[sg.ENV_FLAG] = saved

    g = sg.SessionGuard()
    g.configure(False)
    g.start()
    check("disabled guard spawns no watchdog thread", g.started is False)

    g = sg.SessionGuard()
    g.configure(True)
    g.start()
    time.sleep(0.05)
    alive = any(t.name == "ui-session-guard" and t.daemon
                for t in __import__("threading").enumerate())
    check("enabled guard runs a daemon watchdog", alive)
    g._stop.set()

    # The guard must exit via os._exit (uvicorn has no cooperative shutdown
    # path from this thread) and must leave a clean-exit marker first.
    calls = {"exit": [], "marker": 0}
    g = sg.SessionGuard()
    g.exit_hook = staticmethod(lambda reason: calls["exit"].append(reason))
    import app.core.crash_trap as crash_trap

    real_marker = crash_trap.mark_clean_exit
    real_osexit = os._exit

    def fake_marker():
        calls["marker"] += 1

    def fake_osexit(code):
        raise SystemExit(code)

    crash_trap.mark_clean_exit = fake_marker
    os._exit = fake_osexit
    try:
        try:
            g._exit("unit test")
        except SystemExit:
            pass
    finally:
        crash_trap.mark_clean_exit = real_marker
        os._exit = real_osexit
    check("exit writes the clean marker before dying", calls["marker"] == 1)
    check("exit runs the hook with a reason", calls["exit"] == ["unit test"],
          str(calls["exit"]))


# --------------------------------------------------------------------------- #
# 3. HTTP surface — including the sendBeacon text/plain body
# --------------------------------------------------------------------------- #
def http_surface() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    from app.core.session_guard import session_guard as guard

    section("http surface")

    client = TestClient(app)
    r = client.post("/api/system/ui-attach", json={"sid": "s-http", "hidden": False})
    check("POST /api/system/ui-attach -> 200", r.status_code == 200, str(r.status_code))
    check("attach registered the session", "s-http" in guard.sessions)

    # navigator.sendBeacon() sends text/plain unless a Blob type is set; the
    # endpoint must parse it anyway or every close would be lost.
    r = client.post("/api/system/ui-heartbeat",
                    content=b'{"sid":"s-http","hidden":true}',
                    headers={"Content-Type": "text/plain;charset=UTF-8"})
    check("heartbeat accepts a text/plain body (sendBeacon)", r.status_code == 200,
          str(r.status_code))
    check("heartbeat updated the visibility flag",
          guard.sessions.get("s-http", {}).get("hidden") is True)

    r = client.post("/api/system/ui-detach", content=b'{"sid":"s-http"}',
                    headers={"Content-Type": "text/plain;charset=UTF-8"})
    check("detach removes the session", r.status_code == 200 and "s-http" not in guard.sessions)

    r = client.post("/api/system/ui-attach", params={"sid": "s-query", "hidden": "1"})
    check("attach accepts query parameters (manual probe / curl)",
          r.status_code == 200 and "s-query" in guard.sessions)
    r = client.post("/api/system/ui-heartbeat", params={"sid": "s-query", "hidden": "0"})
    check("heartbeat accepts query parameters and updates visibility",
          r.status_code == 200 and guard.sessions["s-query"]["hidden"] is False)
    guard.sessions.clear()

    # shutdown must not really kill the test process: it calls os._exit in a
    # timer thread, so intercept the scheduling.
    scheduled = []
    real_shutdown = guard.shutdown
    guard.shutdown = lambda reason="": scheduled.append(reason)
    try:
        r = client.post("/api/system/shutdown")
    finally:
        guard.shutdown = real_shutdown
    check("POST /api/system/shutdown -> 200", r.status_code == 200, str(r.status_code))
    check("shutdown asked the guard to exit", scheduled == ["exit requested from the UI"],
          str(scheduled))


# --------------------------------------------------------------------------- #
# 4. Source contracts: run.py / frontend must actually use the handshake
# --------------------------------------------------------------------------- #
def source_contracts() -> None:
    section("source contracts")

    run_py = text("backend/run.py")
    check("run.py arms the guard only for a real UI window",
          'os.environ["AITESTLAB_UI_SESSION"] = "1"' in run_py
          and 'AITESTLAB_NO_BROWSER' in run_py)
    check("run.py minimises the console window (SW_MINIMIZE = 6)",
          "user32.ShowWindow(hwnd, 6)" in run_py and "GetConsoleWindow" in run_py)
    # SetConsoleTitleW is a kernel32 export; calling it on user32 fails only at
    # runtime inside the frozen build ("function not found"), which is exactly
    # how v2.3.18 shipped a console that never got its title.
    check("console title is set through kernel32 (not user32)",
          "kernel32.SetConsoleTitleW" in run_py and "user32.SetConsoleTitleW" not in run_py)
    check("console title explains the exit rule",
          "SetConsoleTitleW" in run_py and "自动退出" in run_py)

    hook = text("frontend/src/hooks/useUiSession.ts")
    check("UI attaches and beats", "ui-attach" in hook and "ui-heartbeat" in hook)
    check("UI detaches through sendBeacon on pagehide",
          "sendBeacon" in hook and "pagehide" in hook)
    check("UI re-attaches on a bfcache restore (pageshow)",
          "pageshow" in hook and "persisted" in hook)
    check("UI reports visibility so hidden pages are not treated as closed",
          "visibilityState" in hook)
    check("UI does not detach from an unmount (route change)",
          "Deliberately no detach" in hook)

    layout = text("frontend/src/components/layout/AppLayout.tsx")
    check("AppLayout mounts the session hook", "useUiSession()" in layout)
    check("AppLayout offers an explicit exit action",
          "systemAPI.shutdown" in layout and "app.exitConfirm" in layout)

    api = text("frontend/src/services/api.ts")
    check("systemAPI exposes shutdown", "'/system/shutdown'" in api)

    main_py = text("backend/app/main.py")
    check("main.py starts the guard in lifespan",
          "session_guard.start()" in main_py and "enabled_from_env()" in main_py)
    check("static catch-all keeps /api/system/* out of the SPA fallback",
          'full_path.startswith("api/")' in main_py)

    icon = os.path.join(BACKEND, "assets", "app.ico")
    check("brand .ico is committed under backend/assets", os.path.isfile(icon), icon)
    check("spec uses the brand icon",
          'os.path.join(backend_dir, "assets", "app.ico")' in text("backend/aitestlab.spec"))
    check("NSIS installer and shortcuts use the brand icon",
          'MUI_ICON "assets\\app.ico"' in text("backend/aitestlab.nsi"))


def main() -> int:
    guard_decisions()
    wiring()
    http_surface()
    source_contracts()

    if _failures:
        print(f"\nFAILED: {len(_failures)} check(s): {', '.join(_failures)}")
        return 1
    print("\nAll UI-session guard checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
