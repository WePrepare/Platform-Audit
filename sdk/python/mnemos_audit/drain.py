"""Async spool -> /v1/ingest delivery: at-least-once, circuit breaker, exponential backoff.

Server dedupes by record id, so redelivery (crash before offset commit, retries) is harmless.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float = 5.0):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, None


class Breaker:
    def __init__(self, threshold=3, base=1.0, cap=60.0, clock=time.monotonic):
        self.threshold, self.base, self.cap, self.clock = threshold, base, cap, clock
        self.fails = 0
        self.open_until = 0.0

    def allow(self) -> bool:  # open => False; after cooldown a single probe is let through
        return self.clock() >= self.open_until

    def ok(self):
        self.fails, self.open_until = 0, 0.0

    def fail(self):
        self.fails += 1
        if self.fails >= self.threshold:
            self.open_until = self.clock() + min(self.cap, self.base * 2 ** (self.fails - self.threshold))

    @property
    def state(self) -> str:
        return "closed" if self.fails < self.threshold else ("open" if not self.allow() else "half-open")


class Drainer:
    def __init__(self, spool, endpoint, token, *, sdk_stats=None, transport=None, batch=100,
                 breaker=None):
        self.spool, self.url = spool, endpoint.rstrip("/") + "/v1/ingest"
        self.headers = {"Content-Type": "application/json", "X-Service-Token": token or ""}
        self.sdk_stats = sdk_stats or (lambda: {})
        self.transport = transport or urllib_transport
        self.batch = batch
        self.breaker = breaker or Breaker()
        self.delivered = self.rejected = 0
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def drain_once(self) -> int:
        """Deliver everything pending. Never raises. Returns records delivered."""
        total = 0
        try:
            while self.breaker.allow():
                recs, end = self.spool.read_batch(self.batch)
                if not recs:
                    self.spool.commit(end)  # skip corrupt-only tail
                    break
                body = json.dumps({"records": recs, "sdk": self.sdk_stats()}, default=str).encode()
                try:
                    status, resp = self.transport(self.url, self.headers, body)
                    if status != 200:
                        raise RuntimeError(f"ingest returned {status}")
                except Exception as e:  # noqa: BLE001 - any failure => keep spool, back off
                    self.breaker.fail()
                    self.last_error = repr(e)
                    break
                self.breaker.ok()
                self.last_error = None
                self.rejected += len((resp or {}).get("rejected", []))
                self.spool.commit(end)
                self.delivered += len(recs)
                total += len(recs)
        except Exception as e:  # noqa: BLE001
            self.last_error = repr(e)
        return total

    def start(self, interval: float = 2.0):
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, args=(interval,), daemon=True,
                                        name="mnemos-audit-drain")
        self._thread.start()

    def _run(self, interval):
        while not self._stop.wait(interval):
            self.drain_once()

    def stop(self):
        self._stop.set()
