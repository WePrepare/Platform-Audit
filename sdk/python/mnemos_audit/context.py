"""Trace/span/decision propagation (contextvars in-process, X-Audit-* headers across HTTP)."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

TRACE_HEADER = "X-Audit-Trace"
SPAN_HEADER = "X-Audit-Span"


@dataclass(frozen=True)
class Ctx:
    trace_id: str | None = None
    span_id: str | None = None
    decision_id: str | None = None


_ctx: ContextVar[Ctx] = ContextVar("mnemos_audit_ctx", default=Ctx())  # noqa: B039 - frozen dataclass, immutable


def new_id() -> str:
    return str(uuid.uuid4())


def current() -> Ctx:
    return _ctx.get()


@contextmanager
def bind(**changes):
    tok = _ctx.set(replace(_ctx.get(), **changes))
    try:
        yield _ctx.get()
    finally:
        _ctx.reset(tok)


def headers() -> dict[str, str]:
    """Outgoing headers; merge next to ai_core.guard.identity_headers()."""
    c = current()
    out = {}
    if c.trace_id:
        out[TRACE_HEADER] = c.trace_id
    if c.span_id:
        out[SPAN_HEADER] = c.span_id
    return out


def from_headers(h) -> Ctx:
    low = {str(k).lower(): v for k, v in dict(h).items()}
    return Ctx(trace_id=low.get(TRACE_HEADER.lower()), span_id=low.get(SPAN_HEADER.lower()))
