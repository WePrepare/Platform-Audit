"""Public SDK surface. Hard rule: nothing here may raise into host code because of auditing.

Host exceptions raised *inside* a scope/span/llm call are the host's own and propagate unchanged.
"""
from __future__ import annotations

import functools
import hashlib
import hmac
import inspect
import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from . import context as cx
from .drain import Drainer
from .redact import redact
from .spool import Spool

SCHEMA_VERSION = "1"
_scope: ContextVar = ContextVar("mnemos_audit_scope", default=None)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _jsonable(x):
    if isinstance(x, (dict, list, str, int, float, bool)) or x is None:
        return x
    for m in ("model_dump", "to_dict", "dict"):
        if hasattr(x, m):
            try:
                return getattr(x, m)()
            except Exception:  # noqa: BLE001
                break
    return str(x)


def _g(o, k):
    return o.get(k) if isinstance(o, dict) else getattr(o, k, None)


def _safe(fn):
    @functools.wraps(fn)
    def w(self, *a, **k):
        try:
            fn(self, *a, **k)
        except Exception:  # noqa: BLE001
            self._a._dropped += 1
        return self
    return w


class DecisionScope:
    def __init__(self, a: Audit, name: str, **meta):
        self._a = a
        self.id = cx.new_id()
        self._t0 = time.perf_counter()
        self.rec = {
            "record": "decision", "decision_id": self.id, "module": a.module, "name": name,
            "decided_at": now(), "code_version": a.code_version, "config_hash": a.config_hash,
            "inputs": {"summary": {}, "refs": []}, "alternatives": [],
            "rationale": {"rules_fired": [], "factors": []}, "evidence": [], "cost": {},
            "outcome": "pending", **{k: v for k, v in meta.items() if v is not None},
        }

    # --- builder (each call is individually fail-safe) ---
    @_safe
    def version(self, *, rubric_version=None, model=None, prompt_hash=None):
        for k, v in (("rubric_version", rubric_version), ("model", model), ("prompt_hash", prompt_hash)):
            if v is not None:
                self.rec[k] = v

    @_safe
    def inputs(self, *, summary=None, refs=(), snapshot=None):
        i = self.rec["inputs"]
        i["summary"] = summary or {}
        i["refs"] = list(refs)
        if snapshot is not None:
            i["snapshot_uri"], i["snapshot_sha256"] = self._a._blob(snapshot)

    @_safe
    def alternatives(self, items):
        self.rec["alternatives"] = [
            a if isinstance(a, dict) else
            {"option": a[0], "score": a[1] if len(a) > 1 else None,
             "rejected_because": a[2] if len(a) > 2 else ""}
            for a in items
        ]

    @_safe
    def chosen(self, value, *, method="rule", confidence=None, rules_fired=None, factors=None,
               free_text=None):
        self.rec["chosen"] = {"value": value, "method": method, "confidence": confidence}
        self.rationale(rules_fired=rules_fired, factors=factors, free_text=free_text)

    @_safe
    def rationale(self, *, rules_fired=None, factors=None, free_text=None):
        r = self.rec["rationale"]
        if rules_fired is not None:
            r["rules_fired"] = list(rules_fired)
        if factors is not None:
            r["factors"] = list(factors)
        if free_text is not None:
            r["free_text"] = free_text

    @_safe
    def evidence(self, refs):
        self.rec["evidence"] = list(refs)  # opaque until ai_core.evidence is wired (A2)

    @_safe
    def output(self, kind, id):  # noqa: A002
        self.rec["output_ref"] = {"kind": kind, "id": str(id)}

    @_safe
    def cost(self, **kw):
        self.rec["cost"].update(kw)

    # --- lifecycle ---
    def __enter__(self):
        try:
            self.rec["trace_id"], self.rec["span_id"] = self._a._ids()
            self._cm = cx.bind(decision_id=self.id)
            self._cm.__enter__()
            self._st = _scope.set(self)
        except Exception:  # noqa: BLE001
            self._a._dropped += 1
        return self

    def __exit__(self, et, ev, tb):
        try:
            self.rec["cost"]["latency_ms"] = round((time.perf_counter() - self._t0) * 1000, 3)
            if et is not None:
                self.rec["rationale"]["error"] = et.__name__
            self._a._emit(self.rec)
        except Exception:  # noqa: BLE001
            self._a._dropped += 1
        finally:
            try:
                _scope.reset(self._st)
                self._cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
        return False


class _Shared:
    """decision_scope() with no name inside an @decision: reuse the outer scope, emit nothing."""

    def __init__(self, scope):
        self.scope = scope

    def __enter__(self):
        return self.scope

    def __exit__(self, *a):
        return False


class _Null:
    """Inert stand-in if building a scope ever fails: every call is a no-op."""

    def __getattr__(self, _):
        return lambda *a, **k: self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Audit:
    def __init__(self):
        self.module = "unconfigured"
        self.code_version = "unknown"
        self.config_hash = _sha("{}")[:16]
        self.env = "dev"
        self.build_manifest: dict = {}
        self._pseudo_key: bytes | None = None
        self._spool: Spool | None = None
        self._drainer: Drainer | None = None
        self._blob_dir: Path | None = None
        self._sink = None  # AuditSpy hook
        self._dropped = 0

    # ---------- setup ----------
    def configure(self, module, *, code_version="unknown", spool_dir=None, endpoint=None, token=None,
                  env=None, build_manifest=None, pseudo_key=None, transport=None, autodrain=True,
                  max_spool_bytes=50_000_000, fsync=True):
        try:
            self.module, self.code_version = module, code_version
            self.env = env or os.environ.get("AUDIT_ENV", "dev")
            self.build_manifest = build_manifest or {}
            self.config_hash = _sha(_canon(self.build_manifest))[:16]
            key = pseudo_key or os.environ.get("AUDIT_PSEUDO_KEY")
            self._pseudo_key = key.encode() if key else None
            d = Path(spool_dir or os.environ.get("AUDIT_SPOOL_DIR", ".audit_spool"))
            self._blob_dir = d / "blobs"
            self._spool = Spool(d, name=module, max_bytes=max_spool_bytes, fsync=fsync)
            self._drainer = Drainer(
                self._spool, endpoint or os.environ.get("AUDIT_URL", "http://127.0.0.1:8190"),
                token or os.environ.get("AUDIT_SERVICE_TOKEN"), sdk_stats=self.stats,
                transport=transport)
            if autodrain:
                self._drainer.start()
        except Exception:  # noqa: BLE001
            self._dropped += 1
        return self

    def flush(self) -> int:
        """Synchronous drain attempt (shutdown / tests). Never raises."""
        try:
            return self._drainer.drain_once() if self._drainer else 0
        except Exception:  # noqa: BLE001
            return 0

    def stats(self) -> dict:
        s, d = self._spool, self._drainer
        return {
            "module": self.module, "configured": s is not None,
            "dropped": self._dropped + (s.dropped if s else 0),
            "corrupt": s.corrupt if s else 0, "spool_bytes": s.size() if s else 0,
            "delivered": d.delivered if d else 0, "rejected": d.rejected if d else 0,
            "breaker": d.breaker.state if d else "none", "last_error": d.last_error if d else None,
        }

    # ---------- plumbing ----------
    def _ids(self):
        c = cx.current()
        return c.trace_id or f"untraced-{self.module}", c.span_id

    def _emit(self, rec: dict) -> None:
        try:
            rec.setdefault("schema_version", SCHEMA_VERSION)
            rec = redact(rec)
            if self._sink is not None:
                self._sink(rec)
            elif self._spool is None:
                self._dropped += 1  # unconfigured: loud via stats()/deps, never silent
            else:
                self._spool.append(rec)  # counts its own drops
        except Exception:  # noqa: BLE001
            self._dropped += 1

    def _blob(self, obj) -> tuple[str, str]:
        body = _canon(redact(obj))
        sha = _sha(body)
        if self._blob_dir is not None:  # unconfigured/spy: keep hash + uri, skip persisting
            p = self._blob_dir / sha
            if not p.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding="utf-8")
        return f"blob:sha256:{sha}", sha

    def _pseudo(self, subject) -> str | None:
        if subject is None or not self._pseudo_key:
            return None
        return hmac.new(self._pseudo_key, str(subject).encode(), "sha256").hexdigest()[:16]

    def _common(self, record: str, id_field: str) -> dict:
        t, s = self._ids()
        return {"record": record, id_field: cx.new_id(), "trace_id": t, "span_id": s,
                "module": self.module}

    # ---------- traces & spans ----------
    @contextmanager
    def trace(self, kind, *, session_ref=None, subject=None):
        tid = cx.new_id()
        try:
            self._emit({"record": "trace", "trace_id": tid, "kind": kind, "started_at": now(),
                        "status": "running", "root_module": self.module, "session_ref": session_ref,
                        "subject_pseudo_id": self._pseudo(subject), "env": self.env,
                        "build_manifest": self.build_manifest})
        except Exception:  # noqa: BLE001
            self._dropped += 1
        status = "ok"
        with cx.bind(trace_id=tid, span_id=cx.new_id()):
            try:
                yield tid
            except BaseException:
                status = "error"
                raise
            finally:
                self._emit({"record": "trace", "trace_id": tid, "ended_at": now(), "status": status})

    @contextmanager
    def continue_trace(self, headers):
        """Adopt trace/span from incoming X-Audit-* headers (host framework middleware)."""
        c = cx.from_headers(headers)
        with cx.bind(trace_id=c.trace_id, span_id=c.span_id):
            yield c.trace_id

    @contextmanager
    def span(self, name, *, type="module_call", **attrs):  # noqa: A002
        parent, sid, t0, level = cx.current().span_id, cx.new_id(), time.perf_counter(), "info"
        with cx.bind(span_id=sid):
            try:
                yield sid
            except BaseException:
                level = "error"
                raise
            finally:
                self.event(name, type=type, level=level, span_id=sid, parent_span_id=parent,
                           duration_ms=round((time.perf_counter() - t0) * 1000, 3), **attrs)

    def event(self, name, *, type="state_transition", level="info", span_id=None,  # noqa: A002
              parent_span_id=None, duration_ms=None, **attrs):
        try:
            r = self._common("event", "event_id")
            r.update(ts=now(), level=level, type=type, name=name, attrs=attrs,
                     parent_span_id=parent_span_id, duration_ms=duration_ms)
            if span_id:
                r["span_id"] = span_id
            self._emit(r)
        except Exception:  # noqa: BLE001
            self._dropped += 1

    # ---------- decisions ----------
    def decision_scope(self, name=None, **meta):
        try:
            outer = _scope.get()
            if name is None and outer is not None:
                return _Shared(outer)
            return DecisionScope(self, name or "unnamed", **meta)
        except Exception:  # noqa: BLE001
            self._dropped += 1
            return _Null()

    def decision(self, name, **meta):
        """Decorator: wraps the function in a decision scope (sync or async)."""
        def deco(fn):
            if inspect.iscoroutinefunction(fn):
                @functools.wraps(fn)
                async def aw(*a, **k):
                    with self.decision_scope(name, **meta):
                        return await fn(*a, **k)
                return aw

            @functools.wraps(fn)
            def w(*a, **k):
                with self.decision_scope(name, **meta):
                    return fn(*a, **k)
            return w
        return deco

    # ---------- LLM calls ----------
    def llm_call(self, *, call, provider, model, messages, purpose, params=None, validate=(),
                 dimension_order_seed=None):
        """Run `call()` (zero-arg closure over the real provider call) and record it.

        Records the decorrelation lever (dimension_order_seed), not temperature.
        """
        t0, resp, exc = time.perf_counter(), None, None
        try:
            resp = call()
        except BaseException as e:  # noqa: BLE001 - recorded then re-raised unchanged
            exc = e
        try:
            r = self._common("llm_call", "call_id")
            u = _g(resp, "usage")
            req = {"provider": provider, "model": model, "messages": messages, "params": params or {}}
            r.update(
                ts=now(), decision_id=cx.current().decision_id, provider=provider, model=model,
                purpose=purpose, params=params or {}, dimension_order_seed=dimension_order_seed,
                request_hash=_sha(_canon(redact(req))),
                request_snapshot_uri=self._blob(req)[0],
                latency_ms=round((time.perf_counter() - t0) * 1000, 3), retries=[],
                tokens_in=_g(u, "input_tokens") or _g(u, "prompt_tokens") if u else None,
                tokens_out=_g(u, "output_tokens") or _g(u, "completion_tokens") if u else None,
                finish_reason=_g(resp, "stop_reason") or _g(resp, "finish_reason") if resp else None,
                error=repr(exc) if exc else None,
            )
            if exc is None:
                r["response_snapshot_uri"] = self._blob(_jsonable(resp))[0]
                r["validation"] = {}
                for v in validate:
                    try:
                        ok = bool(v(resp))
                    except Exception:  # noqa: BLE001
                        ok = False
                    r["validation"][getattr(v, "__name__", repr(v))] = ok
            self._emit(r)
        except Exception:  # noqa: BLE001
            self._dropped += 1
        if exc is not None:
            raise exc
        return resp

    # ---------- inline invariants ----------
    def check(self, name, ok, *, severity="P2", detail=None) -> bool:
        try:
            ok = bool(ok)
        except Exception:  # noqa: BLE001
            ok = False
        try:
            r = self._common("check", "check_id")
            r.update(ts=now(), name=name, ok=ok, severity=severity, detail=detail or {})
            self._emit(r)
        except Exception:  # noqa: BLE001
            self._dropped += 1
        return ok


audit = Audit()
decision = audit.decision
