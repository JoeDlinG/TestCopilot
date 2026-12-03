#!/usr/bin/env python3
"""Guards for AI-generated structured result parsers (generation side).

Covers, in order:
  A. prompt contract — generate_test_cases prompt declares `parsers` + bus-agnostic fields
  B. normalisation — _normalize_test_cases keeps/validates parsers on steps
  C. flow landing — _description_to_flow writes config.parsers to action nodes
  D. schema — TestGenerateResponse / TestStep tolerate parsers
  E. extensibility — bus adapter registry (CAN/LIN/Ethernet) + no core edits
  F. anti-hallucination — sample replay flags bad specs
  G. integration — AI JSON -> normalise -> flow -> runtime parse/judge
  H. regression — numeric edges, byte_order contract, real bus-signal context

Run:  python Test/test_ai_parsers.py
"""
import os
import sys
import inspect

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)

PASSED = 0
FAILED = 0


def check(label, condition, detail=""):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  PASS  {label}")
    else:
        FAILED += 1
        print(f"  FAIL  {label} :: {detail}")


def src(path):
    with open(os.path.join(BACKEND, path), "r", encoding="utf-8") as f:
        return f.read()


# --------------------------------------------------------------------------- #
def prompt_checks():
    print("\n[A] prompt contract")
    text = src("app/services/ai_service.py")
    # The parsers contract must live in the generate_test_cases prompt block
    gen = text[text.index("async def generate_test_cases"):]
    gen = gen[:gen.index("async def natural_language_query")] if "async def natural_language_query" in gen else gen
    for token in (
        "parsers", "STRUCTURED RESULT PARSERS", "data_type", "conditions",
        "byte_order", "bus-agnostic",
    ):
        check(f"prompt declares {token}", token in gen)
    check("prompt warns against invented bit offsets", "never invent" in gen)


# --------------------------------------------------------------------------- #
SAMPLE_AI_JSON = {
    "test_cases": [{
        "name": "读取母线电压 · PeakCAN",
        "description": "周期发送并解析 CAN 应答",
        "devices_required": ["PeakCAN"],
        "tags": ["电压"],
        "flow_description": "send then receive",
        "expected_result": "电压在 10~60V",
        "parameters": {},
        "steps": [
            {
                "step_number": 1,
                "action": "发送读电压指令",
                "expected_result": "",
                "parameters": {"command": "send 0x100"},
                "device_type": "PeakCAN",
            },
            {
                "step_number": 2,
                "action": "读取应答并解析电压",
                "expected_result": "10~60V",
                "parameters": {"command": "recv"},
                "device_type": "PeakCAN",
                "parsers": [{
                    "name": "bus_voltage",
                    "data_type": "dec",
                    "start": 0,
                    "length": 2,
                    "unit": "byte",
                    "conditions": {"min": 10, "max": 60},
                }],
            },
        ],
    }]
}


def normalisation_checks():
    print("\n[B] normalisation keeps parsers")
    from app.services.ai_service import _normalize_test_cases
    out = _normalize_test_cases(SAMPLE_AI_JSON)
    steps = out["test_cases"][0]["steps"]
    check("step count preserved", len(steps) == 2, str(len(steps)))
    check("send step has no parsers key added", "parsers" not in steps[0])
    recv = steps[1]
    check("recv step keeps parsers", isinstance(recv.get("parsers"), list), str(recv))
    check("parser name kept", recv["parsers"][0]["name"] == "bus_voltage")
    check("parser conditions kept", recv["parsers"][0]["conditions"]["max"] == 60)

    # malformed parsers are dropped (never reach the runtime to cause a bad judgement)
    bad = {"test_cases": [{"steps": [{"action": "x", "parsers": "not-a-list"}]}]}
    out2 = _normalize_test_cases(bad)
    check("non-list parsers dropped (never reach runtime)",
          "parsers" not in out2["test_cases"][0]["steps"][0])


# --------------------------------------------------------------------------- #
def flow_checks():
    print("\n[C] flow landing")
    from app.services.testgen_service import testgen_service
    nodes, edges = testgen_service._description_to_flow(
        SAMPLE_AI_JSON["test_cases"][0]["steps"], "send then receive"
    )
    action_nodes = [n for n in nodes if n["type"] == "action"]
    with_parsers = [n for n in action_nodes if n["config"].get("parsers")]
    check("one action node carries parsers", len(with_parsers) == 1,
          f"found {len(with_parsers)}")
    if with_parsers:
        p = with_parsers[0]["config"]["parsers"][0]
        check("flow parser spec intact", p.get("name") == "bus_voltage" and
              p.get("conditions", {}).get("max") == 60, str(p))
    check("send-only node has empty parsers",
          any(not n["config"].get("parsers") for n in action_nodes))


# --------------------------------------------------------------------------- #
def schema_checks():
    print("\n[D] schema tolerance")
    text = src("app/schemas/schemas.py")
    check("TestCaseGenerateResponse.parsed is open Dict",
          "parsed: Dict[str, Any]" in text)
    check("TestStep.parameters is Dict[str, Any] (parsers pass-through)",
          "parameters: Dict[str, Any]" in text)


# --------------------------------------------------------------------------- #
def extensibility_checks():
    print("\n[E] bus adapter extensibility")
    from app.services.parser_spec_service import (
        parser_spec_registry, normalise_parser_spec, CanBusAdapter,
    )
    check("registry ships generic/can/lin/ethernet",
          all(b in parser_spec_registry.types() for b in ("generic", "can", "lin", "ethernet")),
          str(parser_spec_registry.types()))
    check("CAN adapter registered as BusAdapter",
          isinstance(parser_spec_registry.get("can"), CanBusAdapter))
    check("unknown bus falls back to generic (no crash)",
          parser_spec_registry.get("future_bus").bus_type == "generic")

    spec, problems = normalise_parser_spec({
        "name": "v", "data_type": "dec", "start": 0, "length": 2,
        "unit": "byte", "conditions": {"min": 1, "max": 5},
    }, bus_type="lin")
    check("LIN bus spec normalises", spec is not None and spec["source"]["bus"] == "lin",
          str(spec))
    check("valid spec has no problems", problems == [], str(problems))

    # can adapter build via real DBC helper
    sig = {"name": "Temp", "start": 0, "length": 8, "byte_order": "intel",
           "is_signed": False, "factor": 1.0, "offset": -40.0}
    built = CanBusAdapter().build(sig, {"message_id": 256})
    check("CAN adapter builds byte_order spec", built.get("byte_order") == "intel", str(built))

    # registration-based extension: add a new bus at runtime, no core edit
    from app.services.parser_spec_service import BusAdapter
    class FlexBusAdapter(BusAdapter):
        bus_type = "flexray"
    parser_spec_registry.register(FlexBusAdapter())
    check("new bus registers without core edit", parser_spec_registry.has("flexray"))

    # AI source injection: CAN adapter can surface real DBC signals
    import asyncio
    from app.services.parser_spec_service import build_bus_signal_context
    check("build_bus_signal_context is awaitable/defined", callable(build_bus_signal_context))


# --------------------------------------------------------------------------- #
def anti_hallucination_checks():
    print("\n[F] anti-hallucination replay")
    from app.services.parser_spec_service import validate_parsers_against_samples
    good = {"name": "ok", "data_type": "dec", "start": 0, "length": 1,
            "unit": "byte", "conditions": {"min": 10, "max": 60}}
    bad = {"name": "bad", "data_type": "dec", "start": 999, "length": 4,
           "unit": "byte", "conditions": {"min": 10, "max": 60}}
    reports = validate_parsers_against_samples([good, bad], ["0x20"])
    check("in-range spec not flagged", reports[0]["needs_review"] is False, str(reports[0]))
    check("out-of-range spec flagged", reports[1]["needs_review"] is True, str(reports[1]))

    from app.services.parser_spec_service import flag_parser_reviews
    parsed_case = {"test_cases": [{"steps": [{
        "parsers": [
            {"name": "ok", "data_type": "dec", "start": 0, "length": 1, "unit": "byte"},
            {"name": "bad", "data_type": "dec", "start": 999, "length": 4, "unit": "byte"},
        ]}]}]}
    flagged = flag_parser_reviews(parsed_case, [])
    p0, p1 = flagged["test_cases"][0]["steps"][0]["parsers"]
    check("flag_parser_reviews keeps parsers", len(flagged["test_cases"][0]["steps"][0]["parsers"]) == 2)
    check("valid parser not review-flagged", p0.get("_review", {}).get("needs_review") is False,
          str(p0))
    check("bad parser review-flagged", p1.get("_review", {}).get("needs_review") is True,
          str(p1))


# --------------------------------------------------------------------------- #
def integration_checks():
    print("\n[G] integration: AI JSON -> flow -> runtime")
    from app.services.testgen_service import testgen_service
    from app.services.response_parser import ResponseParser
    from app.services.parser_spec_service import normalise_parser_specs

    steps = SAMPLE_AI_JSON["test_cases"][0]["steps"]
    raw_parsers = steps[1]["parsers"]
    specs, problems = normalise_parser_specs(raw_parsers)
    check("specs normalised", len(specs) == 1 and not problems, str(problems))

    nodes, _ = testgen_service._description_to_flow(steps, "x")
    node = next(n for n in nodes if n["config"].get("parsers"))
    parsers = node["config"]["parsers"]
    # runtime reads config.parsers via parse_all -> same engine as execution
    ok_results = ResponseParser.parse_all("0x0014", parsers)  # 20 in [10,60]
    check("runtime judges parsed value", all(r.get("ok") for r in ok_results),
          str(ok_results))
    bad_results = ResponseParser.parse_all("0x0064", parsers)  # 100 out of range
    check("runtime fails out-of-range value", any(not r.get("ok") for r in bad_results),
          str(bad_results))


def regression_checks():
    """Runtime guards for defects found while reviewing v2.3.16.

    These call the real functions (no source-string scanning): a malformed
    AI parser spec must never abort generation, and the bus context handed to
    the model must use the same canonical ParserSpec shape as the UI.
    """
    print("\n[H] regression: numeric edges / byte_order / bus context")
    import asyncio
    from app.services.parser_spec_service import (
        normalise_parser_spec, normalise_parser_specs, flag_parser_reviews,
        build_bus_signal_context, CanBusAdapter, _finite_json,
    )

    # NaN/Inf used to reach int() and raise ValueError/OverflowError, which
    # escaped _normalize_test_cases and turned the whole generation into 500.
    for label, value in (("nan", "nan"), ("inf", "inf"), ("1e309", 1e309)):
        try:
            spec, problems = normalise_parser_spec({"name": "x", "length": value})
            check(f"length={label} dropped without raising",
                  spec is None and any("length" in p for p in problems),
                  f"{spec} {problems}")
        except Exception as exc:
            check(f"length={label} dropped without raising", False,
                  f"{type(exc).__name__}: {exc}")

    for label, value in (("nan", "nan"), ("inf", float("inf"))):
        try:
            spec, problems = normalise_parser_spec(
                {"name": "x", "length": 1, "start": value})
            check(f"start={label} clamped without raising",
                  spec is not None and spec["start"] == 0
                  and any("start" in p for p in problems), f"{spec} {problems}")
        except Exception as exc:
            check(f"start={label} clamped without raising", False,
                  f"{type(exc).__name__}: {exc}")

    specs, problems = normalise_parser_specs([
        {"name": "good", "length": 1},
        {"name": "poison", "length": "nan"},
        {"name": "good2", "length": 2},
    ])
    check("one poison item does not abort the batch",
          [s["name"] for s in specs] == ["good", "good2"] and len(problems) == 1,
          f"{[s['name'] for s in specs]} {problems}")

    spec, _ = normalise_parser_spec(
        {"name": "x", "length": 1, "conditions": {"equals": ""}})
    check("empty equals does not become a judgement rule",
          spec is not None and "conditions" not in spec, str(spec))

    for raw_bo, expected in (("little_endian", "intel"), ("big_endian", "motorola"),
                             ("intel", "intel"), ("motorola", "motorola")):
        s, probs = normalise_parser_spec(
            {"name": "s", "length": 8, "byte_order": raw_bo})
        check(f"byte_order {raw_bo} -> {expected}",
              s["byte_order"] == expected and s["source"]["bus"] == "can"
              and not probs, f"{s} {probs}")
    s, probs = normalise_parser_spec(
        {"name": "s", "length": 8, "byte_order": "garbage"})
    check("invalid byte_order falls back with a note",
          s["byte_order"] == "intel" and any("byte_order" in p for p in probs),
          f"{s} {probs}")

    # With real captured replies the full needs_review report must be used
    # (the old extra branch was dead code because the probe was already set).
    parsed = {"test_cases": [{"steps": [{"parsers": [
        {"name": "ok", "data_type": "dec", "start": 0, "length": 1, "unit": "byte"},
        {"name": "never", "data_type": "dec", "start": 0, "length": 1,
         "unit": "byte", "conditions": {"min": 9999}},
    ]}]}]}
    flagged = flag_parser_reviews(parsed, ["0x01"])
    reviews = {p["name"]: p["_review"]["needs_review"]
               for p in flagged["test_cases"][0]["steps"][0]["parsers"]}
    check("real sample: failed judgement is flagged",
          reviews == {"ok": False, "never": True}, str(reviews))

    encoded = _finite_json({"factor": float("nan"), "nested": [float("inf")]})
    check("non-finite floats sanitised in prompt JSON",
          "NaN" not in encoded and "Infinity" not in encoded
          and "null" in encoded, encoded)

    async def _ctx():
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from app.models.models import Base, DbcFile, DbcMessage, DbcSignal
        eng = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with eng.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(
                c, tables=[DbcFile.__table__, DbcMessage.__table__,
                           DbcSignal.__table__]))
        session = async_sessionmaker(eng, expire_on_commit=False)
        async with session() as db:
            db.add_all([
                DbcFile(id="f1", name="demo", filename="demo.dbc",
                        sha256="0" * 64, content="BO_ 256 Msg: 8 ECU"),
                DbcMessage(id="m1", file_id="f1", message_id=0x100,
                           name="Msg", dlc=8),
                DbcSignal(id="s1", message_id_fk="m1", name="Speed", start=0,
                          length=16, byte_order="little_endian", is_signed=False,
                          factor=0.25, offset=0.0, physical_unit="rpm"),
            ])
            await db.commit()
            rows = await CanBusAdapter().signal_context(db)
            ctx = await build_bus_signal_context(db)
        await eng.dispose()
        return rows, ctx

    try:
        rows, ctx = asyncio.run(_ctx())
        check("signal_context returns canonical ParserSpec",
              len(rows) == 1 and rows[0]["byte_order"] == "intel"
              and rows[0]["dbc_message_id"] == 256
              and rows[0]["unit"] == "bit", str(rows[:1]))
        check("prompt has no DB-internal byte_order spelling",
              "little_endian" not in ctx and "dbc_message_id" in ctx, ctx[:200])
    except Exception as exc:
        check("signal_context returns canonical ParserSpec", False,
              f"{type(exc).__name__}: {exc}")
        check("prompt has no DB-internal byte_order spelling", False,
              f"{type(exc).__name__}: {exc}")


def main() -> int:
    print("=" * 60)
    print("AI structured-parser generation guards")
    print("=" * 60)
    prompt_checks()
    normalisation_checks()
    flow_checks()
    schema_checks()
    extensibility_checks()
    anti_hallucination_checks()
    integration_checks()
    regression_checks()
    print("\n" + "=" * 60)
    print(f"RESULT: {PASSED} passed, {FAILED} failed")
    print("=" * 60)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())