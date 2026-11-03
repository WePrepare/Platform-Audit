import random

from backend_AUDIT.main import create_app
from backend_AUDIT.store import LedgerRow, TraceRow, canonical, link
from fastapi.testclient import TestClient
from sqlmodel import Session, select

NOW = "2026-11-03T10:00:00+00:00"
H = {"X-Service-Token": "test-token"}


def ev(i, trace="t1"):
    return {"record": "event", "event_id": f"e{i}-{trace}", "trace_id": trace, "module": "M",
            "ts": NOW, "name": f"n{i}"}


def dec(i, trace="t1"):
    return {"record": "decision", "decision_id": f"d{i}-{trace}", "trace_id": trace, "module": "M",
            "name": "M.x", "decided_at": NOW, "code_version": "v"}


def seed(store, n=5):
    store.ingest([ev(i) if i % 2 else dec(i) for i in range(n)] + [ev(0, "t2"), ev(1, "t2")])


def row(s, rid):
    return s.exec(select(LedgerRow).where(LedgerRow.record_id == rid)).one()


def test_chain_intact_and_links(store):
    seed(store)
    assert store.verify_chain() == []
    with Session(store.engine) as s:
        rows = s.exec(select(LedgerRow).where(LedgerRow.trace_id == "t1").order_by(LedgerRow.seq)).all()
    assert rows[0].prev_hash == "0" * 64
    assert all(b.prev_hash == a.hash for a, b in zip(rows, rows[1:], strict=False))


def test_edited_body_is_detected_and_scoped_to_its_trace(store):
    seed(store)
    with Session(store.engine) as s:
        r = row(s, "d2-t1")
        r.body = r.body.replace('"M.x"', '"M.evil"')
        s.add(r)
        s.commit()
    br = store.verify_chain()
    assert [b["reason"] for b in br] == ["hash_mismatch"] and br[0]["trace_id"] == "t1"
    assert store.verify_chain("t2") == []


def test_deleted_row_is_detected(store):
    seed(store)
    with Session(store.engine) as s:
        s.delete(row(s, "e1-t1"))
        s.commit()
    assert store.verify_chain()[0]["reason"] == "prev_hash_mismatch"


def test_rehashing_one_row_still_breaks_the_next_link(store):
    seed(store)
    with Session(store.engine) as s:
        r = row(s, "e1-t1")
        r.body = r.body.replace('"n1"', '"nX"')
        r.hash = link(r.prev_hash, r.body)  # attacker recomputes their own row's hash
        s.add(r)
        s.commit()
    assert store.verify_chain()[0]["reason"] == "prev_hash_mismatch"


def test_duplicate_delivery_is_idempotent(store):
    batch = [ev(1), dec(2)]
    assert store.ingest(batch)["accepted"] == 2
    r = store.ingest(batch)
    assert (r["accepted"], r["duplicate"]) == (0, 2)
    assert store.count() == 2 and store.verify_chain() == []


def test_duplicate_within_one_batch(store):
    r = store.ingest([ev(1), ev(1)])
    assert (r["accepted"], r["duplicate"]) == (1, 1)


def test_bad_record_rejected_individually(store):
    r = store.ingest([ev(1), {"record": "event", "trace_id": "t1"}, "junk", {"record": "nope"}, ev(2)])
    assert r["accepted"] == 2 and [x["index"] for x in r["rejected"]] == [1, 2, 3]


def test_canonical_json_is_key_order_stable():
    rng = random.Random(1)
    for _ in range(200):
        d = {f"k{i}": rng.choice([1, 2.5, "é", None, [1, {"z": 1, "a": 2}]]) for i in range(8)}
        items = list(d.items())
        rng.shuffle(items)
        assert canonical(d) == canonical(dict(items))
        assert link("0" * 64, canonical(d)) == link("0" * 64, canonical(dict(items)))


def test_trace_upsert_and_no_reopen(store):
    base = {"record": "trace", "trace_id": "t9"}
    store.ingest([{**base, "kind": "gd", "started_at": NOW, "status": "running"}])
    store.ingest([{**base, "ended_at": NOW, "status": "ok"}])
    store.ingest([{**base, "kind": "gd", "started_at": NOW, "status": "running"}])  # redelivery
    with Session(store.engine) as s:
        t = s.get(TraceRow, "t9")
    assert (t.kind, t.status, t.ended_at) == ("gd", "ok", NOW)


# ---- API ----
def test_ingest_requires_service_token(client):
    assert client.post("/v1/ingest", json={"records": []}).status_code == 401
    bad = {"X-Service-Token": "bad"}
    assert client.post("/v1/ingest", json={"records": []}, headers=bad).status_code == 401
    assert client.post("/v1/ingest", json={"records": [ev(1)]}, headers=H).json()["accepted"] == 1


def test_unconfigured_token_fails_loudly(store):
    c = TestClient(create_app(store, service_token=""))
    assert c.post("/v1/ingest", json={"records": []}, headers={"X-Service-Token": "x"}).status_code == 503
    assert c.get("/v1/deps").json()["status"] == "degraded"


def test_health_deps_verify(client, store):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/v1/deps").json()["status"] == "ok"
    sdk = {"module": "M13", "dropped": 2, "breaker": "closed"}
    client.post("/v1/ingest", json={"records": [ev(1)], "sdk": sdk}, headers=H)
    d = client.get("/v1/deps").json()
    assert d["status"] == "degraded" and any(x["name"] == "sdk:M13" and not x["ok"] for x in d["deps"])
    assert client.get("/v1/verify", headers=H).json() == {"intact": True, "breaks": []}
    with Session(store.engine) as s:
        r = s.exec(select(LedgerRow)).first()
        r.body = "{}"
        s.add(r)
        s.commit()
    assert client.get("/v1/verify", headers=H).json()["intact"] is False


def test_oversized_batch_rejected(client):
    r = client.post("/v1/ingest", json={"records": [ev(i) for i in range(1001)]}, headers=H)
    assert r.status_code == 422
