# CHA-BAGAN OPS AI — 22-Hour Execution Plan

## Wave 1 (Now – 4:00 PM | Checkpoint 1)
- Core Hexagonal domain (`backend/core/`), Ports, Section 9 State Machine, R1 (SLI + exclusions + 4-tier burn rate), R2 (Attribution + decline), R3 (Blast radius + severity).
- `fixture_adapter.py` (request path + metric path on `fixtures/corrected/`) + `rules_adapter.py` + `llm_adapter.py` + `fault_adapter.py`.
- FastAPI driving routes (`/services`, `/slo`, `/observations`, `/incidents`, `/scenarios/{id}/run`, `/health`, `/ready`) + `test_architecture.py`.
- React Vite UI shell with 1-click Role Switcher, Scenario Replay (A–E), and live SLO editor.

## Wave 2 (4:00 PM – 10:00 PM | Checkpoint 2)
- R4–R6 (7-guard Chain of Responsibility safety gate, ordered recovery ladder, idempotent execution + replay suppression, verification + human closure) for Scenarios F–H.
- R15–R16 (Bounded Agent trajectory viewer, L0–L3 autonomy toggle, Kill Switch, Scenario Q prompt-injection flagger, Scenario R fault adapter).
- R17 (2 FastAPI instances :8001/:8002 behind `stack/lb/nginx.conf` :8080 + separate `backend/worker/` + shared Postgres outbox).

## Wave 3 (10:00 PM – 6:00 AM | Part II Depth & Docs)
- R8–R12 (72h evaluator, latency/per-merchant SLI, 4 change sources, Git PR Saga, metastable retry storm) for Scenarios I–P.
- R7 + R13 (OTel Collector stack + 3 alerts from 14B + meta-telemetry) + R14 (calibration + operator correction reuse).
- 5 ADRs + C4 diagram in `docs/`. Hard Feature Freeze at 6:00 AM.

## Wave 4 (6:00 AM – 8:00 AM | Code Freeze)
- Execute full `TESTING.md` checklist across Scenarios A–R, chaos tests, and final commit before 8:00 AM.
