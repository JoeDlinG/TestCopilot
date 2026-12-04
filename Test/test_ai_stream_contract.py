#!/usr/bin/env python3
"""Runtime regression guards for AI streaming + conversation sessions.

These are *real execution* guards, not source-string scans. They drive the
actual call chain introduced with the streaming/session work:

  A. SSE serialisation (_sse): strict JSON, non-finite floats, multi-line
     content, CJK — the browser-side JSON.parse must never throw.
  B. Base AIProvider.stream_chat: must be an async generator so the
     documented NotImplementedError fallback works (Anthropic & friends).
  C. AIService.chat_stream: drive the REAL generator against an in-memory
     SQLite DB with a provider that has no native stream; assert the fallback
     yields meta -> delta -> done and persists both turns.
  D. Conversation sessions (list / messages / delete) against a real DB.
  E. DBC file deletion cascades to messages and signals (real DB).

Run: ``python Test/test_ai_stream_contract.py``
"""
import asyncio
import inspect
import json
import os
import sys
import tempfile
from typing import Any, Dict, List
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, BACKEND)

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  PASS  {label}")
    else:
        FAILED += 1
        print(f"  FAIL  {label} :: {detail}")


def strict_json(raw: str) -> Any:
    """Equivalent of the browser's JSON.parse: reject NaN/Infinity tokens."""
    def reject(tok: str):
        raise ValueError(f"invalid JSON token: {tok}")
    return json.loads(raw, parse_constant=reject)


def sse_payload(frame: str) -> Dict[str, Any]:
    """Faithful replica of frontend handleSseFrame's data-line handling."""
    lines = [l[5:].strip() for l in frame.split("\n") if l.startswith("data:")]
    return strict_json("\n".join(lines))


# --------------------------------------------------------------------------- #
def sse_checks() -> None:
    """A. _sse must emit strict JSON for every payload shape."""
    from app.api.ai import _sse

    print("\n[A] SSE serialisation")
    cases = [
        ("plain delta", {"type": "delta", "content": "hello"}, {"content": "hello"}),
        ("CJK + newline content", {"type": "delta", "content": "第一行\n第二行"},
         {"content": "第一行\n第二行"}),
        ("done with normal usage", {"type": "done", "session_id": "sess_1",
                                    "usage": {"total": 12}},
         {"session_id": "sess_1", "usage": {"total": 12}}),
    ]
    for label, ev, expected in cases:
        frame = _sse(ev)
        try:
            got = sse_payload(frame)
            check(f"{label}: strict JSON + roundtrip", got == expected, repr(got))
        except Exception as e:
            check(f"{label}: strict JSON + roundtrip", False, f"{type(e).__name__}: {e}")

    # Non-finite floats: must NOT leak bare NaN / Infinity (browser JSON.parse
    # would throw and the frontend silently drops the whole frame).
    nonfinite = [
        ("NaN in usage", {"type": "done", "session_id": "s1",
                          "usage": {"completion": float("nan")}}),
        ("Infinity in usage", {"type": "done", "session_id": "s1",
                               "usage": {"total": float("inf")}}),
        ("nested -Infinity", {"type": "done", "session_id": "s1",
                              "usage": {"a": {"b": [1, float("-inf")]}}}),
        ("NaN content", {"type": "delta", "content": float("nan")}),
    ]
    for label, ev in nonfinite:
        frame = _sse(ev)
        try:
            got = sse_payload(frame)
            ok = "NaN" not in frame and "Infinity" not in frame
            check(f"{label}: frame stays strict JSON", ok,
                  f"parsed={got!r} frame={frame[:120]!r}")
        except Exception as e:
            check(f"{label}: frame stays strict JSON", False,
                  f"{type(e).__name__}: {e} frame={frame[:120]!r}")

    # Framing: event name + terminating blank line.
    f = _sse({"type": "meta", "session_id": "sess_abc"})
    check("meta frame has event name", f.startswith("event: meta\n"), repr(f[:40]))
    check("frame terminates with blank line", f.endswith("\n\n"), repr(f[-10:]))
    check("type excluded from payload", "type" not in sse_payload(f), repr(f))


# --------------------------------------------------------------------------- #
def provider_checks() -> None:
    """B. Base stream_chat must be an async generator (fallback signal)."""
    from app.ai import AIProvider, OpenAIProvider, AnthropicProvider

    print("\n[B] provider streaming contract")
    check("AIProvider.stream_chat is async generator function",
          inspect.isasyncgenfunction(AIProvider.stream_chat),
          f"isasyncgen={inspect.isasyncgenfunction(AIProvider.stream_chat)}")
    check("OpenAIProvider.stream_chat is async generator function",
          inspect.isasyncgenfunction(OpenAIProvider.stream_chat))
    check("AnthropicProvider inherits base stream_chat",
          AnthropicProvider.stream_chat is AIProvider.stream_chat)

    class NoStreamProvider(AIProvider):
        """Mimics Anthropic: no native stream, only chat()."""
        async def chat(self, messages, stream=False):
            return {"content": "fallback-answer", "usage": {"total": 7}}

    async def probe():
        p = NoStreamProvider("dummy")
        try:
            async for _piece in p.stream_chat([{"role": "user", "content": "hi"}]):
                pass
            return "no-exception"
        except NotImplementedError:
            return "NotImplementedError"
        except Exception as e:
            return f"{type(e).__name__}: {e}"

    got = asyncio.run(probe())
    check("async for raises NotImplementedError (fallback trigger)",
          got == "NotImplementedError", got)


# --------------------------------------------------------------------------- #
async def _chat_stream_fallback() -> None:
    """C. Drive the REAL chat_stream with a non-streaming provider."""
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import select, func
    from app.core.database import Base
    from app.models.models import ChatHistory, AIModelConfig
    from app.services import ai_service as svc

    class NoStreamProvider:
        """No stream_chat at all -> chat_stream must fall back to chat()."""
        async def chat(self, messages, stream=False):
            return {"content": "流式回退成功", "usage": {"total": 3}}

        async def stream_chat(self, messages):
            # exactly like the fixed base provider
            raise NotImplementedError("no native stream")
            yield {}  # pragma: no cover

    class FakeModel:
        provider = "anthropic"
        model_name = "claude-test"
        parameters = None
        api_key_encrypted = None
        base_url = None

    with tempfile.TemporaryDirectory() as td:
        engine = create_async_engine(f"sqlite+aiosqlite:///{td}/chat.db")
        Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        svc_inst = svc.AIService()

        async def fake_get_model(db, model_id):
            return FakeModel()

        async with Session() as db:
            with patch.object(svc_inst, "get_model", fake_get_model), \
                 patch.object(svc, "_provider_with_min_tokens",
                              lambda model, min_tokens: NoStreamProvider()), \
                 patch.object(svc, "_build_skill_context",
                              lambda skill_protocols, auto_detect_text=None: ""):
                events = []
                async for ev in svc_inst.chat_stream(db, "model_x", "你好"):
                    events.append(ev)

        types = [e["type"] for e in events]
        check("chat_stream yields meta -> delta -> done (no error)",
              types == ["meta", "delta", "done"] and "error" not in types,
              repr(types))
        deltas = [e for e in events if e["type"] == "delta"]
        check("fallback chat() text delivered as delta",
              len(deltas) == 1 and deltas[0]["content"] == "流式回退成功",
              repr(deltas))
        metas = [e for e in events if e["type"] == "meta"]
        dones = [e for e in events if e["type"] == "done"]
        check("meta and done share session_id",
              bool(metas) and bool(dones)
              and metas[0]["session_id"] == dones[0]["session_id"]
              and bool(metas[0]["session_id"]),
              f"meta={metas} done={dones}")
        check("done carries fallback usage",
              bool(dones) and dones[0].get("usage") == {"total": 3},
              repr(dones))

        async with Session() as db:
            cnt = (await db.execute(
                select(func.count()).select_from(ChatHistory)
            )).scalar()
            rows = (await db.execute(select(ChatHistory))).scalars().all()
            roles = sorted(r.role for r in rows)
            contents = [r.content for r in rows]
        check("both user and assistant turns persisted",
              cnt == 2 and roles == ["assistant", "user"],
              f"cnt={cnt} roles={roles}")
        check("persisted assistant content matches streamed delta",
              "流式回退成功" in contents and "你好" in contents,
              repr(contents))
        await engine.dispose()


def chat_stream_checks() -> None:
    print("\n[C] chat_stream real fallback chain")
    try:
        asyncio.run(_chat_stream_fallback())
    except Exception as e:
        import traceback
        check("chat_stream fallback chain executes", False,
              f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


# --------------------------------------------------------------------------- #
async def _session_and_dbc_checks() -> None:
    """D/E. New session + DBC delete endpoints against a real DB."""
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import select, func
    from app.core.database import Base
    from app.models.models import ChatHistory, DbcFile, DbcMessage, DbcSignal
    from app.services import ai_service as svc
    from app.services.dbc_service import dbc_service

    with tempfile.TemporaryDirectory() as td:
        engine = create_async_engine(f"sqlite+aiosqlite:///{td}/svc.db")
        Session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        svc_inst = svc.AIService()

        async with Session() as db:
            for sid, role, content in [
                ("sess_A", "user", "第一个问题"),
                ("sess_A", "assistant", "第一个回答"),
                ("sess_B", "user", "第二个问题"),
                ("sess_B", "assistant", "第二个回答"),
            ]:
                db.add(ChatHistory(session_id=sid, role=role, content=content))
            await db.commit()

            sessions = await svc_inst.list_sessions(db)
            check("list_sessions returns distinct sessions",
                  len(sessions) == 2 and {s["session_id"] for s in sessions}
                  == {"sess_A", "sess_B"}, repr(sessions))
            check("list_sessions preview = first user message",
                  all(s["preview"] in ("第一个问题", "第二个问题") for s in sessions),
                  repr([s["preview"] for s in sessions]))
            check("list_sessions message_count = 2 each",
                  all(s["message_count"] == 2 for s in sessions),
                  repr([s["message_count"] for s in sessions]))

            msgs = await svc_inst.get_session_messages(db, "sess_A")
            check("get_session_messages returns ordered turns",
                  len(msgs) == 2 and msgs[0]["role"] == "user"
                  and msgs[1]["role"] == "assistant", repr(msgs))

            deleted = await svc_inst.delete_session(db, "sess_A")
            check("delete_session returns True for existing", deleted is True)
            remaining = (await db.execute(
                select(func.count()).select_from(ChatHistory)
            )).scalar()
            check("delete_session removes only its own turns", remaining == 2,
                  f"remaining={remaining}")
            check("delete_session returns False for missing",
                  await svc_inst.delete_session(db, "sess_A") is False)

        # --- DBC delete cascade ---
        dbc_text = (
            'VERSION ""\n\nNS_ :\n\nBS_:\n\nBU_: ECU\n\n'
            'BO_ 100 MsgOne: 8 ECU\n'
            ' SG_ SigA : 0|8@1+ (1,0) [0|255] "km/h" ECU\n'
            ' SG_ SigB : 8|8@1+ (1,0) [0|255] "" ECU\n\n'
            'BO_ 200 MsgTwo: 8 ECU\n'
            ' SG_ SigC : 0|16@1- (0.1,0) [-100|100] "V" ECU\n'
        )
        async with Session() as db:
            r = await dbc_service.import_dbc(db, dbc_text, "synthetic.dbc")
            fid = r["id"]
            before_msgs = (await db.execute(
                select(func.count()).select_from(DbcMessage)
            )).scalar()
            before_sigs = (await db.execute(
                select(func.count()).select_from(DbcSignal)
            )).scalar()
            check("DBC imported with messages+signals",
                  before_msgs == 2 and before_sigs == 3,
                  f"msgs={before_msgs} sigs={before_sigs}")

            ok = await dbc_service.delete_file(db, fid)
            check("delete_file returns True", ok is True)

            n_files = (await db.execute(
                select(func.count()).select_from(DbcFile)
            )).scalar()
            n_msgs = (await db.execute(
                select(func.count()).select_from(DbcMessage)
            )).scalar()
            n_sigs = (await db.execute(
                select(func.count()).select_from(DbcSignal)
            )).scalar()
            check("delete_file cascades to messages and signals",
                  n_files == 0 and n_msgs == 0 and n_sigs == 0,
                  f"files={n_files} msgs={n_msgs} sigs={n_sigs}")
            check("delete_file returns False for missing",
                  await dbc_service.delete_file(db, fid) is False)

        await engine.dispose()


def session_and_dbc_checks() -> None:
    print("\n[D/E] sessions + DBC delete cascade (real DB)")
    try:
        asyncio.run(_session_and_dbc_checks())
    except Exception as e:
        import traceback
        check("session/DBC chain executes", False,
              f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


def main() -> int:
    print("=" * 64)
    print("AI streaming / SSE / sessions runtime contract guards")
    print("=" * 64)
    sse_checks()
    provider_checks()
    chat_stream_checks()
    session_and_dbc_checks()
    print("\n" + "=" * 64)
    print(f"RESULT: {PASSED} passed, {FAILED} failed")
    if FAILED:
        # Also emit the marker run_all.sh greps for, so a wrapper that ignores
        # the exit code still cannot report a false PASS.
        print(f"FAILED: {FAILED} check(s)")
    print("=" * 64)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
