"""Versioned record contracts (source of truth; JSON Schemas are exported from these).

Additive evolution: unknown fields are kept (extra="allow"); a major bump changes the pattern.
Server-side chain fields (prev_hash, hash) are NOT part of the client record.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

SCHEMA_VERSION = "1"
Severity = Literal["P0", "P1", "P2", "P3"]


class _Rec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: str = Field(SCHEMA_VERSION, pattern=r"^1(\.\d+)*$")


class Trace(_Rec):
    record: Literal["trace"] = "trace"
    trace_id: str
    kind: str = "unknown"  # interview|gd|viva|resume|jd|github|counsel|...
    started_at: str | None = None
    ended_at: str | None = None
    status: str = "running"  # running|ok|error
    root_module: str | None = None
    subject_pseudo_id: str | None = None
    session_ref: str | None = None
    env: str = "dev"
    build_manifest: dict[str, Any] = {}


class Event(_Rec):
    record: Literal["event"] = "event"
    event_id: str
    trace_id: str
    span_id: str | None = None
    parent_span_id: str | None = None
    module: str
    ts: str
    level: Literal["debug", "info", "warn", "error"] = "info"
    type: Literal["module_call", "http", "db", "degradation", "error", "user_action",
                  "state_transition", "timer"] = "state_transition"
    name: str
    attrs: dict[str, Any] = {}
    duration_ms: float | None = None


class Inputs(BaseModel):
    model_config = ConfigDict(extra="allow")
    summary: dict[str, Any] = {}
    refs: list[Any] = []
    snapshot_uri: str | None = None
    snapshot_sha256: str | None = None


class Alternative(BaseModel):
    model_config = ConfigDict(extra="allow")
    option: Any
    score: Any = None
    rejected_because: str = ""


class Chosen(BaseModel):
    model_config = ConfigDict(extra="allow")
    value: Any = None
    confidence: float | None = None
    method: Literal["rule", "model", "ensemble", "human"] = "rule"


class Rationale(BaseModel):
    model_config = ConfigDict(extra="allow")
    rules_fired: list[str] = []
    factors: list[Any] = []
    free_text: str | None = None


class Cost(BaseModel):
    model_config = ConfigDict(extra="allow")
    tokens_in: int | None = None
    tokens_out: int | None = None
    usd: float | None = None
    latency_ms: float | None = None


class DecisionRecord(_Rec):
    record: Literal["decision"] = "decision"
    decision_id: str
    trace_id: str
    span_id: str | None = None
    module: str
    name: str  # e.g. "M05.select_next_question"
    decided_at: str
    code_version: str
    rubric_version: str | None = None
    model: str | None = None
    prompt_hash: str | None = None
    config_hash: str | None = None
    inputs: Inputs = Inputs()
    alternatives: list[Alternative] = []
    chosen: Chosen | None = None
    rationale: Rationale = Rationale()
    evidence: list[dict[str, Any]] = []  # ai_core EvidenceRef shape; verified from A2
    output_ref: dict[str, Any] | None = None
    cost: Cost = Cost()
    outcome: Literal["pending", "accepted", "overridden", "disputed", "retracted"] = "pending"


class LLMCall(_Rec):
    record: Literal["llm_call"] = "llm_call"
    call_id: str
    trace_id: str
    span_id: str | None = None
    decision_id: str | None = None
    module: str
    ts: str
    provider: str
    model: str
    purpose: str
    request_hash: str
    request_snapshot_uri: str | None = None
    response_snapshot_uri: str | None = None
    params: dict[str, Any] = {}
    dimension_order_seed: int | str | None = None  # decorrelation lever (not temperature)
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: float | None = None
    finish_reason: str | None = None
    retries: list[Any] = []
    validation: dict[str, bool] = {}  # e.g. schema_ok, span_verify_ok, repair_applied
    error: str | None = None


class Check(_Rec):
    record: Literal["check"] = "check"
    check_id: str
    trace_id: str
    span_id: str | None = None
    module: str
    ts: str
    name: str
    ok: bool
    severity: Severity = "P2"
    detail: dict[str, Any] = {}


class Issue(_Rec):
    issue_id: str
    severity: Severity
    rule_id: str  # prefixed by failure taxonomy: DATA|LOGIC|MODEL|EVIDENCE|INTEG|AVAIL|PRIV|FAIR|COST
    trace_id: str | None = None
    decision_id: str | None = None
    module: str
    first_seen: str
    last_seen: str
    count: int = 1
    status: Literal["open", "ack", "fixed", "wontfix"] = "open"
    assignee: str | None = None
    notes: str = ""
    fix_commit: str | None = None


Record = Annotated[Union[Trace, Event, DecisionRecord, LLMCall, Check], Field(discriminator="record")]
RECORD = TypeAdapter(Record)

# ledger id field per record kind (trace is a mutable summary, not chained)
ID_FIELD = {"event": "event_id", "decision": "decision_id", "llm_call": "call_id", "check": "check_id"}


class IngestRequest(BaseModel):
    records: list[dict[str, Any]] = Field(max_length=1000)
    sdk: dict[str, Any] | None = None  # SDK self-report: dropped/backlog/breaker


MODELS = {"trace": Trace, "event": Event, "decision": DecisionRecord, "llm_call": LLMCall,
          "check": Check, "issue": Issue, "ingest_request": IngestRequest}
