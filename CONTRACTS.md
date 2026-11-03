# Platform_Audit contracts (schema_version "1")

JSON Schemas: `schemas/*.schema.json` (generated from `Backend/backend_AUDIT/schemas.py`; CI fails if stale).
Golden examples: `schemas/examples/`. Unknown fields are preserved (additive evolution); a major bump
(`"2"`) is rejected by v1 servers per-record.

## HTTP (service-auth: header `X-Service-Token`)
| Route | Auth | Notes |
|---|---|---|
| `GET /health` | none | `{status, module, version}` |
| `GET /v1/deps` | none | DB, service auth, and each SDK's last self-report; `degraded` if any SDK has `dropped>0` or breaker not closed, or token unset |
| `POST /v1/ingest` | service | `{records:[...], sdk:{module,dropped,breaker,...}}` (max 1000). 200 `{accepted, duplicate, rejected:[{index,error}]}`. Per-record validation: one bad record never fails the batch. Idempotent by record id. 503 if token unconfigured. |
| `GET /v1/verify?trace_id=` | service | `{intact, breaks:[{trace_id, seq, reason}]}` |

## Records (`record` discriminator): trace, event, decision, llm_call, check
- `trace` is a mutable summary (upsert; finished traces are never reopened by redelivery). Not chained.
- event / decision / llm_call / check are immutable, stored in `ledger`, chained per trace:
  `hash = sha256(prev_hash || canonical_json(record))`, genesis = 64 zeros.
- Ids: `event_id`, `decision_id`, `call_id`, `check_id` (idempotency keys, globally unique).
- Calls made outside a trace use `trace_id = "untraced-<module>"` (to be flagged by `P.trace_complete`, A3).

## Headers (propagation)
`X-Audit-Trace`, `X-Audit-Span` next to `ai_core.guard.identity_headers()`.

## Not yet (by milestone)
Evidence verification via `ai_core.evidence` (A2), blob shipping to server (A2/A4), read/query APIs + UI (A2),
invariants/issues (A3), replay (A4), golden sets (A5), detection (A6), event sampling (A7).
