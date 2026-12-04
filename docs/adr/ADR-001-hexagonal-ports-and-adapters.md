# ADR-001: Hexagonal ports and adapters, with a stdlib-only core

- **Status:** Accepted (2026-12)
- **Requirement:** Section 19 (mandatory architecture), R7, R13
- **Deciders:** Team IdeaX

## Context

The platform must decide SLO burn, attribution, remediation safety and closure. The rules must be the same whether:

- telemetry comes from shipped fixtures or a live Prometheus/Loki/Tempo stack;
- reasoning is deterministic rules, a hosted LLM, or a deliberately faulty model;
- state lives in memory or in a shared PostgreSQL database.

Judges must be able to swap any of these by configuration, and the safety logic must never depend on a framework or a vendor SDK.

## Decision

`backend/core/` holds the domain, the engines and the port definitions. It imports **only the Python standard library and itself**. Everything with I/O is an adapter in `backend/adapters/`. Adapters are chosen in one composition root, `backend/api/wiring.py` `build()`. The API (`backend/api/`) and the worker (`backend/worker/`) share that root.

### Driven ports (`backend/core/ports/driven.py`)

| Port | Methods | Adapters |
|---|---|---|
| `MetricsQuery` | `scenario`, `observations`, `series`, `counters` | `telemetry/fixture_adapter.py`, `telemetry/live_stack_adapter.py` (PromQL) |
| `LogQuery` | `logs` | fixture, live (LogQL on Loki) |
| `TraceQuery` | `spans` | fixture, live (TraceQL on Tempo) |
| `ChangeEvent` | `revisions`, `change_events` | fixture, live (git, gitops, k8s_audit, feature_flag) |
| `Remediation` | `execute(action, idempotency_key, dry_run)`, `undo` | `remediation/router.py` over `simulated_cluster.py` (channel `cluster`) and `git_pr_saga.py` (channel `gitops`) |
| `Reasoning` | `explain(ReasoningBrief) -> ReasoningOutput` | `reasoning/rules_adapter.py`, `llm_adapter.py`, `fault_adapter.py` |
| `Notification` | `notify` | `system/basic.py` `LogNotification` |
| `AuditStore` | incidents, `append_event`, `history`, `ping` (+ idempotency, outbox, autonomy state) | `storage/memory_store.py`, `storage/postgres_store.py` |
| `Clock` | `now` | `system/basic.py` `SystemClock`, fixed clocks in tests |

The driving port `IncidentCommand` (`backend/core/ports/driving.py`) is served by FastAPI routes and the outbox worker. Routes stay thin: validation order and state rules live in the core.

## How it is enforced

`backend/tests/test_architecture.py` parses every `backend/core/**/*.py` file with `ast` and fails on any import that is not:

- `backend.core.*`, or
- a module in `sys.stdlib_module_names` **and** not in the banned I/O list: `sqlite3`, `urllib`, `http`, `socket`, `ssl`, `subprocess`, `importlib`, `smtplib`, `ftplib`.

It resolves relative imports and also flags dynamic `__import__(...)` calls. So `fastapi`, `pydantic`, `sqlalchemy`, `psycopg`, `httpx`, `openai`, `google-genai` and any `backend.adapters.*` import inside the core fail CI.

## Config-only swapping

Environment variables override `config/agent.yaml`. YAML files are re-read on every call (`_agent_raw()`, `SloConfigProvider`), so policy edits apply without a restart. A change of adapter needs a process restart, but **no code change**.

| Concern | Setting | Values | Default |
|---|---|---|---|
| Reasoning | `REASONING_ADAPTER` / `reasoning.adapter` | `rules` \| `llm` \| `fault` | `rules` |
| LLM provider | `AI_PROVIDER` + `<PROVIDER>_API_KEY`, `AI_MODEL` | `gemini` \| `groq` \| `openrouter` (temperature 0) | `gemini` |
| Telemetry | `TELEMETRY_ADAPTER` / `telemetry.adapter` | `fixture` \| `live` | `fixture` |
| Storage | `STORAGE_ADAPTER` (+ `DATABASE_URL`) | `memory` \| `postgres` | `postgres` when `DATABASE_URL` is a PostgreSQL URL |
| Fixture reading | `FIXTURE_READING` | `corrected` \| `part1` | `corrected` |
| Safety reference time | `SAFETY_REFERENCE_TIME` | `decision_time` \| `wall` | `decision_time` |

R13 cross-cuts without touching the core. `MetaOtel.wrap()` wraps the telemetry adapter (tool spans) and the reasoning adapter (LLM spans) behind the **same port interface**, so the core sees no difference.

## Consequences

- **+** Safety, attribution and SLO maths can be unit-tested with no network, DB or model.
- **+** The fixture and live telemetry paths give the same verdict on the same data (R7). The rules and fault reasoning paths give the same attribution (R16).
- **+** A real forge, Argo CD client or Kubernetes API can replace the simulations by writing one adapter.
- **−** The core cannot use convenient libraries (YAML parsing, HTTP, pydantic). Adapters parse the files and hand the core plain mappings (`SafetyPolicy.from_mappings`, `AgentPolicy.from_mapping`).
- **−** Protocol conformance is structural (duck-typed). A wrong adapter signature shows up at test time, not import time.

## Alternatives rejected

- **Layered FastAPI app with services calling SQLAlchemy directly:** a faster start, but no swap and no boundary proof.
- **An LLM framework (LangChain-style) as the orchestrator:** puts control flow and guardrails inside a third-party runtime and the model loop, which is against ADR-003.

## Evidence

- `backend/tests/test_architecture.py`: `test_core_has_files`, `test_core_imports_only_stdlib_and_itself`
- `backend/tests/test_wave3d_otel_and_swap.py`: `test_config_only_telemetry_swap_runs_the_same_incident`, `test_live_adapter_over_a_running_stack_matches_fixture_answer`, `test_config_only_reasoning_swap_rules_vs_fault`
- `TESTING.md` → "Reasoning adapters" and "Chunk 3D"
