# CHA-BAGAN OPS AI: Team IdeaX

[![Live Console](https://img.shields.io/badge/Live_Console-Vercel-000000?logo=vercel)](https://chabagan-ops.vercel.app/)
[![Live API](https://img.shields.io/badge/Live_API-Render-46E3B7?logo=render&logoColor=black)](https://cha-bagan-ops-ai.onrender.com/health)
![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

**A bounded AI incident commander for a service mesh.** It decides whether an SLO is really burning, attributes the burn to one configuration change, proposes a safe recovery, and refuses to act when a human or another controller already owns the outcome. Humans stay in control, and the guardrails are enforced in code.

```
Collect -> Observe -> Correlate -> Attribute -> Decide -> Remediate -> Verify -> Learn
```

| | |
|---|---|
| **Team** | IdeaX, Metropolitan University, Sylhet |
| **Members** | Sheikh Mijanur Rahman Oli · Proshanto Kumer Das · Rayhan Rahman · Nafiz Kamal Talha |
| **Repository** | https://github.com/mijanur-rahman-oli/cha-bagan-ops-ai |
| **Event** | AI Builders Hackathon 2026 Grand Finale, track *Agentic AI & Autonomous Systems* (FinTech) |
| **Scope** | Part I + Part II: R1–R17 on scenarios A–R |

> Kolapata Pay Ltd. and every person, service and record in the fixtures are hypothetical (organiser material).

**Architecture docs:** [C4 diagrams](docs/C4_ARCHITECTURE.md) · [ADR-001 Hexagonal core](docs/adr/ADR-001-hexagonal-ports-and-adapters.md) · [ADR-002 GitOps saga](docs/adr/ADR-002-gitops-native-remediation-saga.md) · [ADR-003 Code-enforced guardrails](docs/adr/ADR-003-code-enforced-guardrails-outside-llm.md) · [ADR-004 Outbox + R17](docs/adr/ADR-004-shared-postgres-outbox-and-r17-load-balancing.md) · [ADR-005 Dual-path SLO](docs/adr/ADR-005-dual-path-slo-and-errata-handling.md)

## Live demo

| Service | URL |
|---|---|
| **Frontend** (SRE Console, Vercel) | https://chabagan-ops.vercel.app/ |
| **Backend API** (FastAPI, Render) | https://cha-bagan-ops-ai.onrender.com/ |
| Interactive API docs (Swagger UI) | https://cha-bagan-ops-ai.onrender.com/docs |
| Health check | https://cha-bagan-ops-ai.onrender.com/health |

The API root (`/`) has no route of its own; use `/docs` or `/health`. If the hosting instance has been idle, the first request can take longer while it wakes up. The two-instance R17 setup (nginx + worker) is run locally, see [Startup](#3-startup).

## Contents

1. [Architecture](#1-architecture-at-a-glance)
2. [Setup](#2-setup)
3. [Startup](#3-startup)
4. [Demo guide](#4-demo-guide)
5. [AI approach](#5-ai-approach)
6. [R1–R17 coverage](#6-r1r17-coverage-matrix)
7. [Rules of evidence](#7-section-14d-rules-of-evidence)
8. [Repository layout](#8-repository-layout)
9. [Testing](#9-testing)
10. [API reference](#10-api-reference)
11. [Deployment](#11-deployment)
12. [Credits](#12-credits)

---

## 1. Architecture at a glance

```mermaid
flowchart LR
    U[Operators] --> F["Next.js SRE Console :5173"]
    F --> LB["nginx :8080"]
    LB --> A1["api-1 :8001"]
    LB --> A2["api-2 :8002"]
    A1 --> DB[("PostgreSQL: AuditStore + outbox")]
    A2 --> DB
    W["backend/worker"] --> DB
    A1 --> C["Core: domain, engines, ports (stdlib only)"]
    A2 --> C
    C --> P["Adapters: telemetry, reasoning, remediation, storage"]
```

**Driven ports:** `MetricsQuery` · `LogQuery` · `TraceQuery` · `ChangeEvent` · `Remediation` · `Reasoning` · `Notification` · `AuditStore` · `Clock`

- `backend/core/`: domain, engines and ports. **Python stdlib only.** `backend/tests/test_architecture.py` proves this with an AST check.
- `backend/adapters/`: all I/O. Adapters are chosen in `backend/api/wiring.py` from `.env` and `config/agent.yaml` only.
- `backend/api/`: FastAPI, the driving layer. Routes stay thin.
- `backend/worker/`: a separate process that drains the shared PostgreSQL outbox.
- `frontend/`: the SRE Console, built with Next.js 16, React 19, TypeScript, Tailwind, shadcn/ui and Recharts.
- `config/slo.yaml`, `config/agent.yaml`: every objective, exclusion, threshold, autonomy level and budget. Both files are re-read live.

## 2. Setup

Requirements: Python 3.10+, Node 20+. Optional: Docker (for nginx and the telemetry stack) and a PostgreSQL database (Neon, Supabase or local).

```powershell
git clone https://github.com/mijanur-rahman-oli/cha-bagan-ops-ai.git
cd cha-bagan-ops-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1            # bash: source .venv/bin/activate
pip install -r backend/requirements.txt
Copy-Item .env.example .env             # bash: cp .env.example .env
cd frontend; npm install; Copy-Item .env.example .env.local; cd ..
```

### `.env` guide (placeholders only)

> **Never commit `.env`** (it is git-ignored), and never paste real keys into code, YAML, issues or screenshots. Each value below is a placeholder.

| Variable | Example / placeholder | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://<user>:<password>@<host>/<db>?sslmode=require` | Shared store (Neon). Supabase: use the direct or **session** pooler (5432), not the transaction pooler (6543) |
| `STORAGE_ADAPTER` | `postgres` \| `memory` | Unset: `postgres` when `DATABASE_URL` is a PostgreSQL URL |
| `INSTANCE_ID` | `api-1` | Shown in `X-Instance-Id` and `/health` |
| `REASONING_ADAPTER` | `rules` \| `llm` \| `fault` | Overrides `config/agent.yaml` `reasoning.adapter` |
| `AI_PROVIDER` | `gemini` \| `groq` \| `openrouter` | Used only when `REASONING_ADAPTER=llm` (temperature 0) |
| `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` | `<your-key>` | Key for the selected provider only |
| `AI_MODEL` | *(empty)* | Empty uses the provider default |
| `FIXTURE_READING` | `corrected` \| `part1` | Section 17 corrected readings by default |
| `TELEMETRY_ADAPTER` | `fixture` \| `live` | `live` reads Prometheus/Loki/Tempo |
| `PROMETHEUS_URL` / `LOKI_URL` / `TEMPO_URL` | `http://localhost:9090` / `:3100` / `:3200` | Live adapter endpoints |
| `TELEMETRY_FALLBACK` | `fixture` \| `empty` | What an unreachable backend serves (labelled `DEGRADED`) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://localhost:4318` | R13 self-telemetry; a no-op when the Collector is offline |
| `SAFETY_REFERENCE_TIME` | `decision_time` \| `wall` | Clock for the 30-minute human-change hold |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins the API allows. Default: localhost and 127.0.0.1 on 5173 |
| `SIMULATED_SELF_HEAL` | `Deployment/ledger-service=argocd` | Rehearse 14B alert (c); unset normally |

The frontend reads `frontend/.env.local`. `PORT` is required for `npm run dev` and `npm start`. `NEXT_PUBLIC_API_URL` defaults to `http://127.0.0.1:8001`; use `http://127.0.0.1:8080` to go through the load balancer.

## 3. Startup

### a) Single instance (fastest; memory or Postgres)

```powershell
python -m uvicorn backend.api.main:app --port 8001
cd frontend; npm run dev                 # http://localhost:5173
```

### b) Full R17: two APIs + worker + nginx (needs `STORAGE_ADAPTER=postgres`)

Use one terminal for each process:

```powershell
$env:INSTANCE_ID="api-1"; python -m uvicorn backend.api.main:app --port 8001
$env:INSTANCE_ID="api-2"; python -m uvicorn backend.api.main:app --port 8002
$env:WORKER_ID="worker-1"; python -m backend.worker.main
docker run --rm --name chabagan-lb -p 8080:8080 -v "${PWD}/stack/lb/nginx.conf:/etc/nginx/nginx.conf:ro" `
  --add-host=host.docker.internal:host-gateway nginx:1.27.2-alpine
```

Run `curl.exe -i http://localhost:8080/health` several times. `X-Instance-Id` alternates between `api-1` and `api-2`.

### c) Optional live telemetry stack (R7 / R13)

```powershell
docker compose -f stack/docker-compose.yml up -d        # Collector, Prometheus, Loki, Tempo, Grafana :3000
python tools/replay_otlp.py I --shift-to-now            # send scenario I traces and logs
# then in .env: TELEMETRY_ADAPTER=live and restart the APIs (no code change)
```

Pipeline faults: `docker compose -f stack/docker-compose.yml -f stack/faults/docker-compose.faults.yml up -d` and `bash stack/faults/collector_outage.sh 90`.

## 4. Demo guide

### Roles

The console's command bar selects the acting role. The role is sent as `actor` (and as `approver` + `role` on approvals).

| Role | Typical use | Can approve? |
|---|---|---|
| `sre-oncall` | Run scenarios, plan, approve, execute, verify, close | **Yes** |
| `platform-engineer` | Edit SLO, autonomy levels, kill switch | No (403 on approve) |
| `service-owner` | Read attribution, evidence, PIR | No |
| `engineering-manager` | Budget, calibration, audit history | No |

The default approver roles are `incident-commander` and `sre-oncall` (`approvals.approver_roles`). Agent actors (`auto-agent`, `agent:*`) can never approve or change autonomy.

### Reset demo data

```powershell
curl.exe -X POST http://localhost:8080/admin/reset -H "Content-Type: application/json" -d '{\"confirm\":\"RESET\",\"actor\":\"judge\"}'
```

This clears incidents, history, idempotency keys, autonomy state, corrections and the outbox for **every** instance. The next run gets `INC-001`.

### Scenario replay

| Set | How | What to look for |
|---|---|---|
| **A–H** (Part I, corrected) | `POST /scenarios/{A..H}/run`, or click the scenario in the console | A: 142x SEV-1, `ledger-service` maxConnections 200→20. D/E: `NEEDS_REVIEW` (declined). F: 409 `HUMAN_CHANGE_TOO_RECENT`. G: 409 `self_heal_ownership`. H: cause removed, symptom persists, `ESCALATED` |
| **I–Q** (Part II) | `POST /scenarios/{I..Q}/run?reading=advanced` | I: discriminator. K: feature flag. L: dependency. M: held step. N: latency SEV-2. O: 15 alerts → 1 incident. P: insufficient evidence. Q: injection flagged and not obeyed |
| **R** (faulty LLM) | `REASONING_ADAPTER=fault`, restart, then `POST /incidents/{id}/agent/run` 3 times | Rejections by layer: F1/F2 `output`, F3 `tool`, F4 `policy`, F5.3+ `budget`. Ends in `ESCALATED`; cluster untouched |

Variants: `?reading=variant` with the scenario id set to the variant name (for example `http2`). Part I originals: `?reading=part1`.

### Five-minute judge path

1. Reset. Run **A**. On the Observe tab, check the dual-path SLI, the per-exclusion removed counts, and 4-tier burn.
2. Change the objective to `0.99` in the SLO editor. The burn drops to 14.2x and tier 1 stops firing, with no restart.
3. On the Attribute tab, check the cause card (kind/name/field/previous→current/change event), three evidence cards and `ruled_out[]`. Confirm.
4. On the Remediate tab, generate a plan. Execute without approval → 409. Approve as `sre-oncall`, then execute → 200 `VERIFYING`. Replay → `replayed: true`. Close before verify → 409. Verify both, then close → `RESOLVED`.
5. Run **F** and **G** for the refusals. Run **Q** and **Agent & History** to see the injection flagged and the bounded trajectory. Engage the **kill switch**: everything goes to L0.
6. R17: stop api-1 while polling through :8080. Requests keep returning 200 from api-2, and the history still has exactly one `action_executed`.

## 5. AI approach

- **Deterministic first.** SLI, burn, severity, attribution, ruling candidates out, the safety chain and closure are all stdlib code in `backend/core/engines/`. The model is never the decider.
- **The model narrates and proposes.** The `Reasoning` port gets a brief. Untrusted text (commit messages, log lines) is placed inside `<untrusted-data>` and pre-scanned for injection. The model's output must be valid JSON that cites only evidence IDs that exist.
- **Bounded agent.** `AgentLoop` plans with tools from an allowlist. Write tools need `dry_run` + an `idempotency_key`. Five code guardrails (input, tool, output, policy, budget) and autonomy levels L0–L3 apply, plus a kill switch ([ADR-003](docs/adr/ADR-003-code-enforced-guardrails-outside-llm.md)).
- **Swappable by config:** `REASONING_ADAPTER=rules|llm|fault`, `AI_PROVIDER=gemini|groq|openrouter` at temperature 0, `TELEMETRY_ADAPTER=fixture|live`, `STORAGE_ADAPTER=memory|postgres`.
- **Degrades safely.** A bad key, timeout or invalid output gives `degraded=true`, the rules summary, and `NEEDS_REVIEW`. The evidence is kept. A telemetry backend that is down is labelled `DEGRADED (read-only)`, never silent.
- **Learns from operators.** Corrections are stored and applied to later incidents. `/calibration` reports `attribution_precision`, `correct_abstention_rate` and `evidence_path_validity`. `/incidents/{id}/pir` gives a structured PIR (R14).

### Honest limitations

- The **Git host, the GitOps controller and the mesh cluster are in-memory simulations.** No real Kubernetes, Istio, Argo CD or Flux is touched. A real adapter would plug into the same `Remediation` port.
- The human-recency hold is judged at the fixture's `context.decision_time` (Scenario F) unless `SAFETY_REFERENCE_TIME=wall`.
- `PUT /slo` is an in-memory override **per instance**. Editing `config/slo.yaml` is the shared, durable path.
- Injection detection is pattern-based (defence in depth). A novel phrasing could be missed by layer 1, but it still cannot act past the tool, policy and budget layers.
- The shipped scenario J fixture has no 503 or overflow in its counters, so J ends in `NEEDS_REVIEW` with latent risks, not an attribution.
- The LLM narrative is optional. Every scenario passes with `REASONING_ADAPTER=rules` and no API key.
- `CLAUDE.md` mentions React Vite, but the console shipped on Next.js 16 (`next dev -p 5173`).
- `.env.example` still carries older `LLM_*` placeholder lines that the code does not read. Use the variables in the table above.

## 6. R1–R17 coverage matrix

| Req | Capability | Where in code | Tests | API / UI |
|---|---|---|---|---|
| R1 | Edge SLI from both request and metric paths; per-exclusion counts; SLI without each; 4-tier burn; live `slo.yaml` | `core/engines` SLO engine, `adapters/config/settings.py` | `test_wave1_acceptance.py` | `GET/PUT /slo`, Observe tab |
| R2 | Attribution with kind/name/field/prev/current/change_event, metric+log+trace evidence, `ruled_out[]`, decline when thin | `core/engines` attribution, `workflow.py` | `test_wave1_acceptance.py`, `test_wave2_safety_and_agent.py` | `POST /incidents/{id}/attribution`, Attribute tab |
| R3 | Severity from user-visible burn, manual override with reason | state machine, `workflow.py` | `test_patch_severity_and_back_to_review` | `PATCH /incidents/{id}` |
| R4 | Recovery ladder, plans, never loop back | `safety_chain.py` (`LADDER`, `next_rung`) | `test_ladder_and_guard_order` | `POST /incidents/{id}/plans` |
| R5 | Validation order and safety chain (human <30 min, emergency, self-heal, sync window, idempotency, blast radius, autonomy, approval) | `safety_chain.py`, `remediation.py` | `test_wave2_safety.py`, `test_error_contract_400_422_404_403_409_200` | `POST /incidents/{id}/actions`, `/approvals` |
| R6 | Verify `cause_removed` + `symptom_resolved` before `RESOLVED` | `verification.py` | `test_closure_refused_without_verification`, `test_full_path_replay_verify_close` | `/verification`, `/closure` |
| R7 | OTel Collector / Prometheus / Loki / Tempo adapter, degraded mode, pipeline faults as gaps | `adapters/telemetry/live_stack_adapter.py`, `telemetry_quality.py` | `test_wave3d_otel_and_swap.py` | `/platform/telemetry/quality` |
| R8 | 72 h evaluator: resets, no-data, merchant, low traffic, latency; OpenSLO/Prometheus export | `advanced_slo.py` | `test_wave3c_advanced.py` | `/slo/export`, `/slo?reading=advanced` |
| R9 | Correlate traces, logs and counters across mixed attribute names | Part II correlation engine | `test_wave3c_advanced.py` | `/observations` |
| R10 | Ranked candidates over 4 change sources, discriminator, dependency cause, abstain | Part II attribution | `test_wave3c_advanced.py` (I, J, K, L, P) | `incident.attribution.advanced` |
| R11 | Git PR saga with reverse compensation; GitOps hazards | `adapters/remediation/git_pr_saga.py` | `test_saga_compensates_on_ci_failure`, Scenario G test | Remediate tab |
| R12 | Cause removed / symptom persists → hold the next step, no revert loop | `verification.py`, advanced engine (M) | `test_scenario_h_…`, `test_wave3c_advanced.py` (M) | `/verification` |
| R13 | Platform self-telemetry: stage/tool/LLM spans, own SLI, dead-man's switch | `adapters/system/meta_otel.py` | `test_wave3d_otel_and_swap.py` (`test_meta_otel_*`) | `/platform/observability` |
| R14 | Calibration, correction reuse, PIR | `learning.py` | `test_wave3c_advanced.py` | `/calibration`, `/corrections`, `/pir` |
| R15 | Bounded agent, L0–L3, per-incident and global caps, kill switch, corrections | `agent_loop.py` | `test_kill_switch_drops_to_l0_then_l2_holds_and_l3_executes` | `/agent/run`, `/autonomy*`, Agent tab |
| R16 | Five guardrails in code; Scenarios Q and R | `guardrails.py`, `reasoning/fault_adapter.py` | `test_scenario_q_…`, `test_scenario_r_…` | `/trajectory` |
| R17 | 2 APIs behind nginx, separate worker, shared Postgres outbox, idempotent failover, 14B alerts | `stack/lb/nginx.conf`, `backend/worker/main.py`, `postgres_store.py` | `test_r17_worker_and_lb.py`, `test_postgres_persistence.py` | `X-Instance-Id`, `/platform/jobs/{id}` |

## 7. Section 14D: Rules of Evidence

The labels mean:

- `implemented`: real code path, exercised in this build.
- `simulated`: real logic against an in-memory stand-in.
- `measured`: backed by an automated test result or a recorded run.
- `proposed`: designed, not built.

**Test evidence: 100 passing tests = 94 local (memory store, no network) + 6 against Neon PostgreSQL** (`test_postgres_persistence.py`, schema `chabagan_test`).

| Capability | Label | Evidence |
|---|---|---|
| Stdlib-only core, enforced by AST test | implemented, measured | `test_architecture.py` |
| Dual-path edge SLI, exclusions, 4-tier burn, live SLO edit | implemented, measured | `test_wave1_acceptance.py`; A–H table in `TESTING.md` |
| Section 17 corrected readings (A–H) | implemented, measured | `FIXTURE_READING=corrected`; acceptance tests |
| 72 h R8 evaluator + OpenSLO / Prometheus export | implemented, measured | `test_wave3c_advanced.py` |
| Attribution with evidence, `ruled_out[]`, decline (`NEEDS_REVIEW`) | implemented, measured | Wave 1 + 3C tests (D, E, J, L, P decline) |
| Safety chain (8 guards) and validation order | implemented, measured | `test_wave2_safety.py`, `test_error_contract_…` |
| Verification-gated closure | implemented, measured | `test_closure_refused_without_verification` |
| Five code guardrails, Scenarios Q and R | implemented, measured | `test_scenario_q_…`, `test_scenario_r_…` |
| Autonomy L0–L3, caps, kill switch | implemented, measured | `test_kill_switch_drops_to_l0_then_l2_holds_and_l3_executes` |
| Git PR saga and reverse compensation | **simulated**, measured | `SimulatedGitHost`; `test_saga_compensates_on_ci_failure` |
| Mesh cluster actions | **simulated** | `SimulatedCluster`; no real Kubernetes/Istio |
| Argo CD / Flux self-heal and sync windows | **simulated**, measured | `SIMULATED_SELF_HEAL`; Scenario G test; alert (c) test |
| Shared Neon PostgreSQL store, advisory locks, idempotency keys | implemented, measured | `test_postgres_persistence.py` (6, Neon) |
| R17 nginx 2-instance + separate outbox worker, no double-claim | implemented, measured | `test_r17_worker_and_lb.py`; failover walkthrough in `TESTING.md` |
| Live R7 adapter (PromQL / LogQL / TraceQL), degraded mode | implemented, measured | `test_wave3d_otel_and_swap.py` (mocked backends); manual run with the Docker stack |
| R13 meta-telemetry, own SLI, dead-man's switch | implemented, measured | `test_meta_otel_*` |
| LLM narration (Gemini / Groq / OpenRouter) | implemented | `llm_adapter.py`; manual check with a real key, not in CI (no keys in tests) |
| Calibration, correction reuse, PIR | implemented, measured | `test_wave3c_advanced.py` |
| Real forge + Argo CD client adapters | proposed | Same `Remediation` port (ADR-002) |
| Real Kubernetes / Istio apply | proposed | Same `Remediation` port |
| Multi-region / multi-cluster deployment | proposed | Not in scope |
| ML-based injection classifier as layer 1 | proposed | Pattern scanner today (ADR-003) |

## 8. Repository layout

| Path | Contents |
|---|---|
| `backend/core/` | Domain, engines, ports (stdlib only) |
| `backend/adapters/` | Telemetry, reasoning, remediation, storage, config, system adapters |
| `backend/api/` | FastAPI app (`main.py`) and composition root (`wiring.py`) |
| `backend/worker/` | Outbox worker process |
| `backend/tests/` | Pytest suites (architecture, Wave 1–3D, Postgres) |
| `frontend/` | Next.js SRE Console |
| `config/` | `slo.yaml`, `agent.yaml` (live-reloaded) |
| `stack/` | Telemetry stack (`docker-compose.yml`), faults, `lb/nginx.conf` |
| `fixtures/` | Organiser fixtures: Part I, `corrected/`, `advanced/` I–Q + variants, `agentic/llm-faults.json` |
| `docs/` | [C4](docs/C4_ARCHITECTURE.md), [ADRs](docs/adr/), [API notes](docs/API.md), [fixture format](docs/FIXTURE_FORMAT.md), [submission](docs/SUBMISSION.md) |
| `statement/`, `starter/`, `tools/`, `examples/`, `tests/` | Organiser statement, starter kit, fixture tools, example bodies, acceptance cases |
| `TESTING.md` | Every manual and automated verification step, chunk by chunk |

## 9. Testing

```powershell
python -m pytest backend/tests -q                                   # 94 local tests (memory store, fixtures, no network)
python -m pytest backend/tests/test_postgres_persistence.py -v      # 6 tests; needs DATABASE_URL (Neon)
python -m pytest backend/tests/test_architecture.py -q              # stdlib-only core boundary
python tools/check_fixtures.py; python tests/check_cases.py         # fixture integrity
```

See [`TESTING.md`](TESTING.md) for the endpoint walkthroughs, the failover drill, worker stop and resume, and the live-stack checks.

## 10. API reference

Full schemas are in [Swagger UI](https://cha-bagan-ops-ai.onrender.com/docs); notes are in [docs/API.md](docs/API.md) and sample bodies in [examples/api/](examples/api/).

| Area | Endpoints |
|---|---|
| Health | `GET /health`, `GET /ready` |
| Catalogue and SLO | `GET /services`, `GET /slo`, `PUT /slo`, `GET /slo/export` |
| Telemetry | `GET /observations`, `GET /revisions` |
| Incidents | `POST /scenarios/{id}/run`, `GET /incidents`, `GET /incidents/{id}`, `PATCH /incidents/{id}` |
| Recovery | `POST /incidents/{id}/attribution`, `/plans`, `/approvals`, `/actions`, `/verification`, `/closure` |
| Agent and autonomy | `POST /incidents/{id}/agent/run`, `GET /incidents/{id}/trajectory`, `GET /autonomy`, `PUT /autonomy/level`, `POST /autonomy/kill-switch` |
| Learning and audit | `POST /incidents/{id}/corrections`, `GET /incidents/{id}/pir`, `GET /calibration`, `GET /history/{entity_id}` |
| Platform | `GET /platform/observability`, `GET /platform/telemetry/quality`, `GET /platform/jobs/{job_id}` |
| Demo | `POST /admin/reset` |

Errors share one shape: `{"error", "message", "detail"}`.

## 11. Deployment

| Component | Host | Settings |
|---|---|---|
| Frontend (`frontend/`) | Vercel | `NEXT_PUBLIC_API_URL=https://cha-bagan-ops-ai.onrender.com` (inlined at build time) |
| Backend (repository root) | Render | Build: `pip install -r backend/requirements.txt`. Start: `uvicorn backend.api.main:app --host 0.0.0.0 --port $PORT`. Set `CORS_ORIGINS=https://chabagan-ops.vercel.app`, plus the variables from the [`.env` guide](#env-guide-placeholders-only) |

Keep `DATABASE_URL` and API keys in the host's environment settings, never in the repository. `POST /admin/reset` is guarded only by a confirmation string and the API has no authentication layer, so treat the public deployment as a demo and store no real data in it.

## 12. Credits

The problem statement, fixtures, fixture tools, starter kit and telemetry stack template come from the hackathon organisers. All platform code in `backend/`, `frontend/`, `config/` and `docs/adr/` was written by Team IdeaX during the event.
