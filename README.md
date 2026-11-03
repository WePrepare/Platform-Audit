# Platform_Audit (A0 + A1)

Decision ledger for the MNEMOS-PREP platform: modules record *decisions* (inputs, alternatives,
rationale, versions, evidence) through the `mnemos_audit` SDK; a small service stores them in an
append-only, per-trace hash-chained ledger. Spec + as-built: `plan_in_depth/Platform_Audit_SPEC.md`. Agent notes: `CLAUDE.md`.

**Status:** A0 (contracts) and A1 (SDK + spool + ingest + chain) done. No UI, invariants, replay yet.

## Run
```
pip install fastapi uvicorn sqlmodel pytest httpx ruff
python -m pytest -q          # 100% offline, no sockets
start_audit.bat              # API on :8190  (set AUDIT_SERVICE_TOKEN first)
python scripts/verify_chain.py   # nightly tamper check, exit 1 on a break
python scripts/export_schemas.py # regenerate schemas/*.json after editing schemas.py
```
Env: `AUDIT_SERVICE_TOKEN` (required), `DATABASE_URL` (default `sqlite:///audit.db`),
`AUDIT_URL`, `AUDIT_SPOOL_DIR`, `AUDIT_PSEUDO_KEY` (SDK side).

## SDK in a module
```python
from mnemos_audit import audit, decision
audit.configure("M05", code_version=GIT_SHA, build_manifest={...})   # once at startup

@decision("M05.select_next_question")
def select_next(...):
    with audit.decision_scope() as d:
        d.inputs(summary={...}); d.alternatives([(id, score, "why not")])
        d.chosen(pick.id, method="rule", rules_fired=["max_info"]); d.output("question", pick.id)
```
`audit.llm_call(call=lambda: client..., provider=, model=, messages=, purpose=, validate=[...])`,
`audit.check(name, ok, severity=)`, `with audit.trace("interview", subject=id)`,
`audit.stats()` for the `dropped` counter on your `/v1/deps`. Tests: `with AuditSpy() as spy: ...`.
Auditing never raises into host code; host exceptions inside scopes propagate unchanged.

