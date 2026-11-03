# Platform_Audit: Spec & As-Built (v1)

Eval, decision ledger and replay for the MNEMOS-PREP AI Interviewer. Written against public `Platform_Core` (`ai_core`, outbox, service auth, model roster) and `Evaluation_Engine` (M13). Per-module event lists in §9 are **proposed from repo descriptions** and must be checked against each module's code before wiring.

---

## Part 1. What it does

**Goal:** when a student, placement officer or developer asks "why did the platform say/do that?", open one page and see every decision behind it (inputs, rules, model + prompt version, evidence, alternatives, output), **replay** it to confirm, and **get alerted** when something looks wrong.

**Why a separate repo (not M13):** M13 evaluates *candidate answers*; this evaluates *the platform itself* (M05 chose a bad question, M06 stalled, M11 mis-endpointed, M13 scored without evidence). It must also observe M13; a system that audits itself shares its blind spots. Like `Platform_Core` it is consumed by every module: pinned-tag package + small service + a UI page in `Platform_Shell`.

**Principles**
1. Never break the host. SDK writes to a local spool first; delivery is async.
2. Log *decisions*, not just events ("chose 3 over 2 and 4 because spans X, Y under rubric `dsa_verbal@r4`, model …, prompt hash …").
3. Verified, not claimed: audit evidence is checked like M13 checks spans (`EvidenceRef.resolve`).
4. Degrade loudly: missing audit service ⇒ spool + `/v1/deps` says so.
5. Bands never from a model: golden expectations carry `band_source: human|rule`. LLM judges are advisory.
6. Blindness preserved: pseudonymous subject ids; mapping staff-only; audit must not re-identify candidates to evaluators (M13 AC-13.2).
7. No test opens a socket (`StubLLM` incl. dishonest mode).
8. Additive schema evolution; modules pin an SDK tag.

## Part 2. Architecture

```
 every module (M03,M05,M06,M11,M13,M14,M16,M20 ...)
   └─ mnemos_audit SDK (Python) / @mnemos/audit (TS, later)
        ├─ context: trace_id, span_id, pseudonymous subject_id
        ├─ @decision / audit.decision_scope(...)   structured decision records
        ├─ audit.llm_call(...)                      wraps provider calls (cassette-able)
        ├─ audit.check(...)                         inline invariants
        └─ local spool (JSONL, fsync'd, size-capped), never blocks, never raises
                │  async drain (at-least-once, circuit breaker, backoff)
                ▼
   Platform_Audit API :8190  (FastAPI + SQLModel; SQLite default / Postgres via DATABASE_URL)
        ├─ Ingest   POST /v1/ingest  (service auth)
        ├─ Ledger   append-only, hash-chained
        ├─ Query    traces, decisions, diffs, search          [A2]
        ├─ Replay   re-execute a trace against LLM cassettes  [A4]
        ├─ Evals    invariants + golden sets + regression     [A3, A5]
        ├─ Detect   anomaly rules -> Issues                   [A6]
        └─ Outbox   alerts out (Slack/email/webhook)          [A6]
   Platform_Audit UI :5290 -> mounted in Platform_Shell ("Audit" under System)  [A2+]
```
Stack: Python 3.11+, FastAPI, SQLModel, pytest + ruff; later React + TS + `@ai/core` tokens; `.bat` launchers, `PORTS.txt`, `module.json`, `CONTRACTS.md` like M13.

## Part 3. Data model

All records carry `schema_version`. Timestamps UTC ISO-8601.

- **Trace**: one end-to-end unit (interview, GD room, viva, resume ingest). `trace_id, kind, started_at, ended_at, status, root_module, subject_pseudo_id, session_ref, env, build_manifest`. `build_manifest` = git SHA per module, `ai_core` version, rubric ids+versions, model roster snapshot, prompt-template hashes, flags, config hash (answers "it worked yesterday").
- **Event** (cheap, high volume): `event_id, trace_id, span_id, parent_span_id, module, ts, level, type, name, attrs, duration_ms`. Types: `module_call, http, db, degradation, error, user_action, state_transition, timer`.
- **DecisionRecord** (the important one): `decision_id, trace_id, span_id, module, name, decided_at, code_version, rubric_version?, model?, prompt_hash?, config_hash, inputs{summary,refs,snapshot_uri,snapshot_sha256}, alternatives[{option,score,rejected_because}], chosen{value,confidence,method: rule|model|ensemble|human}, rationale{rules_fired,factors,free_text}, evidence[EvidenceRef], output_ref{kind,id}, cost{tokens_in,tokens_out,usd,latency_ms}, outcome: pending|accepted|overridden|disputed|retracted`.
- **LLMCall** (child of a decision): `provider, model, request_hash, request/response snapshot uris, params, tokens, latency_ms, finish_reason, retries[], validation{schema_ok, span_verify_ok, repair_applied}`. `claude-sonnet-5` / `claude-opus-5` reject sampling params, so identical calls are one sample twice: record `dimension_order_seed` (decorrelation lever), not temperature.
- **Check**: inline invariant result `{name, ok, severity P0-P3, detail}`.
- **Issue**: `issue_id, severity, rule_id, trace_id?, decision_id?, module, first_seen, last_seen, count, status open|ack|fixed|wontfix, assignee, notes, fix_commit`.
- **EvalRun / EvalResult** [A3+]: `run_id, kind invariant|golden|regression|shadow, target_build_manifest, started_at, results[{case_id, module, passed, expected, actual, band_source, diff, trace_id}]`, aggregates, link to previous run.
- **Tamper evidence:** per-trace chain `hash = sha256(prev_hash || canonical_json(record))`. Nightly `verify_chain`; a break ⇒ P0 Issue.

## Part 4. SDK ergonomics

```python
from mnemos_audit import audit, decision
audit.configure("M05", code_version=GIT_SHA, build_manifest={...})

@decision("M05.select_next_question")
def select_next(ctx, state, bank):
    with audit.decision_scope() as d:
        d.inputs(summary={"theta": state.theta, "se": state.se}, refs=[...])
        d.alternatives([(c.id, c.info, "lower information") for c in cands[1:4]])
        d.chosen(pick.id, method="rule", rules_fired=["max_info", "freshness>0.6"])
        d.output("question", pick.id)
        return pick

resp = audit.llm_call(call=lambda: client.messages.create(...), provider="anthropic", model=route.model,
                      messages=msgs, purpose="m13.evaluate", validate=[schema_ok, spans_verify])
audit.check("m13.score_has_evidence", ok=bool(score.spans), severity="P1", detail={...})
```
Rules: `audit.*` never raises (failures bump `dropped`, exposed on `/v1/deps`); context flows over HTTP via `X-Audit-Trace` / `X-Audit-Span` beside `ai_core.guard.identity_headers()`; decisions, errors and checks are always 100% (high-volume events sampleable); redaction at the edge; snapshots content-addressed (ledger stores hash + URI, bodies in a retention-managed blob store); `AuditSpy` for module tests.

## Part 5. Replay (build in this order)
1. **Inspect** (A2): render the recorded trace read-only.
2. **Cassette replay** (A4): re-run module logic with recorded LLM responses keyed by `request_hash`. Deterministic: "given the same model outputs, does our code still decide the same?" Needs a pure entrypoint per decision (`replay_entrypoints` in `module.json`).
3. **Live re-run / shadow** (A8): new build/model against same inputs, diff decisions, flag divergence above threshold.

Diff per decision: `same | changed(value) | changed(rationale only) | newly-missing | newly-added`.

## Part 6. Eval engine

**Invariants** (declarative checks, `id, module, severity, description, check(trace)->Result`):
- Platform: `P.chain_intact`, `P.trace_complete`, `P.decision_has_inputs_and_version`, `P.llm_call_has_validation`, `P.no_silent_degradation`, `P.latency_budget`, `P.cost_budget`, `P.outbox_not_stuck`.
- M13: `span_verifies` (stored data re-checked), `no_number_without_calibration`, `blind_view_no_leak`, `raw_score_in_enum`, `ensemble_diverse`, `single_eval_never_high_agreement`, `rescore_retracted_old`.
- M05: no repeat within freshness window, information ≥ threshold, topic coverage, theta SE trending down, no question without bank id.
- M06: turn limits, persona consistency, no stuck turn, round-type→rubric mapping.
- M11: endpointing ≤ 2.5 s, barge-in budget, ASR fallback recorded, TTS source recorded.
- M14: speaking-time fairness, complete scorer inputs, no silent participant drop.
- M16/M20: recommendations cite sources/evidence.
- M03/ingestion/JD: parse coverage %, field confidence, "unparseable" surfaced.

**Golden sets:** `golden/<module>/<case>.yaml` with input, expected band or property (never exact model text), `band_source: human|rule` (**reject `model` at load**), rationale. Seed from `Evaluation_Engine` fixtures and from real flagged traces (`scripts/promote_trace_to_golden.py`: every fixed bug becomes a case). Runner produces an `EvalRun` with deltas vs last green; CI gate = no new failures; flaky list explicit and expiring. Metrics: QWK / exact+adjacent agreement, bias slices (only with ethics clearance), stability under rubric-neutral perturbation, injection resistance. LLM-as-judge: advisory triage only, different model family than the producer, never pass/fail.

**Detection:** score-distribution drift (PSI/KS vs 30-day baseline); changes in `spread_levels`, evidence reject rate, repair rate, retry rate; error/latency regression by `build_manifest`; question-bank hot-spotting; rising dispute/override rate; cost anomalies; spool backlog / `dropped > 0`. P0/P1 alert via outbox; P2/P3 inbox only.

## Part 7. Per-module instrumentation (rollout: M13 → M05 → M06 → M11 → rest)

| Module | Decisions to record | Notable inputs/evidence |
|---|---|---|
| M13 Evaluation_Engine | freeze artifact; project view; per-member score; ensemble aggregate; adjudication; calibration gate; emit/retract | rubric id+ver, verified spans, member seeds, gate reasons |
| M05 Question_Intelligence | next-question selection; freshness filter; IRT update | theta/SE, candidates, rejected reasons |
| M06 Mock_Interview_Engine | round plan; follow-up vs move-on; persona line; stop/continue | transcript refs, M05/M13 call ids |
| M11 Voice_Engine | endpoint; barge-in; ASR/TTS route | VAD levels, silence stats, source used |
| M14 GD_Arena | turn allocation; scoring inputs; fairness flags | per-participant talk time |
| M16 / M20 | recommendation; retrieval | sources, mastery states |
| M03 / ingestion / JD | parse results, field confidence, fallbacks | parser version, coverage |
| Platform_Core | dependency probes; degradation; outbox outcomes | module health |
| Platform_Shell | proxy routing; journey transitions | route table version |

Each integration = SDK tag bump + decorators + invariants + ≥3 golden cases + a `CONTRACTS.md` entry.

## Part 8. Debug dashboard (Platform_Shell → System → Audit) [A2+]
Sessions (searchable, never lists identity; staff-only deep link) · Timeline (swimlane per module) · Decision Inspector (inputs, alternatives, rules, versions, evidence with verification state, downstream effects, Replay / Promote to golden / Open Issue) · Run Diff · Issue Inbox · Health Matrix · Golden Runs. Use `@ai/core` tokens; add dedicated "audit severity" tokens (don't reuse the verification palette).

## Part 9. Privacy, security, retention
Pseudonymous subject everywhere; ingest requires service auth; read APIs gated by role (candidate may see own trail in plain language). `redact.py` with a test corpus and a PII-leak test. Retention: events 30 d, decisions 1 yr, golden forever, LLM bodies configurable; tombstones keep metadata when bodies expire. Right-to-delete removes bodies + pseudonym mapping, keeps hash-chain stubs. No API keys or secrets stored.

## Part 10. Milestones

| M | Deliverable | Done when | Status |
|---|---|---|---|
| A0 | Contracts: schemas, JSON Schema, `CONTRACTS.md`, `module.json`, `/health`, `/v1/deps` | Schemas versioned; golden examples validate | **Done** |
| A1 | SDK + spool + ingest + chain + `verify_chain` | Kill server mid-run ⇒ zero host failures, zero lost decisions; chain verifies; host never raises | **Done** |
| A2 | M13 wired + inspector v0 | Open an M13 score and see spans, rubric ver, model, prompt hash, ensemble members | Next |
| A3 | Invariants, Issues, Health Matrix | Seeded bad data trips the right invariant | Todo |
| A4 | Cassette replay + Run Diff | Replay reproduces identical decisions; changed rubric gives readable diff | Todo |
| A5 | Golden & regression, CI gate, promote-trace-to-golden | CI fails on seeded regression | Todo |
| A6 | Detection + alert outbox | Synthetic drift triggers Issue within one window; alert delivered once | Todo |
| A7 | Roll out M05, M06, M11, M14, M16, M20, ingestion | Each has decisions, ≥3 invariants, ≥3 goldens | Todo |
| A8 | Shadow runs + candidate-facing trail | Rubric change evaluated in shadow before release | Todo |

## Part 11. Testing rules
100% offline; dishonest `StubLLM`; every invariant has a must-fail fixture; property tests (canonical hashing stable, redaction idempotent, spool survives truncation); chaos tests (server down, disk full, slow drain, duplicate delivery); version-parity test; ruff + `tsc` clean; release gates numbered `AC-A.n`.

## Part 12. Failure taxonomy (Issue `rule_id` prefixes)
`DATA` · `LOGIC` · `MODEL` · `EVIDENCE` · `INTEG` · `AVAIL` · `PRIV` · `FAIR` · `COST`.

## Part 13. Open decisions (before A2+)
1. Storage: SQLite dev, Postgres-ready via `DATABASE_URL` (current default; blobs on disk).
2. Blob store: local dir now, S3-compatible later?
3. Alert channel: Slack webhook, email, or dashboard only?
4. Candidate-facing trail: A8, or defer until ethics/annotation work lands?
5. Prod retention of raw answer/transcript bodies under the ethics annexe?
6. Module after M13: suggest M05.
7. Naming: `Platform_Audit` (chosen).

---

## Part 14. As-built (A0 + A1)

**Files**
| Path | Purpose |
|---|---|
| `sdk/python/mnemos_audit/audit.py` | `Audit` class + `audit` / `decision` singletons: trace, span, event, decision_scope, llm_call, check, configure, flush, stats |
| `.../context.py` | contextvars + `X-Audit-*` header helpers |
| `.../spool.py` | fsync'd JSONL spool, size cap, torn-tail repair, offset commit (offset written before truncate) |
| `.../drain.py` | `Drainer` (at-least-once), `Breaker` (threshold 3, exp. backoff, half-open probe), urllib transport |
| `.../redact.py` | email / phone (+CC, Indian mobiles) / key patterns + sensitive-key masking; idempotent |
| `.../testing.py` | `AuditSpy` |
| `Backend/backend_AUDIT/schemas.py` | pydantic models, `RECORD` discriminated union on `record`, `IngestRequest` |
| `.../store.py` | `TraceRow`, `LedgerRow`, `IssueRow`; `Store.ingest`, `Store.verify_chain` |
| `.../main.py` | `create_app(store, service_token)` factory |
| `schemas/`, `schemas/examples/` | exported JSON Schemas + golden examples |
| `scripts/` | `export_schemas.py`, `verify_chain.py` |
| `tests/` | 51 tests: schemas, chain, SDK, chaos |
| root | `README.md`, `CONTRACTS.md`, `CLAUDE.md`, `PORTS.txt`, `module.json`, `required_keys.txt`, `start_audit.bat`, `pyproject.toml`, `.github/workflows/tests.yml` |

**HTTP:** `GET /health`, `GET /v1/deps`, `POST /v1/ingest` (service token; ≤1000 records; returns `{accepted, duplicate, rejected[]}`), `GET /v1/verify?trace_id=`.

**Behaviors worth knowing**
- Record kind field is `record` (not `kind`, which `Trace` already uses for interview/gd/…).
- Ledger = one table for event/decision/llm_call/check; `trace` is an unchained upsert summary that never reopens once ended.
- Unconfigured SDK drops loudly (counter) rather than silently; calls outside a trace use `trace_id = untraced-<module>`.
- Poison records are rejected individually server-side, so a bad record never blocks the spool.
- Verified over real HTTP with uvicorn + the default urllib transport (delivered, chain intact, `/v1/deps` ok).

**Deviations from the spec:** `ai_core` unavailable locally (stdlib timestamps + `X-Service-Token`); evidence refs opaque until A2; pseudonym = HMAC with `AUDIT_PSEUDO_KEY` (no mapping table); `llm_call` takes a `call=` closure; snapshot blobs stay local; no sampling, TS SDK, query APIs or UI yet; chain can't detect deletion of the newest rows.
