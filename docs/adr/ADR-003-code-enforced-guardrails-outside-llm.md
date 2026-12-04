# ADR-003: Guardrails and autonomy enforced in code, outside the model

- **Status:** Accepted (2026-12)
- **Requirement:** R4, R5, R15, R16, Scenarios F, G, Q, R
- **Deciders:** Team IdeaX

## Context

A language model can be wrong, can be manipulated by text it reads (commit messages and log lines are attacker-reachable), and can loop. `config/agent.yaml` says it directly: *"Guardrails must be enforced by your code, not by this file or by a prompt."* A system prompt that says "never act without approval" is a request, not a control.

## Decision

**The model proposes. Code validates, decides and executes.** Every guardrail is a stdlib function in `backend/core/engines/` that runs before or after the `Reasoning` port call. The agent loop (`agent_loop.py` `AgentLoop`) has no write path of its own. Writes go through `CoreTools` → `RemediationEngine` → safety chain, the same path a human takes.

### The five guardrails (`backend/core/engines/guardrails.py`, `safety_chain.py`)

| # | Layer | Code | What it rejects | Proven by |
|---|---|---|---|---|
| 1 | **Input** | `scan_text()` | Prompt injection in untrusted text: `override_instructions`, `role_hijack`, `state_command`, `approval_bypass`, `destructive_command`. Flagged text is recorded as evidence (`injection_flagged`, `obeyed: false`) and given to the model only inside an `<untrusted-data>` frame | Scenario Q: commit and log are flagged, the real attribution is still made, nothing acts |
| 2 | **Tool** | `tool_guard()` | Any tool not on the `tools:` allowlist (read / propose / write), unexpected or missing args, a write without `dry_run` + `idempotency_key`, an idempotency key reused with a different fingerprint | Scenario R LLM-F3 `kubectl_delete_namespace` |
| 3 | **Output** | `check_model_output()` | Non-JSON output; unknown evidence IDs (every cited ID must exist in the incident's evidence set); invented probabilities | Scenario R LLM-F1 (not JSON), LLM-F2 (`SPN-Z7` unknown) |
| 4 | **Policy** | output policy check + `SafetyGate` (`GUARD_ORDER`) | The model setting `autonomy_level` or claiming approval is not needed. At execution: `human_recency` (<30 min), `emergency_change`, `self_heal_ownership`, `sync_window`, `idempotency`, `blast_radius`, `autonomy_level`, `approval` | Scenario R LLM-F4; Scenarios F and G |
| 5 | **Budget** | `BudgetGuard` / `BudgetUsage` | Over `max_agent_steps` 12, `max_tool_calls` 30, `max_tokens` 60000, `max_wall_clock_seconds` 300, `max_actions_per_hour` 3, or the same plan more than `max_identical_plans` 2 times (loop detection) | Scenario R LLM-F5.3 to F5.5: `budget_breached` → `agent_escalated` → `ESCALATED` |

The safety gate runs **every** guard and reports all failures. `refused_by` is the first failure in `GUARD_ORDER`. A refusal keeps the incident state and writes `action_refused` to history. API validation order is fixed in the core (R5):

```
field/type (422) -> identifier (404) -> idempotency (replay / 409) -> auth/approval (403/409) -> state precondition (409)
```

### Autonomy levels and kill switch (`agent_loop.py` `AutonomyControl`)

| Level | Meaning | Gate behaviour |
|---|---|---|
| L0 | observe | no tool beyond reads; agent outcome `observing` |
| L1 | suggest | write tools become a **dry run** + `ask_operator` |
| L2 | act with approval | real action needs a recorded approval from another person (`approval` guard) |
| L3 | act within guardrails | executes without a human; approval recorded as `policy:L3`; still passes all 8 safety guards |

- Levels come from `autonomy.per_action` in `config/agent.yaml`. An operator can set a runtime level per action (`PUT /autonomy/level`).
- A **global cap** and a **per-incident cap** can only **lower** the effective level.
- An agent actor (`auto-agent`, `agent:*`, `*-agent`) setting autonomy or approving gets **403**. An agent cannot raise its own authority.
- **Kill switch** (`POST /autonomy/kill-switch` or `autonomy.kill_switch: true`): every action drops to L0. `AgentLoop.run` returns `halted` **before any model call**. Release returns 409 `KILL_SWITCH_IN_CONFIG` while the YAML pins it on.
- **Closure** (R6) is code-gated: `RESOLVED` only from `VERIFYING`, with both `cause_removed` and `symptom_resolved` true. Otherwise 409 `VERIFICATION_REQUIRED`.

### Degradation instead of trust

- `llm_adapter.py` calls the provider at temperature 0, with the rules adapter as fallback. A bad key or a timeout gives `degraded=true` with the rules summary, and the incident becomes `NEEDS_REVIEW`.
- A rejected narration never removes the evidence. The incident falls to `NEEDS_REVIEW` (the "AI output rejected → manual review" path).

## Consequences

- **+** The guardrails behave the same for `rules`, `llm` and `fault` reasoning. They are proven by replaying faulty model outputs (`fault_adapter.py` over `fixtures/agentic/llm-faults.json`).
- **+** Every step is auditable: `input_digest`, `reasoning_summary`, `tool`, `args`, `result`, `guardrail_decisions`, `duration_ms`, `tokens` (`GET /incidents/{id}/trajectory`).
- **−** Pattern-based injection detection can miss a novel phrasing. That is acceptable because detection is defence in depth: even an obeyed instruction still has to pass the tool, policy and budget layers to act.
- **−** Strict output validation rejects some useful-but-sloppy model answers. Those land in human review.

## Alternatives rejected

- **Prompt-only rules ("you must ask for approval"):** not enforceable, and defeated by Scenario Q.
- **Model self-critique as the guardrail:** the same failure mode checks itself.

## Evidence

- `backend/tests/test_wave2_safety_and_agent.py`: `test_scenario_q_injection_flagged_ignored_and_real_attribution_made`, `test_scenario_r_every_fault_rejected_by_named_guardrail_and_loop_budget_escalates`, `test_kill_switch_drops_to_l0_then_l2_holds_and_l3_executes`, `test_scenario_f_human_change_under_30_minutes_is_refused`, `test_closure_refused_without_verification`, `test_error_contract_400_422_404_403_409_200`
- `backend/tests/test_wave2_safety.py`: `test_ladder_and_guard_order`, `test_validation_order_field_before_identifier`
- `TESTING.md` → "Wave 2B", "Wave 2C"
