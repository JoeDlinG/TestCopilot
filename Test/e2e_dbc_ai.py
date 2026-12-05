#!/usr/bin/env python3
"""Issue #35 browser E2E: AI 助手 CAN DBC 支持（FR1 / FR2 / FR4 的界面部分）。

Real Chromium against a running backend (``AITESTLAB_API`` / ``AITESTLAB_PORT``,
default http://127.0.0.1:8000). Checks, in the AI assistant page:

* ``.dbc`` is offered by the file picker (AC1)
* a ``.dbc`` attachment is imported into the persistent library, shows a
  readable result and a chip — never "success but empty" (AC1 / AC2)
* the DBC tab lists files with size / counts and opens a message + signal
  detail with byte order, range, unit and the enum table (AC3 / AC4)
* search filters messages by name / CAN id / signal name (FR2)
* an unknown message is refused with a readable reason and no empty result
  (AC6), and an ambiguous name opens the candidate picker (AC7)

Run: ``AITESTLAB_API=http://127.0.0.1:8012 python Test/e2e_dbc_ai.py``
"""
import json
import os
import sys
import tempfile
import time
from typing import List

import requests
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("AITESTLAB_API") or f"http://127.0.0.1:{os.environ.get('AITESTLAB_PORT', '8000')}"
SHOT_DIR = os.path.join(HERE, "..", ".build_tmp", "dbc_ai")
os.makedirs(SHOT_DIR, exist_ok=True)

_failures: List[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


# A DBC that is definitely not in the workspace library yet.
UNIQUE_DBC = """VERSION ""

BS_:

BU_: ECU PCAN

BO_ 321 E2eIssue35Frame: 8 ECU
 SG_ E2eSpeed : 0|16@1+ (0.25,0) [0|16000] "rpm" PCAN
 SG_ E2eMode : 16|8@0+ (1,0) [0|255] "" PCAN

CM_ BO_ 321 "issue 35 e2e frame";
VAL_ 321 E2eMode 0 "Off" 1 "On" ;
"""


def ensure_model() -> str:
    """A model row is required before the generate button is enabled."""
    body = requests.get(f"{BASE}/api/ai/models", timeout=15).json()
    data = body.get("data") if isinstance(body, dict) else body
    items = data.get("items") if isinstance(data, dict) else data
    for m in (items or []):
        if isinstance(m, dict) and m.get("id"):
            return m["id"]
    payload = {
        "name": "e2e-issue35", "provider": "openai", "model_name": "gpt-4o-mini",
        "api_key": "sk-e2e-not-used", "base_url": "https://api.openai.com/v1",
        "is_default": True,
    }
    r = requests.post(f"{BASE}/api/ai/models", json=payload, timeout=20)
    body = r.json()
    data = body.get("data") if isinstance(body, dict) else body
    return (data or {}).get("id") or ""


def cleanup_dbc(name: str) -> None:
    try:
        files = requests.get(f"{BASE}/api/dbc/files", timeout=15).json()
        for f in files:
            if f.get("name") == name:
                requests.delete(f"{BASE}/api/dbc/files/{f['id']}", timeout=15)
    except Exception:
        pass


def close_modals(page) -> None:
    """A leftover dialog would swallow every later click."""
    for _ in range(3):
        btn = page.locator(".ant-modal-wrap:visible .ant-modal-close")
        if btn.count() == 0:
            break
        try:
            btn.first.click(timeout=3000)
            page.wait_for_timeout(400)
        except Exception:
            break


def run() -> int:
    model_id = ensure_model()
    check("a model is configured", bool(model_id), model_id)

    tmpdir = tempfile.mkdtemp(prefix="issue35_")
    dbc_path = os.path.join(tmpdir, "e2e_issue35.dbc")
    with open(dbc_path, "w", encoding="utf-8") as fh:
        fh.write(UNIQUE_DBC)

    # A crashed earlier run may have left the file behind; start from a known
    # state so the import is a real import and not a duplicate.
    cleanup_dbc("e2e_issue35")

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        ctx.add_init_script("localStorage.setItem('testcopilot.onboarding.v2','1')")
        page = ctx.new_page()
        errors: List[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(f"{BASE}/ai", wait_until="networkidle")
        page.wait_for_timeout(1200)

        # ---- FR1: .dbc offered by the picker ----
        accept = page.locator('input[type="file"]').first.get_attribute("accept") or ""
        check("file picker offers .dbc", ".dbc" in accept.lower(), accept)

        # ---- FR1: importing a .dbc attachment ----
        before = len(requests.get(f"{BASE}/api/dbc/files", timeout=15).json())
        page.locator('input[type="file"]').first.set_input_files(dbc_path)
        page.wait_for_timeout(2000)
        after = len(requests.get(f"{BASE}/api/dbc/files", timeout=15).json())
        check("attachment import added a DBC file", after == before + 1, f"{before} -> {after}")

        chip = page.locator("text=e2e_issue35.dbc").first
        check("attachment chip is shown", chip.count() > 0)
        tagged = page.locator("text=In DBC library").or_(page.locator("text=已导入DBC库"))
        check("chip marks the file as imported", tagged.count() > 0)
        page.screenshot(path=os.path.join(SHOT_DIR, "01_attachment_imported.png"))

        # ---- FR2: DBC tab ----
        tab = page.locator(".ant-tabs-tab", has_text="DBC").first
        check("AI assistant has a DBC tab", tab.count() > 0)
        tab.click()
        page.wait_for_timeout(1200)

        rows = page.locator(".ant-table-tbody tr.ant-table-row")
        check("DBC tab lists imported files", rows.count() >= 1, str(rows.count()))
        body_text = page.locator("body").inner_text()
        check("file list shows a size column", "KB" in body_text or " B" in body_text)
        page.screenshot(path=os.path.join(SHOT_DIR, "02_dbc_tab_files.png"))

        # ---- FR2: message + signal detail ----
        target_row = page.locator(".ant-table-tbody tr.ant-table-row", has_text="e2e_issue35").first
        check("newly imported file is listed", target_row.count() > 0)
        target_row.locator("button", has_text="查看").or_(
            target_row.locator("button", has_text="View")
        ).first.click()
        page.wait_for_timeout(1200)

        detail_text = page.locator("body").inner_text()
        check("message list shows the frame", "E2eIssue35Frame" in detail_text)
        check("message list shows CAN id", "0x141" in detail_text, "expected 0x141 for id 321")
        check("conversion formula is explained",
              "物理值" in detail_text or "Physical value" in detail_text)
        page.screenshot(path=os.path.join(SHOT_DIR, "03_message_list.png"))

        # Signal detail is expanded by default (a search hit must be readable
        # without extra clicks), so there is nothing to click here.
        page.wait_for_timeout(600)
        sig_text = page.locator("body").inner_text()
        for needle in ("E2eSpeed", "E2eMode", "Intel", "Motorola", "rpm"):
            check(f"signal detail shows {needle}", needle in sig_text)
        check("enum table shows raw value and meaning",
              ("0" in sig_text and ("Off" in sig_text and "On" in sig_text)))
        page.screenshot(path=os.path.join(SHOT_DIR, "04_signal_detail.png"))

        # ---- FR2: search ----
        search = page.locator('input[placeholder*="搜索"], input[placeholder*="Search"]').first
        check("detail view has a search box", search.count() > 0)
        if search.count() > 0:
            search.fill("E2eMode")
            page.wait_for_timeout(600)
            check("search by signal name keeps the frame",
                  page.locator("text=E2eIssue35Frame").count() > 0)
            search.fill("0x141")
            page.wait_for_timeout(600)
            check("search by CAN id keeps the frame",
                  page.locator("text=E2eIssue35Frame").count() > 0)
            search.fill("zzz-no-such")
            page.wait_for_timeout(600)
            check("no match shows an empty state with a clear action",
                  page.locator("text=无匹配的报文或信号").or_(
                      page.locator("text=No matching message or signal")).count() > 0)
            page.screenshot(path=os.path.join(SHOT_DIR, "05_search_no_match.png"))
            page.locator("button", has_text="清空搜索").or_(
                page.locator("button", has_text="Clear search")).first.click()
            page.wait_for_timeout(400)

        # ---- FR4: refusal for an unknown message ----
        box = page.locator("textarea").first
        box.fill("发送 DBC 中的消息 NoSuchFrame")
        page.wait_for_timeout(300)
        page.locator("button", has_text="生成测试用例").or_(
            page.locator("button", has_text="Generate cases")).first.click()
        page.wait_for_timeout(2500)
        refusal = page.locator("text=未生成用例").or_(page.locator("text=No test case generated"))
        check("unknown message is refused with a readable reason", refusal.count() > 0)
        page.screenshot(path=os.path.join(SHOT_DIR, "06_refusal_unknown.png"))

        # ---- FR4: ambiguity opens the candidate picker ----
        close_modals(page)
        box = page.locator("textarea").first
        box.fill("发送 DBC 中的消息 EngineData")
        page.wait_for_timeout(300)
        page.locator("button", has_text="生成测试用例").or_(
            page.locator("button", has_text="Generate cases")).first.click()
        page.wait_for_timeout(2500)
        picker = page.locator(".ant-modal-content", has_text="EngineData")
        ambiguous = picker.count() > 0 or page.locator("text=选择目标报文").count() > 0
        check("ambiguous target asks the user to pick", ambiguous)
        page.screenshot(path=os.path.join(SHOT_DIR, "07_ambiguous_picker.png"))

        check("no uncaught browser errors", not errors, str(errors[:3]))
        browser.close()

    cleanup_dbc("e2e_issue35")

    print("\n" + "=" * 60)
    if _failures:
        print(f"FAILED: {len(_failures)} check(s)")
        for f in _failures:
            print("  - " + f)
        return 1
    print("Issue #35 browser E2E passed.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
