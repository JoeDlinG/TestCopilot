#!/usr/bin/env python3
"""UI lifecycle end-to-end: closing the window must stop the backend (v2.3.18).

Three product requirements, verified against a real Chromium page and a real
server process:

1. **Closing the UI stops the backend** — no orphan server, no occupied port.
2. **Reloading does not** — F5 is the first troubleshooting step for a blank
   page; killing the server there would be a disaster.
3. **Minimising does not** — Chromium throttles a hidden page's timers to
   ~1/min, so "no heartbeat" must not be read as "closed".

Plus the explicit 「退出软件」 button (Popconfirm -> /api/system/shutdown).

Each scenario boots its own server on 8016, because success means the server
dies. Run: ``python3 Test/e2e_ui_lifecycle.py``
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
TMP = ROOT / ".build_tmp"
PORT = int(os.environ.get("AITESTLAB_E2E_PORT", "8016"))
BASE = f"http://127.0.0.1:{PORT}"
OUT = TMP / "ui_lifecycle"
DB = TMP / "e2e_ui_lifecycle.db"

passed = 0
failed = 0


def check(label, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {label}  -> {detail}" if detail else f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}  -> {detail}" if detail else f"  FAIL  {label}")


def server_python() -> str:
    """Interpreter that can import uvicorn.

    This suite needs Playwright (the default venv) while the server needs the
    app dependencies (the aitestlab venv); they are not the same interpreter.
    """
    cached = os.environ.get("AITESTLAB_PYTHON")
    if cached:
        return cached
    candidates = [
        sys.executable,
        str(Path.home() / ".workbuddy/binaries/python/envs/aitestlab/Scripts/python.exe"),
        str(ROOT / "backend" / ".venv" / "Scripts" / "python.exe"),
    ]
    for exe in candidates:
        if not os.path.isfile(exe):
            continue
        try:
            out = subprocess.run([exe, "-c", "import uvicorn, fastapi"],
                                 capture_output=True, timeout=60)
            if out.returncode == 0:
                os.environ["AITESTLAB_PYTHON"] = exe
                return exe
        except Exception:
            continue
    return sys.executable


def http_ok(timeout=1.5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(BASE + "/api/health", timeout=timeout) as r:
            return r.status == 200 and json.loads(r.read().decode()).get("status") == "ok"
    except Exception:
        return False


def port_alive():
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


class Server:
    def __init__(self):
        self.proc = None
        self.log = TMP / "e2e_ui_lifecycle.log"

    def start(self):
        env = dict(os.environ)
        env.update({
            "DATABASE_URL": f"sqlite+aiosqlite:///{DB.as_posix()}",
            "AITESTLAB_PORT": str(PORT),
            "AITESTLAB_NO_BROWSER": "1",
            "AITESTLAB_UI_SESSION": "1",   # what run.py sets when a window opens
            # Without this the dev reloader would restart the child the guard
            # just exited, and "closed window" would look like "still running".
            "AITESTLAB_NO_RELOAD": "1",
            "PYTHONUNBUFFERED": "1",
        })
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        self.proc = subprocess.Popen(
            [server_python(), "run.py"], cwd=str(BACKEND), env=env,
            stdout=open(self.log, "a", encoding="utf-8", errors="replace"),
            stderr=subprocess.STDOUT, **kwargs)
        deadline = time.time() + 90
        while time.time() < deadline:
            if http_ok():
                return True
            if self.proc.poll() is not None:
                return False
            time.sleep(0.4)
        return False

    def wait_dead(self, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                return True
            if not port_alive():
                return True
            time.sleep(0.3)
        return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None


def open_ui(pw):
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(f"{BASE}/", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.querySelector('#root') && document.querySelector('#root').children.length > 0",
        timeout=30000)
    page.wait_for_timeout(1500)
    return browser, page


def boot(server):
    server.stop()
    ok = server.start()
    check("backend started on %d" % PORT, ok, str(server.log) if not ok else "")
    return ok


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    DB.unlink(missing_ok=True)
    server = Server()

    with sync_playwright() as pw:
        try:
            # ---------------------------------------------------------------- #
            print("\n--- 1. F5 must not take the server down ---")
            if boot(server):
                browser, page = open_ui(pw)
                page.screenshot(path=str(OUT / "01_loaded.png"))
                check("UI loaded and backend healthy", http_ok())
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(12000)   # > DETACH_GRACE (8 s)
                check("still healthy 12 s after a reload", http_ok(),
                      "old session detaches, the reloaded page re-attaches in time")

                # ------------------------------------------------------------ #
                print("\n--- 2. closing the window stops the backend ---")
                page.close()
                check("backend exited after the window closed",
                      server.wait_dead(timeout=25), "detach + 8 s grace")
                # The socket can linger for a moment after the process is
                # reaped; give the OS a few hundred ms before calling it bound.
                free = False
                for _ in range(20):
                    if not port_alive():
                        free = True
                        break
                    time.sleep(0.15)
                check("port is free (no orphan server)", free)
                b = browser
                browser = None
                b.close() if b else None

            # ---------------------------------------------------------------- #
            print("\n--- 3. a minimised (hidden) window must not stop the server ---")
            if boot(server):
                browser, page = open_ui(pw)
                # Chromium cannot be minimised from Playwright, but the hook
                # reads document.visibilityState: override it and fire the
                # event the browser would fire, then let the 4 s heartbeat
                # report "hidden".
                page.evaluate("""() => {
                    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' })
                    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true })
                    document.dispatchEvent(new Event('visibilitychange'))
                }""")
                page.wait_for_timeout(12000)   # > DETACH_GRACE and 3 heartbeats
                check("healthy 12 s while the page reports hidden", http_ok(),
                      "throttled timers on a hidden page are not a closed window")
                page.evaluate("""() => {
                    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
                    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })
                    document.dispatchEvent(new Event('visibilitychange'))
                }""")
                page.screenshot(path=str(OUT / "02_hidden_ok.png"))
                page.close()
                check("closing it afterwards still stops the backend",
                      server.wait_dead(timeout=25))
                browser.close()

            # ---------------------------------------------------------------- #
            print("\n--- 4. 「退出软件」 button stops the backend ---")
            if boot(server):
                browser, page = open_ui(pw)
                # AntD renders the icon as <span role="img" aria-label="poweroff">,
                # so the accessible name is "poweroff Exit" — match a substring.
                btn = page.get_by_role("button", name=re.compile(r"退出软件|Exit"))
                check("exit button is in the header", btn.count() > 0)
                btn.first.click()
                page.wait_for_timeout(500)
                page.screenshot(path=str(OUT / "03_exit_confirm.png"))
                confirm = page.locator(".ant-popconfirm-buttons .ant-btn-primary, "
                                       ".ant-popover .ant-btn-primary")
                check("a confirmation is required (no accidental exit)",
                      confirm.count() > 0)
                if confirm.count():
                    confirm.first.click()
                page.wait_for_timeout(800)
                page.screenshot(path=str(OUT / "04_exited.png"))
                check("backend exited from the UI action",
                      server.wait_dead(timeout=15))
                browser.close()
        finally:
            server.stop()
            if server.log.exists():
                with open(server.log, encoding="utf-8", errors="replace") as fh:
                    tail = fh.read()[-4000:]
                (OUT / "backend_tail.log").write_text(tail, encoding="utf-8")

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
