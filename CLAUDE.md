# CLAUDE.md: Platform_Audit

Decision ledger + eval/replay/detection for the MNEMOS-PREP AI Interviewer. Full design: `plan_in_depth/Platform_Audit_SPEC.md`. Contracts: `CONTRACTS.md`.

**Status:** A0 (contracts) + A1 (SDK, spool, ingest, hash chain) done. A2+ not started (no UI, invariants, replay, goldens, detection).

## Commands
- Tests (offline, no sockets): `python -m pytest -q -p no:cacheprovider` (pythonpath is set in `pyproject.toml`, no install needed)
- Lint: `ruff check .`
- Run API: `start_audit.bat` (:8190, needs `AUDIT_SERVICE_TOKEN`)
- After editing `Backend/backend_AUDIT/schemas.py`: `python scripts/export_schemas.py` (a test fails if `schemas/*.json` is stale) and keep `schemas/examples/` valid
- Tamper check: `python scripts/verify_chain.py` (exit 1 on a break)

## Layout
- `sdk/python/mnemos_audit/`: stdlib-only SDK. `audit.py` (API), `context.py`, `spool.py`, `drain.py`, `redact.py`, `testing.py` (`AuditSpy`)
- `Backend/backend_AUDIT/`: `schemas.py` (pydantic source of truth), `store.py` (tables, ingest, chain), `main.py` (FastAPI)
- `tests/`: `test_schemas`, `test_chain`, `test_sdk`, `test_chaos`; `conftest.py` injects an in-process transport (no network)

## Hard rules (don't regress)
1. **SDK never raises into host code.** Every emit path is try/except + `dropped` counter. Host exceptions inside scopes propagate unchanged. Argument-binding errors are caller bugs and can't be caught.
2. **Degrade loudly.** Drops, an open breaker or an unset token show up in `audit.stats()` and `/v1/deps`. Never run ingest open (503 if no token).
3. **Ledger is append-only and chained per trace:** `hash = sha256(prev_hash || canonical_json(body))`. The stored `body` text is exactly what is hashed. Never mutate ledger rows.
4. **Ingest is idempotent by record id** and validates per record (a bad record is rejected, never fails the batch). Delivery is at-least-once.
5. **Redact at the edge** in `_emit`, before spool or blob. Redaction must stay idempotent and must not mangle UUIDs, hashes, ISO dates or epoch seconds.
6. **Blindness:** subject ids are HMAC pseudonyms; raw identity never enters records.
7. **Tests open no external sockets.** Use the injected transport and `AuditSpy`. Every new invariant needs a fixture that must fail it.
8. Bands in golden sets are never model-derived (`band_source: human|rule`). LLM judges are advisory only.
9. Additive schema evolution: unknown fields kept (`extra="allow"`); major bump rejected. Keep all five version declarations equal (`module.json`, both `pyproject.toml`, both `__version__`); a test enforces it.

## Known gaps / stand-ins
- `ai_core` is not available locally. Stand-ins: stdlib UTC timestamps, `X-Service-Token` auth. Evidence refs are opaque dicts until `ai_core.evidence` is wired (A2).
- Single `ledger` table for event/decision/llm_call/check (spec listed separate tables). `trace` is a mutable, unchained summary.
- Chain can't detect deletion of the newest rows (needs a signed tail anchor).
- Snapshot blobs stay on the module's disk (not shipped to the server).
- Not built: event sampling, TS SDK, read/query APIs, UI, candidate-facing trail.
- `llm_call` takes a `call=` zero-arg closure; the spec didn't say how the provider call runs.

## Conventions
- Ports API 8190 / web 5290. Python 3.11+. Ruff line length 110.
- Lazy-by-default: smallest working change, no speculative abstractions; mark known ceilings with a `ponytail:` comment.
- Don't commit unless asked.
