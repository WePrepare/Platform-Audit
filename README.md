# Platform Audit (A0 and A1)

The decision ledger for the WePrepare platform. Modules record decisions (inputs, alternatives, rationale, versions, evidence) through the `mnemos_audit` SDK. A small service stores them in an append-only, per-trace hash-chained ledger.

| | |
|---|---|
| Port | API 8190 |
| Spec | `plan_in_depth/Platform_Audit_SPEC.md` |
| Agent notes | `CLAUDE.md` |
| Status | A0 (contracts) and A1 (SDK, spool, ingest, chain) done. No UI, invariants or replay yet |

## Run

```bat
start_audit.bat
python -m pytest -q
```

Set `AUDIT_SERVICE_TOKEN` first. Tests are fully offline.

| Variable | Default |
|---|---|
| `AUDIT_SERVICE_TOKEN` | required |
| `DATABASE_URL` | `sqlite:///audit.db` |
| `AUDIT_URL`, `AUDIT_SPOOL_DIR`, `AUDIT_PSEUDO_KEY` | SDK side |

## Using the SDK

```python
from mnemos_audit import audit, decision

audit.configure("M05", code_version=GIT_SHA, build_manifest={...})

@decision("M05.select_next_question")
def select_next(...):
    with audit.decision_scope() as d:
        d.inputs(summary={...})
        d.chosen(pick.id, method="rule")
```

Auditing never raises into host code. Exceptions raised inside a scope propagate unchanged. In tests, use `with AuditSpy() as spy:`.

## Scripts

- `scripts/verify_chain.py`: nightly tamper check, exits 1 on a break.
- `scripts/export_schemas.py`: regenerates `schemas/*.json` after editing `schemas.py`.
