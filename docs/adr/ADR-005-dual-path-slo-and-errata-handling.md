# ADR-005: Dual-path SLI, Section 17 errata handling and the 72 h R8 evaluator

- **Status:** Accepted (2026-12)
- **Requirement:** R1, R3, R8, Section 17 (corrected readings)
- **Deciders:** Team IdeaX

## Context

- **Where the SLO is measured:** what users feel is measured at `gateway-edge`, not at each internal service. Raw error counts over-state the burn. Canary traffic, mesh-local rate-limit rejections and retried attempts must be excluded, and judges must see what each exclusion removed.
- **Two telemetry shapes:** Part I ships per-request `request_observations` and windowed `metric_series`. An SLI computed from only one can hide a disagreement.
- **Errata:** Section 17 corrects some Part I numbers. The Part I fixtures keep the original values with an `errata` note, and `fixtures/corrected/` holds the corrected version.
- **Part II (R8):** 72 h of 1-minute counters, with counter resets, scrape gaps, a merchant failing inside a healthy aggregate, a low-traffic route, and latency objectives.
- **Live edits:** judges will edit the objective and exclusions live and expect a recompute without a code change or re-ingest.

## Decision

### 1. Dual-path SLI at the edge (R1)

The SLI is computed for the `edge_path: true` service (`payments-api`, `measured_at: gateway-edge`) from **both** `request_observations` and `metric_series`. Both are shown side by side (Observe tab: exclusion breakdown table for each source).

- Each exclusion in `config/slo.yaml` (`canary-route`, `mesh-local-rate-limit`, `retried-attempt`) reports its **removed count** and the **SLI without that exclusion**.
- The result separates raw from user-visible error rate. Retry amplification is shown too.
- **Edge vs off-edge:** `fx-rates-service` is on the edge path, but `fx-rates-cache` is off-edge (internal metrics only) and never counts toward the user-visible SLI. `GET /services` labels every service with its `reporting` role.

### 2. Four-tier multi-window burn rate (R1, R3)

```yaml
burn_rate_ladder:
  - { tier: 1, long: 1h,  short: 5m,  factor: 14.4 }
  - { tier: 2, long: 6h,  short: 30m, factor: 6 }
  - { tier: 3, long: 1d,  short: 2h,  factor: 3 }
  - { tier: 4, long: 3d,  short: 6h,  factor: 1 }
```

- A tier fires only when **both** its long and short windows burn at or above the factor.
- `history_assumption: sustained | clean` states how windows longer than the observed data are filled (Section 17 item 5). It is shown, not hidden.
- Severity: user-visible burn ≥ `severity.sev1_burn_factor` (14.4) is SEV-1.

### 3. Configuration is data, re-read live

`SloConfigProvider` reloads `config/slo.yaml` on every request.

- `PUT /slo` applies a validated runtime override (objective, exclusions, ladder, `history_assumption`) and **recomputes every stored incident** from stored data (`recomputed_incidents`).
- `GET /slo` shows the active `source`. An invalid value is a 422 `INVALID_CONFIG` that names the field.
- `GET /slo/export?format=openslo|prometheus` renders the live objectives as OpenSLO documents or Prometheus recording and alerting rules (`advanced_slo.export_openslo`, `export_prometheus_rules`).

### 4. Errata: corrected readings by default

- `FIXTURE_READING=corrected` (default) reads `fixtures/corrected/` (Section 17 values). `?reading=part1` reads the Part I files.
- `?reading=advanced` reads Part II I–Q, and `?reading=variant` reads the variants.
- The scenario ref (`corrected/A`, `advanced/I`) is stored on the incident, so a replay always uses the same reading.

Expected corrected results (fresh API, `TESTING.md`):

| Scenario | User-visible errors / total | Burn | Severity | Decision |
|---|---|---|---|---|
| A | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED `DestinationRule/ledger-service` maxConnections 200 → 20 |
| B | 18 / 25758 | 0.7x | SEV-2 | ATTRIBUTED canary v41 → v42 |
| C | 105 / 21000 | 5x | SEV-2 | ATTRIBUTED `EnvoyFilter/gateway-local-ratelimit` 150 → 70 |
| D | 1200 / 30000 | 40x | SEV-1 | NEEDS_REVIEW (retry change only correlated) |
| E | 12 / 30000 | 0.4x | SEV-2 | NEEDS_REVIEW (one pod) |
| F | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED, emergency change |
| G | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED |
| H | 19704 / 30000 | 657x | SEV-1 | ATTRIBUTED, maxConnections 20 → 0 (applied remediation) |

### 5. The 72 h R8 evaluator (`backend/core/engines/advanced_slo.py`)

Thresholds live under `advanced:` in `config/slo.yaml` and are re-read per request.

- **Availability:** totals from `reporter=destination`, plus source-reported 5xx for the edge. Per-pod and per-route series are breakdowns only, never added to totals (no double counting).
- **Counter resets:** a pod restart is detected and stitched, never read as a negative rate (`counter_resets`).
- **No-data:** a 2-minute scrape gap raises a `no_data_alerts` entry. A gap is not counted as "good".
- **Per-merchant:** a merchant at ≥ 50 % errors (min 20 events, 2 h) is flagged with `hidden_in_aggregate: true`.
- **Low traffic:** under 100 events per hour is reported, not paged (the payout route).
- **Latency:** 0.99 under 300 ms per route, breaching in **every** alert window at ≥ 2x. Scenario N is SEV-2 with `latency_firing_routes` set and `availability_firing: false`.
- **Onset and alert storm:** the first sustained 3x minute marks onset. Alerts within 120 s collapse into one incident (Scenario O: 15 alerts → 1 incident).

## Consequences

- **+** A disagreement between the request path and the metric path is visible, not averaged away.
- **+** Judges can change the objective, turn an exclusion off, or switch `history_assumption`, and watch the burn, tiers and severity move with no restart.
- **+** Errata never hard-code an answer. The reading is an explicit, stored input.
- **−** A `PUT /slo` override is held in memory per instance. A restart returns to `config/slo.yaml`, and with two instances each must be sent the PUT (or edit the file). Editing the file is the shared, durable path.

## Alternatives rejected

- **One SLI from metrics only:** cannot show per-exclusion counts from request-level fields such as `attempt_number` or `is_canary`.
- **Hard-coding Section 17 numbers:** breaks when judges regenerate fixtures with a new `--seed`.

## Evidence

- `backend/tests/test_wave1_acceptance.py`: A–H acceptance on corrected readings, live SLO edit, exclusion breakdown
- `backend/tests/test_wave3c_advanced.py`: I–Q, counter reset, no-data, merchant, low traffic, latency, OpenSLO and Prometheus export
- `TESTING.md` → "Live SLO edit", "Chunk 3C"
