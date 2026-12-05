#!/usr/bin/env python3
"""Source-level guard for the responsive layout rules behind issue #36.

The real proof is the browser suite ``Test/e2e_responsive_layout.py`` (needs
Playwright + a running backend, so it stays out of ``run_all.sh``). This suite is
the cheap always-on counterpart: it fails the build if somebody reintroduces the
patterns that pushed buttons and dialogs outside a non-maximised window.

Rules enforced:

  A. every ``justifyContent: 'space-between'`` inline style object must be able
     to wrap (``flexWrap``) — a title/action row that cannot wrap is exactly how
     查询数据库 / 生成测试用例 / 发送 ended up past the right edge;
  B. the AI assistant toolbar must be the wrapping flex groups (testid +
     ``flexWrap``) and its skill select must be allowed to shrink
     (``minWidth: 0``), never a fixed ``minWidth: 260``;
  C. the slash-command overlay must carry its testid and a height cap;
  D. no page may pin a wide ``minWidth`` on a full-page container (that forces a
     page-level horizontal scroll);
  E. every antd ``<Table>`` must scroll horizontally (``scroll={{ x: ... }}``),
     per docs/FRONTEND_TABLE_SPEC.md — a table that cannot scroll pushes its
     action buttons out of the card;
  F. modal bodies must be height-capped so a dialog never grows taller than the
     window and hides its own footer;
  G. the browser suite must still exist.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
SRC = os.path.join(ROOT, "frontend", "src")

_fails = []


def check(label, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _fails.append(label)
    return ok


def tsx_files():
    for dirpath, _dirs, files in os.walk(SRC):
        for fn in files:
            if fn.endswith(".tsx"):
                yield os.path.join(dirpath, fn)


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return mask_comments(fh.read())


_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.S)
_COMMENT_LINE = re.compile(r"(?<!:)//[^\n]*")


def mask_comments(text):
    """Blank out comments (keeping offsets) so a rule never trips on prose."""
    text = _COMMENT_BLOCK.sub(lambda m: " " * len(m.group(0)), text)
    return _COMMENT_LINE.sub(lambda m: " " * len(m.group(0)), text)


def style_object(text, idx):
    """Bounds of the {...} style object that contains character index idx."""
    start = text.rfind("{", 0, idx)
    if start < 0:
        return None
    depth = 0
    i = start
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return start, i
        i += 1
    return None


def style_object_after(text, idx):
    """Bounds of the first ``style={{ ... }}`` object that starts after idx."""
    marker = text.find("style={{", idx)
    if marker < 0:
        return None
    return style_object(text, marker + len("style=") + 1)


def tag_text(text, idx):
    """Text of the JSX opening tag starting at idx (up to its closing '>')."""
    i = idx
    # skip a TypeScript generic argument list: <Table<RecordType> ... >
    after = idx + len("<Table")
    if text[after:after + 1] == "<":
        close = text.find(">", after)
        if close < 0:
            return text[idx:]
        i = close + 1
    depth = 0
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == ">" and depth == 0:
            return text[idx:i + 1]
        i += 1
    return text[idx:]


def rule_a_wrap_rows():
    offenders = []
    total = 0
    for path in tsx_files():
        text = read(path)
        for m in re.finditer(r"justifyContent: 'space-between'", text):
            total += 1
            bounds = style_object(text, m.start())
            obj = text[bounds[0]:bounds[1] + 1] if bounds else ""
            if "flexWrap" in obj:
                continue
            # an antd <Space wrap> wraps through its own prop instead
            head = text[max(0, m.start() - 160):m.start()]
            if re.search(r"<Space[^>]*\bwrap\b", head):
                continue
            line = text[:m.start()].count("\n") + 1
            offenders.append(f"{os.path.relpath(path, ROOT)}:{line}")
    check(f"A. all {total} space-between rows can wrap", not offenders,
          "; ".join(offenders[:6]))


def rule_b_ai_toolbar():
    path = os.path.join(SRC, "pages", "AIChat.tsx")
    text = read(path)
    check("B1. AI toolbar keeps its testid", 'data-testid="chat-toolbar"' in text)
    idx = text.find('data-testid="chat-toolbar"')
    bounds = style_object_after(text, idx) if idx >= 0 else None
    obj = text[bounds[0]:bounds[1] + 1] if bounds else ""
    check("B2. AI toolbar style wraps", "flexWrap: 'wrap'" in obj, obj[:120])
    check("B3. skill select may shrink", "minWidth: 0" in text and "minWidth: 260" not in text,
          "fixed minWidth: 260 reintroduced?")
    check("B4. toolbar groups wrap (no bare antd <Space> row)",
          "<Space>\n            <Upload" not in text)


def rule_c_slash_menu():
    text = read(os.path.join(SRC, "pages", "AIChat.tsx"))
    idx = text.find('data-testid="slash-menu"')
    check("C1. slash menu keeps its testid", idx >= 0)
    if idx >= 0:
        bounds = style_object(text, idx)
        obj = text[bounds[0]:bounds[1] + 1] if bounds else ""
        check("C2. slash menu is height capped", "maxHeight" in obj, obj[:120])


def rule_d_no_wide_minwidth():
    offenders = []
    for path in tsx_files():
        text = read(path)
        for m in re.finditer(r"minWidth: (\d{3,})", text):
            value = int(m.group(1))
            if value >= 600:
                line = text[:m.start()].count("\n") + 1
                offenders.append(f"{os.path.relpath(path, ROOT)}:{line} minWidth={value}")
    check("D. no full-page container pins minWidth >= 600", not offenders,
          "; ".join(offenders[:6]))


def rule_e_tables_scroll():
    offenders = []
    total = 0
    for path in tsx_files():
        text = read(path)
        for m in re.finditer(r"<Table(?![A-Za-z])", text):
            tag = tag_text(text, m.start())
            if "DataTable" in tag:
                continue
            total += 1
            if not re.search(r"scroll=\{\{[^}]*\bx\s*:", tag):
                line = text[:m.start()].count("\n") + 1
                offenders.append(f"{os.path.relpath(path, ROOT)}:{line}")
    check(f"E. all {total} antd <Table> declare scroll.x", not offenders,
          "; ".join(offenders[:6]))


def rule_f_modal_cap():
    css = read(os.path.join(SRC, "index.css"))
    ok = re.search(r"\.ant-modal-body\s*\{[^}]*max-height", css) is not None
    check("F. modal body height is capped", ok)


def rule_g_browser_suite():
    path = os.path.join(HERE, "e2e_responsive_layout.py")
    check("G. browser suite present", os.path.isfile(path))


def main() -> int:
    print("=" * 60)
    print("Responsive layout source guards (issue #36)")
    print("=" * 60)
    rule_a_wrap_rows()
    rule_b_ai_toolbar()
    rule_c_slash_menu()
    rule_d_no_wide_minwidth()
    rule_e_tables_scroll()
    rule_f_modal_cap()
    rule_g_browser_suite()
    print("\n" + "=" * 60)
    if _fails:
        print(f"FAILED: {len(_fails)} check(s): {', '.join(_fails)}")
        return 1
    print("All responsive layout source guards passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
