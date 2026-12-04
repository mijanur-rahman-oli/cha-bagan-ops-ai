# ADR-004: Shared PostgreSQL outbox, idempotency keys and R17 load balancing

- **Status:** Accepted (2026-12)
- **Requirement:** R17, 14B platform alerts (a)(b)(c), R13
- **Deciders:** Team IdeaX

## Context

R17 asks for at least two API instances behind a load balancer and a separate worker. Killing one instance mid-incident must not lose state or apply an action twice. Any instance must serve any request, so state cannot live in process memory. The load balancer must also be able to retry a POST on the other instance after a failure, which is only safe when every mutation is idempotent.

## Decision

```
Operators -> Next.js console -> nginx :8080 -> api-1 :8001 | api-2 :8002 --\
                                                                            +--> Neon PostgreSQL (AuditStore + outbox)
                                           backend/worker (worker-1..n) ----/
```

### Load balancer (`stack/lb/nginx.conf`)

- Upstream `cha_bagan_ops_api`: `:8001` and `:8002`, `max_fails=2 fail_timeout=10s` (passive health checks).
- `proxy_next_upstream error timeout http_502 http_503 non_idempotent; proxy_next_upstream_tries 2;`. POSTs are retried on the other instance **on purpose**. This is safe only because of the idempotency rules below.
- Every response carries `X-Instance-Id` (set by API middleware) and `X-Upstream` (set by nginx), so judges can see which instance served each call. The LB answers `/healthz` itself.

### Shared store (`backend/adapters/storage/postgres_store.py`)

Tables are created on first connect (`CREATE TABLE IF NOT EXISTS`, under an advisory lock):

| Table | Purpose |
|---|---|
| `incidents` | incident documents (the state machine) |
| `history_events` | append-only audit trail with `instance_id` (UTC stored, BST displayed) |
| `idempotency_keys` | one row per `(scope, idempotency_key)` → recorded outcome and fingerprint |
| `autonomy_state` | kill switch, global, per-action and per-incident caps (shared by every instance) |
| `operator_corrections` | R14 corrections reused on later incidents |
| `outbox_jobs` | the queue: `kind`, `payload`, `dedupe_key`, `status`, `attempts`, `locked_by`, `last_error`, `result` |
| `worker_heartbeat` | `worker_id`, `beat_at`, `jobs_done`, `pid` |

### At most once, across instances

1. **Cross-instance locks:** `store.exclusive(key)` takes a PostgreSQL session advisory lock on `scenario:{ref}`, `action:{incident}:{key}` and `agent:{incident}`. A concurrent duplicate waits, then **replays** the recorded outcome (`replayed: true`). A lock timeout returns 409 `BUSY` ("retry the same request").
2. **Idempotency guard:** the same key with the same fingerprint replays. The same key with a different action is 409 `refused_by=idempotency`.
3. **Outbox dedupe:** `?async_mode=true` enqueues with `dedupe_key=action:{incident}:{key}` and returns **202** with `job_id` and `poll: /platform/jobs/{id}`. A repeat returns the same job with `queued: false`.

### Separate worker (`python -m backend.worker.main`)

- Claims jobs with `FOR UPDATE SKIP LOCKED`, so two workers never take the same job. Kinds: `analyze_scenario`, `dispatch_action`.
- The API checks field/type and identifier before enqueueing (same 422/404 as sync). The worker runs idempotency → approval → state → dispatch through the **same core safety chain**, under the **same advisory lock** as the sync route.
- On restart, claimed jobs are released (`release_jobs`). Another worker id reclaims them after a stale-claim timeout. Re-running replays the recorded outcome.
- The heartbeat thread writes every `platform.worker_heartbeat_seconds` (5 s), so a long job never looks stalled.

### Platform alerts (`GET /platform/observability`, `backend/core/engines/platform_alerts.py`)

Thresholds live in `config/agent.yaml` → `platform:` and are re-read live.

- **(a)** `slo_page_burn`: an open incident is burning at paging rate.
- **(b)** `worker_stalled_or_queue_aged`: heartbeat older than `worker_stale_seconds` (15), or oldest pending job older than `queue_age_threshold_seconds` (60).
- **(c)** `self_heal_reverted_action`: a controller reverted an applied action within `revert_window_minutes` (see ADR-002).

### Health

- `/health` is liveness: always 200 while serving, and reports `db: up|down`.
- `/ready` returns 503 when the store, fixtures or `config/slo.yaml` fail.

## Consequences

- **+** Killing api-1 mid-incident: nginx retries on api-2, the client sees no 502, and a replayed action reports `replayed: true` with exactly one `action_executed` in history.
- **+** The kill switch and autonomy caps hold on every instance at once.
- **+** `POST /admin/reset {"confirm":"RESET"}` clears incidents, history, keys, autonomy state, corrections and the outbox for **all** instances.
- **−** PostgreSQL is a single shared dependency. Neon's managed HA covers it; `/ready` turns 503 if it is lost.
- **−** Session advisory locks need a session-level connection. With Supabase, use the direct connection or the **session** pooler (5432), **not** the transaction pooler (6543). Neon's normal connection string works.
- **−** The memory store is per-process. It is fine for one instance and the unit tests, but not for the worker or multi-instance mode.

## Alternatives rejected

- **Redis or a message broker for the queue:** adds a second stateful service. A transactional outbox in the same DB as the audit trail keeps enqueue and history consistent.
- **Sticky sessions at the LB:** hides the problem instead of making instances interchangeable, and failover would still lose in-memory state.

## Evidence

- `backend/tests/test_r17_worker_and_lb.py`: async enqueue and dedupe → the worker runs once; resume after stop; redelivery replays without a second `action_executed`; no double-claim under 8 racing workers; `/health` and `/ready` fields; alerts (a)/(b)/(c) fire and clear.
- `backend/tests/test_postgres_persistence.py`: 6 tests against Neon PostgreSQL (schema `chabagan_test`), covering the shared store between two containers, persistence across restart, and idempotency rows.
- `TESTING.md` → "Chunk 3A", "Chunk 3B" (failover walkthrough)
