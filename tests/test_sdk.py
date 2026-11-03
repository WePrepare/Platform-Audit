import asyncio
import json
import os
import random

import pytest
from mnemos_audit import context as cx
from mnemos_audit.audit import Audit
from mnemos_audit.redact import redact
from mnemos_audit.spool import Spool
from mnemos_audit.testing import AuditSpy


def test_unconfigured_sdk_never_raises_and_is_loud():
    a = Audit()
    with a.trace("interview"), a.span("s"):
        with a.decision_scope("X.y") as d:
            d.inputs(summary={"a": 1}).chosen(1)
        assert a.check("c", False) is False
        assert a.llm_call(call=lambda: 7, provider="p", model="m", messages=[], purpose="t") == 7
    assert a.stats()["dropped"] > 0 and a.stats()["configured"] is False


def test_garbage_inputs_never_raise(make_audit):
    a = make_audit()
    circular = {}
    circular["me"] = circular
    with a.trace("t", subject=object()):
        with a.decision_scope("X.y") as d:
            d.inputs(summary=circular, refs=5, snapshot=circular)
            d.alternatives(5)
            d.chosen(object(), method="rule")
            d.evidence(None)
            d.cost(latency_ms=object())
        a.event("e", weird=circular)
        a.check(object(), object())
        a.llm_call(call=lambda: circular, provider="p", model="m", messages=circular, purpose="t",
                   validate=[lambda r: 1 / 0])


def test_disk_full_never_raises_and_counts_drops(make_audit, monkeypatch):
    a = make_audit()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left")))
    a._spool.fsync = True
    for _ in range(5):
        a.check("c", True)
    assert a.stats()["dropped"] == 5


def test_spool_size_cap_drops_and_counts(make_audit):
    a = make_audit(max_spool_bytes=600)
    for i in range(20):
        a.check(f"c{i}", True)
    assert a.stats()["dropped"] > 0 and a._spool.size() <= 600


def test_host_exception_propagates_and_decision_still_recorded():
    a = Audit()
    with AuditSpy(a) as spy:
        with pytest.raises(ZeroDivisionError):
            with a.decision_scope("X.boom"):
                raise ZeroDivisionError
    assert spy.assert_decision("X.boom")["rationale"]["error"] == "ZeroDivisionError"


def test_decorator_nested_scope_emits_one_decision_sync_and_async():
    a = Audit()

    @a.decision("M05.pick")
    def pick(x):
        with a.decision_scope() as d:
            d.inputs(summary={"x": x}).chosen("q1", rules_fired=["max_info"]).evidence([{"r": 1}])
        return x * 2

    @a.decision("M05.apick")
    async def apick(x):
        with a.decision_scope() as d:
            d.chosen(x)
        return x

    with AuditSpy(a) as spy:
        assert pick(2) == 4
        assert asyncio.run(apick(3)) == 3
    assert [d["name"] for d in spy.decisions] == ["M05.pick", "M05.apick"]
    d = spy.assert_decision("M05.pick", evidence=True)
    assert d["chosen"]["value"] == "q1" and d["rationale"]["rules_fired"] == ["max_info"]


def test_llm_call_records_validation_and_reraises_host_error():
    a = Audit()
    resp = {"usage": {"input_tokens": 5, "output_tokens": 6}}

    def schema_ok(r):
        return True

    def spans_verify(r):
        return False

    with AuditSpy(a) as spy:
        assert a.llm_call(call=lambda: resp, provider="p", model="m", messages=[], purpose="t",
                          validate=[schema_ok, spans_verify, lambda r: 1 / 0]) is resp
        with pytest.raises(RuntimeError, match="provider down"):
            a.llm_call(call=lambda: (_ for _ in ()).throw(RuntimeError("provider down")),
                       provider="p", model="m", messages=[], purpose="t")
    ok, bad = spy.of("llm_call")
    assert ok["validation"] == {"schema_ok": True, "spans_verify": False, "<lambda>": False}
    assert (ok["tokens_in"], ok["tokens_out"]) == (5, 6) and ok["request_hash"]
    assert "provider down" in bad["error"] and not bad.get("validation")


def test_trace_context_and_header_propagation(make_audit):
    a = make_audit()
    with AuditSpy(a) as spy:
        with a.trace("interview") as tid:
            h = cx.headers()
            assert h["X-Audit-Trace"] == tid
            with a.span("local") as sid:
                assert cx.headers()["X-Audit-Span"] == sid
        assert cx.headers() == {}
        with a.continue_trace({"x-audit-trace": "T-up", "x-audit-span": "S-up"}):
            a.check("downstream", True)
    chk = spy.checks[0]
    assert (chk["trace_id"], chk["span_id"]) == ("T-up", "S-up")
    assert {r["trace_id"] for r in spy.records if r["record"] == "event"} == {tid}


def test_subject_is_pseudonymous(make_audit):
    a = make_audit()
    with AuditSpy(a) as spy:
        with a.trace("interview", subject="priya@college.edu"):
            pass
    t = spy.records[0]
    assert t["subject_pseudo_id"] and "priya" not in json.dumps(spy.records)
    assert t["subject_pseudo_id"] == a._pseudo("priya@college.edu")


# ---- redaction ----
CASES = {
    "mail priya.k@college.edu now": "[REDACTED:email]",
    "call +91 98765 43210 or 9876543210": "[REDACTED:phone]",
    "key sk-abcdefghijklmnopqrstuvwx": "[REDACTED:key]",
    "Authorization: Bearer abcdefghijklmnop1234": "[REDACTED:key]",
    "api_key=hunter2hunter2": "[REDACTED:key]",
}


@pytest.mark.parametrize("text,marker", CASES.items())
def test_redaction_masks_pii(text, marker):
    assert marker in redact(text)


def test_redaction_leaves_ids_dates_hashes_alone():
    safe = ["2026-11-03T10:00:00+00:00", "1730628000", "123e4567-e89b-12d3-a456-426614174000",
            "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "theta=0.41 se=0.3"]
    assert redact(safe) == safe


def test_redaction_is_idempotent_and_key_based():
    rng = random.Random(7)
    bits = list(CASES) + ["plain", "q17", "9876543210", "x@y.io"]
    for _ in range(200):
        o = {"email": "a@b.co", "n": [rng.choice(bits) for _ in range(3)],
             "nested": {"token": "abc", "text": " ".join(rng.sample(bits, 3))}}
        once = redact(o)
        assert redact(once) == once
    assert once["email"] == "[REDACTED:email]" and once["nested"]["token"] == "[REDACTED:token]"


def test_pii_never_reaches_spool_or_blob(make_audit):
    a = make_audit()
    with a.decision_scope("X.y") as d:
        d.inputs(summary={"note": "reach me at priya@college.edu or 9876543210"},
                 snapshot={"resume": "priya@college.edu"})
    blobs = "".join(p.read_text() for p in a._blob_dir.iterdir())
    raw = a._spool.path.read_text() + blobs
    assert "priya@college.edu" not in raw and "9876543210" not in raw


# ---- spool ----
def test_spool_survives_truncated_tail(tmp_path):
    sp = Spool(tmp_path, fsync=False)
    for i in range(3):
        sp.append({"i": i})
    size = sp.path.stat().st_size
    with open(sp.path, "rb+") as f:  # crash mid-write of the last record
        f.truncate(size - 4)
    sp2 = Spool(tmp_path, fsync=False)  # restart
    sp2.append({"i": 99})
    recs, _ = sp2.read_batch(100)
    assert [r["i"] for r in recs] == [0, 1, 99] and sp2.corrupt == 1


def test_spool_commit_and_stale_offset(tmp_path):
    sp = Spool(tmp_path, fsync=False)
    for i in range(4):
        sp.append({"i": i})
    recs, end = sp.read_batch(2)
    sp.commit(end)
    assert [r["i"] for r in sp.read_batch(10)[0]] == [2, 3]
    recs, end = sp.read_batch(10)
    sp.commit(end)
    assert sp.size() == 0 and sp.read_batch(10)[0] == []
    sp.off_path.write_text("99999")  # stale offset beyond EOF must not hide new records
    sp.append({"i": 7})
    assert [r["i"] for r in sp.read_batch(10)[0]] == [7]


# ---- AuditSpy ----
def test_audit_spy_restores_sink():
    a = Audit()
    with AuditSpy(a) as spy:
        a.check("x", False, severity="P1")
    assert a._sink is None and spy.checks[0]["severity"] == "P1" and spy.checks[0]["ok"] is False
    with pytest.raises(AssertionError):
        spy.assert_decision("nope")
