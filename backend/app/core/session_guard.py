"""UI session guard — the UI window owns the lifetime of the backend.

The desktop build has no native main window: a Chromium ``--app`` window shows
the SPA and ``AITestLab.exe`` runs the server behind it. Closing that window
used to leave the server (and its console) running forever, so the next launch
found port 8000 occupied and simply re-used a zombie instance.

The browser cannot tell us "this is a close, not a reload" reliably, and a
hidden/minimised page throttles timers to ~1/min — a naive "no heartbeat =>
dead" rule would kill the app whenever the user minimised it. So the rules are
split by what each signal actually proves:

* ``ui-attach``    — a page loaded; its session id joins the set.
* ``ui-heartbeat`` — keeps the session fresh and reports visibility.
* ``ui-detach``    — ``pagehide``/``beforeunload`` (fires on close *and* reload).
* ``/api/system/shutdown`` — explicit "退出软件" click.

Exit rules:
  * no sessions left for ``DETACH_GRACE``                    -> the window is gone
  * a *visible* session silent for ``STALE_GRACE``           -> browser crashed
  * hidden sessions are exempt from the staleness rule: the
    page is alive, Chromium just stopped calling us. A crash
    while minimised cannot be told apart from a long pause,
    and exiting a running test bench is worse than an orphan.

A reload detaches the old id and attaches a new one a moment later, inside
``DETACH_GRACE``, so F5 must not take the server down. Timers frozen by the OS
(sleep/hibernate) are detected via the loop's own gap: when the watchdog
itself did not run, the measurements are meaningless and are discarded.

Disabled unless ``AITESTLAB_UI_SESSION=1`` — ``run.py`` sets it only when it
actually opened a UI window, so TestClient runs, headless E2E and the restart
helpers are never affected. ``AITESTLAB_UI_SESSION=0`` is an explicit opt-out.
"""
from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

ENV_FLAG = "AITESTLAB_UI_SESSION"

TICK = 1.0            # watchdog resolution (seconds)
DETACH_GRACE = 8.0    # close->exit delay; also the reload re-attach window
STALE_GRACE = 90.0    # visible page silent this long == browser died
HEARTBEAT_HINT = 4.0  # what the frontend uses (exported for the test)


class SessionGuard:
    def __init__(self) -> None:
        self.enabled = False
        self.sessions: dict[str, dict] = {}
        self.emptied_at: float | None = None
        self.started = False
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ---------------------------------------------------------------- lifecycle
    def configure(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def start(self) -> None:
        """Spawn the watchdog thread once, when the guard is enabled."""
        if not self.enabled or self.started:
            return
        self.started = True
        threading.Thread(target=self._run, name="ui-session-guard",
                         daemon=True).start()
        logger.info("[session] UI session guard armed "
                    "(detach grace %.0fs, stale grace %.0fs)",
                    DETACH_GRACE, STALE_GRACE)

    # ------------------------------------------------------------------- signals
    def attach(self, sid: str, hidden: bool = False) -> None:
        if not sid:
            return
        with self._lock:
            self.sessions[sid] = {"last_seen": time.monotonic(), "hidden": hidden}
            self.emptied_at = None
            count = len(self.sessions)
        logger.info("[session] attach %s (%d open)", sid, count)

    def heartbeat(self, sid: str, hidden: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            session = self.sessions.get(sid)
            if session is None:
                # Deliberately ignored. A beat sent just before ``pagehide`` can
                # arrive *after* its detach; re-registering it would resurrect a
                # closed window and block the exit for a full stale grace. A
                # page restored from the back/forward cache re-attaches
                # explicitly via ``pageshow`` instead.
                return
            session["last_seen"] = now
            session["hidden"] = hidden

    def detach(self, sid: str) -> None:
        with self._lock:
            self.sessions.pop(sid, None)
            if not self.sessions:
                self.emptied_at = time.monotonic()
            count = len(self.sessions)
        logger.info("[session] detach %s (%d open)", sid, count)

    # ------------------------------------------------------------------ watchdog
    def shutdown(self, reason: str = "exit requested") -> None:
        """Exit on purpose (UI "退出软件"). Delayed so the response flushes."""
        self._stop.set()
        timer = threading.Timer(0.35, self._exit, args=(reason,))
        timer.daemon = True
        timer.start()

    def _run(self) -> None:
        last_tick = time.monotonic()
        while not self._stop.wait(TICK):
            now = time.monotonic()
            gap = now - last_tick
            last_tick = now
            if gap > 5 * TICK:
                # The OS suspended us (sleep/hibernate); every measurement in
                # this interval is stale. Re-arm instead of killing the app the
                # moment the user opens the laptop lid.
                logger.info("[session] clock gap %.0fs ignored (system sleep)", gap)
                with self._lock:
                    for s in self.sessions.values():
                        s["last_seen"] = now
                continue
            reason = self._check(now)
            if reason:
                self._exit(reason)
                return

    def _check(self, now: float) -> str | None:
        with self._lock:
            if not self.sessions:
                if self.emptied_at is not None and now - self.emptied_at >= DETACH_GRACE:
                    return "UI window closed"
                return None
            stale = [sid for sid, s in self.sessions.items()
                     if not s["hidden"] and now - s["last_seen"] >= STALE_GRACE]
            if stale and len(stale) == len(self.sessions):
                return "UI heartbeat lost (browser crashed?)"
        return None

    def _exit(self, reason: str) -> None:
        logger.info("[session] %s — shutting the backend down", reason)
        self._stop.set()
        try:
            # A clean marker keeps the next start from filing a bogus
            # "上次异常退出" report for a deliberate exit.
            from app.core.crash_trap import mark_clean_exit

            mark_clean_exit()
        except Exception:
            pass
        try:
            self.exit_hook(reason)
        except Exception:
            logger.error("[session] exit hook failed", exc_info=True)
        os._exit(0)

    # Overridable in tests so a suite can assert the decision without dying.
    exit_hook = staticmethod(lambda reason: None)


def enabled_from_env() -> bool:
    raw = os.environ.get(ENV_FLAG, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


session_guard = SessionGuard()
