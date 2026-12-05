"""AI model configuration, chat, and speech API routes.

GET    /api/ai/models                    - List AI models
POST   /api/ai/models                    - Create model config
GET    /api/ai/models/{id}               - Get model config
PUT    /api/ai/models/{id}               - Update model config
DELETE /api/ai/models/{id}               - Delete model config
POST   /api/ai/models/{id}/activate      - Set as default
POST   /api/ai/models/{id}/test          - Test model connection
POST   /api/ai/chat                      - Chat with AI
POST   /api/ai/generate-testcases        - Generate test cases
POST   /api/ai/query                     - Natural language query
POST   /api/ai/speech/transcribe         - Speech to text
"""
import json
import math
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.models import generate_short_id
from app.schemas.schemas import (
    AIModelConfigCreate, AIModelConfigUpdate, AIModelConfigResponse,
    AIChatRequest, AIChatResponse,
    TestCaseGenerateRequest,
    NLQueryRequest, NLQueryResponse,
    SpeechTranscribeResponse,
)
from app.services.ai_service import ai_service

router = APIRouter(prefix="/api/ai", tags=["AI"])


class TestCaseRefineRequest(BaseModel):
    """Conversational edit of an already generated test-case set."""

    model_id: Optional[str] = None
    test_cases: List[Dict[str, Any]] = Field(default_factory=list)
    instruction: str = Field(..., min_length=1)
    available_devices: Optional[List[Dict[str, Any]]] = None
    skill_protocols: Optional[List[str]] = None
    requirements: Optional[str] = None


class MemoryExtractRequest(BaseModel):
    """Condense a conversation into durable project memory notes."""

    model_id: Optional[str] = None
    messages: List[Dict[str, Any]] = Field(default_factory=list)
    project_name: Optional[str] = None
    existing_memory: Optional[str] = None


def _model_to_dict(model) -> dict:
    """Convert AIModelConfig to dict with parsed JSON fields."""
    params = None
    if model.parameters:
        try:
            params = json.loads(model.parameters) if isinstance(model.parameters, str) else model.parameters
        except (json.JSONDecodeError, TypeError):
            params = model.parameters

    return {
        "id": model.id, "name": model.name,
        "provider": model.provider, "model_name": model.model_name,
        "base_url": model.base_url, "is_default": model.is_default,
        "status": model.status, "parameters": params,
        "last_tested_at": model.last_tested_at.isoformat() if model.last_tested_at else None,
        "created_at": model.created_at.isoformat() if model.created_at else None,
    }


# ============ Model CRUD ============

@router.post("/models", status_code=201)
async def create_model(data: AIModelConfigCreate, db: AsyncSession = Depends(get_db)):
    try:
        model = await ai_service.configure_model(db, data.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail={
            "code": 40008, "message": "配置验证失败", "detail": _unwrap_error(e),
        })
    return {"code": 0, "message": "success", "data": _model_to_dict(model)}


@router.get("/models")
async def list_models(db: AsyncSession = Depends(get_db)):
    models = await ai_service.list_models(db)
    return {
        "code": 0, "message": "success",
        "data": [_model_to_dict(m) for m in models],
    }


@router.get("/models/{model_id}")
async def get_model(model_id: str, db: AsyncSession = Depends(get_db)):
    model = await ai_service.get_model(db, model_id)
    if not model:
        raise HTTPException(status_code=404, detail={
            "code": 40006, "message": "AI model not found",
            "detail": f"No AI model with id={model_id}",
        })
    return {"code": 0, "message": "success", "data": _model_to_dict(model)}


@router.put("/models/{model_id}")
async def update_model(model_id: str, data: AIModelConfigUpdate, db: AsyncSession = Depends(get_db)):
    try:
        model = await ai_service.update_model(db, model_id, data.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail={
            "code": 40008, "message": "配置验证失败", "detail": _unwrap_error(e),
        })
    if not model:
        raise HTTPException(status_code=404, detail={
            "code": 40006, "message": "AI model not found",
        })
    return {"code": 0, "message": "success", "data": _model_to_dict(model)}


@router.delete("/models/{model_id}")
async def delete_model(model_id: str, db: AsyncSession = Depends(get_db)):
    success = await ai_service.delete_model(db, model_id)
    if not success:
        raise HTTPException(status_code=404, detail={
            "code": 40006, "message": "AI model not found",
        })
    return {"code": 0, "message": "Model deleted", "data": None}


@router.post("/models/{model_id}/activate")
async def activate_model(model_id: str, db: AsyncSession = Depends(get_db)):
    try:
        model = await ai_service.set_active_model(db, model_id)
        return {"code": 0, "message": "success", "data": _model_to_dict(model)}
    except Exception as e:
        raise HTTPException(status_code=404, detail={
            "code": 40006, "message": "AI model not found", "detail": _unwrap_error(e),
        })


@router.post("/models/{model_id}/test")
async def test_model(model_id: str, db: AsyncSession = Depends(get_db)):
    try:
        result = await ai_service.test_model(db, model_id)
        return {"code": 0, "message": "success", "data": result}
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "Model test failed", "detail": _unwrap_error(e),
        })


# ============ Chat ============

def _unwrap_error(e: Exception) -> str:
    """Extract the most useful diagnostic string from an exception.

    Custom ``AITestLabException`` subclasses carry a ``detail`` attribute
    with the concrete failure reason (e.g. "Invalid API key").  We prefer
    that over ``str(e)`` (which returns the generic ``message``).
    """
    return getattr(e, "detail", None) or str(e)


@router.post("/chat")
async def chat(data: AIChatRequest, db: AsyncSession = Depends(get_db)):
    session_id = data.session_id or generate_short_id("sess")
    try:
        result = await ai_service.chat(
            db, data.model_id, data.message, session_id,
            data.system_prompt, data.input_type,
            skill_protocols=data.skill_protocols,
            attachments=[a.model_dump() for a in (data.attachments or [])],
        )
        return {"code": 0, "message": "success", "data": result}
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "AI chat failed", "detail": _unwrap_error(e),
        })


def _finite_payload(value: Any) -> Any:
    """Recursively replace non-finite floats with ``None``.

    ``json.dumps`` emits bare ``NaN`` / ``Infinity`` for native floats even
    when ``default=`` is set (that hook is only called for objects it cannot
    serialise, not for floats). Those tokens are invalid JSON: the browser's
    ``JSON.parse`` throws and the frontend SSE handler silently drops the
    frame — e.g. a ``done`` event whose ``usage`` came from a provider that
    reports NaN. ``usage`` is a JSON exit point, so normalise it here as
    required by the project's finite-float rule, and keep ``allow_nan=False``
    below as a guard so a future payload shape can never leak invalid JSON.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _finite_payload(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_payload(v) for v in value]
    return value


def _sse(event: dict) -> str:
    """Serialise one streaming event as a Server-Sent Event frame.

    Multi-line payloads (a markdown delta can contain ``\\n``) are split into
    several ``data:`` lines — the SSE spec joins them back with newlines on the
    client, so the framing survives any content shape.
    """
    name = event.get("type", "message")
    payload = {k: v for k, v in event.items() if k != "type"}
    data = json.dumps(_finite_payload(payload), ensure_ascii=False,
                      default=str, allow_nan=False)
    lines = "\n".join(f"data: {ln}" for ln in data.split("\n"))
    return f"event: {name}\n{lines}\n\n"


@router.post("/chat/stream")
async def chat_stream(data: AIChatRequest, db: AsyncSession = Depends(get_db)):
    """Stream a chat reply token by token (SSE).

    Reasoning models can take minutes before the first token; streaming lets
    the UI show progress instead of a silent 180 s wait. Providers without a
    native stream fall back to a single-shot reply transparently.
    """

    async def event_stream():
        try:
            async for event in ai_service.chat_stream(
                db, data.model_id, data.message,
                session_id=data.session_id,
                system_prompt=data.system_prompt,
                input_type=data.input_type,
                skill_protocols=data.skill_protocols,
                attachments=[a.model_dump() for a in (data.attachments or [])],
            ):
                yield _sse(event)
        except Exception as e:
            # Errors raised inside the generator (e.g. unknown model) must also
            # reach the client as a terminal SSE event, not a broken socket.
            yield _sse({"type": "error", "message": _unwrap_error(e)})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ============ Conversation Sessions ============

@router.get("/sessions")
async def list_sessions(db: AsyncSession = Depends(get_db)):
    sessions = await ai_service.list_sessions(db)
    return {"code": 0, "message": "success", "data": sessions}


@router.get("/sessions/{session_id}/messages")
async def get_session_messages(session_id: str, db: AsyncSession = Depends(get_db)):
    messages = await ai_service.get_session_messages(db, session_id)
    return {"code": 0, "message": "success", "data": messages}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, db: AsyncSession = Depends(get_db)):
    deleted = await ai_service.delete_session(db, session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={
            "code": 40006, "message": "会话不存在",
        })
    return {"code": 0, "message": "Session deleted", "data": None}


# ============ Test Case Generation ============

@router.post("/generate-testcases")
async def generate_test_cases(data: TestCaseGenerateRequest, db: AsyncSession = Depends(get_db)):
    try:
        result = await ai_service.generate_test_cases(
            db, data.model_id, data.requirements, data.available_devices,
            skill_protocols=data.skill_protocols,
            dbc_message_id=data.dbc_message_id,
            device_scope_confirmed=data.device_scope_confirmed,
        )
        return {"code": 0, "message": "success", "data": result}
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "Generation failed", "detail": _unwrap_error(e),
        })


@router.post("/refine-testcases")
async def refine_test_cases(data: TestCaseRefineRequest, db: AsyncSession = Depends(get_db)):
    """Revise an already generated test-case set from a chat instruction."""
    try:
        result = await ai_service.refine_test_cases(
            db, data.model_id, data.test_cases, data.instruction,
            available_devices=data.available_devices,
            skill_protocols=data.skill_protocols,
            requirements=data.requirements or "",
        )
        return {"code": 0, "message": "success", "data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail={
            "code": 40008, "message": "无法修改测试用例", "detail": str(e),
        })
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "Refinement failed", "detail": _unwrap_error(e),
        })


# ============ Project Memory ============

@router.post("/memory/extract")
async def extract_memory(data: MemoryExtractRequest, db: AsyncSession = Depends(get_db)):
    """Condense the current conversation into Markdown memory notes."""
    try:
        result = await ai_service.extract_memory(
            db, data.model_id, data.messages,
            project_name=data.project_name or "",
            existing_memory=data.existing_memory or "",
        )
        return {"code": 0, "message": "success", "data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail={
            "code": 40008, "message": "提炼记忆失败", "detail": str(e),
        })
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "Memory extraction failed", "detail": _unwrap_error(e),
        })


# ============ Natural Language Query ============

@router.post("/query")
async def natural_language_query(data: NLQueryRequest, db: AsyncSession = Depends(get_db)):
    try:
        result = await ai_service.natural_language_query(db, data.model_id, data.query)
        return {"code": 0, "message": "success", "data": result}
    except Exception as e:
        raise HTTPException(status_code=400, detail={
            "code": 40007, "message": "Query failed", "detail": _unwrap_error(e),
        })


# ============ Speech Recognition ============

@router.post("/speech/transcribe")
async def transcribe_speech(file: UploadFile = File(...)):
    try:
        import whisper
        import tempfile
        import os

        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
            content = await file.read()
            tmp.write(content)
            tmp_path = tmp.name

        model = whisper.load_model("base")
        result = model.transcribe(tmp_path)
        os.unlink(tmp_path)

        return {
            "code": 0, "message": "success",
            "data": {
                "text": result["text"],
                "language": result.get("language"),
                "duration": result.get("duration"),
            },
        }
    except ImportError:
        return {
            "code": 0, "message": "success",
            "data": {
                "text": "[Speech recognition not available — install openai-whisper]",
                "language": "en",
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail={
            "code": 40007, "message": "Speech recognition failed", "detail": str(e),
        })
