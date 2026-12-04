# ADR-002: GitOps-native remediation as a compensable Git PR Saga

- **Status:** Accepted (2026-12)
- **Requirement:** R4, R5, R6, R11, Scenario G, Scenario H/M, 14B alert (c)
- **Deciders:** Team IdeaX

## Context

The mesh configuration (`infra/mesh`) is owned by a GitOps controller. `config/slo.yaml` → `safety.self_heal_controllers` declares `argocd` with `self_heal: true`. A controller with self-heal on reconciles the cluster back to Git. If the platform patches the live `DestinationRule` with a direct cluster edit:

1. the controller reverts it within one sync, so the fix silently disappears;
2. the platform may see the symptom return and "fix" it again, so two controllers fight in a loop;
3. Git, the audit source of truth, no longer describes what ran.

A multi-step change can also fail halfway: a PR is open, CI fails, or a sync is never confirmed. That must not leave Git or the cluster in a mixed state.

## Decision

Remediation goes through **two channels behind one `Remediation` port** (`backend/adapters/remediation/router.py`):

- **`gitops`** (default for owned paths): `backend/adapters/remediation/git_pr_saga.py`. A revert is a **pull request against Git**, never a live edit. The controller then syncs it.
- **`cluster`**: `simulated_cluster.py`, for paths no controller owns (for example `retry_with_backoff`), only when the safety chain allows it.

### Saga steps (`STEPS` in `git_pr_saga.py`)

```
safety_chain -> revert_pr -> approval_ci -> sync_confirmed -> verify
```

| Step | Forward action | Compensation (run in reverse order on failure) |
|---|---|---|
| `safety_chain` | Re-run the core safety check (`saga.bind_safety_check(remediation.safety_check)`) at execution time, not only at plan time | none (read-only) |
| `revert_pr` | `open_revert_pr(repo, target, field, from_value, to_value)` | close the PR |
| `approval_ci` | Record the approver (a human, or `policy:L3` within guardrails); run CI; merge only if `approved && ci == success` | revert the merge commit (`revert_merge`) |
| `sync_confirmed` | Wait for the controller to report the reverted value live | restore the previous live value |
| `verify` | Hand off to `VerificationEngine`; the incident moves to `VERIFYING` | none (verification is its own decision) |

On any step failure, every completed step is compensated **in reverse order**, so Git and the cluster end where they started. The outcome records `failed_step` and the list of compensations. The incident moves to `ESCALATED`, never to `RESOLVED`.

### Not fighting the controller

The core safety chain (`backend/core/engines/safety_chain.py`, `GUARD_ORDER`) runs before any channel:

- **`self_heal_ownership`:** a `cluster`-channel action on a path that a self-healing controller owns is refused with 409 and `suggested_action=open_revert_pr`. The fix goes through Git, which the controller then applies itself.
- **`sync_window`:** a `deny` sync window (Argo CD `syncWindows`) for the application refuses `gitops` actions while it is active. When self-heal is paused there, `cluster` actions may pass `self_heal_ownership`.
- **`human_recency` / `emergency_change`:** a human change under 30 minutes old (`safety.human_change_hold_minutes`), or a commit matching `^EMERGENCY-`, is refused. The platform does not revert a person who is still acting.

### Detecting a revert that slipped through (14B alert c)

`SIMULATED_SELF_HEAL="Deployment/ledger-service=argocd"` makes the simulated cluster revert direct edits of that target. The engine records `action_reverted` (controller, applied value, restored value). `GET /platform/observability` then fires `self_heal_reverted_action` for `platform.revert_window_minutes`.

### No retry loops

`next_rung()` walks the ladder `retry_with_backoff → refresh → circuit_break → fall_back → roll_back → quarantine → escalate` and never loops back. A second try of a rung that already failed is 409 `ACTION_ALREADY_FAILED`. In Scenario H/M (cause removed, symptom persists), the incident escalates and the next step is held for approval. It is not reverted again.

## Consequences

- **+** Every remediation on owned config is a reviewable Git diff with an approver and CI result. The audit trail lives where the controller reads.
- **+** There is no controller tug-of-war: the platform proposes, Git decides, the controller applies.
- **+** A partial failure is reversible and visible (`compensations[]`).
- **−** Slower than a live patch: it waits for PR, CI and sync. This is acceptable because the safety chain still allows `cluster` rungs where no controller owns the path.
- **−** The Git host and the controller are **in-memory simulations** in this build. A real adapter needs a forge API (GitHub or Gitea) and an Argo CD or Flux client. The core does not change.

## Alternatives rejected

- **Direct `kubectl apply` with a pause-self-heal annotation:** mutates controller policy as a side effect and leaves Git stale.
- **Fire-and-forget PR without compensation:** a failed CI leaves an orphan PR, and a failed sync leaves Git and the cluster divergent.

## Evidence

- `backend/tests/test_wave2_safety.py`: `test_self_heal_refuses_direct_cluster_edit`, `test_saga_compensates_on_ci_failure`, `test_failed_remediation_escalates_without_loop`, `test_full_path_replay_verify_close`
- `backend/tests/test_wave2_safety_and_agent.py`: `test_scenario_g_gitops_self_heal_conflict_escalates`, `test_scenario_h_failed_remediation_escalates_and_platform_stays_readable`
- `backend/tests/test_r17_worker_and_lb.py`: alert (c) fires and clears
- `TESTING.md` → "Wave 2A", "Self-healing controller revert (alert c)"
