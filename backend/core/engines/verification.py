"""R5/R16: verification and closure.

`cause_removed` and `symptom_resolved` are judged separately. Closure is refused unless the incident is
VERIFYING with a recorded verified recovery; closure records the error budget consumed.
A failed verification never loops: cause still present -> back to PLANNING (bounded by
max_failed_attempts); cause removed but symptom persists (Scenario H) -> ESCALATED.
Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from backend.core.domain.enums import EventType, Status
from backend.core.domain.state_machine import Closure, Incident, InvalidTransition, Verification
from backend.core.engines.remediation import (
    Recorder, Result, escalate, failures, invalid_transition, require_bool, require_str, unknown_incident,
)
from backend.core.engines.safety_chain import SafetyPolicy, next_rung
from backend.core.ports.driven import AuditStore, Clock, Notification


@dataclass(frozen=True)
class Assessment:
    cause_removed: bool
    symptom_resolved: bool
    reasons: tuple[str, ...]


def assess(attribution: Any, live_value: str | None, post_burn_rate: float | None) -> Assessment:
    """Judge both conditions from measurements instead of opinion.

    cause_removed: the attributed field no longer holds the bad value (and holds the prior one, if known).
    symptom_resolved: the user-visible burn rate after the action is below 1x (budget no longer burning).
    """
    reasons = []
    if attribution is None or attribution.current_value is None or live_value is None:
        cause = False
        reasons.append("cause_removed unknown: no attributed value or no live reading")
    else:
        cause = live_value != attribution.current_value and (
            attribution.previous_value is None or live_value == attribution.previous_value)
        reasons.append(f"{attribution.field} live={live_value!r}, bad={attribution.current_value!r}, "
                       f"prior={attribution.previous_value!r} -> cause_removed={cause}")
    if post_burn_rate is None:
        symptom = False
        reasons.append("symptom_resolved unknown: no post-action burn rate")
    else:
        symptom = post_burn_rate < 1.0
        reasons.append(f"post-action burn {post_burn_rate:.2f}x -> symptom_resolved={symptom}")
    return Assessment(cause, symptom, tuple(reasons))


class VerificationEngine:
    def __init__(self, store: AuditStore, clock: Clock, notifier: Notification,
                 policy: Callable[[], SafetyPolicy]) -> None:
        self._rec = Recorder(store, clock)
        self._store, self._clock, self._notifier, self._policy = store, clock, notifier, policy

    def record(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor")
        if isinstance(actor, Result):
            return actor
        measured = "cause_removed" not in body and "symptom_resolved" not in body
        live = body.get("live_value")
        burn = body.get("post_burn_rate")
        if measured:
            if live is not None and not isinstance(live, str):
                return Result.error(422, "INVALID_FIELD", "live_value must be a string", "set live_value",
                                    field="live_value")
            if burn is not None and (isinstance(burn, bool) or not isinstance(burn, (int, float)) or burn < 0):
                return Result.error(422, "INVALID_FIELD", "post_burn_rate must be a non-negative number",
                                    "set post_burn_rate", field="post_burn_rate")
            if live is None and burn is None:
                return Result.error(422, "INVALID_FIELD", "send cause_removed and symptom_resolved, or "
                                    "live_value and post_burn_rate", "set the verification fields",
                                    field="cause_removed")
        else:
            for name in ("cause_removed", "symptom_resolved"):
                v = require_bool(body, name)
                if isinstance(v, Result):
                    return v
        evidence = body.get("evidence", [])
        if not isinstance(evidence, list) or not all(isinstance(e, str) for e in evidence):
            return Result.error(422, "INVALID_FIELD", "evidence must be a list of record ids", "set evidence",
                                field="evidence")
        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        if measured:
            a = assess(incident.attribution, live, float(burn) if burn is not None else None)
            cause, symptom, reasons = a.cause_removed, a.symptom_resolved, list(a.reasons)
        else:
            cause, symptom, reasons = body["cause_removed"], body["symptom_resolved"], []
        # 3. idempotency: an identical verified recovery already on record
        v = incident.verification
        if v is not None and (v.cause_removed, v.symptom_resolved) == (cause, symptom):
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, "verification replayed",
                            kind="verification")
            return Result(200, self._view(incident, replayed=True))
        # 4. auth: any identified actor may record; the closure needs the full pair anyway
        # 5. state precondition
        if incident.status is not Status.VERIFYING:
            return invalid_transition(incident, "record a verification")

        if cause and symptom:
            incident.verification = Verification(actor, self._clock.now(), True, True)
            self._rec.event(incident_id, EventType.RECOVERY_VERIFIED, actor, "cause removed and symptom resolved",
                            cause_removed=True, symptom_resolved=True, evidence=evidence, reasons=reasons)
            self._store.save_incident(incident)
            return Result(200, self._view(incident))

        self._rec.event(incident_id, EventType.VERIFICATION_FAILED, actor,
                        f"cause_removed={cause}, symptom_resolved={symptom}", cause_removed=cause,
                        symptom_resolved=symptom, evidence=evidence, reasons=reasons)
        history = list(self._store.history(incident_id))
        tried = [e.data.get("rung", "") for e in history
                 if e.event_type in (EventType.ACTION_EXECUTED, EventType.ACTION_FAILED)]
        suggestion = next_rung(tried)
        exhausted = len(failures(history)) >= self._policy().max_failed_attempts
        if cause and not symptom:
            # Scenario H: the change is undone but users still fail, e.g. the prior revision is also broken.
            escalate(self._rec, self._notifier, incident, actor,
                     "cause removed but symptom persists; the prior state is not healthy - a human must decide",
                     next_rung="escalate")
        elif exhausted or suggestion == "escalate":
            escalate(self._rec, self._notifier, incident, actor, "verification failed and the retry budget is spent",
                     next_rung="escalate")
        else:
            self._rec.move(incident, (Status.PLANNING,), actor)
        self._store.save_incident(incident)
        body_out = self._view(incident)
        body_out["next_rung"] = "escalate" if incident.status is Status.ESCALATED else suggestion
        return Result(200, body_out)

    def close(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor")
        if isinstance(actor, Result):
            return actor
        recovery = require_str(body, "recovery")
        if isinstance(recovery, Result):
            return recovery
        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        # 3. idempotency
        if incident.status is Status.RESOLVED and incident.closure is not None \
                and incident.closure.recovery == recovery:
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, "closure replayed", kind="closure")
            return Result(200, self._view(incident, replayed=True))
        # 4. auth: actor identified above
        # 5. state precondition: VERIFYING with a recorded verified recovery
        v = incident.verification
        if v is None or not (v.cause_removed and v.symptom_resolved):
            self._rec.event(incident_id, EventType.CLOSURE_REFUSED, actor, "no recorded verification",
                            status=incident.status.value)
            return Result.error(409, "VERIFICATION_REQUIRED",
                                "closure refused: no verified recovery is recorded",
                                "record a verification with cause_removed and symptom_resolved first "
                                "(POST /incidents/{id}/verification); prior state retained",
                                current_status=incident.status.value)
        if incident.status is not Status.VERIFYING:
            return invalid_transition(incident, "close")
        incident.closure = Closure(actor, self._clock.now(), recovery, incident.error_budget_consumed)
        try:
            self._rec.move(incident, (Status.RESOLVED,), actor)
        except InvalidTransition as exc:
            incident.closure = None
            return Result.error(409, "INVALID_TRANSITION", str(exc), "prior state retained",
                                current_status=incident.status.value)
        self._rec.event(incident_id, EventType.INCIDENT_RESOLVED, actor, recovery,
                        budget_consumed=incident.error_budget_consumed,
                        budget_remaining=incident.error_budget_remaining)
        self._store.save_incident(incident)
        return Result(200, self._view(incident))

    @staticmethod
    def _view(incident: Incident, replayed: bool = False) -> dict[str, Any]:
        v, c = incident.verification, incident.closure
        return {
            "incident_id": incident.id, "status": incident.status.value, "replayed": replayed,
            "verification": None if v is None else {
                "actor": v.actor, "at": v.at.isoformat(), "cause_removed": v.cause_removed,
                "symptom_resolved": v.symptom_resolved},
            "closure": None if c is None else {
                "actor": c.actor, "at": c.at.isoformat(), "recovery": c.recovery,
                "budget_consumed": c.budget_consumed},
            "error_budget_consumed": incident.error_budget_consumed,
            "error_budget_remaining": incident.error_budget_remaining,
        }
