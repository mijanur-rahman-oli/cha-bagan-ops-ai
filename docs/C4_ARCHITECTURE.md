# C4 Architecture: CHA-BAGAN OPS AI

This page shows the system at two C4 levels: context and container. Design reasons are in the ADRs:

- [ADR-001](adr/ADR-001-hexagonal-ports-and-adapters.md): ports and adapters
- [ADR-002](adr/ADR-002-gitops-native-remediation-saga.md): GitOps saga
- [ADR-003](adr/ADR-003-code-enforced-guardrails-outside-llm.md): guardrails
- [ADR-004](adr/ADR-004-shared-postgres-outbox-and-r17-load-balancing.md): R17 load balancing and outbox
- [ADR-005](adr/ADR-005-dual-path-slo-and-errata-handling.md): SLO

Time rule: every timestamp is stored in UTC and displayed in Bangladesh Standard Time (UTC+6).

## Level 1: System context

```mermaid
C4Context
  title System Context: CHA-BAGAN OPS AI (Kolapata Pay, hypothetical)

  Person(oncall, "SRE on-call", "Runs scenarios, approves actions, verifies and closes")
  Person(platform, "Platform engineer", "Owns mesh config, edits SLO and autonomy")
  Person(owner, "Service owner", "Reads attribution and PIR for their service")
  Person(manager, "Engineering manager", "Reads budget, calibration and audit trail")

  System(ops, "CHA-BAGAN OPS AI", "Bounded AI incident commander: Collect, Observe, Correlate, Attribute, Decide, Remediate, Verify, Learn")

  System_Ext(git, "Git + GitOps controller", "infra/mesh repo; Argo CD / Flux with self-heal (simulated)")
  System_Ext(mesh, "Service mesh cluster", "Istio DestinationRules, EnvoyFilters (simulated cluster)")
  System_Ext(telemetry, "Telemetry stack", "OTel Collector, Prometheus, Loki, Tempo (or shipped fixtures)")
  System_Ext(llm, "LLM provider", "Gemini / Groq / OpenRouter, temperature 0 (optional)")
  SystemDb_Ext(neon, "Neon PostgreSQL", "Shared AuditStore and outbox")

  Rel(oncall, ops, "Uses", "HTTPS")
  Rel(platform, ops, "Configures", "HTTPS")
  Rel(owner, ops, "Reviews", "HTTPS")
  Rel(manager, ops, "Audits", "HTTPS")
  Rel(ops, telemetry, "Queries metrics, logs, traces", "PromQL / LogQL / TraceQL")
  Rel(ops, git, "Opens revert PRs", "Git PR saga")
  Rel(ops, mesh, "Applies unowned-path actions", "cluster channel")
  Rel(ops, llm, "Asks for a narrative", "HTTPS, untrusted-data framed")
  Rel(ops, neon, "Reads/writes state", "psycopg")
  Rel(git, mesh, "Syncs / self-heals", "GitOps")
```

## Level 2: Containers

```mermaid
C4Container
  title Containers: CHA-BAGAN OPS AI

  Person(ops_user, "Operators", "sre-oncall, platform-engineer, service-owner, engineering-manager")

  System_Boundary(platform, "CHA-BAGAN OPS AI") {
    Container(console, "SRE Console", "Next.js, React, TypeScript, Tailwind, shadcn/ui, Recharts", "Observe, Attribute, Remediate, Agent & History tabs; :5173")
    Container(lb, "Load balancer", "nginx 1.27", ":8080, passive health checks, retries on other instance")
    Container(api1, "api-1", "FastAPI + stdlib core", ":8001, INSTANCE_ID=api-1")
    Container(api2, "api-2", "FastAPI + stdlib core", ":8002, INSTANCE_ID=api-2")
    Container(worker, "Outbox worker", "Python process", "python -m backend.worker.main; FOR UPDATE SKIP LOCKED")
    Container(reasoning, "Reasoning port", "Adapter", "rules | llm | fault (REASONING_ADAPTER)")
  }

  ContainerDb(pg, "Neon PostgreSQL", "PostgreSQL", "incidents, history_events, idempotency_keys, autonomy_state, outbox_jobs, worker_heartbeat")

  System_Boundary(obs, "Telemetry stack (optional, docker compose)") {
    Container(otel, "OTel Collector", "OTLP", ":4317 / :4318")
    ContainerDb(prom, "Prometheus", "TSDB", ":9090")
    ContainerDb(loki, "Loki", "Logs", ":3100")
    ContainerDb(tempo, "Tempo", "Traces", ":3200")
  }

  System_Ext(llmext, "LLM provider", "Gemini / Groq / OpenRouter")

  Rel(ops_user, console, "Uses", "HTTPS")
  Rel(console, lb, "REST calls", "JSON/HTTP")
  Rel(lb, api1, "Round robin", "HTTP")
  Rel(lb, api2, "Round robin", "HTTP")
  Rel(api1, pg, "AuditStore + enqueue", "psycopg, advisory locks")
  Rel(api2, pg, "AuditStore + enqueue", "psycopg, advisory locks")
  Rel(worker, pg, "Claim jobs, heartbeat", "psycopg")
  Rel(api1, reasoning, "explain(brief)")
  Rel(api2, reasoning, "explain(brief)")
  Rel(worker, reasoning, "explain(brief)")
  Rel(reasoning, llmext, "llm adapter only", "HTTPS")
  Rel(api1, prom, "MetricsQuery", "PromQL")
  Rel(api1, loki, "LogQuery", "LogQL")
  Rel(api1, tempo, "TraceQuery", "TraceQL")
  Rel(api1, otel, "Self-telemetry (R13)", "OTLP/HTTP")
  Rel(otel, prom, "metrics")
  Rel(otel, loki, "logs")
  Rel(otel, tempo, "traces")
```

api-2 and the worker use the same telemetry and OTel links as api-1. They are left out above to keep the diagram readable.

## Same containers as a flowchart

Some renderers draw C4 Mermaid poorly. This flowchart shows the same containers.

```mermaid
flowchart LR
  U["Operators<br/>sre-oncall · platform-engineer<br/>service-owner · engineering-manager"]
  C["Next.js SRE Console<br/>:5173"]
  LB["nginx load balancer<br/>:8080"]
  A1["FastAPI api-1<br/>:8001"]
  A2["FastAPI api-2<br/>:8002"]
  W["Outbox worker<br/>backend/worker"]
  PG[("Neon PostgreSQL<br/>AuditStore + outbox")]
  R{{"Reasoning port<br/>rules | llm | fault"}}
  LLM["LLM provider<br/>gemini | groq | openrouter"]
  subgraph OBS["Telemetry stack (optional)"]
    OT["OTel Collector :4318"]
    P[("Prometheus :9090")]
    L[("Loki :3100")]
    T[("Tempo :3200")]
  end
  subgraph REM["Remediation port"]
    G["Git PR saga<br/>(gitops)"]
    K["Simulated cluster<br/>(cluster)"]
  end

  U --> C --> LB
  LB --> A1 & A2
  A1 & A2 -- "enqueue 202" --> PG
  W -- "SKIP LOCKED claim" --> PG
  A1 & A2 & W --> R
  R -. "llm only" .-> LLM
  A1 & A2 & W --> P & L & T
  A1 & A2 & W -- "R13 spans" --> OT
  OT --> P & L & T
  A1 & A2 & W --> G & K
  G -. "Argo CD / Flux sync" .-> K
```

## Container to code

| Container | Code | Swapped by |
|---|---|---|
| SRE Console | `frontend/` (`npm run dev`, port 5173) | `NEXT_PUBLIC_API_URL` |
| Load balancer | `stack/lb/nginx.conf` | upstream list |
| API instances | `backend/api/main.py`, composition root `backend/api/wiring.py` | `INSTANCE_ID`, port |
| Worker | `backend/worker/main.py` | `WORKER_ID`, `WORKER_POLL_SECONDS` |
| Domain core (inside API and worker) | `backend/core/` (stdlib only, `test_architecture.py`) | none, never swapped |
| AuditStore + outbox | `backend/adapters/storage/postgres_store.py`, `memory_store.py` | `STORAGE_ADAPTER`, `DATABASE_URL` |
| Telemetry ports | `backend/adapters/telemetry/fixture_adapter.py`, `live_stack_adapter.py` | `TELEMETRY_ADAPTER` |
| Reasoning port | `backend/adapters/reasoning/{rules,llm,fault}_adapter.py` | `REASONING_ADAPTER`, `AI_PROVIDER` |
| Remediation port | `backend/adapters/remediation/{router,git_pr_saga,simulated_cluster}.py` | request `channel` |
| Self-telemetry | `backend/adapters/system/meta_otel.py` | `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_SDK_DISABLED` |
| Telemetry stack | `stack/docker-compose.yml` (+ `stack/faults/`) | none |
