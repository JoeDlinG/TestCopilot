#!/usr/bin/env python3
"""Issue #36 follow-up guards: 生成用例时只看需求里点名的设备。

背景：生成接口曾把**所有**已注册设备塞进 prompt，prompt 里又把某个品牌写成
「默认发送方」，于是「让网关接收 X 信号」的需求也被补出两条「激励报文周期发送 ·
PeakCAN USB」用例 —— 用户从未要求。

本套件守住三件事：

1. **范围** — ``_scope_devices`` 只保留需求点名的设备；名称命中优先于协议命中；
   通用类别（type="can"）不能当设备标识；一个都没点名时返回全部并标记未命中
   （由 UI 让用户确认）。
2. **Prompt** — 跨设备段落去品牌化，并带「不得自行引入激励源设备」的硬约束。
3. **Skill** — 自动检测到的设备 Skill 必须限制在范围内，提到 "CAN" 不得注入
   无关适配器的命令语法。

Run: ``python3 Test/test_device_scope_generation.py``
"""
import io
import os
import sys
from typing import List

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)

from app.services.ai_service import (  # noqa: E402
    _build_skill_context,
    _device_needles,
    _scope_devices,
)

_failures: List[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


MG100 = {"id": "d1", "name": "Mini Gateway 100", "protocol": "mini_gateway100", "type": "gateway"}
PEAK = {"id": "d2", "name": "PeakCAN USB", "protocol": "peakcan", "type": "can"}
MG100_B = {"id": "d3", "name": "MG100 二号", "protocol": "mini_gateway100", "type": "gateway"}
DEVICES = [MG100, PEAK, MG100_B]

print("== 1. 设备范围 ==")

used, dropped, matched = _scope_devices(DEVICES, "通过mini-Gateway100接受CAN消息，分析信号Engine Speed。")
check("需求只提 MG100 时不再带上 PeakCAN", [d["name"] for d in used] == ["Mini Gateway 100"],
      str([d["name"] for d in used]))
check("被排除的设备有记录", [d["name"] for d in dropped] == ["PeakCAN USB", "MG100 二号"],
      str([d["name"] for d in dropped]))
check("命中结果标记为 matched", matched is True)

used, dropped, matched = _scope_devices(DEVICES, "用 MG100 接收 EngineData")
check("简写 MG100 能匹配 Mini Gateway 100", [d["name"] for d in used] == ["Mini Gateway 100"],
      str([d["name"] for d in used]))

used, _, matched = _scope_devices(DEVICES, "同时用 PeakCAN USB 发、Mini Gateway 100 收")
check("需求点名两台设备时两台都保留",
      sorted(d["name"] for d in used) == ["Mini Gateway 100", "PeakCAN USB"],
      str([d["name"] for d in used]))

used, _, matched = _scope_devices(DEVICES, "分析一下信号")
check("需求未点名设备时保留全部并标记未命中",
      len(used) == 3 and matched is False, f"{len(used)} matched={matched}")

used, _, matched = _scope_devices(DEVICES, "用 peakcan 发一帧")
check("协议名也能定位设备", [d["name"] for d in used] == ["PeakCAN USB"],
      str([d["name"] for d in used]))

used, _, matched = _scope_devices([MG100], "")
check("空需求不裁剪设备", len(used) == 1 and matched is False)

check("type 不参与匹配（CAN 不会命中所有 CAN 设备）",
      "can" not in _device_needles(PEAK) and "can" not in _device_needles(MG100),
      str(_device_needles(PEAK)))

used, _, matched = _scope_devices(DEVICES, "使用 CAN 设备测试")
check("只说 CAN 不构成设备命中（交给 UI 确认，不静默裁剪）",
      matched is False and len(used) == 3, f"matched={matched} used={[d['name'] for d in used]}")

print("== 2. Prompt 契约 ==")

src = io.open(os.path.join(BACKEND, "app", "services", "ai_service.py"), encoding="utf-8").read()
for banned in ("PeakCAN sends", "PeakCAN `send_periodic` with `period_ms` set to the requested"):
    check(f"prompt 已移除品牌默认示例：{banned[:22]}", banned not in src)

for required in (
    "DEVICE SCOPE (hard rule",
    "Registration is not intent",
    "NEVER invent a stimulus / sender device",
    "applies ONLY when the requirement text explicitly names two or more devices",
    "The number of entries in \"Available devices\" is NOT a trigger",
):
    check(f"prompt 含约束：{required[:38]}", required in src)

print("== 3. Skill 自动检测范围 ==")

broad = _build_skill_context([], auto_detect_text="CAN总线测试")
scoped = _build_skill_context(
    [], auto_detect_text="CAN总线测试", allowed_protocols=["mini_gateway100"]
)
check("宽泛 CAN 文本仍能自动命中设备 skill（基线）", "PeakCAN" in broad or "peakcan" in broad)
check("范围外的 skill 不被自动注入", "peakcan" not in scoped.lower(), scoped[:60].replace("\n", " "))

explicit = _build_skill_context(
    ["peakcan"], auto_detect_text="", allowed_protocols=["mini_gateway100"]
)
check("用户显式选择的 skill 仍保留", "peakcan" in explicit.lower(), explicit[:60].replace("\n", " "))

print()
if _failures:
    print(f"{len(_failures)} check(s) FAILED")
    sys.exit(1)
print("All device-scope checks passed.")
