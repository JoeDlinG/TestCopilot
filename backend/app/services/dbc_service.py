"""DBC import / browse / signal-to-parser-spec service (Issue #24)."""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.types import LargeBinary

from app.models.models import DbcFile, DbcMessage, DbcSignal
from app.services.dbc_parser import (
    parse_dbc,
    signal_to_parser_spec,
    decode_signal,
)

_EXTENDED_FLAG = 0x80000000
_CAN_ID_MASK = 0x1FFFFFFF

# ``0x1A2`` / ``1A2h`` / ``418`` — the same id written three ways. A bare
# decimal string is ambiguous (100 could be 0x64 or 0x100), so both readings
# are offered as candidates and the caller reports ambiguity instead of
# silently picking one.
_HEX_PREFIX_RE = re.compile(r"^0[xX]([0-9a-fA-F]{1,8})$")
_HEX_SUFFIX_RE = re.compile(r"^([0-9a-fA-F]{1,8})[hH]$")
_DEC_RE = re.compile(r"^[0-9]{1,10}$")


def can_id_candidates(term: str) -> Set[int]:
    """Every CAN id a term could mean. Empty when the term is not an id."""
    t = (term or "").strip()
    if not t:
        return set()
    m = _HEX_PREFIX_RE.match(t) or _HEX_SUFFIX_RE.match(t)
    if m:
        try:
            return {int(m.group(1), 16)}
        except ValueError:
            return set()
    if _DEC_RE.match(t):
        out = {int(t, 10)}
        try:
            out.add(int(t, 16))
        except ValueError:
            pass
        return out
    return set()


def _sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _finite(value: Any, default: float) -> float:
    """Never let a stored NaN/Infinity reach a JSON response."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _finite_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _signal_to_dict(sig: DbcSignal) -> Dict[str, Any]:
    out = {
        "id": sig.id,
        "name": sig.name,
        "start": sig.start,
        "length": sig.length,
        "byte_order": sig.byte_order,
        "is_signed": sig.is_signed,
        "factor": _finite(sig.factor, 1.0),
        "offset": _finite(sig.offset, 0.0),
        "physical_unit": sig.physical_unit,
        "multiplexer": sig.multiplexer,
        "comment": sig.comment,
    }
    for field in ("receivers", "choices"):
        raw = getattr(sig, field)
        if raw:
            try:
                loaded = json.loads(raw)
                out[field] = loaded if isinstance(loaded, list) else []
            except (json.JSONDecodeError, TypeError):
                out[field] = []
        else:
            out[field] = []
    lo = _finite_or_none(sig.min_value)
    hi = _finite_or_none(sig.max_value)
    if lo is not None:
        out["min"] = lo
    if hi is not None:
        out["max"] = hi
    return out


def _message_to_dict(msg: DbcMessage, include_signals: bool = True) -> Dict[str, Any]:
    raw_id = msg.message_id or 0
    out = {
        "id": msg.id,
        "message_id": msg.message_id,
        # DBC encodes an extended frame by setting bit 31 of BO_ id; show the
        # real 29-bit arbitration id separately so the UI never displays
        # 0x80000100 when the frame is actually 0x100.
        "can_id": raw_id & _CAN_ID_MASK,
        "is_extended": bool(raw_id & _EXTENDED_FLAG),
        "name": msg.name,
        "dlc": msg.dlc,
        "sender": msg.sender,
        "comment": msg.comment,
    }
    if include_signals:
        out["signals"] = [_signal_to_dict(s) for s in msg.signals]
    return out


class DbcService:
    async def import_dbc(self, db: AsyncSession, content: str, filename: Optional[str] = None) -> Dict[str, Any]:
        """Parse + persist a DBC file, de-duplicated by content hash."""
        content = content or ""
        digest = _sha256(content)

        existing = (await db.execute(
            select(DbcFile).where(DbcFile.sha256 == digest)
        )).scalars().first()
        if existing is not None:
            return {"id": existing.id, "name": existing.name, "duplicate": True}

        parsed = parse_dbc(content)
        name = filename or "untitled.dbc"
        if name.endswith(".dbc"):
            name = name[:-4]

        dbf = DbcFile(
            name=name,
            filename=filename,
            sha256=digest,
            content=content,
            message_count=len(parsed["messages"]),
            signal_count=sum(len(m["signals"]) for m in parsed["messages"]),
        )
        # Capture the response before commit: a later refresh() failure used to
        # report 500 even though the rows were already committed (a retry then
        # misleadingly said "duplicate").
        result = {"id": None, "name": dbf.name, "duplicate": False}
        try:
            db.add(dbf)
            await db.flush()  # assign dbf.id
            result["id"] = dbf.id

            for m in parsed["messages"]:
                dbm = DbcMessage(
                    file_id=dbf.id,
                    message_id=m["id"],
                    name=m["name"],
                    dlc=m["length"],
                    sender=m.get("sender"),
                    comment=m.get("comment") or None,
                )
                db.add(dbm)
                await db.flush()

                for s in m["signals"]:
                    db.add(DbcSignal(
                        message_id_fk=dbm.id,
                        name=s["name"],
                        start=s["start"],
                        length=s["length"],
                        byte_order=s["byte_order"],
                        is_signed=s["is_signed"],
                        factor=_finite(s["factor"], 1.0),
                        offset=_finite(s["offset"], 0.0),
                        min_value=_finite_or_none(s["min"]),
                        max_value=_finite_or_none(s["max"]),
                        physical_unit=s.get("unit") or None,
                        receivers=json.dumps(s.get("receivers") or [], ensure_ascii=False),
                        multiplexer=s.get("multiplexer"),
                        comment=s.get("comment") or None,
                        choices=json.dumps(
                            [{"value": v, "text": t} for v, t in (s.get("choices") or [])],
                            ensure_ascii=False,
                        ),
                    ))
            await db.commit()
        except Exception:
            # Without an explicit rollback the session stays in a failed
            # transaction and every subsequent request on it errors out.
            await db.rollback()
            raise
        return result

    async def list_files(self, db: AsyncSession) -> List[Dict[str, Any]]:
        """List imported DBC files, including the on-disk size in bytes.

        ``size`` is computed in SQL (``length(CAST(content AS BLOB))``) so a
        5 MiB database is never pulled into memory just to render a list.
        """
        try:
            rows = (await db.execute(
                select(
                    DbcFile,
                    func.length(cast(DbcFile.content, LargeBinary)).label("size"),
                ).order_by(DbcFile.created_at.desc())
            )).all()
            out = []
            for row in rows:
                f = row[0]
                out.append({
                    "id": f.id,
                    "name": f.name,
                    "filename": f.filename,
                    "message_count": f.message_count,
                    "signal_count": f.signal_count,
                    "size": int(row[1] or 0),
                    "created_at": f.created_at.isoformat() if f.created_at else None,
                })
            return out
        except Exception:  # noqa: BLE001 - fall back to an in-Python size
            await db.rollback()
            rows = (await db.execute(
                select(DbcFile).order_by(DbcFile.created_at.desc())
            )).scalars().all()
            return [{
                "id": f.id,
                "name": f.name,
                "filename": f.filename,
                "message_count": f.message_count,
                "signal_count": f.signal_count,
                "size": len((f.content or "").encode("utf-8", errors="replace")),
                "created_at": f.created_at.isoformat() if f.created_at else None,
            } for f in rows]

    async def _load_scope(
        self, db: AsyncSession, file_id: Optional[str] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Load the searchable scope: file summaries + messages with signals.

        Every message carries ``file_id`` / ``file_name`` so a hit can always be
        traced back to the DBC it came from (issue #35, FR3 traceability).
        """
        stmt = select(DbcFile)
        if file_id:
            stmt = stmt.where(DbcFile.id == file_id)
        files = (await db.execute(stmt.order_by(DbcFile.created_at.desc()))).scalars().all()
        if not files:
            return [], []

        names = {f.id: f.name for f in files}
        filenames = {f.id: f.filename for f in files}
        scope = [{
            "id": f.id,
            "name": f.name,
            "filename": f.filename,
            "message_count": f.message_count,
            "signal_count": f.signal_count,
        } for f in files]

        rows = (await db.execute(
            select(DbcMessage)
            .where(DbcMessage.file_id.in_(list(names)))
            .options(selectinload(DbcMessage.signals))
            .order_by(DbcMessage.file_id, DbcMessage.message_id)
        )).scalars().all()

        messages: List[Dict[str, Any]] = []
        for m in rows:
            data = _message_to_dict(m, include_signals=True)
            data["file_id"] = m.file_id
            data["file_name"] = names.get(m.file_id)
            data["file_filename"] = filenames.get(m.file_id)
            messages.append(data)
        return scope, messages

    @staticmethod
    def _match_term(
        messages: Sequence[Dict[str, Any]], term: str
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
        """Match one term against messages (name / CAN id) and signal names.

        Exact matches win; a case-insensitive substring match is only used when
        nothing matched exactly, so ``MotorSpeed`` never loses to ``MotorSpeed2``
        by accident.
        """
        t = (term or "").strip()
        if not t:
            return [], [], "empty"
        tl = t.lower()

        msg_hits = [m for m in messages if (m.get("name") or "").lower() == tl]
        how = "message_name" if msg_hits else ""

        ids = can_id_candidates(t)
        if not msg_hits and ids:
            msg_hits = [
                m for m in messages
                if m.get("can_id") in ids or m.get("message_id") in ids
            ]
            how = "can_id" if msg_hits else how

        sig_hits: List[Dict[str, Any]] = []
        for m in messages:
            for s in (m.get("signals") or []):
                if (s.get("name") or "").lower() == tl:
                    sig_hits.append({
                        "file_id": m.get("file_id"),
                        "file_name": m.get("file_name"),
                        "message_id": m.get("id"),
                        "message_name": m.get("name"),
                        "can_id": m.get("can_id"),
                        "is_extended": m.get("is_extended"),
                        "dlc": m.get("dlc"),
                        "signal": s,
                    })
        if sig_hits:
            how = how or "signal_name"

        if not msg_hits and not sig_hits:
            msg_hits = [m for m in messages if tl in (m.get("name") or "").lower()]
            for m in messages:
                for s in (m.get("signals") or []):
                    if tl in (s.get("name") or "").lower():
                        sig_hits.append({
                            "file_id": m.get("file_id"),
                            "file_name": m.get("file_name"),
                            "message_id": m.get("id"),
                            "message_name": m.get("name"),
                            "can_id": m.get("can_id"),
                            "is_extended": m.get("is_extended"),
                            "dlc": m.get("dlc"),
                            "signal": s,
                        })
            how = "substring" if (msg_hits or sig_hits) else "not_found"
        return msg_hits, sig_hits, how

    async def resolve(
        self,
        db: AsyncSession,
        terms: Iterable[str],
        file_id: Optional[str] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Locate messages / signals across the imported DBC files.

        Used by the AI assistant (issue #35) so an answer is always backed by a
        real definition: every hit names its source file, and anything that
        could mean more than one thing is reported as ``ambiguous`` instead of
        being guessed.

        status:
          ``no_files``     no DBC imported at all
          ``empty_query``  no term supplied (returns the message list)
          ``ok``           every term resolved to exactly one message/signal
          ``partial``      some terms resolved, others unknown
          ``ambiguous``    at least one term matches more than one message
          ``not_found``    nothing matched
        """
        term_list = [t.strip() for t in (terms or []) if (t or "").strip()]
        scope, messages = await self._load_scope(db, file_id)
        if not scope:
            return {
                "terms": term_list, "status": "no_files", "files": [],
                "messages": [], "signals": [], "matches": [], "truncated": False,
            }
        if not term_list:
            capped = messages[: max(1, limit)]
            return {
                "terms": [], "status": "empty_query", "files": scope,
                "messages": capped, "signals": [], "matches": [],
                "truncated": len(messages) > len(capped),
            }

        matches: List[Dict[str, Any]] = []
        out_messages: Dict[str, Dict[str, Any]] = {}
        out_signals: Dict[str, Dict[str, Any]] = {}
        seen_msg_ids: Set[str] = set()
        seen_sig_ids: Set[str] = set()

        for term in term_list:
            msg_hits, sig_hits, how = self._match_term(messages, term)
            parents = {h["message_id"] for h in sig_hits}
            distinct = {m["id"] for m in msg_hits} | parents
            if not distinct:
                status = "not_found"
            elif len(distinct) > 1:
                status = "ambiguous"
            else:
                status = "ok"
            matches.append({
                "term": term,
                "status": status,
                "how": how,
                "message_ids": [m["id"] for m in msg_hits],
                "signal_ids": [h["signal"]["id"] for h in sig_hits],
            })
            for m in msg_hits:
                if m["id"] not in seen_msg_ids:
                    seen_msg_ids.add(m["id"])
                    out_messages[m["id"]] = m
            for h in sig_hits:
                sid = h["signal"]["id"]
                if sid not in seen_sig_ids:
                    seen_sig_ids.add(sid)
                    out_signals[sid] = h
                # A signal hit is useless without its frame definition.
                for m in messages:
                    if m["id"] == h["message_id"] and m["id"] not in seen_msg_ids:
                        seen_msg_ids.add(m["id"])
                        out_messages[m["id"]] = m

        statuses = {m["status"] for m in matches}
        if statuses == {"not_found"}:
            overall = "not_found"
        elif "ambiguous" in statuses:
            overall = "ambiguous"
        elif "not_found" in statuses:
            overall = "partial"
        else:
            overall = "ok"

        msg_list = list(out_messages.values())
        sig_list = list(out_signals.values())
        truncated = len(msg_list) > limit or len(sig_list) > limit
        return {
            "terms": term_list,
            "status": overall,
            "files": scope,
            "messages": msg_list[: max(1, limit)],
            "signals": sig_list[: max(1, limit)],
            "matches": matches,
            "truncated": truncated,
        }

    async def get_file(self, db: AsyncSession, file_id: str) -> Optional[Dict[str, Any]]:
        f = (await db.execute(
            select(DbcFile).where(DbcFile.id == file_id)
        )).scalars().first()
        if f is None:
            return None
        msgs = (await db.execute(
            select(DbcMessage).where(DbcMessage.file_id == file_id)
            .order_by(DbcMessage.message_id, DbcMessage.id)
            .options(selectinload(DbcMessage.signals))
        )).scalars().all()
        return {
            "id": f.id,
            "name": f.name,
            "filename": f.filename,
            "message_count": f.message_count,
            "signal_count": f.signal_count,
            "created_at": f.created_at.isoformat() if f.created_at else None,
            "messages": [_message_to_dict(m, include_signals=True) for m in msgs],
        }

    async def delete_file(self, db: AsyncSession, file_id: str) -> bool:
        """Delete a DBC file, cascading to its messages and signals.

        The relationships are loaded up front so the ORM ``delete-orphan``
        cascade never has to lazy-load in the async session.
        """
        f = (await db.execute(
            select(DbcFile).where(DbcFile.id == file_id)
            .options(selectinload(DbcFile.messages).selectinload(DbcMessage.signals))
        )).scalars().first()
        if f is None:
            return False
        await db.delete(f)
        await db.commit()
        return True

    async def get_message(self, db: AsyncSession, message_id: str) -> Optional[Dict[str, Any]]:
        m = (await db.execute(
            select(DbcMessage).where(DbcMessage.id == message_id)
            .options(selectinload(DbcMessage.signals))
        )).scalars().first()
        return _message_to_dict(m, include_signals=True) if m else None

    async def get_message_with_source(
        self, db: AsyncSession, message_id: str
    ) -> Optional[Dict[str, Any]]:
        """One message plus the DBC file it came from (issue #35 traceability).

        Used when the user has already picked a candidate, so the AI context can
        be built from an exact row instead of re-resolving a name that may be
        ambiguous.
        """
        m = (await db.execute(
            select(DbcMessage).where(DbcMessage.id == message_id)
            .options(selectinload(DbcMessage.signals))
        )).scalars().first()
        if m is None:
            return None
        f = (await db.execute(
            select(DbcFile).where(DbcFile.id == m.file_id)
        )).scalars().first()
        data = _message_to_dict(m, include_signals=True)
        data["file_id"] = m.file_id
        data["file_name"] = f.name if f else None
        data["file_filename"] = f.filename if f else None
        return data

    async def get_signal(self, db: AsyncSession, signal_id: str) -> Optional[Dict[str, Any]]:
        s = (await db.execute(
            select(DbcSignal).where(DbcSignal.id == signal_id)
        )).scalars().first()
        return _signal_to_dict(s) if s else None

    async def signal_parser_spec(self, db: AsyncSession, signal_id: str) -> Optional[Dict[str, Any]]:
        """Build a platform ParserSpec from a stored DBC signal."""
        s = (await db.execute(
            select(DbcSignal).where(DbcSignal.id == signal_id)
        )).scalars().first()
        if s is None:
            return None
        msg = (await db.execute(
            select(DbcMessage).where(DbcMessage.id == s.message_id_fk)
        )).scalars().first()
        return signal_to_parser_spec(_signal_to_dict(s), message_id=msg.message_id if msg else None)

    async def search(self, db: AsyncSession, file_id: str, query: str) -> List[Dict[str, Any]]:
        """Search messages/signals by name (case-insensitive substring)."""
        q = (query or "").strip().lower()
        data = await self.get_file(db, file_id)
        if data is None:
            return []
        results: List[Dict[str, Any]] = []
        if not q:
            for m in data["messages"]:
                results.append({"type": "message", "message_id": m["message_id"], "name": m["name"]})
            return results
        for m in data["messages"]:
            if q in m["name"].lower():
                results.append({"type": "message", "message_id": m["message_id"], "name": m["name"]})
            for s in m["signals"]:
                if q in s["name"].lower():
                    results.append({
                        "type": "signal",
                        "message_id": m["message_id"],
                        "message_name": m["name"],
                        "name": s["name"],
                        "signal_id": s["id"],
                    })
        return results

    @staticmethod
    def preview_decode(signal: Dict[str, Any], payload: bytes) -> Optional[float]:
        """Decode a raw payload with a stored signal (reuses dbc_parser)."""
        return decode_signal(
            payload,
            signal.get("start", 0),
            signal.get("length", 8),
            signal.get("byte_order", "little_endian"),
            signal.get("is_signed", False),
            signal.get("factor", 1.0),
            signal.get("offset", 0.0),
        )


dbc_service = DbcService()
