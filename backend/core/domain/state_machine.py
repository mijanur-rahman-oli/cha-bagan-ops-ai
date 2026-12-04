"""Section 9 lifecycle. Status changes only through Incident.transition()."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from backend.core.domain.enums import Severity, Status

TRANSITIONS: dict[Status, frozenset[Status]] = {
    Status.DETECTED: frozenset({Status.ATTRIBUTING}),
    Status.ATTRIBUTING: frozenset({Status.ATTRIBUTED, Status.NEEDS_REVIEW}),
    Status.ATTRIBUTED: frozenset({Status.PLANNING, Status.NEEDS_REVIEW}),
    Status.NEEDS_REVIEW: frozenset({Status.ATTRIBUTING}),
    Status.PLANNING: frozenset({Status.AWAITING_APPROVAL, Status.EXECUTING, Status.ESCALATED}),
    Status.AWAITING_APPROVAL: frozenset({Status.EXECUTING, Status.NEEDS_REVIEW, Status.ESCALATED}),
    Status.EXECUTING: frozenset({Status.VERIFYING, Status.ESCALATED}),
    Status.VERIFYING: frozenset({Status.RESOLVED, Status.PLANNING, Status.ESCALATED}),
    Status.ESCALATED: frozenset({Status.PLANNING}),
    Status.RESOLVED: frozenset({Status.ATTRIBUTING}),  # reopen
}


class InvalidTransition(Exception):
    def __init__(self, current: Status, target: Status, reason: str = "") -> None:
        self.current = current
        self.target = target
        self.reason = reason or "transition not permitted"
        super().__init__(f"{current.value} -> {target.value}: {self.reason}")


@dataclass(frozen=True)
class Verification:
    actor: str
    at: datetime
    cause_removed: bool
    symptom_resolved: bool


@dataclass(frozen=True)
class Closure:
    actor: str
    at: datetime
    recovery: str
    budget_consumed: float


@dataclass
class Incident:
    id: str
    scenario_ref: str
    service: str
    summary: str
    created_at: datetime
    severity: Severity = Severity.UNATTRIBUTED
    severity_reason: str = ""
    indicator: Any = None
    attribution: Any = None
    blast_radius: Any = None
    reasoning: Any = None
    error_budget_consumed: float = 0.0
    error_budget_remaining: float = 1.0
    verification: Verification | None = None
    closure: Closure | None = None
    _status: Status = field(default=Status.DETECTED, init=False)

    @property
    def status(self) -> Status:
        return self._status

    def transition(self, target: Status) -> Status:
        """Move to target and return the previous status."""
        current = self._status
        if target not in TRANSITIONS[current]:
            raise InvalidTransition(current, target)
        if target is Status.RESOLVED:
            v = self.verification
            if v is None or not (v.cause_removed and v.symptom_resolved):
                raise InvalidTransition(current, target, "verification of cause_removed and symptom_resolved required")
            if self.closure is None:
                raise InvalidTransition(current, target, "closure record required")
        if current is Status.RESOLVED:
            # Reopen: the original closure stays in history; a new one is needed to resolve again.
            self.verification = None
            self.closure = None
        self._status = target
        return current
