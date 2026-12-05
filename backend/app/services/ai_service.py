"""AI model integration service — uses the AI provider abstraction layer.

Supports OpenAI, Anthropic Claude, Ollama, LocalAI, vLLM, and more
through a unified ProviderFactory.
"""
from __future__ import annotations
import base64
import json
import logging
import re
import time
from typing import Optional, List, Dict, Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.models.models import AIModelConfig, ChatHistory, TestCase, ChatInputType, generate_short_id
from app.ai import ai_provider_factory, AIProvider
from app.core.exceptions import AIModelNotFoundError, AICallError
from app.services.plugin_service import plugin_service
from app.core.crypto import encrypt_value, decrypt_value

logger = logging.getLogger(__name__)


# Cap for an inlined text attachment so one huge log cannot blow the budget.
_MAX_INLINE_TEXT = 120_000


def _attachment_text_block(att: Dict[str, Any]) -> str:
    """Render a non-image attachment as an inline, labelled text block."""
    name = att.get("name") or "attachment"
    try:
        raw = base64.b64decode(att.get("data") or "")
        text = raw.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - a bad payload must not break the chat
        return f"\n[附件 {name}：无法解码为文本]\n"
    if len(text) > _MAX_INLINE_TEXT:
        text = text[:_MAX_INLINE_TEXT] + "\n…（附件内容过长，已截断）"
    return f"\n=== 附件：{name} ===\n{text}\n=== 附件结束：{name} ===\n"


def _build_user_content(
    message: str,
    attachments: Optional[List[Dict[str, Any]]],
    provider_name: str,
):
    """Build the ``content`` of the user turn.

    Returns a plain string when nothing is attached (identical to the previous
    behaviour), otherwise a list of content parts in the shape the provider
    expects.  Anthropic and OpenAI-compatible APIs disagree on how an image is
    expressed, so both are handled explicitly.
    """
    if not attachments:
        return message

    images: List[tuple] = []
    blobs: List[str] = []
    for att in attachments:
        data = att.get("data") or ""
        if not data:
            continue
        mime = (att.get("mime") or "").lower()
        if mime.startswith("image/"):
            images.append((att.get("name") or "image", mime, data))
        else:
            blobs.append(_attachment_text_block(att))

    text = (message or "") + "".join(blobs)
    if not images:
        return text or "（仅附件）"

    prompt = text or "请分析这些图片"
    if provider_name == "anthropic":
        parts: List[Any] = [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
            for _n, mime, data in images
        ]
        parts.append({"type": "text", "text": prompt})
        return parts

    # OpenAI-compatible: openai / deepseek / ollama / vLLM / LocalAI …
    parts = [{"type": "text", "text": prompt}]
    parts.extend(
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
        for _n, mime, data in images
    )
    return parts


_SEPARATOR_RE = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")


def _norm_token(value: str) -> str:
    """Lower-case and strip separators so "Mini-Gateway 100" == "minigateway100"."""
    return _SEPARATOR_RE.sub("", (value or "").lower())


def _device_needles(device: Dict[str, Any]) -> List[str]:
    """Name aliases that count as naming this device in the requirement text.

    The protocol is handled separately by the caller. ``type`` is deliberately
    excluded: it is a generic category ("can", "serial"), so "CAN消息" would
    otherwise match every CAN adapter. The common short form (initials of the
    name plus its trailing digits, "Mini Gateway 100" → "mg100") is added for
    ASCII names.
    """
    out: List[str] = []
    name = str(device.get("name") or "")
    token = _norm_token(name)
    if len(token) >= 3:
        out.append(token)

    words = [w for w in _SEPARATOR_RE.split(name) if w]
    if len(words) >= 2 and all(w.isascii() for w in words):
        letters = "".join(w[0] for w in words if w[0].isalpha()).lower()
        digits = "".join(w for w in words if w.isdigit())
        alias = f"{letters}{digits}"
        if len(alias) >= 3 and alias not in out:
            out.append(alias)
    return out


def _scope_devices(
    available_devices: Optional[List[Dict[str, Any]]],
    requirements: str,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """Keep only the devices the requirement actually names.

    Registration is not intent: before this, the generator received *every*
    device, so "let the gateway receive a frame" also handed the model an
    unrelated CAN adapter — which it then used as the stimulus sender. When
    nothing matches, all devices are returned (the UI is expected to ask the
    user) and the prompt forbids adding devices outside the list.
    """
    devices = [d for d in (available_devices or []) if isinstance(d, dict)]
    if not devices:
        return [], [], False

    text = _norm_token(requirements or "")
    if not text:
        return devices, [], False

    # Name/alias hits win over protocol hits: two units can share a protocol,
    # and a request that names one model must not drag the other along.
    by_name: List[Dict[str, Any]] = []
    by_protocol: List[Dict[str, Any]] = []
    for device in devices:
        protocol = _norm_token(str(device.get("protocol") or ""))
        if any(n and n in text for n in _device_needles(device)):
            by_name.append(device)
        elif protocol and len(protocol) >= 3 and protocol in text:
            by_protocol.append(device)

    used = by_name or by_protocol
    if not used:
        return devices, [], False

    dropped = [d for d in devices if d not in used]
    return used, dropped, True


def _build_skill_context(
    skill_protocols: Optional[List[str]],
    *,
    auto_detect_text: Optional[str] = None,
    allowed_protocols: Optional[List[str]] = None,
) -> str:
    """Assemble plugin skill + manual markdown into an AI context block.

    ``skill_protocols`` are explicitly requested protocols; if
    ``auto_detect_text`` is given, skills whose name/keywords appear in the
    text are auto-attached as well (so "用 Mini Gateway 100 生成测试用例"
    works without manual import). ``allowed_protocols`` narrows *auto-detected*
    skills to devices that are actually in scope — a mention of "CAN" must not
    pull in an unrelated adapter's command syntax. Explicitly selected skills
    are always kept.
    """
    from app.services.dbc_ai import BUILTIN_DBC_SKILL

    # Built-in virtual skills have no plugin behind them; the DBC one is
    # handled by ``dbc_ai`` instead of the plugin loader.
    protocols: List[str] = [
        p for p in (skill_protocols or []) if p and not str(p).startswith("__builtin_")
    ]
    if auto_detect_text:
        try:
            allowed = {p for p in (allowed_protocols or []) if p}
            for p in plugin_service.match_skills_for_text(auto_detect_text):
                if p not in protocols and p != BUILTIN_DBC_SKILL:
                    if allowed and p not in allowed:
                        logger.info(
                            "skill '%s' auto-detected but out of device scope — skipped", p
                        )
                        continue
                    protocols.append(p)
        except Exception as e:
            logger.warning(f"Skill auto-detection failed: {e}")

    sections = []
    for protocol in protocols:
        try:
            content = plugin_service.get_plugin_skill_content(protocol)
        except Exception as e:
            logger.warning(f"Failed to load skill '{protocol}': {e}")
            continue
        if not content:
            continue
        part = f"## 设备 Skill: {content['name']} (protocol: {protocol})\n\n{content['skill']}"
        if content.get("manual"):
            part += f"\n\n## 设备使用手册: {content['name']}\n\n{content['manual']}"
        sections.append(part)

    if not sections:
        return ""
    return (
        "# 已导入的设备插件知识（Skill / 使用手册）\n\n"
        "生成测试用例或回答设备相关问题时，必须严格遵循以下设备的命令格式、"
        "协议约束与测试流程：\n\n" + "\n\n---\n\n".join(sections)
    )


async def _build_dbc_context(
    db: AsyncSession,
    text: str,
    skill_protocols: Optional[List[str]],
    message_id: Optional[str] = None,
) -> str:
    """CAN DBC facts for the prompt (issue #35). Never raises.

    The block is the only thing that lets the model talk about frames and
    signals, so an empty result means "no DBC data" and the model is told not
    to invent any.
    """
    try:
        from app.services.dbc_ai import BUILTIN_DBC_SKILL, build_context

        enabled = BUILTIN_DBC_SKILL in (skill_protocols or [])
        info = await build_context(db, text, enabled=enabled, message_id=message_id)
        return info.get("context") or ""
    except Exception as exc:  # noqa: BLE001 - a DBC lookup must not break chat
        logger.warning("DBC context unavailable: %s", exc)
        return ""


def _provider_with_min_tokens(model, min_tokens: int):
    """Build a provider for ``model`` but guarantee a sane ``max_tokens`` floor.

    Reasoning-capable models (e.g. DeepSeek-R1/v4) spend a large share of the
    output budget on ``reasoning_content``; if the configured ``max_tokens`` is
    too small the final ``content`` (or the JSON payload) gets truncated, which
    previously produced empty test-case results. We therefore enforce a minimum
    so the model always has room to emit a complete answer.
    """
    params: dict = {}
    if model.parameters:
        try:
            params = json.loads(model.parameters)
        except (json.JSONDecodeError, TypeError):
            params = {}
    if not isinstance(params, dict):
        params = {}
    try:
        cur = int(params.get("max_tokens") or 0)
    except (TypeError, ValueError):
        cur = 0
    if cur < min_tokens:
        params["max_tokens"] = min_tokens
    return ai_provider_factory.create(
        provider=model.provider,
        model_name=model.model_name,
        api_key=decrypt_value(model.api_key_encrypted),
        base_url=model.base_url,
        parameters=params,
    )


def _sanitize_json(value: Any) -> Any:
    """Recursively replace NaN/Infinity with None.

    ``json.loads`` happily parses the non-standard ``NaN`` / ``Infinity`` the
    model sometimes emits, but Starlette's JSON encoder rejects them
    (``allow_nan=False``) — which surfaced as a 500 raised *outside* the
    endpoint's try/except (Issue #13). Sanitising before returning keeps the
    response JSON-compliant.
    """
    if isinstance(value, float):
        if value != value or value == float("inf") or value == float("-inf"):
            return None
        return value
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json(v) for v in value]
    return value


def _slice_balanced(s: str, start: int, open_ch: str, close_ch: str) -> Optional[str]:
    """Return ``s[start:]`` up to the bracket matching ``open_ch`` at ``start``."""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
    return None


def _extract_json_object(text: str) -> Optional[dict]:
    """Best-effort extraction of a JSON object from arbitrary model output.

    Robust to: markdown code fences, surrounding prose, a bare JSON array
    ``[{...}]`` (wrapped into ``{"test_cases": [...]}``), the canonical
    ``{"test_cases": [...]}`` shape, and a lone JSON object.
    """
    if not text or not text.strip():
        return None
    s = text.strip()

    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", s)
    if fence:
        s = fence.group(1).strip()

    # 1) Direct parse
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
        if isinstance(obj, list):
            return {"test_cases": obj}
    except (json.JSONDecodeError, ValueError):
        pass

    # 2) {"test_cases": [...]}
    m = re.search(r'\{\s*"test_cases"\s*:\s*\[', s)
    if m:
        sub = _slice_balanced(s, m.start(), "{", "}")
        if sub is not None:
            try:
                obj = json.loads(sub)
                if isinstance(obj, dict):
                    return obj
            except (json.JSONDecodeError, ValueError):
                pass

    # 3) Bare top-level JSON array
    m = re.search(r"\[\s*\{", s)
    if m:
        sub = _slice_balanced(s, m.start(), "[", "]")
        if sub is not None:
            try:
                arr = json.loads(sub)
                if isinstance(arr, list):
                    return {"test_cases": arr}
            except (json.JSONDecodeError, ValueError):
                pass

    # 4) First balanced object as last resort
    m = re.search(r"\{", s)
    if m:
        sub = _slice_balanced(s, m.start(), "{", "}")
        if sub is not None:
            try:
                obj = json.loads(sub)
                if isinstance(obj, dict):
                    return obj
            except (json.JSONDecodeError, ValueError):
                pass

    # 5) Salvage truncated JSON — reasoning models may exhaust their token
    #    budget on reasoning_content, leaving the final JSON payload truncated
    #    (missing closing braces / brackets).  We count unmatched open tokens
    #    and append the needed closers, then try to parse the result.
    m = re.search(r'\{\s*"test_cases"\s*:\s*\[', s)
    if m:
        salvage = s[m.start():]
        # Count unmatched braces and brackets
        depth_obj = 0
        depth_arr = 0
        in_str = False
        esc = False
        for ch in salvage:
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == "{":
                depth_obj += 1
            elif ch == "}":
                depth_obj -= 1
            elif ch == "[":
                depth_arr += 1
            elif ch == "]":
                depth_arr -= 1
        # Close unmatched brackets
        suffix = "]" * max(depth_arr, 0) + "}" * max(depth_obj, 0)
        if suffix:
            candidate = salvage + suffix
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except (json.JSONDecodeError, ValueError):
                pass

    return None


def _normalize_test_cases(parsed: dict) -> dict:
    """Normalize whatever the model returned into a stable test-case structure.

    Guarantees each case has ``name``, ``description``, ``steps`` (list of
    ``{step_number, action, expected_result, parameters, device_type}``),
    ``expected_result``, ``parameters``, ``devices_required``, ``tags`` and
    ``flow_description`` — so both the UI render and the save endpoint receive a
    predictable shape even when the model uses alternate key names
    (``testCaseId``, ``expectedResults``, string-only steps, ...).
    """
    raw_list = parsed.get("test_cases") if isinstance(parsed, dict) else None
    if not isinstance(raw_list, list):
        if isinstance(parsed, dict) and any(
            k in parsed for k in ("name", "testCaseId", "title", "description")
        ):
            raw_list = [parsed]
        else:
            raw_list = []

    cases = []
    for idx, raw in enumerate(raw_list, 1):
        if not isinstance(raw, dict):
            continue
        name = (
            raw.get("name")
            or raw.get("testCaseId")
            or raw.get("title")
            or f"测试用例 {idx}"
        )
        description = raw.get("description") or raw.get("summary") or ""
        steps_raw = raw.get("steps") or []
        steps = []
        if isinstance(steps_raw, list):
            for si, st in enumerate(steps_raw, 1):
                if isinstance(st, dict):
                    step = {
                        "step_number": st.get("step_number") or si,
                        "action": st.get("action") or st.get("description")
                        or st.get("step") or "",
                        "expected_result": st.get("expected_result")
                        or st.get("expectedResult") or st.get("expected") or "",
                        "parameters": st.get("parameters") or {},
                        "device_type": st.get("device_type"),
                    }
                    # AI-generated structured result parsers (see prompt
                    # contract). Normalise via the extensible service so bad
                    # specs are dropped/flagged here instead of at runtime.
                    parsers_raw = st.get("parsers")
                    if parsers_raw is not None:
                        from app.services.parser_spec_service import normalise_parser_specs
                        specs, problems = normalise_parser_specs(parsers_raw)
                        if specs:
                            step["parsers"] = specs
                        if problems:
                            logger.info(
                                "AI parser specs normalised with notes: %s", problems
                            )
                    # Keep any future bus-specific step metadata untouched.
                    for extra_key in ("flow_type", "condition", "true_branch",
                                      "false_branch", "loop_type", "loop_variable",
                                      "loop_expression", "loop_body", "duration_ms"):
                        if extra_key in st and st[extra_key] is not None:
                            step[extra_key] = st[extra_key]
                    steps.append(step)
                elif isinstance(st, str):
                    steps.append({
                        "step_number": si,
                        "action": st,
                        "expected_result": "",
                        "parameters": {},
                        "device_type": None,
                    })
        expected_result = (
            raw.get("expected_result")
            or raw.get("expectedResult")
            or raw.get("expectedResults")
            or ""
        )
        parameters = raw.get("parameters") or {}
        devices_required = raw.get("devices_required") or raw.get("devicesRequired") or []
        tags = raw.get("tags") or []
        flow_description = (
            raw.get("flow_description")
            or raw.get("flowDescription")
            or description
        )
        cases.append({
            "name": name,
            "description": description,
            "steps": steps,
            "expected_result": expected_result,
            "parameters": parameters if isinstance(parameters, dict) else {},
            "devices_required": devices_required if isinstance(devices_required, list) else [],
            "tags": tags if isinstance(tags, list) else [],
            "flow_description": flow_description,
        })
    return {"test_cases": cases}


class AIService:
    """Unified AI service for local and cloud models."""

    # Providers whose APIs enforce exact model names.  Any value NOT in the list
    # (or, for list-check providers, any value that doesn't match one of them)
    # is rejected at save time so the user gets immediate feedback instead of an
    # opaque "400 Bad Request" error later during a test or chat.
    _PROVIDER_STRICT_MODEL_NAMES: Dict[str, List[str]] = {
        "deepseek": ["deepseek-v4-pro", "deepseek-v4-flash"],
    }

    def _validate_model_config(self, data: dict) -> None:
        """Reject configurations that cannot possibly connect.

        Checks:
        1. ``custom`` provider MUST have an explicit ``base_url``.
        2. Known providers with a strict model-name contract (e.g. DeepSeek)
           only accept the exact names listed in ``_PROVIDER_STRICT_MODEL_NAMES``.
        """
        provider = data.get("provider", "")
        model_name = data.get("model_name", "")

        # 1. custom provider needs a base_url
        if provider == "custom":
            base_url = data.get("base_url")
            if not base_url or not str(base_url).strip():
                raise ValueError(
                    "自定义 (custom) 供应商必须填写 Base URL（OpenAI 兼容接口地址）"
                )

        # 2. strict model name check
        if provider in self._PROVIDER_STRICT_MODEL_NAMES:
            valid = self._PROVIDER_STRICT_MODEL_NAMES[provider]
            if model_name and model_name not in valid:
                raise ValueError(
                    f"供应商 '{provider}' 仅接受以下模型名称: {', '.join(valid)}。"
                    f"当前值 '{model_name}' 无效，请修改后重试。"
                )

    async def configure_model(self, db: AsyncSession, data: dict) -> AIModelConfig:
        # Set api_key_encrypted separately from api_key field
        api_key = data.pop("api_key", None)
        parameters = data.pop("parameters", None)
        is_default = data.pop("is_default", False)

        self._validate_model_config(data)

        model = AIModelConfig(**data)
        if api_key:
            model.api_key_encrypted = encrypt_value(api_key)
        if parameters:
            model.parameters = json.dumps(parameters, ensure_ascii=False)

        # If this model is set as default, deactivate all others
        if is_default:
            model.is_default = True
            all_models = await self.list_models(db)
            for m in all_models:
                m.is_default = False

        db.add(model)
        await db.commit()
        await db.refresh(model)
        return model

    async def update_model(self, db: AsyncSession, model_id: str, data: dict) -> Optional[AIModelConfig]:
        model = await self.get_model(db, model_id)
        if not model:
            return None

        # Validate the effective configuration (provider may change to custom)
        effective = {
            "provider": data.get("provider", model.provider),
            "base_url": data.get("base_url", model.base_url),
        }
        self._validate_model_config(effective)

        for key, value in data.items():
            if key == "parameters" and value is not None:
                model.parameters = json.dumps(value, ensure_ascii=False)
            elif key == "api_key" and value is not None:
                model.api_key_encrypted = encrypt_value(value)
            elif value is not None:
                setattr(model, key, value)

        await db.commit()
        await db.refresh(model)
        return model

    async def list_models(self, db: AsyncSession) -> List[AIModelConfig]:
        result = await db.execute(select(AIModelConfig).order_by(AIModelConfig.created_at.desc()))
        return result.scalars().all()

    async def get_model(self, db: AsyncSession, model_id: str) -> Optional[AIModelConfig]:
        result = await db.execute(select(AIModelConfig).where(AIModelConfig.id == model_id))
        return result.scalar_one_or_none()

    async def get_active_model(self, db: AsyncSession) -> Optional[AIModelConfig]:
        result = await db.execute(
            select(AIModelConfig).where(AIModelConfig.is_default == True)
        )
        return result.scalar_one_or_none()

    async def set_active_model(self, db: AsyncSession, model_id: str) -> AIModelConfig:
        model = await self.get_model(db, model_id)
        if not model:
            raise AIModelNotFoundError(model_id)

        # Deactivate all models
        all_models = await self.list_models(db)
        for m in all_models:
            m.is_default = (m.id == model_id)
        await db.commit()

        return model

    async def delete_model(self, db: AsyncSession, model_id: str) -> bool:
        model = await self.get_model(db, model_id)
        if not model:
            return False
        await db.delete(model)
        await db.commit()
        return True

    def _get_provider(self, model: AIModelConfig) -> AIProvider:
        """Create an AI provider instance from model config."""
        params = {}
        if model.parameters:
            try:
                params = json.loads(model.parameters)
            except json.JSONDecodeError:
                pass

        return ai_provider_factory.create(
            provider=model.provider,
            model_name=model.model_name,
            api_key=decrypt_value(model.api_key_encrypted),
            base_url=model.base_url,
            parameters=params,
        )

    async def test_model(self, db: AsyncSession, model_id: str) -> dict:
        """Test if a model is reachable and working.

        Returns ``{"model_id", "status", "error"}`` where ``error`` carries the
        concrete failure reason (e.g. invalid API key, wrong model name,
        unreachable host) so the user can fix the configuration.
        """
        model = await self.get_model(db, model_id)
        if not model:
            raise AIModelNotFoundError(model_id)

        try:
            provider = self._get_provider(model)
            is_ok = await provider.test_connection()
            error = getattr(provider, "last_error", None)

            # Reset status to active on success; mark error on failure
            model.status = "active" if is_ok else "error"
            model.last_tested_at = None  # Will be set on commit
            await db.commit()

            return {
                "model_id": model_id,
                "status": "ok" if is_ok else "failed",
                "error": error,
            }
        except Exception as e:
            model.status = "error"
            await db.commit()
            raise AICallError(model.provider, str(e))

    async def chat(
        self,
        db: AsyncSession,
        model_id: str,
        message: str,
        session_id: Optional[str] = None,
        system_prompt: Optional[str] = None,
        input_type: str = "text",
        skill_protocols: Optional[List[str]] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> dict:
        model = await self.get_model(db, model_id)
        if not model:
            raise AIModelNotFoundError(model_id)

        # Attach plugin skills: explicitly imported ones + auto-detected from
        # the user's message (e.g. mentions "Mini Gateway 100").
        skill_context = _build_skill_context(
            skill_protocols, auto_detect_text=message
        )
        if skill_context:
            system_prompt = (
                f"{system_prompt}\n\n{skill_context}" if system_prompt else skill_context
            )

        # Built-in "CAN DBC 解析" skill (issue #35): real message / signal
        # definitions, or an explicit "no DBC imported" notice.
        dbc_context = await _build_dbc_context(db, message, skill_protocols)
        if dbc_context:
            system_prompt = (
                f"{system_prompt}\n\n{dbc_context}" if system_prompt else dbc_context
            )

        # A chat session must have an id so history can be grouped; if the
        # client didn't supply one (e.g. the very first message), generate it.
        # This also satisfies the NOT NULL constraint on chat_history.session_id.
        if not session_id:
            session_id = generate_short_id("sess")

        # Reasoning models need headroom or long answers get truncated.
        provider = _provider_with_min_tokens(model, 16384)

        # Save user message
        chat_msg = ChatHistory(
            session_id=session_id,
            role="user",
            content=message,
            input_type=input_type,
        )
        db.add(chat_msg)

        # Build messages with history
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        if session_id:
            history_result = await db.execute(
                select(ChatHistory)
                .where(ChatHistory.session_id == session_id)
                .order_by(ChatHistory.created_at.desc())
                .limit(10)
            )
            history = history_result.scalars().all()
            for h in reversed(history):
                messages.append({"role": h.role, "content": h.content})

        content = _build_user_content(message, attachments, model.provider)
        if not messages or messages[-1].get("role") != "user":
            messages.append({"role": "user", "content": content})
        else:
            # The freshly stored user turn came back through the history query;
            # swap in the multimodal payload.
            messages[-1]["content"] = content

        has_images = bool(attachments) and any(
            (a.get("mime") or "").lower().startswith("image/") and a.get("data")
            for a in attachments
        )
        try:
            result = await provider.chat(messages)
        except Exception as e:
            if has_images:
                # Most text-only models reject an image part outright. Retry
                # with the text content so the user still gets an answer
                # instead of an opaque failure.
                logger.warning(
                    "AI chat rejected the image attachment (%s); retrying text-only: %s",
                    model.provider, e,
                )
                text_only = _build_user_content(message, [
                    a for a in (attachments or [])
                    if not (a.get("mime") or "").lower().startswith("image/")
                ], model.provider)
                if messages and messages[-1].get("role") == "user":
                    messages[-1]["content"] = text_only or message
                try:
                    result = await provider.chat(messages)
                except Exception as e2:
                    logger.error(f"AI chat error ({model.provider}): {e2}")
                    raise AICallError(model.provider, str(e2))
                result["content"] = (
                    "⚠️ 当前模型不支持图片输入，已忽略附件图片，仅按文字内容回答：\n\n"
                    + (result.get("content") or "")
                )
            else:
                logger.error(f"AI chat error ({model.provider}): {e}")
                raise AICallError(model.provider, str(e))

        # Save assistant response
        assistant_msg = ChatHistory(
            session_id=session_id,
            role="assistant",
            content=result["content"],
        )
        db.add(assistant_msg)
        await db.commit()

        return {
            "session_id": session_id,
            "response": result["content"],
            "usage": result.get("usage"),
        }

    async def chat_stream(
        self,
        db: AsyncSession,
        model_id: str,
        message: str,
        session_id: Optional[str] = None,
        system_prompt: Optional[str] = None,
        input_type: str = "text",
        skill_protocols: Optional[List[str]] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ):
        """Stream a chat reply, yielding event dicts for /api/ai/chat/stream.

        Mirrors :meth:`chat` (skill context, history, multimodal attachments)
        but persists the user turn *before* streaming so a client disconnect
        never loses the user message, and forwards provider deltas as they
        arrive. Yields, in order:

          {"type": "meta", "session_id": str}
          {"type": "reasoning", "content": str}   (optional, reasoning models)
          {"type": "delta", "content": str}
          {"type": "done", "session_id": str, "usage": dict | None}
          {"type": "error", "message": str}        (terminal, on failure)
        """
        model = await self.get_model(db, model_id)
        if not model:
            raise AIModelNotFoundError(model_id)

        skill_context = _build_skill_context(
            skill_protocols, auto_detect_text=message
        )
        if skill_context:
            system_prompt = (
                f"{system_prompt}\n\n{skill_context}" if system_prompt else skill_context
            )

        # Built-in "CAN DBC 解析" skill (issue #35) — same facts as `chat`.
        dbc_context = await _build_dbc_context(db, message, skill_protocols)
        if dbc_context:
            system_prompt = (
                f"{system_prompt}\n\n{dbc_context}" if system_prompt else dbc_context
            )

        if not session_id:
            session_id = generate_short_id("sess")

        provider = _provider_with_min_tokens(model, 16384)

        db.add(ChatHistory(
            session_id=session_id,
            role="user",
            content=message,
            input_type=input_type,
        ))

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        history_result = await db.execute(
            select(ChatHistory)
            .where(ChatHistory.session_id == session_id)
            .order_by(ChatHistory.created_at.desc())
            .limit(10)
        )
        history = history_result.scalars().all()
        for h in reversed(history):
            messages.append({"role": h.role, "content": h.content})

        content = _build_user_content(message, attachments, model.provider)
        if not messages or messages[-1].get("role") != "user":
            messages.append({"role": "user", "content": content})
        else:
            messages[-1]["content"] = content

        # Persist the user turn now so a mid-stream disconnect keeps it.
        await db.commit()

        yield {"type": "meta", "session_id": session_id}

        has_images = bool(attachments) and any(
            (a.get("mime") or "").lower().startswith("image/") and a.get("data")
            for a in attachments
        )

        full = ""
        usage = None

        try:
            try:
                async for piece in provider.stream_chat(messages):
                    if piece.get("reasoning_content"):
                        yield {"type": "reasoning", "content": piece["reasoning_content"]}
                    if piece.get("content"):
                        full += piece["content"]
                        yield {"type": "delta", "content": piece["content"]}
            except NotImplementedError:
                # No native stream — deliver the whole answer as one delta.
                result = await provider.chat(messages)
                full = result.get("content") or ""
                usage = result.get("usage")
                yield {"type": "delta", "content": full}
        except Exception as e:
            if has_images:
                # Text-only models reject image parts outright; retry without
                # them (same behaviour as the non-streaming chat()).
                logger.warning(
                    "AI chat stream rejected image (%s); retrying text-only: %s",
                    model.provider, e,
                )
                text_only = _build_user_content(message, [
                    a for a in (attachments or [])
                    if not (a.get("mime") or "").lower().startswith("image/")
                ], model.provider)
                if messages and messages[-1].get("role") == "user":
                    messages[-1]["content"] = text_only or message
                try:
                    result = await provider.chat(messages)
                    full = (
                        "⚠️ 当前模型不支持图片输入，已忽略附件图片，仅按文字内容回答：\n\n"
                        + (result.get("content") or "")
                    )
                    usage = result.get("usage")
                    yield {"type": "delta", "content": full}
                except Exception as e2:
                    logger.error(f"AI chat stream error ({model.provider}): {e2}")
                    await db.rollback()
                    yield {"type": "error", "message": str(e2)}
                    return
            else:
                logger.error(f"AI chat stream error ({model.provider}): {e}")
                await db.rollback()
                yield {"type": "error", "message": str(e)}
                return

        db.add(ChatHistory(
            session_id=session_id,
            role="assistant",
            content=full,
        ))
        await db.commit()
        yield {"type": "done", "session_id": session_id, "usage": usage}

    # ------------------------------------------------------------------ #
    # Conversation sessions — list / load / delete grouped ChatHistory
    # ------------------------------------------------------------------ #

    async def list_sessions(self, db: AsyncSession) -> List[Dict[str, Any]]:
        """Return distinct conversations, most recently updated first."""
        rows = (await db.execute(
            select(ChatHistory).order_by(ChatHistory.created_at.asc())
        )).scalars().all()

        sessions: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        for h in rows:
            if h.session_id not in sessions:
                order.append(h.session_id)
                sessions[h.session_id] = {
                    "message_count": 0,
                    "updated_at": h.created_at,
                    "preview": None,
                }
            s = sessions[h.session_id]
            s["message_count"] += 1
            s["updated_at"] = h.created_at  # asc order → ends on the newest
            if h.role == "user" and s["preview"] is None:
                s["preview"] = h.content

        result = []
        for sid in reversed(order):  # most recent first
            s = sessions[sid]
            result.append({
                "session_id": sid,
                "preview": (s["preview"] or "").strip()[:80],
                "message_count": s["message_count"],
                "updated_at": s["updated_at"].isoformat() if s["updated_at"] else None,
            })
        return result

    async def get_session_messages(self, db: AsyncSession, session_id: str) -> List[Dict[str, Any]]:
        rows = (await db.execute(
            select(ChatHistory)
            .where(ChatHistory.session_id == session_id)
            .order_by(ChatHistory.created_at.asc())
        )).scalars().all()
        return [{
            "role": h.role,
            "content": h.content,
            "created_at": h.created_at.isoformat() if h.created_at else None,
        } for h in rows]

    async def delete_session(self, db: AsyncSession, session_id: str) -> bool:
        rows = (await db.execute(
            select(ChatHistory).where(ChatHistory.session_id == session_id)
        )).scalars().all()
        if not rows:
            return False
        for h in rows:
            await db.delete(h)
        await db.commit()
        return True

    async def generate_test_cases(
        self,
        db: AsyncSession,
        model_id: Optional[str],
        requirements: str,
        available_devices: Optional[List[Dict[str, Any]]] = None,
        skill_protocols: Optional[List[str]] = None,
        dbc_message_id: Optional[str] = None,
        device_scope_confirmed: bool = False,
    ) -> dict:
        # CAN DBC gate (issue #35). A request that names a message which does
        # not exist, is ambiguous, or asks for an out-of-range signal value must
        # be refused *before* the model is called — otherwise the model happily
        # invents a frame definition. Only a resolved intent reaches the model.
        dbc_intent: Dict[str, Any] = {"enabled": False, "status": "skipped"}
        try:
            from app.services.dbc_ai import (
                BUILTIN_DBC_SKILL, resolve_generation_intent, refusal_text,
            )

            dbc_intent = await resolve_generation_intent(
                db,
                requirements,
                enabled=BUILTIN_DBC_SKILL in (skill_protocols or []),
                message_id=dbc_message_id,
            )
        except Exception as exc:  # noqa: BLE001 - never block generation on DBC
            logger.warning("DBC intent resolution failed: %s", exc)

        if dbc_intent.get("status") not in ("skipped", "ok"):
            return {
                "raw_response": refusal_text(dbc_intent),
                "parsed": {"test_cases": []},
                "usage": None,
                "dbc": _sanitize_json(dbc_intent),
            }

        # Device scope (issue #36 follow-up), checked AFTER the DBC gate so a
        # bad frame reference is still refused on the first call. When the
        # requirement names no device, the model is NOT called: the UI must ask
        # the user which devices this run may use, then resend with
        # ``device_scope_confirmed``.
        if not device_scope_confirmed:
            devices_used, devices_dropped, devices_matched = _scope_devices(
                available_devices, requirements
            )
            if available_devices and not devices_matched:
                return {
                    "raw_response": "",
                    "parsed": {"test_cases": []},
                    "usage": None,
                    "device_scope": _sanitize_json({
                        "status": "needs_confirmation",
                        "matched": False,
                        "candidates": [
                            {
                                "id": d.get("id"),
                                "name": d.get("name"),
                                "protocol": d.get("protocol"),
                                "type": d.get("type"),
                                "status": d.get("status"),
                            }
                            for d in devices_used
                        ],
                        "used": [],
                        "excluded": [],
                    }),
                }
        else:
            devices_used = [d for d in (available_devices or []) if isinstance(d, dict)]
            devices_dropped = []
            devices_matched = True

        # Use active model if none specified
        if model_id:
            model = await self.get_model(db, model_id)
        else:
            model = await self.get_active_model(db)

        if not model:
            raise AIModelNotFoundError(model_id or "default")

        # Reasoning models (DeepSeek-V4/R1) split max_tokens between
        # reasoning_content and the final content.  With a large system
        # prompt the model can exhaust most of the budget on reasoning,
        # leaving an empty or truncated JSON payload.  A generous floor
        # guarantees the model always has room for a complete answer.
        provider = _provider_with_min_tokens(model, 32768)

        system_prompt = """You are a test automation expert. Generate structured test cases as a single JSON object: {"test_cases": [...]}.

Each test case object: {name, description, steps, expected_result, parameters, devices_required, tags, flow_description}
Each step object: {step_number, action, expected_result, parameters, device_type?, flow_type?, parsers?}

STRUCTURED RESULT PARSERS (attach `parsers` to any step whose device returns data that must be decoded/judged):
- The platform can parse a device reply into fields and judge them at runtime.
  Emit `parsers: [ <parser>, ... ]` on that step so verification is automatic
  instead of a free-text "expected_result" only. Each <parser>:
  {name, data_type, start, length, unit, hex_field?, conditions?}
  - data_type: "hex" | "bin" | "bool" | "dec" | "string"
  - start/length: integer offsets; unit: "bit" | "byte"
  - hex_field: which "0x.." field of a multi-field reply is the payload
    ("all" | "0" | "last" | ...). Omit when not needed.
  - conditions: {min?, max?, equals?: [str, ...]} — min/max are numeric bounds,
    equals is an OR-list of acceptable values. Omit when only parsing.
- If the device skill or the requirement supplies a DBC signal, emit the DBC
  fields too: byte_order ("intel"|"motorola"), is_signed, factor, offset —
  plus dbc_signal / dbc_message_id for traceability.
- The spec is bus-agnostic: the same flat shape covers CAN/DBC, LIN and
  Ethernet byte streams. Only emit fields you actually know from the device
  skill/DBC data — never invent bit offsets, lengths or DBC fields.
- Only add `parsers` to receive/query/poll steps that produce a measurable
  reply. Send-only or delay steps must omit it.

Flow node types:
- "action" (default): sequential step. No extra fields needed.
- "condition": if/else branch. Include "condition" (Python expr), "true_branch" (action), "false_branch" (action).
- "loop": repeating block. Include "loop_type" ("for"|"while"), "loop_variable" (for loop var name), "loop_expression" (range or while cond), "loop_body" (action description).
- "delay": wait before the next step. Include "duration_ms" (integer, milliseconds). Use it whenever the device needs settling time (power-up, mode switch, retry backoff) — never put "wait N seconds" only in prose.

COMMAND RULES (critical — the platform executes these commands against real hardware):
- Put the actual device command in step `parameters.command` (single string) or
  `parameters.commands` (array). The `action` field is a one-line human summary ONLY.
- NEVER write driver/library pseudo-code as a command (e.g. `bus.recv(timeout=2.0)`,
  `can.send(...)`, `write("...")`). The device does not execute Python code — it would
  be skipped silently. Use the command syntax of the selected device skill.
- Follow the command syntax of the attached device skills (provided below) exactly.
- "Every N ms / periodic / cyclic" requirements MUST be expressed with the
  selected device's own periodic command, exactly as its skill defines it
  (`period_ms` or equivalent is a parameter — set it to what the requirement
  asks, e.g. 200 or 500, never a hardcoded value). Only fall back to a loop +
  delay node when that device has no periodic feature.
- Set each step's `device_type` to the target device's protocol or name so the generated
  flow binds the step to the right device.

DEVICE SCOPE (hard rule — read this before writing any step):
- "Available devices" is the COMPLETE and ONLY set of devices you may use. Never
  name, mention, or add a device that is not in that list — not in `devices_required`,
  not in a step, not in a case title.
- Use a device only when the requirement refers to it. Registration is not intent.
- NEVER invent a stimulus / sender device that the requirement did not ask for. If a
  receive step needs a frame on the bus but no sender was requested, do not add one:
  describe the receive flow on its own and state in `description`/`expected_result`
  that an external stimulus source is required.
- If the requirement names no device at all, use only the devices listed in
  "Available devices" for the operations it asks for, and do not invent extra roles.

MULTI-DEVICE RULE (applies ONLY when the requirement text explicitly names two or more devices):
- The number of entries in "Available devices" is NOT a trigger. A single named device
  always yields flows that use that device alone.
- When the requirement does name several devices, operations targeting different devices
  MUST NOT be merged into one sequential flow. Split them into separate, independent
  test cases — one per NAMED device — so each is its own parallel flow.
For every such case:
- "devices_required": exactly ONE device (the one this lane drives).
- "name": suffix with the device, e.g. "<功能> · <设备A>", "<功能> · <设备B>".
- "tags": include the shared group tag "并行:<需求简称>" plus the device name, so the
  UI can recognise the cases as one parallel group.
- Keep each flow self-contained (its own start → steps → end). Do not reference step
  outputs of another device's case; if two devices must be synchronised, insert a
  "delay" step instead of a cross-device dependency.

SEND/RECEIVE TIMING ALIGNMENT (only when the requirement explicitly asks for a sender
and a receiver as two named devices):
- A receive/poll command only returns data that is on the bus AT THE MOMENT it runs —
  a frame sent afterwards is missed. NEVER emit "sender sends once, then receiver polls
  once" as a strict sequential pair.
- Make the sender and receiver OVERLAP in time: the sender transmits repeatedly with its
  own periodic command, and the receiver polls during that same window, so a fresh frame
  is always available when the receiver reads.
- Mind the receiver's RX filter: a configured RX ID is only read while the poll command
  runs (with no RX filter it monitors every bus message). Align the receiver's polling
  with the sender's transmission window.

Output ONLY the JSON object. No markdown fences, no explanatory text. Preserve this exact top-level key: "test_cases" (array)."""

        # Attach plugin skills (explicit + auto-detected from requirements) so
        # generated test cases follow the device's real command protocol.
        # Auto-detected skills are limited to in-scope devices, otherwise a
        # passing mention of "CAN" injects every adapter's syntax.
        skill_context = _build_skill_context(
            skill_protocols,
            auto_detect_text=requirements,
            allowed_protocols=[str(d.get("protocol") or "") for d in devices_used],
        )
        if skill_context:
            system_prompt += f"\n\n{skill_context}"

        # The resolved DBC definition + the user's signal values (issue #35).
        if dbc_intent.get("context"):
            system_prompt += f"\n\n{dbc_intent['context']}"

        # Attach real bus signals (e.g. imported DBC signals) so the AI can
        # emit `parsers` from actual data instead of inventing bit offsets.
        # The bus adapter registry decides which sources contribute; adding a
        # LIN/Ethernet source later needs no change here.
        try:
            from app.services.parser_spec_service import build_bus_signal_context
            bus_context = await build_bus_signal_context(db)
            if bus_context:
                system_prompt += f"\n\n{bus_context}"
        except Exception as exc:
            logger.info("bus signal context unavailable: %s", exc)

        devices_info = ""
        if devices_used:
            devices_info = "\nAvailable devices:\n" + json.dumps(devices_used, indent=2)

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Generate test cases for:\n{requirements}{devices_info}"},
        ]

        try:
            t0 = time.monotonic()
            result = await provider.chat(messages)
            elapsed = time.monotonic() - t0
            response_text = result["content"]
            usage = result.get("usage", {})
            reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
            logger.info(
                "generate_test_cases: model=%s elapsed=%.1fs tokens={prompt=%s completion=%s total=%s reasoning=%s}",
                model.model_name, elapsed,
                usage.get("prompt_tokens"), usage.get("completion_tokens"),
                usage.get("total_tokens"), reasoning,
            )
        except Exception as e:
            raise AICallError(model.provider, str(e))

        # Parse JSON from response (robust to fences / bare arrays / truncation)
        response_text = response_text or ""
        parsed_raw = _extract_json_object(response_text)
        if parsed_raw is None:
            logger.warning(
                "Failed to parse AI test-case response as JSON (len=%d); "
                "returning empty test_cases.",
                len(response_text),
            )
            parsed = {"test_cases": []}
        else:
            parsed = _normalize_test_cases(parsed_raw)

        # Anti-hallucination: annotate parser specs that would fail at runtime
        # (bad offsets / malformed conditions) so the UI can ask for review.
        # Additive only — never drops a parser here.
        try:
            from app.services.parser_spec_service import flag_parser_reviews
            parsed = flag_parser_reviews(parsed, [])
        except Exception as exc:
            logger.info("parser review pass skipped: %s", exc)

        # Stamp each case with the DBC file + message it came from and flag any
        # parser that contradicts the stored definition (issue #35).
        if dbc_intent.get("status") == "ok":
            try:
                from app.services.dbc_ai import annotate_cases
                parsed = annotate_cases(parsed, dbc_intent)
            except Exception as exc:
                logger.info("DBC annotation skipped: %s", exc)

        return {
            "raw_response": response_text,
            "parsed": _sanitize_json(parsed),
            "usage": _sanitize_json(result.get("usage")),
            "dbc": _sanitize_json({
                k: v for k, v in dbc_intent.items() if k != "context"
            }),
            "device_scope": _sanitize_json({
                "matched": devices_matched,
                "used": [d.get("name") for d in devices_used],
                "excluded": [d.get("name") for d in devices_dropped],
            }),
        }

    async def natural_language_query(
        self,
        db: AsyncSession,
        model_id: Optional[str],
        query: str,
    ) -> dict:
        if model_id:
            model = await self.get_model(db, model_id)
        else:
            model = await self.get_active_model(db)

        if not model:
            raise AIModelNotFoundError(model_id or "default")

        # Reasoning models (DeepSeek-V4/R1) split max_tokens between
        # reasoning_content and the final content.  With a large system
        # prompt the model can exhaust most of the budget on reasoning,
        # leaving an empty or truncated JSON payload.  A generous floor
        # guarantees the model always has room for a complete answer.
        provider = _provider_with_min_tokens(model, 32768)

        schema_info = """
Database tables:
- devices(id, name, type, protocol, connection_type, status, visa_address, ip_address, connected_at, created_at)
- test_cases(id, name, description, requirement_raw, status, tags, created_at)
- test_flows(id, testcase_id, nodes, edges, created_at)
- test_executions(id, testcase_id, status, result, total_steps, passed_steps, failed_steps, started_at, completed_at, duration_ms, created_at)
- test_step_results(id, execution_id, step_index, node_id, node_type, label, status, command, expected, actual, duration_ms)
- communication_logs(id, timestamp, device_id, execution_id, direction, protocol, raw_data, status, duration_ms)
- test_reports(id, title, execution_id, format, status, created_at)
- ai_models(id, name, provider, model_name, is_default, status)
- plugins(id, name, version, protocol_type, status)
"""

        system_prompt = f"""You are a SQL query generator for SQLite. Given the schema and a natural language query, output ONLY the SQL query.

Schema:
{schema_info}

Rules:
1. Output ONLY the SQL query, no explanations
2. Use standard SQLite syntax
3. Use LIKE for fuzzy text matching
4. Limit results to 100 unless specified otherwise"""

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ]

        try:
            result = await provider.chat(messages)
            response_text = result["content"]
        except Exception as e:
            raise AICallError(model.provider, str(e))

        # Extract SQL
        sql = response_text.strip()
        sql_match = re.search(r'```sql\n?([\s\S]*?)```', response_text)
        if sql_match:
            sql = sql_match.group(1).strip()
        elif not sql.upper().startswith("SELECT"):
            # Try to find the SELECT statement
            select_match = re.search(r'(SELECT[\s\S]+?)(?:;|$)', response_text, re.IGNORECASE)
            if select_match:
                sql = select_match.group(1).strip()

        # Execute SQL safely
        try:
            from sqlalchemy import text
            result = await db.execute(text(sql))
            rows = result.fetchall()
            columns = list(result.keys())
            results_list = [dict(zip(columns, row)) for row in rows]

            return {
                "query": query,
                "sql_generated": sql,
                "results": results_list,
                "result_count": len(results_list),
                "explanation": f"Found {len(results_list)} results.",
            }
        except Exception as e:
            logger.error(f"SQL execution error: {e}")
            return {
                "query": query,
                "sql_generated": sql,
                "results": [],
                "result_count": 0,
                "explanation": f"Query execution failed: {str(e)}",
            }

    # ------------------------------------------------------------------ #
    # Conversational refinement of generated test cases
    # ------------------------------------------------------------------ #

    async def refine_test_cases(
        self,
        db: AsyncSession,
        model_id: Optional[str],
        current_cases: List[Dict[str, Any]],
        instruction: str,
        available_devices: Optional[List[Dict[str, Any]]] = None,
        skill_protocols: Optional[List[str]] = None,
        requirements: str = "",
    ) -> dict:
        """Apply a conversational edit instruction to generated test cases.

        The model receives the *complete* current case set and returns the
        complete revised set, so the UI can simply swap its state — no fragile
        per-field patching on either side.
        """
        if model_id:
            model = await self.get_model(db, model_id)
        else:
            model = await self.get_active_model(db)
        if not model:
            raise AIModelNotFoundError(model_id or "default")

        if not current_cases:
            raise ValueError("没有可修改的测试用例，请先生成")

        provider = _provider_with_min_tokens(model, 32768)

        system_prompt = """You are a test automation expert revising an existing set of test case definitions.

You will receive the CURRENT test cases as JSON and a MODIFICATION INSTRUCTION in Chinese.

Rules:
1. Apply ONLY what the instruction asks. Everything else must stay byte-identical.
2. Return the COMPLETE revised test case set — never a diff, never a subset.
3. Output exactly one JSON object: {"test_cases": [ ... ]}. No markdown fences, no commentary.
4. Preserve the schema of every test case object:
   {name, description, steps, expected_result, parameters, devices_required, tags, flow_description}
   and every step object:
   {step_number, action, expected_result, parameters, device_type?, flow_type?}
5. Renumber step_number sequentially from 1 within each case.
6. Keep device command syntax exactly as the attached skills define it. Never
   invent Python/driver pseudo-code as a command.
7. If the instruction is ambiguous, choose the most conservative interpretation
   that satisfies it literally.

Output ONLY the JSON object."""

        skill_context = _build_skill_context(
            skill_protocols,
            auto_detect_text=instruction,
            allowed_protocols=[
                str(d.get("protocol") or "")
                for d in (available_devices or []) if isinstance(d, dict)
            ],
        )
        if skill_context:
            system_prompt += f"\n\n{skill_context}"

        devices_info = ""
        if available_devices:
            devices_info = "\nAvailable devices:\n" + json.dumps(available_devices, indent=2)

        payload = {
            "original_requirement": requirements or "(未提供)",
            "test_cases": current_cases,
        }
        user_content = (
            f"CURRENT TEST CASES (JSON):\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
            f"\n{devices_info}"
            f"\n\nMODIFICATION INSTRUCTION:\n{instruction}"
        )

        try:
            t0 = time.monotonic()
            result = await provider.chat([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ])
            logger.info(
                "refine_test_cases: model=%s elapsed=%.1fs",
                model.model_name, time.monotonic() - t0,
            )
        except Exception as e:
            raise AICallError(model.provider, str(e))

        response_text = result["content"] or ""
        parsed_raw = _extract_json_object(response_text)
        if parsed_raw is None:
            logger.warning(
                "refine_test_cases: unparsable response (len=%d) — keeping the "
                "previous test cases untouched.",
                len(response_text),
            )
            return {
                "raw_response": response_text,
                "parsed": {"test_cases": current_cases},
                "usage": _sanitize_json(result.get("usage")),
                "changed": False,
                "warning": "AI 返回内容无法解析为 JSON，已保留原测试用例。",
            }

        parsed = _normalize_test_cases(parsed_raw)
        revised = (parsed.get("test_cases") or [])
        if not revised:
            # A model that "forgets" the cases must not wipe the user's work.
            return {
                "raw_response": response_text,
                "parsed": {"test_cases": current_cases},
                "usage": _sanitize_json(result.get("usage")),
                "changed": False,
                "warning": "AI 未返回任何测试用例，已保留原测试用例。",
            }

        return {
            "raw_response": response_text,
            "parsed": _sanitize_json(parsed),
            "usage": _sanitize_json(result.get("usage")),
            "changed": True,
            "warning": None,
        }

    # ------------------------------------------------------------------ #
    # Project memory — condense a conversation into durable notes
    # ------------------------------------------------------------------ #

    async def extract_memory(
        self,
        db: AsyncSession,
        model_id: Optional[str],
        messages: List[Dict[str, Any]],
        project_name: str = "",
        existing_memory: str = "",
    ) -> dict:
        """Summarise the key content of a conversation into Markdown notes."""
        if model_id:
            model = await self.get_model(db, model_id)
        else:
            model = await self.get_active_model(db)
        if not model:
            raise AIModelNotFoundError(model_id or "default")

        transcript = "\n".join(
            f"[{m.get('role', 'user')}] {m.get('content', '')}"
            for m in (messages or [])
            if (m.get("content") or "").strip()
        )
        if not transcript.strip():
            raise ValueError("没有可提炼的对话内容")

        provider = _provider_with_min_tokens(model, 16384)

        system_prompt = """你是项目记忆助理。请从对话中提炼**值得长期保留的关键内容**，输出 Markdown 片段（不要输出 ```markdown 代码块围栏）。

保留：
1. **决策** — 已确认的方案取舍、技术选型、版本/范围决定
2. **约定** — 命名规范、格式约定、接口约定、流程约定
3. **事实** — 环境信息、设备/端口/协议、已验证通过的结论
4. **约束与风险** — 已知限制、待办、未决问题

要求：
- 使用 `### 决策` / `### 约定` / `### 事实` / `### 约束与风险` 作为小标题，只保留有内容的分类
- 每条用 `- ` 开头，一条一行，简洁具体，包含必要的数值与名称
- 忽略寒暄、重复表述和中间试错过程
- 若某分类无内容，直接省略该小标题
- 不要写"以上是…"之类的总结句"""

        user_content = (
            f"项目名称：{project_name or '未命名项目'}\n\n"
            f"=== 对话记录 ===\n{transcript}\n"
        )
        if (existing_memory or "").strip():
            user_content += (
                "\n=== 已有记忆（避免重复记录已存在的内容）===\n"
                f"{existing_memory.strip()[:6000]}\n"
            )

        try:
            result = await provider.chat([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ])
        except Exception as e:
            raise AICallError(model.provider, str(e))

        content = (result["content"] or "").strip()
        # Strip an occasional ```markdown fence.
        fence = re.search(r"```(?:markdown|md)?\n?([\s\S]*?)```", content)
        if fence:
            content = fence.group(1).strip()

        return {
            "content": content,
            "raw_response": result["content"],
            "usage": _sanitize_json(result.get("usage")),
        }


ai_service = AIService()