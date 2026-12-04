from enum import Enum


class Status(str, Enum):
    """Section 9 lifecycle statuses."""

    DETECTED = "DETECTED"
    ATTRIBUTING = "ATTRIBUTING"
    ATTRIBUTED = "ATTRIBUTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


class Severity(str, Enum):
    SEV1 = "SEV-1"
    SEV2 = "SEV-2"
    SEV3 = "SEV-3"
    UNATTRIBUTED = "UNATTRIBUTED"


class AutonomyLevel(str, Enum):
    L0 = "L0"  # observe
    L1 = "L1"  # suggest
    L2 = "L2"  # act with approval
    L3 = "L3"  # act within guardrails


class FailureMode(str, Enum):
    POOL_OVERFLOW = "connection_pool_overflow"
    NO_HEALTHY_UPSTREAM = "no_healthy_upstream"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    CONNECTION_TERMINATED = "upstream_connection_terminated"
    RATE_LIMITED = "local_rate_limited"
    RETRY_EXHAUSTED = "retry_limit_exhausted"
    CANARY_ERROR = "canary_upstream_error"
    UPSTREAM_ERROR = "genuine_upstream_error"
    UNKNOWN = "unknown"


class EventType(str, Enum):
    INCIDENT_DETECTED = "incident_detected"
    INDICATOR_COMPUTED = "indicator_computed"
    CAUSE_ATTRIBUTED = "cause_attributed"
    CAUSE_DECLINED = "cause_declined"
    SEVERITY_CHANGED = "severity_changed"
    PLAN_PROPOSED = "plan_proposed"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_GRANTED = "approval_granted"
    APPROVAL_REJECTED = "approval_rejected"
    ACTION_DRY_RUN = "action_dry_run"
    ACTION_EXECUTED = "action_executed"
    ACTION_FAILED = "action_failed"
    ACTION_REPLAYED = "action_replayed"
    ACTION_REFUSED = "action_refused"
    ACTION_REVERTED = "action_reverted"      # 14B: a self-healing controller undid an applied platform action
    VERIFICATION_FAILED = "verification_failed"
    CLOSURE_REFUSED = "closure_refused"
    RECOVERY_VERIFIED = "recovery_verified"
    INCIDENT_RESOLVED = "incident_resolved"
    INCIDENT_ESCALATED = "incident_escalated"
    STATUS_CHANGED = "status_changed"
    REASONING_COMPLETED = "reasoning_completed"
    REASONING_REJECTED = "reasoning_rejected"
    # R15/R16 bounded agent
    AGENT_STEP = "agent_step"
    AGENT_PROPOSAL = "agent_proposal"
    AGENT_ESCALATED = "agent_escalated"
    OPERATOR_QUESTION = "operator_question"
    OPERATOR_CORRECTION = "operator_correction"
    INJECTION_FLAGGED = "injection_flagged"
    GUARDRAIL_REJECTED = "guardrail_rejected"
    BUDGET_BREACHED = "budget_breached"
    AUTONOMY_CHANGED = "autonomy_changed"
    KILL_SWITCH_CHANGED = "kill_switch_changed"
