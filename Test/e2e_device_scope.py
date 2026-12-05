#!/usr/bin/env python3
"""Issue #36 follow-up: 生成用例时设备范围收敛（真实浏览器）。

复现用户场景：注册一台 Mini Gateway 100 + 一台 PeakCAN USB，需求只点名
MG100，此前会生成
「激励报文周期发送 · PeakCAN USB」用例。本套件不调用真实模型，而是拦截
``POST /api/ai/generate-testcases`` 检查**实际发出的请求体**：

1. 需求点名 MG100 时，``available_devices`` 只能有 MG100（PeakCAN 不得出现），
   且 ``device_scope_confirmed=true``。
2. 需求没点名任何设备时，先弹「选择本次使用的设备」，不允许直接发请求；
   用户勾选后才发送所选设备。
3. 需求点名两台设备时，两台都要保留（多设备并行拆分仍然可用）。

Run: ``AITESTLAB_E2E_BASE=http://127.0.0.1:8014 python3 Test/e2e_device_scope.py``
"""
import json
import os
import sys

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("AITESTLAB_E2E_BASE", "http://127.0.0.1:8014").rstrip("/")
OUT = os.path.abspath(".build_tmp/device_scope")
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


def ensure_model():
    r = requests.get(f"{BASE}/api/ai/models", timeout=15)
    body = r.json() or {}
    data = body.get("data") or {}
    items = data.get("items") if isinstance(data, dict) else data
    for m in items or []:
        if m.get("id"):
            return m["id"]
    payload = {
        "name": "e2e-scope", "provider": "openai", "model_name": "gpt-4o-mini",
        "api_key": "sk-e2e-not-used", "base_url": "https://api.openai.com/v1",
        "is_default": True,
    }
    r = requests.post(f"{BASE}/api/ai/models", json=payload, timeout=20)
    body = r.json() or {}
    data = body.get("data") or body
    return data.get("id") or ""


def seed_devices():
    existing = requests.get(f"{BASE}/api/devices/", timeout=15).json()
    items = (existing.get("data") or {}).get("items") or (existing.get("data") or [])
    by_name = {d.get("name"): d for d in items if isinstance(d, dict)}
    wanted = [
        {"name": "Mini Gateway 100", "type": "gateway", "protocol": "mini_gateway100", "connection_type": "serial"},
        {"name": "PeakCAN USB", "type": "can_adapter", "protocol": "peakcan", "connection_type": "usb"},
    ]
    for spec in wanted:
        if spec["name"] not in by_name:
            requests.post(f"{BASE}/api/devices/", json=spec, timeout=20)
    items = requests.get(f"{BASE}/api/devices/", timeout=15).json()
    items = (items.get("data") or {}).get("items") or (items.get("data") or [])
    return {d.get("name"): d for d in items if isinstance(d, dict)}


def fake_generation(payload):
    """Return a valid envelope without calling any model."""
    return {
        "code": 0, "message": "success",
        "data": {
            "raw_response": "",
            "parsed": {"test_cases": []},
            "usage": None,
            "dbc": {"status": "skipped"},
            "device_scope": {
                "matched": True,
                "used": [d.get("name") for d in payload.get("available_devices", [])],
                "excluded": [],
            },
        },
    }


def main():
    os.makedirs(OUT, exist_ok=True)
    model_id = ensure_model()
    devices = seed_devices()
    print(f"model={model_id or '<none>'} devices={sorted(devices)}")

    captured = []

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        ctx.add_init_script("localStorage.setItem('testcopilot.onboarding.v2','1')")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def handle_generate(route):
            payload = json.loads(route.request.post_data or "{}")
            if not payload.get("device_scope_confirmed"):
                # Precheck: let the real backend answer. It checks DBC first and
                # returns needs_confirmation without calling any model.
                route.continue_()
                return
            captured.append(payload)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(fake_generation(payload), ensure_ascii=False),
            )

        page.route("**/api/ai/generate-testcases", handle_generate)

        # ---- 1. 需求只点名 MG100 ----
        page.goto(f"{BASE}/ai", wait_until="networkidle")
        page.wait_for_timeout(1200)
        box = page.locator("textarea").first
        box.fill("通过mini-Gateway100采集CAN数据并解析")
        page.get_by_role("button", name="生成测试用例").first.click()
        page.wait_for_timeout(1500)

        check("发出了生成请求", len(captured) == 1, str(len(captured)))
        if captured:
            names = [d.get("name") for d in captured[0].get("available_devices", [])]
            check("available_devices 只含 Mini Gateway 100", names == ["Mini Gateway 100"], str(names))
            check("PeakCAN 不在请求体里", "PeakCAN USB" not in names, str(names))
            check("device_scope_confirmed=true", captured[0].get("device_scope_confirmed") is True,
                  str(captured[0].get("device_scope_confirmed")))
        page.screenshot(path=os.path.join(OUT, "01_named_device.png"))

        # ---- 2. 需求未点名设备：必须先弹确认框 ----
        captured.clear()
        page.goto(f"{BASE}/ai", wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.locator("textarea").first.fill("做一轮基本功能检查")
        page.get_by_role("button", name="生成测试用例").first.click()
        page.wait_for_timeout(1200)

        modal = page.locator(".ant-modal-content").filter(has_text="选择本次使用的设备")
        check("未点名设备时弹出确认框", modal.count() > 0 and modal.first.is_visible(),
              str(modal.count()))
        check("未确认前没有发出已确认的生成请求", len(captured) == 0, str(len(captured)))
        checks = modal.locator(".ant-checkbox-wrapper")
        check("确认框列出全部设备", checks.count() == 2, str(checks.count()))
        page.screenshot(path=os.path.join(OUT, "02_device_picker.png"))

        # 勾选 PeakCAN 后确认
        modal.locator(".ant-checkbox-wrapper").filter(has_text="PeakCAN USB").click()
        page.wait_for_timeout(300)
        modal.get_by_role("button", name="生成测试用例").click()
        page.wait_for_timeout(1500)
        check("确认后发出一次请求", len(captured) == 1, str(len(captured)))
        if captured:
            names = [d.get("name") for d in captured[0].get("available_devices", [])]
            check("只发送用户勾选的设备", names == ["PeakCAN USB"], str(names))

        # ---- 3. 需求点名两台设备：两台都保留 ----
        captured.clear()
        page.goto(f"{BASE}/ai", wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.locator("textarea").first.fill("同时用 PeakCAN USB 发、Mini Gateway 100 收")
        page.get_by_role("button", name="生成测试用例").first.click()
        page.wait_for_timeout(1500)
        check("点名两台设备时直接生成（不弹框）", len(captured) == 1, str(len(captured)))
        if captured:
            names = sorted(d.get("name") for d in captured[0].get("available_devices", []))
            check("两台设备都保留", names == ["Mini Gateway 100", "PeakCAN USB"], str(names))
        page.screenshot(path=os.path.join(OUT, "03_two_devices.png"))

        check("无未捕获的浏览器异常", errors == [], str(errors)[:200])
        ctx.close()
        browser.close()

    print()
    if failed:
        print(f"{failed} check(s) FAILED ({passed} passed)")
        sys.exit(1)
    print(f"Device-scope browser E2E passed ({passed} checks).")


if __name__ == "__main__":
    main()
