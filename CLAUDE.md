# CHA-BAGAN OPS AI — Team IdeaX

## Mandatory Architecture (Hexagonal — Section 19)
- `backend/core/` MUST use Python stdlib ONLY (ZERO FastAPI, SQLAlchemy, psycopg, httpx, openai, google-genai, or adapter imports).
- Required driven ports in `backend/core/ports/`: MetricsQuery, LogQuery, TraceQuery, ChangeEvent, Remediation, Reasoning, Notification, AuditStore, Clock.
- Adapters in `backend/adapters/` are swappable by `.env` / `config/agent.yaml` only (Reasoning ships: `rules_adapter.py`, `llm_adapter.py`, `fault_adapter.py`).
- Driving layer: `backend/api/` (FastAPI on :8001/:8002 behind `stack/lb/nginx.conf` :8080) + `backend/worker/` (separate process using shared Postgres outbox).
- Frontend: `frontend/` (React Vite + TypeScript + Tailwind + shadcn/ui + Recharts).

## Core Domain Rules
- Timestamps: store UTC, display Bangladesh Standard Time (UTC+6).
- R1/R8: Compute SLI at `gateway-edge` from BOTH `request_observations` AND `metric_series`; show per-exclusion removed counts + SLI without each exclusion; 4-tier multi-window burn rate (14.4x, 6x, 3x, 1x); load `config/slo.yaml` dynamically so judges can edit SLO/exclusions live without code changes.
- R2/R10: Attribution requires `object_kind`, `object_name`, `field`, `previous_value`, `current_value`, `change_event`, linked evidence (metric+log+trace), and `ruled_out[]`; decline (`NEEDS_REVIEW`) if evidence is thin. Never confuse `fx-rates-service` (edge) with `fx-rates-cache` (off-edge).
- R4/R5/R16: Validation order = field/type -> identifier -> idempotency -> auth/approval -> state precondition. Safety chain (code outside LLM) refuses human change <30m, emergency change, or GitOps self-heal conflict. Never close (`RESOLVED`) without `VERIFYING` both `cause_removed` and `symptom_resolved`.
- AI Provider: support `AI_PROVIDER=gemini|groq|openrouter` with `temperature=0`.

## STRICT TOKEN-SAVING RULE
- NEVER run `pytest`, `uvicorn`, `npm test`, `npm run build`, `docker`, or `curl` automatically after writing code.
- Write clean, lint-safe code and append all manual verification commands/steps to `TESTING.md`.
