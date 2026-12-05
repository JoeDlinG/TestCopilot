"""AI-facing CAN DBC semantic layer (issue #35).

The AI assistant must never invent frames, signals or enum values. Everything
it is allowed to say about a DBC comes from here:

* :func:`build_context` — deterministic facts (file list + the exact message /
  signal definitions a question refers to) rendered as a prompt block.
* :func:`resolve_generation_intent` — the strict gate in front of test-case
  generation: no DBC imported, unknown message, ambiguous name or an
  out-of-range / undefined signal value all end in an explicit refusal instead
  of a hallucinated case.
* :func:`annotate_cases` — post-generation audit: every case is stamped with the
  DBC file + message it came from, and any parser that contradicts the stored
  definition is flagged for human review.

Nothing in this module calls a model; it only reads the database.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.dbc_service import dbc_service

logger = logging.getLogger(__name__)

#: Protocol name of the built-in "CAN DBC 解析" skill. It is not a plugin, so
#: the plugin skill loader must never be asked for it.
BUILTIN_DBC_SKILL = "__builtin_dbc"

# Words that mean "the user is talking about DBC content".
_DBC_HINT_RE = re.compile(
    r"(dbc|报文|消息|信号|枚举|帧|can\s*id|can_id|canid|frame|message|signal|val_)",
    re.IGNORECASE,
)

# Explicit references — these MUST resolve, otherwise the request is refused.
_MSG_REF_RE = re.compile(
    r"(?:消息|报文|帧|message|msg|frame)\s*[「『“\"']?\s*"
    r"([A-Za-z_][A-Za-z0-9_]{1,63})\s*[」』”\"']?",
    re.IGNORECASE,
)
_SIG_REF_RE = re.compile(
    r"(?:信号|signal)\s*[「『“\"']?\s*([A-Za-z_][A-Za-z0-9_]{1,63})\s*[」』”\"']?",
    re.IGNORECASE,
)
# "xxx 里的报文 / xxx 中的信号" — the name in front of the particle is the frame.
_MSG_OF_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]{1,63})\s*(?:里|中|内|当中)\s*(?:的)?\s*(?:消息|报文|信号|帧)"
)
_QUOTED_RE = re.compile(r"[「『“\"']([A-Za-z_][A-Za-z0-9_]{1,63})[」』”\"']")
_ID_REF_RE = re.compile(r"\b0[xX][0-9A-Fa-f]{1,8}\b|\b[0-9A-Fa-f]{1,8}[hH]\b")
# The lookbehind keeps the "x100" inside "0x100" from being read as a name.
_IDENT_RE = re.compile(r"(?<![0-9A-Za-z_])[A-Za-z_][A-Za-z0-9_]{2,63}")

# "把 SignalX 设为 80" / "set SignalX to 80" / "SignalX = 80"
_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]{1,63})\s*"
    r"(?:设为|设置为|置为|赋值为|赋值|调为|调到|改成|改为|写为|写入|=|:|：|为|to)\s*"
    r"(-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)

# Identifiers that are almost never a DBC name — resolving them would only add
# noise (device names, bus names, English filler words).
_STOP_TERMS = {
    "dbc", "can", "canid", "can_id", "message", "messages", "msg", "msgs",
    "signal", "signals", "frame", "frames", "send", "sends", "read", "reads",
    "write", "writes", "test", "tests", "case", "cases", "the", "and", "for",
    "with", "via", "using", "set", "to", "of", "in", "on", "id", "hex", "val",
    "value", "values", "data", "bus", "check", "verify", "judge", "expect",
    "expected", "result", "results", "step", "steps", "flow", "period",
    "periodic", "cyclic", "ms", "sec", "second", "seconds", "mini", "gateway",
    "gateway100", "peakcan", "pcan", "usb", "lan", "rs485", "rs232", "serial",
    "port", "channel", "device", "devices", "skill", "skills", "import",
    "imported", "file", "files", "all", "any", "one", "two", "first", "last",
}


def mentions_dbc(text: str) -> bool:
    """True when the text talks about DBC content (drives skill auto-attach)."""
    return bool(_DBC_HINT_RE.search(text or ""))


def extract_refs(text: str) -> Dict[str, List[str]]:
    """Split the references in a sentence into typed, explicit and weak ones.

    ``messages`` / ``signals`` / ``ids`` / ``quoted`` are *explicit*: the user
    named something on purpose ("消息 xxx", "信号 yyy", "0x1A2", 「xxx」), so it
    must resolve or the request is refused. ``weak`` is every other identifier;
    it only enriches the context and never causes a refusal, because ordinary
    words must not be mistaken for frame names.
    """
    t = text or ""

    def _collect(rx: "re.Pattern[str]", bucket: List[str]) -> None:
        for m in rx.finditer(t):
            name = m.group(1)
            if name and name.lower() not in _STOP_TERMS and name not in bucket:
                bucket.append(name)

    messages: List[str] = []
    signals: List[str] = []
    quoted: List[str] = []
    ids: List[str] = []
    _collect(_MSG_REF_RE, messages)
    _collect(_MSG_OF_RE, messages)
    _collect(_SIG_REF_RE, signals)
    _collect(_QUOTED_RE, quoted)
    for m in _ID_REF_RE.finditer(t):
        token = m.group(0)
        if token not in ids:
            ids.append(token)

    explicit = messages + signals + quoted + ids
    weak: List[str] = []
    for m in _IDENT_RE.finditer(t):
        name = m.group(0)
        if name.lower() in _STOP_TERMS or name in explicit or name in weak:
            continue
        weak.append(name)
    return {
        "messages": messages,
        "signals": signals,
        "quoted": quoted,
        "ids": ids,
        "explicit": explicit,
        "weak": weak,
    }


def extract_assignments(text: str) -> List[Tuple[str, float]]:
    """Pull ``<signal> 设为 <number>`` style assignments out of a sentence."""
    out: List[Tuple[str, float]] = []
    for m in _ASSIGN_RE.finditer(text or ""):
        name = m.group(1)
        if not name or name.lower() in _STOP_TERMS:
            continue
        try:
            value = float(m.group(2))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        if any(n.lower() == name.lower() for n, _ in out):
            continue
        out.append((name, value))
    return out


# ---------------------------------------------------------------- signal math

def raw_bounds(sig: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Representable raw range of a signal from its bit length / signedness."""
    try:
        length = int(sig.get("length") or 0)
    except (TypeError, ValueError):
        return None
    if length <= 0:
        return None
    if sig.get("is_signed"):
        return (-(2 ** (length - 1)), 2 ** (length - 1) - 1)
    return (0, 2 ** length - 1)


def physical_bounds(sig: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Physical range: the DBC min/max when present, else derived from bits."""
    lo = sig.get("min")
    hi = sig.get("max")
    derived = None
    rb = raw_bounds(sig)
    try:
        factor = float(sig.get("factor") or 1.0)
        offset = float(sig.get("offset") or 0.0)
    except (TypeError, ValueError):
        factor, offset = 1.0, 0.0
    if rb is not None and math.isfinite(factor) and factor != 0:
        a = rb[0] * factor + offset
        b = rb[1] * factor + offset
        derived = (min(a, b), max(a, b))

    try:
        lo_f = float(lo) if lo is not None else (derived[0] if derived else None)
        hi_f = float(hi) if hi is not None else (derived[1] if derived else None)
    except (TypeError, ValueError):
        return derived
    if lo_f is None or hi_f is None:
        return derived
    if not (math.isfinite(lo_f) and math.isfinite(hi_f)):
        return derived
    return (min(lo_f, hi_f), max(lo_f, hi_f))


def to_raw(sig: Dict[str, Any], physical: float) -> Optional[float]:
    """Invert ``physical = raw * factor + offset``; None when not encodable."""
    try:
        factor = float(sig.get("factor") or 1.0)
        offset = float(sig.get("offset") or 0.0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(factor) or factor == 0:
        return None
    raw = (physical - offset) / factor
    rb = raw_bounds(sig)
    if rb is not None and (raw < rb[0] - 1e-9 or raw > rb[1] + 1e-9):
        return None
    return raw


def validate_signal_value(sig: Dict[str, Any], value: float) -> Optional[str]:
    """Return a readable error when *value* is not acceptable for *sig*.

    Enum signals must use a value the DBC actually defines; everything else is
    checked against the physical range. ``None`` means the value is fine.
    """
    name = sig.get("name") or "?"
    unit = sig.get("physical_unit") or ""

    choices = sig.get("choices") or []
    allowed: List[Tuple[float, str]] = []
    for c in choices:
        try:
            allowed.append((float(c.get("value")), str(c.get("text") or "")))
        except (TypeError, ValueError):
            continue
    if allowed:
        if any(math.isclose(value, a, rel_tol=1e-9, abs_tol=1e-9) for a, _ in allowed):
            return None
        listing = ", ".join(f"{a:g}={t}" for a, t in allowed[:12])
        if len(allowed) > 12:
            listing += f" …（共 {len(allowed)} 项）"
        return (
            f"信号 {name} 是枚举信号，取值 {value:g} 未在 DBC 中定义；"
            f"已定义取值：{listing}"
        )

    bounds = physical_bounds(sig)
    if bounds and (value < bounds[0] - 1e-9 or value > bounds[1] + 1e-9):
        return (
            f"信号 {name} 取值 {value:g}{unit} 超出量程 "
            f"[{bounds[0]:g}, {bounds[1]:g}]{unit}"
        )
    return None


# ------------------------------------------------------------------ rendering

def _fmt_num(value: Any) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(f):
        return str(value)
    return f"{f:g}"


def format_signal(sig: Dict[str, Any]) -> str:
    """One signal as a single, verifiable line."""
    order = "Motorola" if sig.get("byte_order") == "big_endian" else "Intel"
    signed = "有符号" if sig.get("is_signed") else "无符号"
    unit = sig.get("physical_unit") or ""
    bounds = physical_bounds(sig)
    rng = f"[{_fmt_num(bounds[0])}, {_fmt_num(bounds[1])}]" if bounds else "未定义"
    parts = [
        f"{sig.get('name')}: 起始位 {sig.get('start')}, 位长 {sig.get('length')}, "
        f"{order}, {signed}, factor={_fmt_num(sig.get('factor'))}, "
        f"offset={_fmt_num(sig.get('offset'))}, 量程 {rng}{unit}"
    ]
    if sig.get("multiplexer"):
        parts.append(f"多路复用={sig.get('multiplexer')}")
    choices = sig.get("choices") or []
    if choices:
        listing = ", ".join(
            f"{_fmt_num(c.get('value'))}={c.get('text')}" for c in choices[:16]
        )
        if len(choices) > 16:
            listing += f" …（共 {len(choices)} 项）"
        parts.append(f"枚举: {listing}")
    if sig.get("comment"):
        parts.append(f"注释: {sig.get('comment')}")
    return "  - " + " | ".join(parts)


def format_message(msg: Dict[str, Any]) -> str:
    """A message with all of its signals, tagged with its source DBC file."""
    try:
        can = int(msg.get("can_id", msg.get("message_id")) or 0)
    except (TypeError, ValueError):
        can = 0
    frame = "扩展帧(29-bit)" if msg.get("is_extended") else "标准帧(11-bit)"
    source = msg.get("file_name") or msg.get("file_id") or "未知文件"
    lines = [
        f"### 报文 {msg.get('name')}（来源 DBC：{source}）",
        f"- CAN ID: 0x{can:X}（{frame}）  DLC: {msg.get('dlc')}  "
        f"发送节点: {msg.get('sender') or '未指定'}",
    ]
    if msg.get("comment"):
        lines.append(f"- 注释: {msg.get('comment')}")
    signals = msg.get("signals") or []
    if not signals:
        lines.append("- 信号: （该报文未定义信号）")
        return "\n".join(lines)
    lines.append(
        f"- 信号（共 {len(signals)} 个；换算关系：物理值 = 原始值 × factor + offset）："
    )
    lines.extend(format_signal(s) for s in signals)
    return "\n".join(lines)


def format_files(files: Sequence[Dict[str, Any]]) -> str:
    if not files:
        return "（尚未导入任何 DBC 文件）"
    return "\n".join(
        f"- {f.get('name')}（id={f.get('id')}）：{f.get('message_count', 0)} 条报文 / "
        f"{f.get('signal_count', 0)} 个信号"
        for f in files
    )


def _candidate(msg: Dict[str, Any]) -> Dict[str, Any]:
    try:
        can = int(msg.get("can_id", msg.get("message_id")) or 0)
    except (TypeError, ValueError):
        can = 0
    return {
        "message_id": msg.get("id"),
        "name": msg.get("name"),
        "can_id": can,
        "is_extended": bool(msg.get("is_extended")),
        "dlc": msg.get("dlc"),
        "sender": msg.get("sender"),
        "file_id": msg.get("file_id"),
        "file_name": msg.get("file_name"),
        "signal_count": len(msg.get("signals") or []),
    }


# ------------------------------------------------------------------- context

def _signal_names(msg: Dict[str, Any]) -> set:
    return {(s.get("name") or "").lower() for s in (msg.get("signals") or [])}


def _contains_all(msg: Dict[str, Any], wanted: set) -> bool:
    return wanted.issubset(_signal_names(msg))


async def resolve_targets(
    db: AsyncSession,
    text: str,
    *,
    message_id: Optional[str] = None,
    max_messages: int = 8,
) -> Dict[str, Any]:
    """Resolve which DBC message a sentence is about.

    Explicit signal references narrow same-named frames: "EngineData 里的信号
    EngineSpeed" is unambiguous even when two databases define ``EngineData``,
    because only one of them carries that signal. Anything still ambiguous is
    reported with every candidate — never resolved by guessing.

    status: ``ok`` | ``not_found`` | ``ambiguous`` | ``no_target``
    """
    out: Dict[str, Any] = {
        "status": "ok", "reason": "", "errors": [],
        "messages": [], "candidates": [], "signal_hits": [],
    }

    if message_id:
        msg = await dbc_service.get_message_with_source(db, message_id)
        if msg is None:
            return {
                **out,
                "status": "not_found",
                "reason": "unknown_message_id",
                "errors": [f"指定的报文 id {message_id} 不存在，请重新选择候选报文。"],
            }
        out["messages"] = [msg]
        out["candidates"] = [_candidate(msg)]
        return out

    refs = extract_refs(text)
    msg_terms = refs["messages"] + refs["ids"] + refs["quoted"]
    sig_terms = refs["signals"]

    messages: List[Dict[str, Any]] = []
    if msg_terms:
        res = await dbc_service.resolve(db, msg_terms, limit=max_messages)
        messages = res["messages"]
        unknown = [m["term"] for m in res["matches"] if m["status"] == "not_found"]
        if unknown:
            scope = await dbc_service.resolve(db, [], limit=max_messages)
            return {
                **out,
                "status": "not_found",
                "reason": "unknown_target",
                "errors": [
                    "未在已导入的 DBC 中找到：" + "、".join(unknown) + "。"
                    "请核对报文名称或 CAN ID。"
                ],
                "candidates": [_candidate(m) for m in scope["messages"]],
            }
        if not messages:
            return {
                **out,
                "status": "not_found",
                "reason": "unknown_target",
                "errors": ["未在已导入的 DBC 中找到：" + "、".join(msg_terms) + "。"],
            }

    if sig_terms:
        sig_res = await dbc_service.resolve(db, sig_terms, limit=max_messages)
        sig_hits = sig_res["signals"]
        out["signal_hits"] = sig_hits
        wanted = {s.lower() for s in sig_terms}
        missing = [
            m["term"] for m in sig_res["matches"]
            if m["status"] == "not_found" and not m["signal_ids"]
        ]
        if messages:
            keep = [m for m in messages if _contains_all(m, wanted)]
            if not keep:
                owners = sorted({h.get("message_name") or "?" for h in sig_hits})
                where = ("；该信号出现在：" + "、".join(owners)) if owners else ""
                names: List[str] = []
                for m in messages:
                    nm = m.get("name") or "?"
                    if nm not in names:
                        names.append(nm)
                return {
                    **out,
                    "status": "not_found",
                    "reason": "unknown_signal",
                    "errors": [
                        "报文 " + "、".join(names)
                        + " 中不存在信号 " + "、".join(sig_terms) + where
                    ],
                    "candidates": [_candidate(m) for m in messages],
                }
            messages = keep
        else:
            if missing or not sig_hits:
                return {
                    **out,
                    "status": "not_found",
                    "reason": "unknown_signal",
                    "errors": [
                        "未在已导入的 DBC 中找到信号：" + "、".join(missing or sig_terms) + "。"
                    ],
                }
            parents = {h["message_id"] for h in sig_hits}
            pool = [m for m in sig_res["messages"] if m["id"] in parents]
            keep = [m for m in pool if _contains_all(m, wanted)]
            messages = keep or pool
            if not messages:
                return {
                    **out,
                    "status": "not_found",
                    "reason": "unknown_signal",
                    "errors": ["未在已导入的 DBC 中找到信号：" + "、".join(sig_terms) + "。"],
                }

    if not messages:
        # No explicit reference: try the remaining identifiers as a hint only.
        if refs["weak"]:
            weak_res = await dbc_service.resolve(db, refs["weak"], limit=max_messages)
            messages = weak_res["messages"]
        if not messages:
            return {**out, "status": "no_target", "reason": "no_target"}

    out["messages"] = messages
    out["candidates"] = [_candidate(m) for m in messages[:max_messages]]
    if len(messages) > 1:
        out["status"] = "ambiguous"
        out["reason"] = "multiple_candidates"
        out["errors"] = ["指令中的报文对应多个候选，请先确认目标后再继续。"]
    return out


# ------------------------------------------------------------------- context

async def build_context(
    db: AsyncSession,
    text: str,
    *,
    enabled: bool = False,
    message_id: Optional[str] = None,
    max_messages: int = 3,
) -> Dict[str, Any]:
    """Facts for a chat turn: which DBC files exist and what the text refers to.

    Informational only — it never blocks a reply. When nothing is imported the
    block explicitly tells the model that no DBC data exists, which is what
    stops it from inventing frames.
    """
    text = text or ""
    active = bool(enabled or message_id or mentions_dbc(text))
    if not active:
        return {
            "enabled": False, "status": "skipped", "context": "",
            "messages": [], "files": [], "errors": [],
        }

    files = await dbc_service.list_files(db)
    if not files:
        return {
            "enabled": True,
            "status": "no_dbc",
            "files": [],
            "messages": [],
            "errors": ["尚未导入任何 DBC 文件"],
            "context": (
                "# CAN DBC 语义层（内置 Skill）\n\n"
                "当前**没有导入任何 DBC 文件**。回答中不得出现任何报文 ID、信号名、"
                "位布局或枚举值；请提示用户先在 AI 助手「DBC」页签或「DBC 数据库」页面"
                "导入 .dbc 文件。"
            ),
        }

    targets = await resolve_targets(db, text, message_id=message_id, max_messages=max_messages)
    messages = targets["messages"][:max_messages]

    blocks = [format_message(m) for m in messages]
    header = (
        "# CAN DBC 语义层（内置 Skill）\n\n"
        "以下内容来自已导入的 DBC 文件，是唯一可信来源。回答报文/信号问题时必须"
        "逐字段引用下述定义，并标注来源文件；**不得编造不存在的报文、信号、位偏移"
        "或枚举值**。若用户询问的报文不在下述定义中，请直接说明未找到并列出可用报文。\n\n"
        "## 已导入的 DBC 文件\n" + format_files(files)
    )
    if blocks:
        header += "\n\n## 相关报文定义\n" + "\n\n".join(blocks)
    else:
        header += (
            "\n\n## 相关报文定义\n（用户本轮未指明具体报文；如需报文细节请先让用户"
            "给出报文名或 CAN ID）"
        )
    return {
        "enabled": True,
        "status": targets["status"],
        "files": files,
        "messages": messages,
        "errors": targets["errors"],
        "context": header,
    }


# --------------------------------------------------------- generation gate

def _find_signal(
    messages: Sequence[Dict[str, Any]], name: str
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    low = (name or "").lower()
    for m in messages:
        for s in (m.get("signals") or []):
            if (s.get("name") or "").lower() == low:
                return m, s
    return None


async def resolve_generation_intent(
    db: AsyncSession,
    requirements: str,
    *,
    enabled: bool = False,
    message_id: Optional[str] = None,
    max_candidates: int = 8,
) -> Dict[str, Any]:
    """Decide whether a test case may be generated from DBC data at all.

    Returns a dict whose ``status`` is one of:

    ``skipped``        DBC not involved — generation proceeds unchanged
    ``ok``             exactly one target message, all signal values legal
    ``no_dbc``         nothing imported yet
    ``not_found``      the named message / signal does not exist
    ``ambiguous``      several candidates (or no target at all) — ask the user
    ``invalid_value``  a requested signal value is out of range / undefined

    Only ``ok`` may reach the model; everything else is a refusal that carries
    ``candidates`` and human-readable ``errors``.
    """
    text = requirements or ""
    active = bool(enabled or message_id or mentions_dbc(text))
    base = {
        "enabled": active, "status": "skipped", "reason": "", "errors": [],
        "candidates": [], "message": None, "messages": [], "signal_values": [],
        "files": [], "context": "",
    }
    if not active:
        return base

    files = await dbc_service.list_files(db)
    base["files"] = files
    if not files:
        return {
            **base,
            "status": "no_dbc",
            "reason": "no_dbc",
            "errors": [
                "尚未导入任何 DBC 文件，无法按 DBC 定义生成用例。"
                "请先在 AI 助手「DBC」页签或「DBC 数据库」页面导入 .dbc 文件。"
            ],
        }

    targets = await resolve_targets(db, text, message_id=message_id, max_messages=max_candidates)
    status = targets["status"]
    messages = targets["messages"]

    if status == "not_found":
        return {
            **base,
            "status": "not_found",
            "reason": targets["reason"],
            "errors": targets["errors"],
            "candidates": targets["candidates"],
            "messages": messages,
        }

    if status in ("ambiguous", "no_target"):
        pool = list(messages)
        if not pool:
            scope = await dbc_service.resolve(db, [], limit=max_candidates)
            pool = scope["messages"]
        return {
            **base,
            "status": "ambiguous",
            "reason": targets["reason"] or "no_target",
            "errors": [
                targets["errors"][0] if targets["errors"]
                else "未能确定唯一的目标准文，请选择要使用的报文后再生成用例。"
            ],
            "candidates": [_candidate(m) for m in pool[:max_candidates]],
            "messages": pool[:max_candidates],
        }

    message = messages[0]

    # Validate every signal value the user asked for.
    values: List[Dict[str, Any]] = []
    errors: List[str] = []
    explicit_signals = {s.lower() for s in _SIG_REF_RE.findall(text)}
    for name, value in extract_assignments(text):
        found = _find_signal(messages, name)
        if found is None:
            if name.lower() in explicit_signals:
                known = "、".join(
                    (s.get("name") or "") for s in (message.get("signals") or [])
                ) or "（该报文没有信号）"
                errors.append(
                    f"报文 {message.get('name')} 中不存在信号 {name}；可用信号：{known}"
                )
            continue
        owner, sig = found
        err = validate_signal_value(sig, value)
        if err:
            errors.append(err)
        raw = to_raw(sig, value)
        values.append({
            "name": sig.get("name"),
            "value": value,
            "raw": raw,
            "unit": sig.get("physical_unit") or "",
            "message_id": owner.get("id"),
            "message_name": owner.get("name"),
            "file_name": owner.get("file_name"),
            "ok": err is None,
            "error": err,
        })

    if errors:
        return {
            **base,
            "status": "invalid_value",
            "reason": "signal_value",
            "errors": errors,
            "message": message,
            "messages": messages,
            "signal_values": values,
            "candidates": [_candidate(message)],
        }

    context = (
        "# CAN DBC 语义层（内置 Skill）\n\n"
        "本次用例必须严格基于以下 DBC 定义生成，**不得编造报文、信号、位偏移、"
        "系数或枚举值**；所有信号取值必须落在量程内，枚举信号只能使用已定义的取值。\n\n"
        "## 已导入的 DBC 文件\n" + format_files(files)
        + "\n\n## 目标报文定义\n" + format_message(message)
    )
    if values:
        lines = "\n".join(
            f"- {v['name']} = {v['value']:g}{v['unit']}"
            + (f"（原始值 {v['raw']:g}）" if v.get("raw") is not None else "")
            for v in values
        )
        context += "\n\n## 用户指定的信号取值（必须原样使用）\n" + lines

    return {
        **base,
        "status": "ok",
        "reason": "",
        "message": message,
        "messages": messages,
        "signal_values": values,
        "candidates": [_candidate(message)],
        "context": context,
    }


def refusal_text(intent: Dict[str, Any]) -> str:
    """A readable explanation for a refused request (no model call involved)."""
    status = intent.get("status")
    errors = intent.get("errors") or []
    lines = ["⚠️ 未生成测试用例：" + (errors[0] if errors else "请求无法满足。")]
    for extra in errors[1:]:
        lines.append(f"- {extra}")
    candidates = intent.get("candidates") or []
    if candidates:
        lines.append("")
        lines.append("可选报文（请确认后重试）：")
        for c in candidates:
            frame = "扩展帧" if c.get("is_extended") else "标准帧"
            lines.append(
                f"- {c.get('name')}（0x{int(c.get('can_id') or 0):X}，{frame}，"
                f"DLC {c.get('dlc')}，来源 {c.get('file_name')}）"
            )
    if status == "no_dbc":
        lines.append("")
        lines.append("导入 DBC 后即可用自然语言生成用例，例如「发送 DBC 中的消息 xxx」。")
    return "\n".join(lines)


# --------------------------------------------------------------- post audit

_BYTE_ORDER_ALIASES = {
    "intel": "little_endian", "little_endian": "little_endian", "little": "little_endian",
    "motorola": "big_endian", "big_endian": "big_endian", "big": "big_endian",
}


def audit_case_against_message(case: Dict[str, Any], message: Dict[str, Any]) -> List[str]:
    """Flag parsers that contradict the stored DBC definition.

    A generated parser that names a real DBC signal but disagrees on bit
    position, length, byte order, factor or offset is a hallucination the user
    must see — this is the deterministic half of "不允许臆造".
    """
    warnings: List[str] = []
    signals = {((s.get("name") or "").lower()): s for s in (message.get("signals") or [])}
    if not signals:
        return warnings

    for step in (case.get("steps") or []):
        for parser in (step.get("parsers") or []):
            if not isinstance(parser, dict):
                continue
            name = parser.get("dbc_signal") or parser.get("name")
            sig = signals.get((name or "").lower())
            if sig is None:
                continue
            label = f"步骤 {step.get('step_number')} 的解析项 {name}"
            for field, dbc_field in (("start", "start"), ("length", "length")):
                if parser.get(field) is None:
                    continue
                try:
                    if int(parser[field]) != int(sig.get(dbc_field)):
                        warnings.append(
                            f"{label}：{field}={parser[field]} 与 DBC 定义 "
                            f"{sig.get(dbc_field)} 不一致"
                        )
                except (TypeError, ValueError):
                    continue
            if parser.get("byte_order"):
                want = _BYTE_ORDER_ALIASES.get(str(parser["byte_order"]).lower())
                if want and want != sig.get("byte_order"):
                    warnings.append(
                        f"{label}：字节序 {parser['byte_order']} 与 DBC 定义 "
                        f"{sig.get('byte_order')} 不一致"
                    )
            for field in ("factor", "offset"):
                if parser.get(field) is None:
                    continue
                try:
                    if not math.isclose(
                        float(parser[field]), float(sig.get(field) or 0.0),
                        rel_tol=1e-9, abs_tol=1e-9,
                    ):
                        warnings.append(
                            f"{label}：{field}={parser[field]} 与 DBC 定义 "
                            f"{sig.get(field)} 不一致"
                        )
                except (TypeError, ValueError):
                    continue
    return warnings


def annotate_cases(parsed: Dict[str, Any], intent: Dict[str, Any]) -> Dict[str, Any]:
    """Stamp every generated case with its DBC source and audit its parsers."""
    message = intent.get("message")
    if not message or not isinstance(parsed, dict):
        return parsed
    try:
        can = int(message.get("can_id", message.get("message_id")) or 0)
    except (TypeError, ValueError):
        can = 0
    source = {
        "file_id": message.get("file_id"),
        "file_name": message.get("file_name"),
        "message_id": message.get("id"),
        "message_name": message.get("name"),
        "can_id": can,
        "is_extended": bool(message.get("is_extended")),
        "dlc": message.get("dlc"),
    }
    cases = parsed.get("test_cases")
    if not isinstance(cases, list):
        return parsed
    for case in cases:
        if not isinstance(case, dict):
            continue
        case["dbc_source"] = source
        warnings = audit_case_against_message(case, message)
        if warnings:
            case["dbc_warnings"] = warnings
    return parsed


__all__ = [
    "BUILTIN_DBC_SKILL",
    "mentions_dbc",
    "extract_refs",
    "extract_assignments",
    "raw_bounds",
    "physical_bounds",
    "to_raw",
    "validate_signal_value",
    "format_signal",
    "format_message",
    "format_files",
    "resolve_targets",
    "build_context",
    "resolve_generation_intent",
    "refusal_text",
    "audit_case_against_message",
    "annotate_cases",
]
