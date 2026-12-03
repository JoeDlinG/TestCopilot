"""Generation-side contract for structured result parsers embedded by AI.

The runtime engine (``response_parser`` / ``execution_service`` /
``codegen_service``) already understands ``config.parsers``.  This module is
the *generation* side: it normalises and validates parser specs that an AI
model emits, and provides a pluggable **bus adapter registry** so new buses
(LIN, Ethernet, ...) can be added later by registering an adapter — without
editing the shared normalisation code or the runtime engine.

Design goals
------------
1. Backward compatible: the flat top-level fields (``name``, ``data_type``,
   ``start``, ``length``, ``unit``, ``hex_field``, ``conditions``) and the
   existing DBC fields (``byte_order``/``is_signed``/``factor``/``offset``)
   stay exactly where the runtime reads them.  Nothing here changes runtime.
2. Extensible: bus-specific knowledge lives in a ``BusAdapter`` registered by
   ``bus_type``.  ``normalise`` delegates to the adapter via a lookup, so
   adding a bus is a registration, not an edit to a switch statement.
3. Non-destructive: unknown/extra keys are preserved under ``source`` for
   future buses, and never rejected, so older AI output still imports.
"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple

# Keep in sync with ResponseParser.DATA_TYPES / UNITS but do not import the
# runtime module here (avoids a generation->runtime dependency cycle).
DATA_TYPES = ("hex", "bin", "bool", "dec", "string")
UNITS = ("bit", "byte")


# --------------------------------------------------------------------------- #
# Bus adapter registry
# --------------------------------------------------------------------------- #
class BusAdapter:
    """Base contract for a bus-specific parser-spec producer/validator.

    Subclasses override ``build`` (signal description -> ParserSpec) and may
    override ``validate`` (bus-specific field checks).  The registry, not the
    caller, decides which adapter handles a given ``bus_type``.
    """

    bus_type: str = "generic"
    label: str = "通用"

    def build(
        self, signal: Dict[str, Any], message: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        raise NotImplementedError

    def validate(self, spec: Dict[str, Any]) -> List[str]:
        """Return a list of human-readable problems; empty means valid."""
        return []


class GenericBusAdapter(BusAdapter):
    """No bus-specific logic. Accepts any flat spec as-is."""

    bus_type = "generic"
    label = "通用"

    def build(
        self, signal: Dict[str, Any], message: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return dict(signal)


class CanBusAdapter(BusAdapter):
    """CAN / DBC signal adapter — mirrors the existing DBC->ParserSpec rules.

    Kept here (rather than inline in AI code) so LIN/Ethernet adapters can be
    added symmetrically. The actual DBC conversion delegates to the existing
    ``signal_to_parser_spec`` to guarantee bit-identical output with the UI's
    DbcSignalPicker.
    """

    bus_type = "can"
    label = "CAN (DBC)"

    def build(
        self, signal: Dict[str, Any], message: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        from app.services.dbc_parser import signal_to_parser_spec

        message_id = (message or {}).get("message_id")
        return signal_to_parser_spec(signal, message_id=message_id)

    def validate(self, spec: Dict[str, Any]) -> List[str]:
        problems: List[str] = []
        bo = spec.get("byte_order")
        if bo is not None and str(bo).lower() not in ("intel", "motorola"):
            problems.append(f"byte_order 必须是 intel/motorola，实际 {bo!r}")
        return problems

    async def signal_context(self, db: Any) -> List[Dict[str, Any]]:
        """Real DBC signals as canonical ParserSpecs for AI context.

        Uses the same ``signal_to_parser_spec`` as DbcSignalPicker, so the
        prompt shows intel/motorola + dbc_message_id instead of the DB's
        internal little_endian spelling with no frame id at all.
        """
        from sqlalchemy import select
        from app.models.models import DbcSignal, DbcMessage
        from app.services.dbc_parser import signal_to_parser_spec

        rows = (await db.execute(
            select(DbcSignal, DbcMessage.message_id)
            .join(DbcMessage, DbcSignal.message_id_fk == DbcMessage.id)
            .order_by(DbcMessage.message_id, DbcSignal.start)
            .limit(40)
        )).all()
        out: List[Dict[str, Any]] = []
        for signal, message_id in rows:
            out.append(signal_to_parser_spec({
                "name": signal.name,
                "start": signal.start,
                "length": signal.length,
                "byte_order": signal.byte_order,
                "is_signed": bool(signal.is_signed),
                "factor": signal.factor,
                "offset": signal.offset,
                "physical_unit": signal.physical_unit,
            }, message_id=message_id))
        return out


class LinBusAdapter(BusAdapter):
    """LIN bus adapter — reserved extension point.

    LIN frames use a single signal-carrying response with a protected
    identifier and checksum. The flat spec (start/length/unit/conditions) is
    already sufficient for the runtime; this adapter exists so a future LIN
    signal catalogue can map into ParserSpec without touching core code.
    Register concrete mapping logic here when LIN devices are onboarded.
    """

    bus_type = "lin"
    label = "LIN (预留)"

    def build(
        self, signal: Dict[str, Any], message: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        spec = dict(signal)
        spec.setdefault("unit", "byte")
        return spec


class EthernetBusAdapter(BusAdapter):
    """Ethernet bus adapter — reserved extension point.

    Ethernet payloads are byte streams (e.g. TCP/UDP payload, Modbus/TCP PDU).
    The generic byte/bit slicer covers the common case; a future protocol
    registry can enrich this adapter with offset conventions without any
    change to normalisation or the runtime engine.
    """

    bus_type = "ethernet"
    label = "以太网 (预留)"

    def build(
        self, signal: Dict[str, Any], message: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        spec = dict(signal)
        spec.setdefault("unit", "byte")
        return spec


class ParserSpecRegistry:
    """Registry keyed by ``bus_type``. Register to extend, never edit core."""

    def __init__(self) -> None:
        self._adapters: Dict[str, BusAdapter] = {}

    def register(self, adapter: BusAdapter) -> None:
        self._adapters[adapter.bus_type.lower()] = adapter

    def get(self, bus_type: Optional[str]) -> BusAdapter:
        key = str(bus_type or "generic").lower()
        return self._adapters.get(key, self._adapters["generic"])

    def has(self, bus_type: Optional[str]) -> bool:
        return str(bus_type or "generic").lower() in self._adapters

    def types(self) -> List[str]:
        return sorted(self._adapters)


parser_spec_registry = ParserSpecRegistry()
parser_spec_registry.register(GenericBusAdapter())
parser_spec_registry.register(CanBusAdapter())
parser_spec_registry.register(LinBusAdapter())
parser_spec_registry.register(EthernetBusAdapter())


# --------------------------------------------------------------------------- #
# Normalisation / validation (bus-agnostic core)
# --------------------------------------------------------------------------- #
def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_int(value: Any, default: int) -> int:
    """Coerce to int without ever raising on NaN/Inf from an AI model.

    ``int(float('nan'))`` raises ValueError and ``int(float('inf'))`` raises
    OverflowError. Both used to escape ``normalise_parser_spec`` and turn a
    single malformed parser item into a 500 for the whole generation.
    """
    n = _as_number(value)
    if n is None or not math.isfinite(n):
        return default
    return int(n)


def _finite_json(value: Any) -> str:
    """JSON-encode a prompt row with non-finite floats replaced by ``None``.

    DB columns are user-importable; a NaN factor must never leak into the
    prompt as the non-standard ``NaN`` literal (nor break ``allow_nan=False``).
    """
    def clean(item: Any) -> Any:
        if isinstance(item, float) and not math.isfinite(item):
            return None
        if isinstance(item, dict):
            return {k: clean(v) for k, v in item.items()}
        if isinstance(item, (list, tuple, set)):
            return [clean(v) for v in item]
        return item

    return json.dumps(clean(value), ensure_ascii=False, allow_nan=False)


def normalise_parser_spec(
    raw: Any, index: int = 0, bus_type: Optional[str] = None
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Normalise one AI-produced parser spec into the runtime shape.

    Returns ``(spec, problems)``. ``spec`` is ``None`` only when the item is
    unusable (not an object / no length). Bus-specific validation is delegated
    to the registered adapter, so a new bus is a registration away.
    """
    if not isinstance(raw, dict):
        return None, [f"解析项 #{index + 1} 不是对象"]

    problems: List[str] = []
    spec: Dict[str, Any] = {}

    name = str(raw.get("name") or f"字段{index + 1}").strip()
    spec["name"] = name

    dt = str(raw.get("data_type") or "string").lower()
    if dt not in DATA_TYPES:
        problems.append(f"解析项 '{name}' data_type {dt!r} 非法，回退 string")
        dt = "string"
    spec["data_type"] = dt

    unit = str(raw.get("unit") or "byte").lower()
    if unit not in UNITS:
        problems.append(f"解析项 '{name}' unit {unit!r} 非法，回退 byte")
        unit = "byte"
    spec["unit"] = unit

    raw_length = raw.get("length")
    length = _as_int(raw_length, -1)
    if length < 1:
        problems.append(f"解析项 '{name}' length 非法（{raw_length!r}），跳过该项")
        return None, problems
    spec["length"] = length

    raw_start = raw.get("start")
    start_num = _as_number(raw_start)
    start = _as_int(raw_start, 0)
    if start_num is not None and not math.isfinite(start_num):
        problems.append(f"解析项 '{name}' start {raw_start!r} 非法，已归零")
    elif start < 0:
        problems.append(f"解析项 '{name}' start 为负，已归零")
        start = 0
    spec["start"] = start

    hex_field = raw.get("hex_field")
    if hex_field is not None:
        spec["hex_field"] = hex_field

    # Conditions — validate numerically so a bad bound never reaches runtime.
    cond_raw = raw.get("conditions")
    if isinstance(cond_raw, dict):
        cond: Dict[str, Any] = {}
        for key in ("min", "max"):
            val = cond_raw.get(key)
            if val is None or str(val).strip() == "":
                continue
            num = _as_number(val)
            if num is None or not math.isfinite(num):
                problems.append(f"解析项 '{name}' conditions.{key} {val!r} 非法，已忽略")
            else:
                cond[key] = num
        equals = cond_raw.get("equals")
        if equals is not None:
            if isinstance(equals, (list, tuple, set)):
                options = [str(e).strip() for e in equals if str(e).strip()]
            else:
                options = [s.strip() for s in str(equals).split(",") if s.strip()]
            # An empty OR-list is not a judgement: omit it rather than emit
            # {"equals": []}, which downstream UIs would render as a rule.
            if options:
                cond["equals"] = options
        if cond:
            spec["conditions"] = cond

    # Bus-specific flat fields (DBC today; other buses may add more). Preserve
    # existing top-level names so the runtime's decode_signal path is untouched.
    for key in (
        "byte_order", "is_signed", "factor", "offset", "physical_unit",
        "comment", "choices", "dbc_signal", "dbc_message_id",
        "dbc_is_extended", "dbc_raw_message_id", "multiplexer",
    ):
        if key in raw and raw[key] is not None:
            spec[key] = raw[key]

    for key in ("factor", "offset"):
        if key in spec:
            num = _as_number(spec[key])
            if num is None or not math.isfinite(num):
                problems.append(f"解析项 '{name}' {key} {spec[key]!r} 非法，已移除")
                spec.pop(key, None)
            else:
                spec[key] = num
    if "is_signed" in spec:
        spec["is_signed"] = bool(spec["is_signed"])

    # byte_order has several historical spellings: the DB stores
    # little_endian/big_endian while DbcSignalPicker emits intel/motorola.
    # Canonicalise here so runtime, codegen and the CAN adapter all agree,
    # and so the adapter's validation sees a value it can actually check.
    if "byte_order" in spec:
        bo = str(spec["byte_order"]).strip().lower()
        if bo in ("intel", "little_endian", "little", "1"):
            spec["byte_order"] = "intel"
        elif bo in ("motorola", "big_endian", "big", "0"):
            spec["byte_order"] = "motorola"
        else:
            problems.append(f"解析项 '{name}' byte_order {bo!r} 非法，回退 intel")
            spec["byte_order"] = "intel"

    # Source metadata: records which bus produced the spec. Runtime ignores
    # unknown keys, so this is a pure extension slot for LIN/Ethernet.
    source_bus = bus_type
    if source_bus is None and isinstance(raw.get("source"), dict):
        source_bus = raw["source"].get("bus")
    if source_bus is None:
        # AI output rarely carries the optional ``source.bus`` hint. Infer CAN
        # from DBC fields, otherwise every AI spec would fall through to the
        # generic adapter and the CAN validation would never run.
        if any(k in raw for k in ("byte_order", "dbc_signal", "dbc_message_id")):
            source_bus = "can"
        else:
            source_bus = "generic"
    spec["source"] = {"bus": str(source_bus).lower()}
    if isinstance(raw.get("source"), dict):
        for k, v in raw["source"].items():
            if k != "bus":
                spec["source"][k] = v

    problems.extend(parser_spec_registry.get(source_bus).validate(spec))
    return spec, problems


def normalise_parser_specs(
    raw: Any, bus_type: Optional[str] = None
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Normalise a list of parser specs. Invalid items are dropped, not fatal."""
    if not isinstance(raw, list):
        return [], [f"parsers 必须是数组，实际 {type(raw).__name__}"]
    specs: List[Dict[str, Any]] = []
    problems: List[str] = []
    for i, item in enumerate(raw):
        try:
            spec, errs = normalise_parser_spec(item, i, bus_type=bus_type)
        except Exception as exc:
            # A single poison item (or a third-party adapter raising) must
            # never abort generation of the remaining test cases.
            spec, errs = None, [f"解析项 #{i + 1} 归一化异常，已跳过: {exc}"]
        problems.extend(errs)
        if spec is not None:
            specs.append(spec)
    return specs, problems


def validate_against_sample(
    spec: Dict[str, Any], sample_response: Any
) -> Dict[str, Any]:
    """Replay one AI-produced spec against a real/captured reply.

    Uses the SAME engine as runtime, so a spec that fails here would fail at
    execution. Returns a report used to flag hallucinated bit offsets.
    """
    from app.services.response_parser import ResponseParser

    report: Dict[str, Any] = {
        "name": spec.get("name"),
        "ok": False,
        "status": "error",
        "value": None,
        "detail": "",
    }
    try:
        result = ResponseParser.parse(sample_response, spec)
    except Exception as exc:  # never let a bad spec break generation
        report["detail"] = f"回放异常: {exc}"
        return report
    report["ok"] = bool(result.get("ok"))
    report["status"] = result.get("status")
    report["value"] = result.get("value")
    report["detail"] = str(result.get("detail") or "")
    return report


async def build_bus_signal_context(db: Any) -> str:
    """Build a prompt snippet listing real bus signals available for parsers.

    Currently sources CAN/DBC signals from the database via the registered CAN
    adapter. Other buses (LIN/Ethernet) can contribute by registering an
    adapter that implements ``signal_context(db)`` — no change here needed.
    Returns "" when no signals exist, so generation is unchanged for users
    who do not use DBC.
    """
    lines: List[str] = []
    for bus_type in parser_spec_registry.types():
        adapter = parser_spec_registry.get(bus_type)
        collector = getattr(adapter, "signal_context", None)
        if collector is None:
            continue
        try:
            rows = await collector(db)
        except Exception:
            rows = []
        for row in (rows or [])[:40]:  # cap to keep the prompt bounded
            lines.append(_finite_json(row))
    if not lines:
        return ""
    return (
        "\nAVAILABLE BUS SIGNALS (use these EXACT fields for `parsers`; "
        "do not invent signals):\n" + "\n".join(lines)
    )


def validate_parsers_against_samples(
    specs: List[Dict[str, Any]], samples: List[Any]
) -> List[Dict[str, Any]]:
    """Validate each spec against every sample; mark those needing review."""
    reports: List[Dict[str, Any]] = []
    for spec in specs:
        name = spec.get("name")
        sample_reports = [validate_against_sample(spec, s) for s in samples] or [
            {"name": name, "ok": False, "status": "unknown",
             "value": None, "detail": "没有可用样例应答"}
        ]
        any_error = any(r.get("status") == "error" for r in sample_reports)
        any_pass = any(r.get("ok") for r in sample_reports)
        reports.append({
            "name": name,
            "needs_review": bool(any_error or not any_pass),
            "samples": sample_reports,
        })
    return reports


def flag_parser_reviews(parsed: Dict[str, Any], samples: List[Any]) -> Dict[str, Any]:
    """Annotate AI-generated parsers with structural validation reports.

    Purely additive: adds ``_review`` per parser so the UI can mark suspicious
    specs for human confirmation. Never removes a parser (the normaliser
    already dropped unusable ones). Without samples, a structural check runs
    against a zero-filled probe sized from ``length``/``unit`` to catch
    out-of-range and malformed configurations.
    """
    real_samples = [s for s in (samples or []) if s is not None]
    probe_only = not real_samples
    # Without captured replies, a zero-filled 64-byte payload is a purely
    # structural probe: a judgement failure on zeros is expected, so only
    # status=="error" (out-of-range / malformed) is flagged. With real
    # samples, the full needs_review report (including failed judgements)
    # is used. Previously the "(not probe_samples ...)" branch was dead code
    # because probe_samples had already been filled with the zero probe.
    probe_samples = real_samples or ["0x" + "00" * 64]

    for case in (parsed.get("test_cases") or []):
        if not isinstance(case, dict):
            continue
        for step in (case.get("steps") or []):
            if not isinstance(step, dict):
                continue
            parsers = step.get("parsers")
            if not isinstance(parsers, list) or not parsers:
                continue
            reports = validate_parsers_against_samples(parsers, probe_samples)
            for parser, report in zip(parsers, reports):
                if probe_only:
                    flagged = any(
                        r.get("status") == "error" for r in report["samples"]
                    )
                else:
                    flagged = bool(report.get("needs_review"))
                parser["_review"] = {
                    "needs_review": bool(flagged),
                    "detail": "; ".join(
                        r.get("detail", "") for r in report["samples"] if r.get("detail")
                    )[:300],
                }
    return parsed