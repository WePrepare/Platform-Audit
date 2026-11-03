"""AuditSpy: assert a code path emitted audit records, no server or spool needed.

    with AuditSpy() as spy:
        run_my_module()
    spy.assert_decision("M05.select_next_question", evidence=True)
"""
from __future__ import annotations

from .audit import audit as _audit


class AuditSpy:
    def __init__(self, target=None):
        self.a = target or _audit
        self.records: list[dict] = []

    def __enter__(self):
        self._prev = self.a._sink
        self.a._sink = self.records.append
        return self

    def __exit__(self, *exc):
        self.a._sink = self._prev
        return False

    def of(self, record: str, name: str | None = None) -> list[dict]:
        return [r for r in self.records if r["record"] == record and (name is None or r.get("name") == name)]

    @property
    def decisions(self):
        return self.of("decision")

    @property
    def checks(self):
        return self.of("check")

    def assert_decision(self, name, *, evidence=False, alternatives=False) -> dict:
        found = self.of("decision", name)
        assert found, f"no decision {name!r}; saw {[d['name'] for d in self.decisions]}"
        d = found[-1]
        if evidence:
            assert d["evidence"], f"decision {name!r} has no evidence"
        if alternatives:
            assert d["alternatives"], f"decision {name!r} has no alternatives"
        return d
