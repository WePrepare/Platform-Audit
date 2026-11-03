"""A1 acceptance: server down / duplicate delivery / slow drain => host unaffected, nothing lost."""
import threading
import time

from backend_AUDIT.store import LedgerRow
from conftest import client_transport
from mnemos_audit.drain import Breaker
from sqlmodel import Session, select


def run_host(a, n=20):
    """A 'host' doing real work under audit; must never fail because of auditing."""
    out = []
    with a.trace("interview", subject="stu"):
        for i in range(n):
            with a.decision_scope(f"M05.pick{i}") as d:
                d.inputs(summary={"i": i}).chosen(i)
            out.append(i)
    return out


def decisions_in(store):
    with Session(store.engine) as s:
        return {r.name for r in s.exec(select(LedgerRow).where(LedgerRow.record == "decision"))}


class Flaky:
    """Transport that is 'down' until .up is set."""
    def __init__(self, inner):
        self.inner, self.up, self.calls = inner, False, 0

    def __call__(self, *a):
        self.calls += 1
        if not self.up:
            raise ConnectionError("audit server down")
        return self.inner(*a)


def test_server_down_then_back_loses_nothing(make_audit, client, store):
    t = [0.0]
    flaky = Flaky(client_transport(client))
    a = make_audit(transport=flaky)
    a._drainer.breaker = Breaker(clock=lambda: t[0])

    assert run_host(a) == list(range(20))           # host unaffected while server is down
    assert a.flush() == 0 and a.stats()["breaker"] != "closed" or flaky.calls >= 1
    assert a.stats()["last_error"] and a.stats()["spool_bytes"] > 0
    assert store.count() == 0

    flaky.up = True
    for _ in range(10):                              # breaker backs off; advance time until probe
        t[0] += 100
        a.flush()
    assert decisions_in(store) == {f"M05.pick{i}" for i in range(20)}
    assert store.verify_chain() == []
    assert a.stats()["spool_bytes"] == 0 and a.stats()["last_error"] is None


def test_breaker_opens_and_stops_hammering_the_server(make_audit, client):
    t = [0.0]
    flaky = Flaky(client_transport(client))
    a = make_audit(transport=flaky)
    a._drainer.breaker = Breaker(threshold=3, clock=lambda: t[0])
    run_host(a, 3)
    for _ in range(10):
        a.flush()
    assert flaky.calls == 3 and a.stats()["breaker"] == "open"   # no retries while open
    t[0] += 1000
    assert a.stats()["breaker"] == "half-open"
    a.flush()
    assert flaky.calls == 4                                       # exactly one probe


def test_server_5xx_is_a_failure_not_a_loss(make_audit, client, store):
    mode = {"bad": True}

    def t(url, headers, body):
        return (500, None) if mode["bad"] else client_transport(client)(url, headers, body)

    a = make_audit(transport=t)
    run_host(a, 5)
    assert a.flush() == 0 and a.stats()["spool_bytes"] > 0
    mode["bad"] = False
    a._drainer.breaker = Breaker()
    a.flush()
    assert len(decisions_in(store)) == 5


def test_duplicate_delivery_is_harmless(make_audit, client, store):
    inner = client_transport(client)

    def twice(url, headers, body):
        inner(url, headers, body)
        return inner(url, headers, body)

    a = make_audit(transport=twice)
    run_host(a, 8)
    a.flush()
    assert len(decisions_in(store)) == 8 and store.verify_chain() == []


def test_crash_after_send_before_commit_redelivers_without_duplicates(make_audit, store):
    a = make_audit()
    run_host(a, 6)
    real_commit, lost = a._spool.commit, {"n": 1}

    def crashy(end):                                  # ack received but offset never persisted
        if lost["n"]:
            lost["n"] -= 1
            return
        real_commit(end)

    a._spool.commit = crashy
    a.flush()
    before = store.count()
    a.flush()                                         # redelivers the same records
    assert store.count() == before and len(decisions_in(store)) == 6 and a.stats()["spool_bytes"] == 0


def test_partial_batch_rejections_dont_block_the_spool(make_audit, store):
    a = make_audit()
    a._spool.append({"record": "event", "trace_id": "t"})   # poison record (invalid)
    run_host(a, 3)
    a.flush()
    assert len(decisions_in(store)) == 3 and a.stats()["rejected"] == 1 and a.stats()["spool_bytes"] == 0


def test_slow_drain_never_blocks_the_host(make_audit, client):
    gate, started = threading.Event(), threading.Event()
    inner = client_transport(client)

    def slow(*a):
        started.set()
        gate.wait(10)
        return inner(*a)

    a = make_audit(transport=slow)
    a._drainer.start(interval=0.01)                    # real background drain thread
    run_host(a, 1)
    assert started.wait(5)                             # drain is now stuck inside the transport
    t0 = time.perf_counter()
    assert run_host(a, 50) == list(range(50))
    assert time.perf_counter() - t0 < 5                # host completed while drain was blocked
    gate.set()
    a._drainer.stop()
