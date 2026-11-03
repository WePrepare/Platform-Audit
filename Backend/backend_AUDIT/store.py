"""Tables, idempotent ingest and the per-trace hash chain.

Immutable records (event/decision/llm_call/check) live in one append-only `ledger` table;
hash = sha256(prev_hash || canonical_json(record)), chained per trace.
ponytail: tail truncation (deleting the newest rows) is not detectable by the chain alone;
add a signed per-trace tail anchor if that threat matters.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import event as sa_event
from sqlmodel import Field, Session, SQLModel, create_engine, select

from .schemas import ID_FIELD, RECORD

GENESIS = "0" * 64


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def link(prev_hash: str, body: str) -> str:
    return hashlib.sha256((prev_hash + body).encode()).hexdigest()


class TraceRow(SQLModel, table=True):
    __tablename__ = "trace"
    trace_id: str = Field(primary_key=True)
    kind: str = "unknown"
    started_at: str | None = None
    ended_at: str | None = None
    status: str = "running"
    root_module: str | None = None
    subject_pseudo_id: str | None = Field(default=None, index=True)
    session_ref: str | None = None
    env: str = "dev"
    build_manifest: str = "{}"  # JSON text
    created_at: str = Field(default_factory=utcnow)


class LedgerRow(SQLModel, table=True):
    __tablename__ = "ledger"
    seq: int | None = Field(default=None, primary_key=True)
    trace_id: str = Field(index=True)
    record: str = Field(index=True)  # event|decision|llm_call|check
    record_id: str = Field(unique=True)  # idempotency key
    module: str = Field(index=True)
    name: str | None = None
    body: str  # canonical JSON, exactly what the hash covers
    prev_hash: str
    hash: str
    received_at: str = Field(default_factory=utcnow)


class IssueRow(SQLModel, table=True):
    __tablename__ = "issue"
    issue_id: str = Field(primary_key=True)
    severity: str
    rule_id: str = Field(index=True)
    trace_id: str | None = None
    decision_id: str | None = None
    module: str = Field(index=True)
    first_seen: str
    last_seen: str
    count: int = 1
    status: str = "open"
    assignee: str | None = None
    notes: str = ""
    fix_commit: str | None = None


class Store:
    def __init__(self, url: str | None = None):
        url = url or os.environ.get("DATABASE_URL", "sqlite:///audit.db")
        kw = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
        self.engine = create_engine(url, **kw)
        if url.startswith("sqlite"):
            @sa_event.listens_for(self.engine, "connect")
            def _wal(conn, _):
                conn.execute("PRAGMA journal_mode=WAL")
        SQLModel.metadata.create_all(self.engine)
        self.lock = threading.Lock()  # serialises chain appends within this process

    def ingest(self, raw_records: list) -> dict:
        accepted = duplicate = 0
        rejected: list[dict] = []
        with self.lock, Session(self.engine) as s:
            for i, raw in enumerate(raw_records):
                try:
                    rec = RECORD.validate_python(raw)
                except ValidationError as e:
                    err = e.errors()[0]
                    rejected.append({"index": i, "error": f"{'.'.join(map(str, err['loc']))}: {err['msg']}"})
                    continue
                if rec.record == "trace":
                    self._upsert_trace(s, rec)
                    accepted += 1
                    continue
                rid = getattr(rec, ID_FIELD[rec.record])
                if s.exec(select(LedgerRow.seq).where(LedgerRow.record_id == rid)).first() is not None:
                    duplicate += 1
                    continue
                if s.get(TraceRow, rec.trace_id) is None:
                    s.add(TraceRow(trace_id=rec.trace_id, root_module=rec.module))
                prev = s.exec(select(LedgerRow.hash).where(LedgerRow.trace_id == rec.trace_id)
                              .order_by(LedgerRow.seq.desc()).limit(1)).first() or GENESIS
                body = canonical(rec.model_dump(mode="json"))
                s.add(LedgerRow(trace_id=rec.trace_id, record=rec.record, record_id=rid,
                                module=rec.module, name=getattr(rec, "name", None), body=body,
                                prev_hash=prev, hash=link(prev, body)))
                accepted += 1
            s.commit()
        return {"accepted": accepted, "duplicate": duplicate, "rejected": rejected}

    @staticmethod
    def _upsert_trace(s: Session, rec) -> None:
        row = s.get(TraceRow, rec.trace_id) or TraceRow(trace_id=rec.trace_id)
        for k in rec.model_fields_set - {"record", "schema_version", "trace_id"}:
            v = getattr(rec, k)
            if k == "build_manifest":
                v = canonical(v)
            if k == "status" and row.status in ("ok", "error") and v == "running":
                continue  # redelivered start must not reopen a finished trace
            if k == "ended_at" and row.ended_at:
                continue
            setattr(row, k, v)
        s.add(row)

    def verify_chain(self, trace_id: str | None = None) -> list[dict]:
        """Returns breaks; empty list == intact."""
        q = select(LedgerRow).order_by(LedgerRow.trace_id, LedgerRow.seq)
        if trace_id:
            q = q.where(LedgerRow.trace_id == trace_id)
        breaks, expected, cur = [], GENESIS, None
        with Session(self.engine) as s:
            for r in s.exec(q):
                if r.trace_id != cur:
                    cur, expected = r.trace_id, GENESIS
                if r.prev_hash != expected:
                    breaks.append({"trace_id": r.trace_id, "seq": r.seq, "reason": "prev_hash_mismatch"})
                elif link(r.prev_hash, r.body) != r.hash:
                    breaks.append({"trace_id": r.trace_id, "seq": r.seq, "reason": "hash_mismatch"})
                expected = r.hash
        return breaks

    def list_traces(self, limit: int = 100) -> list[dict]:
        out = []
        with Session(self.engine) as s:
            for t in s.exec(select(TraceRow).order_by(TraceRow.created_at.desc()).limit(limit)):
                q = select(LedgerRow.record, LedgerRow.body).where(LedgerRow.trace_id == t.trace_id)
                recs = s.exec(q).all()
                out.append({
                    **t.model_dump(exclude={"build_manifest"}),
                    "decisions": sum(r == "decision" for r, _ in recs),
                    "failed_checks": sum(r == "check" and '"ok":false' in b for r, b in recs),
                    "records": len(recs),
                })
        return out

    def get_trace(self, trace_id: str) -> dict | None:
        with Session(self.engine) as s:
            t = s.get(TraceRow, trace_id)
            if t is None:
                return None
            q = select(LedgerRow).where(LedgerRow.trace_id == trace_id).order_by(LedgerRow.seq)
            rows = s.exec(q).all()
        return {**t.model_dump(exclude={"build_manifest"}), "build_manifest": json.loads(t.build_manifest),
                "chain_breaks": self.verify_chain(trace_id),
                "records": [{"seq": r.seq, "hash": r.hash, **json.loads(r.body)} for r in rows]}

    def count(self) -> int:
        with Session(self.engine) as s:
            return len(s.exec(select(LedgerRow.seq)).all())
