#!/usr/bin/env python3
"""Real-browser layout guard for issue #36 (non-fullscreen window resize).

The bug report: after resizing the window while not maximised, buttons and the
dialogs they open did not follow the new size — controls were clipped, covered
each other, or fell outside the software boundary. The AI assistant toolbar was
the reproducible case (one non-wrapping flex row pushed 查询数据库 / 生成测试用例 /
发送 past the right edge, and the only way back was an invisible horizontal
scroll).

This suite renders the real React UI in Chromium and asserts, at several
non-maximised window sizes:

  1. no actionable control (button / select / input / tag / tab / menu item)
     escapes the viewport — unless it sits inside a container that scrolls on
     purpose (tables per the frontend table spec, modal/drawer bodies, code
     blocks), where the container itself must still fit;
  2. reaching a control never requires a *page-level* horizontal scroll;
  3. the AI assistant toolbar stays fully reachable *after a live resize*;
  4. overlays opened from buttons (slash menu, skill dropdown, modals, drawers)
     stay inside the viewport, including after resizing while they are open.

Optional by design: it needs Playwright + a running backend, so it is NOT part
of ``run_all.sh`` (which must stay hardware/browser independent). The cheap
source-level counterpart lives in ``test_responsive_layout.py``.

Usage:
  AITESTLAB_E2E_BASE=http://127.0.0.1:8011 \
    <envs/default>/python.exe Test/e2e_responsive_layout.py
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
BASE = os.environ.get("AITESTLAB_E2E_BASE", "http://127.0.0.1:8011").rstrip("/")
SHOTS = os.path.join(ROOT, ".build_tmp", "layout")

# Every route the shell exposes, so "check the other windows too" is measured
# rather than assumed.
ROUTES = [
    "/", "/dashboards", "/devices", "/debug-terminal", "/ai", "/testcases",
    "/executions", "/execution-plans", "/logs", "/reports", "/plugins",
    "/plugin-editor", "/skill-editor", "/model-config", "/projects", "/dbc",
]

# (width, height) — 1440 is the comfortable default, the rest are the
# non-maximised sizes a user actually drags the window to.
VIEWPORTS = [(1440, 900), (1100, 800), (900, 700)]

# Controls that must never be pushed out of reach.
CONTROL_SELECTOR = (
    ".ant-btn, .ant-select, .ant-input, .ant-input-number, .ant-tag, "
    ".ant-tabs-tab, .ant-menu-item, .ant-pagination-item, .ant-switch, "
    "button, input, select, textarea"
)

# Containers that are *supposed* to scroll horizontally (frontend table spec,
# code blocks, markdown tables, antd's own tab strip / dropdowns). Anything
# else that needs a horizontal scroll to reveal its own content is a bug.
SCROLL_ALLOWED = re.compile(
    r"ant-table|ant-select-dropdown|ant-dropdown|ant-picker|ant-modal-body|"
    r"ant-drawer-body|ant-tabs|ant-input-number|md-body|monaco|CodeMirror|"
    r"react-flow|flow|scroll|pre|code"
)

_op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_fails = []
_notes = []


def check(label, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _fails.append(label)
    return ok


def note(text):
    _notes.append(text)
    print("  NOTE  " + text)


def api(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with _op.open(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw[:300]


def service_ready():
    try:
        with _op.open(BASE + "/api/health", timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_model():
    """The AI page disables its textarea without a configured model, which would
    make the slash-menu check impossible. Seed one and return its id so the run
    can clean up after itself."""
    st, res = api("GET", "/api/ai/models")
    rows = (res.get("data") if isinstance(res, dict) else res) or []
    if rows:
        return None
    st, res = api("POST", "/api/ai/models", {
        "name": "E2E 布局测试模型", "provider": "openai",
        "model_name": "gpt-4o-mini", "is_default": True,
    })
    if st not in (200, 201):
        note(f"could not seed an AI model (HTTP {st}); slash-menu check may be skipped")
        return None
    return (res.get("data") or {}).get("id")


JS_AUDIT = """
(args) => {
  const vw = window.innerWidth;
  const controlSel = args.controlSelector;
  const scrollAllowed = new RegExp(args.scrollAllowed, 'i');
  const out = { vw, vh: window.innerHeight, offenders: [], scrollers: [] };

  const visible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  // A control inside a container that scrolls on purpose is reachable through
  // that container's own scrollbar; only the container itself has to fit.
  const inAllowedScroller = (el) => {
    let p = el.parentElement;
    while (p) {
      const cs = getComputedStyle(p);
      if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') {
        const cls = String(p.className || '');
        if (scrollAllowed.test(cls) || scrollAllowed.test(p.tagName)) return true;
      }
      p = p.parentElement;
    }
    return false;
  };

  document.querySelectorAll(controlSel).forEach((el) => {
    if (!visible(el)) return;
    const r = el.getBoundingClientRect();
    if (r.right <= vw + 1 && r.left >= -1) return;
    if (inAllowedScroller(el)) return;
    out.offenders.push({
      kind: 'control',
      cls: String(el.className || '').slice(0, 70),
      text: (el.innerText || el.value || '').trim().slice(0, 40),
      left: Math.round(r.left), right: Math.round(r.right), vw,
    });
  });

  document.querySelectorAll('*').forEach((el) => {
    if (!visible(el)) return;
    const cs = getComputedStyle(el);
    const ox = cs.overflowX;
    if (ox !== 'auto' && ox !== 'scroll' && ox !== 'hidden') return;
    if (el.scrollWidth <= el.clientWidth + 2) return;
    // ellipsis truncation is a deliberate design choice, not a layout bug
    if (cs.textOverflow === 'ellipsis') return;
    const cls = String(el.className || '');
    if (scrollAllowed.test(cls) || scrollAllowed.test(el.tagName)) return;
    out.scrollers.push({
      kind: 'scroll',
      cls: cls.slice(0, 70),
      tag: el.tagName,
      scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
    });
  });

  out.docScroll = document.documentElement.scrollWidth;
  out.docClient = document.documentElement.clientWidth;
  return out;
}
"""


def audit(page, label):
    data = page.evaluate(JS_AUDIT, {
        "controlSelector": CONTROL_SELECTOR,
        "scrollAllowed": SCROLL_ALLOWED.pattern,
    })
    off = data["offenders"]
    scr = data["scrollers"]
    ok_ctrl = check(f"{label}: no control outside viewport", not off,
                    json.dumps(off[:3], ensure_ascii=False))
    ok_scr = check(f"{label}: no page-level horizontal scroll", not scr,
                   json.dumps(scr[:3], ensure_ascii=False))
    ok_doc = check(f"{label}: document does not scroll horizontally",
                   data["docScroll"] <= data["docClient"] + 2,
                   f"scrollWidth={data['docScroll']} clientWidth={data['docClient']}")
    return ok_ctrl and ok_scr and ok_doc


def rect_of(page, selector):
    loc = page.locator(selector)
    if loc.count() == 0:
        return None
    return loc.first.bounding_box()


def inside_viewport(box, vw, vh):
    if not box:
        return False
    return box["x"] >= -1 and box["x"] + box["width"] <= vw + 1


def main() -> int:
    if not service_ready():
        print(f"  [SKIP] backend not responding at {BASE}")
        return 0
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  [SKIP] Playwright is not installed in this interpreter")
        return 0

    os.makedirs(SHOTS, exist_ok=True)
    seeded_model = ensure_model()
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
            # The first-launch onboarding tour opens its spotlight mask on every
            # fresh profile and swallows clicks; this suite is about layout, so
            # mark the tour as already seen (same key the app writes itself).
            context.add_init_script(
                "try { localStorage.setItem('testcopilot.onboarding.v2', '1'); } catch (e) {}"
            )
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            # ---------- 1. every route at every non-maximised size ----------
            for w, h in VIEWPORTS:
                page.set_viewport_size({"width": w, "height": h})
                for route in ROUTES:
                    label = f"{route} @{w}x{h}"
                    try:
                        page.goto(BASE + route, wait_until="networkidle", timeout=30000)
                        page.wait_for_timeout(500)
                        if not audit(page, label):
                            slug = route.strip("/").replace("/", "_") or "home"
                            page.screenshot(path=os.path.join(SHOTS, f"fail_{slug}_{w}.png"))
                    except Exception as exc:  # navigation / render failure is a real finding
                        check(f"{label}: page renders", False, f"{type(exc).__name__}: {exc}")

            # ---------- 2. AI assistant toolbar survives a live resize ----------
            page.set_viewport_size({"width": 1100, "height": 800})
            page.goto(BASE + "/ai", wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(700)
            for w, h in [(1100, 800), (900, 700), (760, 640)]:
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(500)
                audit(page, f"/ai toolbar after resize @{w}x{h}")
                page.screenshot(path=os.path.join(SHOTS, f"ai_toolbar_{w}.png"))

            # the action buttons must be reachable without scrolling sideways
            page.set_viewport_size({"width": 760, "height": 640})
            page.wait_for_timeout(400)
            toolbar = page.locator('[data-testid="chat-toolbar"]')
            check("/ai: toolbar rendered", toolbar.count() == 1)
            btns = toolbar.locator(".ant-btn")
            n = btns.count()
            check("/ai: toolbar buttons present", n >= 4, f"count={n}")
            bad = []
            for i in range(n):
                box = btns.nth(i).bounding_box()
                if box and not inside_viewport(box, 760, 640):
                    bad.append({"i": i, "box": box})
            check("/ai @760: every toolbar button inside the viewport", not bad,
                  json.dumps(bad[:3], ensure_ascii=False))
            page.screenshot(path=os.path.join(SHOTS, "ai_toolbar_760_final.png"))

            # ---------- 3. overlays opened from buttons ----------
            # 3a. slash command menu (anchored to the textarea)
            try:
                page.set_viewport_size({"width": 900, "height": 700})
                page.goto(BASE + "/ai", wait_until="networkidle", timeout=30000)
                page.wait_for_timeout(600)
                ta = page.locator("textarea").first
                if ta.count() == 0:
                    check("/ai: textarea present", False)
                elif ta.is_disabled():
                    note("AI textarea disabled (no active model); slash-menu check skipped")
                else:
                    ta.fill("/")
                    page.wait_for_timeout(400)
                    box = rect_of(page, '[data-testid="slash-menu"]')
                    check("/ai: slash menu opens", bool(box), "missing [data-testid=slash-menu]")
                    if box:
                        check("/ai: slash menu inside viewport", inside_viewport(box, 900, 700),
                              json.dumps(box))
                        page.screenshot(path=os.path.join(SHOTS, "ai_slash_menu.png"))
                    ta.fill("")
            except Exception as exc:
                check("/ai: slash menu check", False, f"{type(exc).__name__}: {exc}")

            # 3b. skill multi-select dropdown
            try:
                page.goto(BASE + "/ai", wait_until="networkidle", timeout=30000)
                page.wait_for_timeout(600)
                sel = page.locator('[data-testid="chat-toolbar"] .ant-select').first
                if sel.count():
                    sel.click()
                    page.wait_for_timeout(500)
                    dd = rect_of(page, ".ant-select-dropdown:not(.ant-select-dropdown-hidden)")
                    check("/ai: skill dropdown opens", bool(dd), "no visible .ant-select-dropdown")
                    if dd:
                        check("/ai: skill dropdown inside viewport", inside_viewport(dd, 900, 700),
                              json.dumps(dd))
                        page.screenshot(path=os.path.join(SHOTS, "ai_skill_dropdown.png"))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                else:
                    check("/ai: skill select present", False)
            except Exception as exc:
                check("/ai: skill dropdown check", False, f"{type(exc).__name__}: {exc}")

            # 3c. modals / drawers on the other pages, including a resize while open
            for route, pattern in [
                ("/devices", r"创建|新建|添加|新增|Add|New|Create"),
                ("/model-config", r"创建|新建|添加|新增|Add|New|Create"),
                ("/projects", r"创建|新建|添加|新增|Add|New|Create"),
                ("/testcases", r"创建|新建|添加|新增|Add|New|Create"),
            ]:
                try:
                    page.set_viewport_size({"width": 900, "height": 700})
                    page.goto(BASE + route, wait_until="networkidle", timeout=30000)
                    page.wait_for_timeout(600)
                    btn = page.get_by_role("button", name=re.compile(pattern)).first
                    if btn.count() == 0:
                        note(f"{route}: no create/add button found, dialog sweep skipped")
                        continue
                    btn.click()
                    page.wait_for_timeout(700)
                    box = rect_of(page, ".ant-modal-content") or rect_of(page, ".ant-drawer-content")
                    if not box:
                        note(f"{route}: the first create/add button opens no dialog, geometry check skipped")
                        continue
                    check(f"{route}: dialog inside viewport @900", inside_viewport(box, 900, 700),
                          json.dumps(box))
                    check(f"{route}: dialog fits the window height @900",
                          box["height"] <= 700 + 1, f"height={round(box['height'])}")
                    # the dialog's own content must not need a horizontal scroll
                    audit(page, f"{route} dialog open @900")
                    page.screenshot(path=os.path.join(SHOTS, f"dialog_{route.strip('/')}_900.png"))
                    # resize while the dialog is open — the reported symptom
                    page.set_viewport_size({"width": 700, "height": 600})
                    page.wait_for_timeout(500)
                    box2 = rect_of(page, ".ant-modal-content") or rect_of(page, ".ant-drawer-content")
                    check(f"{route}: dialog still inside viewport after resize @700",
                          inside_viewport(box2, 700, 600), json.dumps(box2))
                    if box2:
                        check(f"{route}: dialog still fits the window height @700",
                              box2["height"] <= 600 + 1, f"height={round(box2['height'])}")
                    page.screenshot(path=os.path.join(SHOTS, f"dialog_{route.strip('/')}_700.png"))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                    # best-effort cleanup: never let a hidden close button fail the run
                    try:
                        close = page.locator(".ant-modal-close:visible, .ant-drawer-close:visible")
                        if close.count():
                            close.first.click(timeout=3000)
                            page.wait_for_timeout(300)
                    except Exception:
                        pass
                except Exception as exc:
                    check(f"{route}: dialog sweep", False, f"{type(exc).__name__}: {exc}")

            browser.close()
    finally:
        if seeded_model:
            api("DELETE", f"/api/ai/models/{seeded_model}")

    check("no uncaught browser page errors", not errors, str(errors[:3]))
    if _fails:
        print(f"\nFAILED: {len(_fails)} check(s): {', '.join(_fails[:12])}")
        return 1
    print("\nResponsive layout browser E2E passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
