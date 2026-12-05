#!/usr/bin/env python3
"""Issue #35 guards: AI 助手 CAN DBC 支持（FR1–FR4 的后端部分）。

覆盖三件事，任何一件退化都会让 AI 开始"编造"报文定义：

1. **定位** — ``dbc_service.resolve`` 按报文名 / CAN ID / 信号名跨文件定位，
   每个命中都带来源文件；同名歧义必须报 ``ambiguous`` 而不是猜一个。
2. **拒绝** — ``dbc_ai.resolve_generation_intent`` 在调模型之前拦下
   未导入 DBC / 报文不存在 / 歧义 / 信号超量程 / 枚举未定义。
3. **留痕** — 生成结果标注来源文件与报文；与 DBC 定义冲突的解析项必须被标记。

Run: ``python3 Test/test_dbc_ai_skill.py``
"""
import asyncio
import json
import os
import sys
import tempfile
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)

from app.services.dbc_ai import (  # noqa: E402
    BUILTIN_DBC_SKILL,
    annotate_cases,
    audit_case_against_message,
    extract_assignments,
    extract_refs,
    mentions_dbc,
    physical_bounds,
    raw_bounds,
    resolve_generation_intent,
    to_raw,
    validate_signal_value,
)
from app.services.dbc_service import dbc_service  # noqa: E402

_failures: List[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        _failures.append(label)


FIXTURE = os.path.join(HERE, "fixtures", "mg100_demo.dbc")
with open(FIXTURE, encoding="utf-8") as fh:
    DBC_TEXT = fh.read()

# A second database that reuses the frame name on purpose: resolving
# "EngineData" must then report ambiguity instead of picking one.
DBC_TEXT_DUP = """VERSION ""

BS_:

BU_: ECU PCAN

BO_ 256 EngineData: 8 ECU
 SG_ Rpm : 0|16@1+ (1,0) [0|65535] "rpm" PCAN
"""


# --------------------------------------------------------------- pure helpers

def pure_checks() -> None:
    print("\n-- 纯函数：引用提取 / 取值校验 --")

    check("DBC 关键词识别", mentions_dbc("发送 DBC 中的消息 EngineData") is True)
    check("无关文本不触发 DBC", mentions_dbc("你好，帮我写个用例") is False)

    refs = extract_refs("发送 DBC 中的消息 EngineData")
    check("显式报文引用被提取", "EngineData" in refs["explicit"], str(refs))

    refs2 = extract_refs("把 BatteryStatus 里的信号 Voltage 设为 12.5")
    check("「X 里的信号 Y」两个名字都被提取",
          "BatteryStatus" in refs2["explicit"] and "Voltage" in refs2["explicit"],
          str(refs2))

    refs3 = extract_refs("发送 0x100 报文")
    check("CAN ID 引用被提取", "0x100" in refs3["explicit"], str(refs3))

    assigns = extract_assignments("把信号 Voltage 设为 12.5，EngineSpeed = 800")
    check("信号赋值被提取",
          ("Voltage", 12.5) in assigns and ("EngineSpeed", 800.0) in assigns,
          str(assigns))

    sig = {"name": "EngineSpeed", "length": 16, "is_signed": False,
           "factor": 0.25, "offset": 0, "min": 0, "max": 16000,
           "physical_unit": "rpm", "choices": []}
    check("量程内取值通过", validate_signal_value(sig, 800) is None)
    err = validate_signal_value(sig, 99999)
    check("超量程取值被拒绝", err is not None and "超出量程" in err, str(err))
    check("原始值范围由位长推导", raw_bounds(sig) == (0, 65535), str(raw_bounds(sig)))
    check("物理量程来自 DBC min/max", physical_bounds(sig) == (0, 16000))
    check("物理值反算原始值", to_raw(sig, 800) == 3200, str(to_raw(sig, 800)))

    enum_sig = {"name": "SOC", "length": 8, "is_signed": False, "factor": 0.5,
                "offset": 0, "min": 0, "max": 100, "physical_unit": "%",
                "choices": [{"value": 0, "text": "Empty"}, {"value": 100, "text": "Full"}]}
    check("枚举已定义取值通过", validate_signal_value(enum_sig, 100) is None)
    err = validate_signal_value(enum_sig, 7)
    check("枚举未定义取值被拒绝", err is not None and "未在 DBC" in err, str(err))

    # A signal with no DBC min/max still gets a derived range from its bits.
    derived = {"name": "Raw", "length": 8, "is_signed": True, "factor": 1,
               "offset": 0, "choices": []}
    check("无 min/max 时按位长推导量程", physical_bounds(derived) == (-128, 127),
          str(physical_bounds(derived)))
    check("推导量程能拦住越界值", validate_signal_value(derived, 500) is not None)


# ------------------------------------------------------------------ db checks

async def _db_checks_async() -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base

    with tempfile.TemporaryDirectory() as td:
        engine = create_async_engine(f"sqlite+aiosqlite:///{td}/dbc_ai.db")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

            async with Session() as db:
                print("\n-- 未导入 DBC --")
                files = await dbc_service.list_files(db)
                check("初始列表为空", files == [], str(files))

                intent = await resolve_generation_intent(
                    db, "发送 DBC 中的消息 EngineData", enabled=True
                )
                check("未导入 DBC 时拒绝生成",
                      intent["status"] == "no_dbc" and intent["errors"],
                      json.dumps(intent["errors"], ensure_ascii=False))

                print("\n-- 导入 + 文件清单 --")
                r1 = await dbc_service.import_dbc(db, DBC_TEXT, "mg100_demo.dbc")
                check("导入成功", bool(r1["id"]) and not r1["duplicate"], str(r1))
                files = await dbc_service.list_files(db)
                check("列表带文件大小",
                      len(files) == 1 and files[0]["size"] == len(DBC_TEXT.encode("utf-8")),
                      str(files[0]))

                print("\n-- 跨文件定位 --")
                res = await dbc_service.resolve(db, ["EngineData"])
                check("按报文名精确定位",
                      res["status"] == "ok" and len(res["messages"]) == 1
                      and res["messages"][0]["name"] == "EngineData", str(res["status"]))
                check("命中带来源文件",
                      res["messages"][0].get("file_name") == "mg100_demo",
                      str(res["messages"][0].get("file_name")))
                check("命中带完整信号定义",
                      len(res["messages"][0]["signals"]) == 5,
                      str(len(res["messages"][0]["signals"])))

                res_id = await dbc_service.resolve(db, ["0x100"])
                check("按 0x CAN ID 定位",
                      res_id["status"] == "ok"
                      and res_id["messages"][0]["can_id"] == 256, str(res_id["status"]))

                res_sig = await dbc_service.resolve(db, ["Voltage"])
                check("按信号名定位并带出所属报文",
                      res_sig["status"] == "ok" and len(res_sig["signals"]) == 1
                      and res_sig["signals"][0]["message_name"] == "BatteryStatus",
                      str(res_sig["status"]))
                check("信号命中同时返回报文定义",
                      any(m["name"] == "BatteryStatus" for m in res_sig["messages"]))

                res_none = await dbc_service.resolve(db, ["NoSuchFrame"])
                check("不存在的报文返回 not_found",
                      res_none["status"] == "not_found" and not res_none["messages"],
                      str(res_none["status"]))

                res_all = await dbc_service.resolve(db, [])
                check("空查询返回全部报文",
                      res_all["status"] == "empty_query" and len(res_all["messages"]) == 3,
                      str(len(res_all["messages"])))

                print("\n-- 歧义 --")
                r2 = await dbc_service.import_dbc(db, DBC_TEXT_DUP, "second.dbc")
                check("第二个 DBC 导入成功", bool(r2["id"]), str(r2))
                res_amb = await dbc_service.resolve(db, ["EngineData"])
                check("同名报文报歧义并列出全部候选",
                      res_amb["status"] == "ambiguous" and len(res_amb["messages"]) == 2,
                      f"{res_amb['status']} / {len(res_amb['messages'])}")
                check("候选各自标注来源文件",
                      {m["file_name"] for m in res_amb["messages"]}
                      == {"mg100_demo", "second"},
                      str({m["file_name"] for m in res_amb["messages"]}))

                intent_amb = await resolve_generation_intent(
                    db, "发送 DBC 中的消息 EngineData", enabled=True
                )
                check("歧义时拒绝生成并给候选",
                      intent_amb["status"] == "ambiguous"
                      and len(intent_amb["candidates"]) == 2,
                      str(intent_amb["status"]))
                check("候选含 CAN ID 与来源文件",
                      all(c.get("file_name") and c.get("can_id") is not None
                          for c in intent_amb["candidates"]),
                      str(intent_amb["candidates"][:1]))

                # Disambiguation by explicit id must work on the same data.
                target = None
                for c in intent_amb["candidates"]:
                    if c["file_name"] == "mg100_demo":
                        target = c["message_id"]
                intent_pick = await resolve_generation_intent(
                    db, "发送 DBC 中的消息 EngineData", enabled=True, message_id=target
                )
                check("指定报文 id 后解除歧义",
                      intent_pick["status"] == "ok"
                      and intent_pick["message"]["name"] == "EngineData"
                      and intent_pick["message"]["file_name"] == "mg100_demo",
                      str(intent_pick["status"]))

                print("\n-- 生成前置校验 --")
                ok_intent = await resolve_generation_intent(
                    db, "发送 DBC 中的消息 BatteryStatus", enabled=True
                )
                check("合法指令通过校验", ok_intent["status"] == "ok", str(ok_intent["status"]))
                check("上下文含报文定义与来源",
                      "BatteryStatus" in ok_intent["context"]
                      and "mg100_demo" in ok_intent["context"])

                missing = await resolve_generation_intent(
                    db, "发送 DBC 中的消息 NoSuchFrame", enabled=True
                )
                check("不存在的报文被拒绝",
                      missing["status"] == "not_found" and missing["errors"],
                      str(missing["status"]))

                over = await resolve_generation_intent(
                    db, "把 EngineData 里的信号 EngineSpeed 设为 99999", enabled=True
                )
                check("超量程信号值被拒绝",
                      over["status"] == "invalid_value"
                      and any("超出量程" in e for e in over["errors"]),
                      str(over["errors"]))

                bad_enum = await resolve_generation_intent(
                    db, "把 BatteryStatus 里的信号 SOC 设为 7", enabled=True
                )
                check("未定义枚举值被拒绝",
                      bad_enum["status"] == "invalid_value"
                      and any("未在 DBC" in e for e in bad_enum["errors"]),
                      str(bad_enum["errors"]))

                unknown_sig = await resolve_generation_intent(
                    db, "把 EngineData 里的信号 NoSuchSignal 设为 1", enabled=True
                )
                check("不存在的信号被拒绝",
                      unknown_sig["status"] == "not_found"
                      and unknown_sig["reason"] == "unknown_signal"
                      and any("不存在信号" in e for e in unknown_sig["errors"]),
                      f"{unknown_sig['status']} / {unknown_sig['errors']}")

                # A signal reference must narrow same-named frames: only
                # mg100_demo's EngineData carries EngineSpeed.
                narrowed = await resolve_generation_intent(
                    db, "把 EngineData 里的信号 EngineSpeed 设为 800", enabled=True
                )
                check("信号引用收窄同名报文候选",
                      narrowed["status"] == "ok"
                      and narrowed["message"]["file_name"] == "mg100_demo",
                      f"{narrowed['status']} / "
                      f"{(narrowed.get('message') or {}).get('file_name')}")

                good_val = await resolve_generation_intent(
                    db, "把 BatteryStatus 里的信号 Voltage 设为 12.5", enabled=True
                )
                check("合法信号值通过并换算原始值",
                      good_val["status"] == "ok"
                      and good_val["signal_values"]
                      and good_val["signal_values"][0]["raw"] == 1250,
                      str(good_val["signal_values"]))

                no_target = await resolve_generation_intent(
                    db, "用 DBC 生成一个读取并判定的用例", enabled=True
                )
                check("未指明报文时要求澄清",
                      no_target["status"] == "ambiguous" and no_target["candidates"],
                      str(no_target["status"]))

                skipped = await resolve_generation_intent(db, "帮我写个电源用例")
                check("与 DBC 无关的指令不受影响",
                      skipped["status"] == "skipped" and not skipped["enabled"],
                      str(skipped["status"]))

                print("\n-- 生成结果留痕 --")
                msg = ok_intent["message"]
                parsed = {
                    "test_cases": [
                        {
                            "name": "读电压",
                            "steps": [
                                {
                                    "step_number": 1,
                                    "action": "读取",
                                    "parsers": [
                                        {"name": "Voltage", "start": 0, "length": 16,
                                         "byte_order": "intel", "factor": 0.01, "offset": 0},
                                        {"name": "Voltage", "start": 4, "length": 8,
                                         "byte_order": "motorola", "factor": 1, "offset": 0},
                                    ],
                                }
                            ],
                        }
                    ]
                }
                annotated = annotate_cases(json.loads(json.dumps(parsed)), ok_intent)
                case = annotated["test_cases"][0]
                check("用例标注来源文件与报文",
                      case["dbc_source"]["file_name"] == "mg100_demo"
                      and case["dbc_source"]["message_name"] == "BatteryStatus"
                      and case["dbc_source"]["can_id"] == 257,
                      str(case.get("dbc_source")))
                warns = case.get("dbc_warnings") or []
                check("与 DBC 冲突的解析项被标记",
                      any("start" in w for w in warns)
                      and any("字节序" in w for w in warns)
                      and any("factor" in w for w in warns),
                      str(warns))
                check("一致的解析项不产生告警",
                      not any("start=0" in w for w in warns), str(warns))

                check("未标注的报文不产生告警",
                      audit_case_against_message(
                          {"steps": [{"step_number": 1, "parsers": [{"name": "Nope"}]}]},
                          msg,
                      ) == [])
        finally:
            await engine.dispose()


def db_checks() -> None:
    asyncio.run(_db_checks_async())


# ------------------------------------------------------------------ api checks

def api_checks() -> None:
    print("\n-- HTTP 接口 --")
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from fastapi.testclient import TestClient
    from app.core.database import Base, get_db
    from app.main import app

    with tempfile.TemporaryDirectory() as td:
        engine = create_async_engine(f"sqlite+aiosqlite:///{td}/api.db")
        Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async def prepare():
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

        asyncio.run(prepare())

        async def override_get_db():
            async with Session() as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db
        try:
            client = TestClient(app, raise_server_exceptions=False)

            empty = client.get("/api/dbc/resolve", params={"q": "EngineData"})
            check("未导入时 resolve 返回 no_files",
                  empty.status_code == 200 and empty.json()["status"] == "no_files",
                  str(empty.status_code))

            r = client.post("/api/dbc/import",
                            json={"filename": "mg100_demo.dbc", "content": DBC_TEXT})
            check("导入成功", r.status_code == 200 and r.json().get("id"), str(r.status_code))

            files = client.get("/api/dbc/files")
            check("文件列表带 size",
                  files.status_code == 200 and files.json()[0]["size"] > 0,
                  str(files.json()[0] if files.json() else None))

            res = client.get("/api/dbc/resolve", params={"q": "EngineData"})
            body = res.json()
            check("resolve 命中并标注来源",
                  res.status_code == 200 and body["status"] == "ok"
                  and body["messages"][0]["file_name"] == "mg100_demo",
                  str(body.get("status")))

            multi = client.get("/api/dbc/resolve", params={"q": "EngineData Voltage"})
            check("多词查询返回逐词匹配明细",
                  multi.status_code == 200 and len(multi.json()["matches"]) == 2,
                  str(len(multi.json().get("matches", []))))

            bad = client.get("/api/dbc/resolve", params={"q": "EngineData", "limit": 0})
            check("非法 limit 返回 400", bad.status_code == 400, str(bad.status_code))

            # Empty / oversized / malformed imports must never look successful.
            empty_import = client.post("/api/dbc/import", json={"filename": "x.dbc", "content": ""})
            check("空内容导入被拒绝且非 5xx",
                  empty_import.status_code in (400, 422),
                  str(empty_import.status_code))
            huge = client.post("/api/dbc/import",
                               json={"filename": "big.dbc", "content": "A" * (6 * 1024 * 1024)})
            check("超限导入返回 413", huge.status_code == 413, str(huge.status_code))
            garbage = client.post("/api/dbc/import",
                                  json={"filename": "bad.dbc", "content": "not a dbc at all"})
            check("非法格式导入返回 4xx 且不产生文件",
                  garbage.status_code in (400, 422)
                  and len(client.get("/api/dbc/files").json()) == 1,
                  f"{garbage.status_code} / {len(client.get('/api/dbc/files').json())}")
        finally:
            app.dependency_overrides.pop(get_db, None)


def main() -> int:
    pure_checks()
    db_checks()
    api_checks()
    print("\n" + "=" * 60)
    if _failures:
        print(f"FAILED: {len(_failures)} check(s)")
        for f in _failures:
            print("  - " + f)
        return 1
    print("All DBC AI skill guards passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
