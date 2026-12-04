"""R4/R5: approvals and idempotent action execution behind the safety gate.

Validation order (Section 12): field/type -> identifier -> idempotency -> auth/approval -> state precondition.
Action outcomes are event-sourced in the AuditStore, so idempotency survives any API instance.
Standard library only.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Sequence

from backend.core.domain.enums import EventType, Status
from backend.core.domain.models import HistoryEvent
from backend.core.domain.state_machine import Incident
from backend.core.engines.safety_chain import (
    KNOWN_ACTIONS, ActionRequest, Approval, GateContext, GateVerdict, SafetyGate, SafetyPolicy, autonomy_for,
    is_agent, needs_approval, next_rung, parse_controllers, parse_sync_windows, rung_of,
)
from backend.core.ports.driven import AuditStore, ChangeEvent, Clock, MetricsQuery, Notification, Remediation

_TARGET = re.compile(r"^[A-Za-z][A-Za-z0-9]*/[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# Where an action may start from, and the path to EXECUTING.
_TO_EXECUTING: Mapping[Status, tuple[Status, ...]] = {
    Status.ATTRIBUTED: (Status.PLANNING, Status.EXECUTING),
    Status.ESCALATED: (Status.PLANNING, Status.EXECUTING),
    Status.PLANNING: (Status.EXECUTING,),
    Status.AWAITING_APPROVAL: (Status.EXECUTING,),
}
_TO_ESCALATED: Mapping[Status, tuple[Status, ...]] = {
    Status.ATTRIBUTED: (Status.PLANNING, Status.ESCALATED),
    Status.PLANNING: (Status.ESCALATED,),
    Status.AWAITING_APPROVAL: (Status.ESCALATED,),
    Status.EXECUTING: (Status.ESCALATED,),
    Status.VERIFYING: (Status.ESCALATED,),
}
_OUTCOME_EVENTS = (EventType.ACTION_EXECUTED, EventType.ACTION_FAILED)
_FAILURE_EVENTS = (EventType.ACTION_FAILED, EventType.VERIFICATION_FAILED)


# --------------------------------------------------------------------------- shared helpers (used by verification)


@dataclass(frozen=True)
class Result:
    """Transport-neutral outcome; `status` follows HTTP semantics so the API can pass it through."""

    status: int
    body: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status < 400

    @staticmethod
    def error(status: int, code: str, message: str, detail: str, **extra: Any) -> "Result":
        return Result(status, {"error": code, "message": message, "detail": detail, **extra})


class Recorder:
    """Status changes and append-only history for one engine."""

    def __init__(self, store: AuditStore, clock: Clock) -> None:
        self.store, self.clock = store, clock

    def event(self, entity_id: str, kind: EventType, actor: str, note: str, **data: Any) -> HistoryEvent:
        ev = HistoryEvent(uuid.uuid4().hex, entity_id, kind, actor, self.clock.now(), note, data)
        self.store.append_event(ev)
        return ev

    def move(self, incident: Incident, path: Sequence[Status], actor: str) -> None:
        for target in path:
            before = incident.transition(target)
            self.event(incident.id, EventType.STATUS_CHANGED, actor, f"{before.value} -> {target.value}",
                       before=before.value, after=target.value)


def require_str(body: Mapping[str, Any], name: str, optional: bool = False) -> str | Result | None:
    value = body.get(name)
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        return Result.error(422, "INVALID_FIELD", f"{name} is required and must be a non-empty string",
                            f"set {name}", field=name)
    return value.strip()


def require_bool(body: Mapping[str, Any], name: str, default: bool | None = None) -> bool | Result:
    value = body.get(name, default)
    if not isinstance(value, bool):
        return Result.error(422, "INVALID_FIELD", f"{name} must be true or false", f"set {name} to a boolean",
                            field=name)
    return value


def unknown_incident(incident_id: str) -> Result:
    return Result.error(404, "UNKNOWN_INCIDENT", f"incident {incident_id} not found",
                        "use an id from GET /incidents; no other incident is substituted", incident_id=incident_id)


def invalid_transition(incident: Incident, wanted: str) -> Result:
    return Result.error(409, "INVALID_TRANSITION", f"cannot {wanted} while the incident is {incident.status.value}",
                        "prior state retained", current_status=incident.status.value)


def failures(history: Sequence[HistoryEvent]) -> list[HistoryEvent]:
    return [e for e in history if e.event_type in _FAILURE_EVENTS]


def failed_actions(history: Sequence[HistoryEvent]) -> set[tuple[str, str]]:
    """(rung, target) pairs that failed to execute, or executed and then failed verification."""
    out: set[tuple[str, str]] = set()
    last_executed: tuple[str, str] | None = None
    for e in history:
        pair = (str(e.data.get("rung", "")), str(e.data.get("target", "")))
        if e.event_type is EventType.ACTION_FAILED:
            out.add(pair)
        elif e.event_type is EventType.ACTION_EXECUTED and pair[0] != "escalate":
            last_executed = pair
        elif e.event_type is EventType.VERIFICATION_FAILED and last_executed is not None:
            out.add(last_executed)
    return out


def escalate(rec: Recorder, notifier: Notification, incident: Incident, actor: str, reason: str,
             **data: Any) -> None:
    path = _TO_ESCALATED.get(incident.status)
    if path is None:
        return
    rec.move(incident, path, actor)
    rec.event(incident.id, EventType.INCIDENT_ESCALATED, actor, reason, **data)
    notifier.notify(incident.id, incident.severity.value, f"ESCALATED: {reason}")


# --------------------------------------------------------------------------- engine


class RemediationEngine:
    def __init__(self, store: AuditStore, clock: Clock, remediation: Remediation, changes: ChangeEvent,
                 metrics: MetricsQuery, notifier: Notification, policy: Callable[[], SafetyPolicy],
                 reference_time: Callable[[Incident], datetime] | None = None,
                 gate: SafetyGate | None = None) -> None:
        self._rec = Recorder(store, clock)
        self._store, self._clock = store, clock
        self._port, self._changes, self._metrics, self._notifier = remediation, changes, metrics, notifier
        self._policy = policy
        # Human-recency is judged against this time. Default: wall clock. Fixture replays may pass the
        # scenario window end so "22 minutes ago" means what it meant during the incident.
        self._reference_time = reference_time or (lambda _incident: clock.now())
        self._gate = gate or SafetyGate()

    # approvals ------------------------------------------------------------
    def approve(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        values = {}
        for name in ("action_id", "approver", "role", "decision"):
            v = require_str(body, name)
            if isinstance(v, Result):
                return v
            values[name] = v
        if values["decision"] not in ("approve", "reject"):
            return Result.error(422, "INVALID_FIELD", "decision must be approve or reject", "set decision",
                                field="decision")
        note = body.get("note", "")
        if not isinstance(note, str):
            return Result.error(422, "INVALID_FIELD", "note must be a string", "set note", field="note")
        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        # 3. idempotency: the same decision by the same approver is a replay
        latest = self._latest_approval(incident_id, values["action_id"])
        if latest and (latest.approver, latest.decision, latest.role) == (
                values["approver"], values["decision"], values["role"]) and not self._expired(latest):
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, values["approver"], "approval replayed",
                            kind="approval", action_id=values["action_id"])
            return Result(200, {"incident_id": incident_id, "action_id": values["action_id"],
                                "decision": latest.decision, "approver": latest.approver, "replayed": True})
        # 4. authorisation
        roles = list(self._policy().approver_roles)
        if values["role"] not in roles:
            return Result.error(403, "FORBIDDEN", f"role {values['role']!r} cannot approve actions",
                                f"an approver needs one of {roles}", required_roles=roles)
        if is_agent(values["approver"]):
            return Result.error(403, "FORBIDDEN", "the agent cannot approve actions",
                                "a human with an approver role must approve", required_roles=roles)
        # 5. state
        if incident.status in (Status.RESOLVED, Status.DETECTED, Status.ATTRIBUTING):
            return invalid_transition(incident, "approve an action")
        kind = EventType.APPROVAL_GRANTED if values["decision"] == "approve" else EventType.APPROVAL_REJECTED
        self._rec.event(incident_id, kind, values["approver"], note or f"{values['decision']} {values['action_id']}",
                        action_id=values["action_id"], role=values["role"], decision=values["decision"],
                        plan_id=body.get("plan_id"))
        self._rec.event(values["action_id"], kind, values["approver"], f"{values['decision']} on {incident_id}",
                        incident_id=incident_id, role=values["role"])
        return Result(200, {"incident_id": incident_id, "action_id": values["action_id"],
                            "decision": values["decision"], "approver": values["approver"], "replayed": False,
                            "status": incident.status.value})

    # actions ----------------------------------------------------------------
    def execute(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        parsed = self._parse(incident_id, body)
        if isinstance(parsed, Result):
            return parsed
        req = parsed
        # 2. identifier
        found = self._identify(incident_id, req)
        if isinstance(found, Result):
            return found
        incident, revisions = found
        # 3. idempotency: replay returns the original outcome whatever the current status
        history = list(self._store.history(incident_id))
        prior = next((e for e in history if e.event_type in _OUTCOME_EVENTS
                      and e.data.get("idempotency_key") == req.idempotency_key), None)
        if prior is not None and tuple(prior.data.get("fingerprint") or ()) == req.fingerprint:
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, req.actor,
                            f"replay of {req.idempotency_key}; side effect not applied again",
                            idempotency_key=req.idempotency_key, original_event=prior.id, action_id=req.action_id)
            self._rec.event(req.action_id, EventType.ACTION_REPLAYED, req.actor, f"replay on {incident_id}",
                            idempotency_key=req.idempotency_key, original_event=prior.id)
            return Result(200, {**prior.data.get("response", {}), "replayed": True,
                                "current_status": incident.status.value})
        # 4. auth / approval (tool allowlist, then the full safety chain)
        policy = self._policy()
        tool = "open_revert_pr" if req.channel == "gitops" else "apply_simulated_action"
        if is_agent(req.actor) and req.rung != "escalate" and tool not in policy.write_tools:
            return Result.error(403, "FORBIDDEN", f"tool {tool} is not on the agent's write allowlist",
                                "a human operator must run this action", required_tool=tool)
        if req.rung != "escalate":
            verdict = self._gate.evaluate(self._context(incident, req, policy, revisions, history))
            if not verdict.allowed:
                return self._refused(incident, req, verdict)
        # 5. state precondition
        problem = self._state_problem(incident, req, history, policy)
        if problem is not None:
            return problem
        if req.rung == "escalate":
            return self._escalate(incident, req)
        return self._dispatch(incident, req)

    def precheck(self, incident_id: str, body: Mapping[str, Any]) -> Result | None:
        """Steps 1-2 only (field/type, identifier) for a dispatch queued to the worker (R17 async mode).
        Never acts and writes no history; idempotency, approval and state are judged when the worker runs it."""
        parsed = self._parse(incident_id, body)
        if isinstance(parsed, Result):
            return parsed
        found = self._identify(incident_id, parsed)
        return found if isinstance(found, Result) else None

    def safety_check(self, payload: Mapping[str, Any]) -> tuple[bool, str]:
        """Re-run the gate at saga time (R11 step 1). Payload is what _dispatch sends to the port."""
        verdict = self.safety_verdict(payload)
        if isinstance(verdict, str):
            return False, verdict
        return verdict.allowed, verdict.reason

    def safety_verdict(self, payload: Mapping[str, Any]) -> GateVerdict | str:
        """The full gate verdict for a would-be action, or why it could not be evaluated. Never acts."""
        incident = self._store.get_incident(str(payload.get("incident_id", "")))
        if incident is None:
            return "incident not found"
        parsed = self._parse(incident.id, payload)
        if isinstance(parsed, Result):
            return str(parsed.body.get("message", "invalid action"))
        revisions = list(self._changes.revisions(incident.scenario_ref))
        if parsed.target not in self._known_targets(incident, revisions):
            return f"{parsed.target} is not a known target; none is substituted"
        history = list(self._store.history(incident.id))
        return self._gate.evaluate(self._context(incident, parsed, self._policy(), revisions, history))

    # internals ---------------------------------------------------------------
    def _parse(self, incident_id: str, body: Any) -> ActionRequest | Result:
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        values: dict[str, str] = {}
        for name in ("plan_id", "action_id", "action", "target", "actor", "idempotency_key"):
            v = require_str(body, name)
            if isinstance(v, Result):
                return v
            values[name] = v
        if values["action"] not in KNOWN_ACTIONS:
            return Result.error(422, "INVALID_FIELD", f"unknown action {values['action']!r}",
                                f"use one of {sorted(KNOWN_ACTIONS)}", field="action")
        if not _TARGET.match(values["target"]):
            return Result.error(422, "INVALID_FIELD", "target must look like Kind/name",
                                "e.g. DestinationRule/ledger-service", field="target")
        if not _KEY.match(values["idempotency_key"]):
            return Result.error(422, "INVALID_FIELD", "idempotency_key must be 1-128 of [A-Za-z0-9._:-]",
                                "set idempotency_key", field="idempotency_key")
        dry_run = require_bool(body, "dry_run", False)
        if isinstance(dry_run, Result):
            return dry_run
        channel = body.get("channel", "gitops" if values["action"] == "open_revert_pr" else "cluster")
        if channel not in ("cluster", "gitops"):
            return Result.error(422, "INVALID_FIELD", "channel must be cluster or gitops", "set channel",
                                field="channel")
        if values["action"] == "open_revert_pr" and channel != "gitops":
            return Result.error(422, "INVALID_FIELD", "open_revert_pr always uses channel gitops",
                                "drop channel or set it to gitops", field="channel")
        revert_of = require_str(body, "revert_of", optional=True)
        if isinstance(revert_of, Result):
            return revert_of
        return ActionRequest(incident_id, values["plan_id"], values["action_id"], values["action"], values["target"],
                             values["actor"], values["idempotency_key"], dry_run, channel, revert_of)

    def _identify(self, incident_id: str, req: ActionRequest) -> tuple[Incident, list[Any]] | Result:
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        revisions = list(self._changes.revisions(incident.scenario_ref))
        if req.target not in self._known_targets(incident, revisions):
            return Result.error(404, "UNKNOWN_TARGET", f"{req.target} is not a known mesh object or workload",
                                "use a target from the incident's attribution or revisions; none is substituted",
                                target=req.target)
        if req.revert_of and not any(r.id == req.revert_of for r in revisions):
            return Result.error(404, "UNKNOWN_REVISION", f"revision {req.revert_of} not found",
                                "use a revision id from GET /revisions", revision=req.revert_of)
        return incident, revisions

    def _known_targets(self, incident: Incident, revisions: Sequence[Any]) -> set[str]:
        known = {f"{r.object_kind}/{r.object_name}" for r in revisions}
        a = incident.attribution
        if a is not None and a.object_kind and a.object_name:
            known.add(f"{a.object_kind}/{a.object_name}")
        info = self._metrics.scenario(incident.scenario_ref)
        for s in info.services:
            known.update({f"Service/{s.id}", f"Deployment/{s.id}"})
        radius = incident.blast_radius
        if radius is not None:
            known.update(f"Pod/{p}" for p in radius.pods)
        return known

    def _context(self, incident: Incident, req: ActionRequest, policy: SafetyPolicy, revisions: Sequence[Any],
                 history: Sequence[HistoryEvent]) -> GateContext:
        context = self._metrics.scenario(incident.scenario_ref).context or {}
        used = {e.data["idempotency_key"]: tuple(e.data.get("fingerprint") or ())
                for e in history if e.event_type in _OUTCOME_EVENTS and e.data.get("idempotency_key")}
        a, radius = incident.attribution, incident.blast_radius
        attributed = f"{a.object_kind}/{a.object_name}" if a is not None and a.object_kind and a.object_name else None
        return GateContext(
            request=req, policy=policy, now=self._reference_time(incident), wall_now=self._clock.now(),
            revisions=revisions, controllers=parse_controllers(context.get("controllers")),
            sync_windows=parse_sync_windows(context.get("sync_windows")), used_keys=used,
            blast_services=tuple(radius.services) if radius is not None else (),
            blast_scope=radius.scope if radius is not None else "", attributed_target=attributed,
            actions_last_hour=self._actions_last_hour(), approval=self._latest_approval(incident.id, req.action_id),
        )

    def actions_last_hour(self) -> int:
        """Real (non dry-run) actions executed platform-wide in the last hour."""
        return self._actions_last_hour()

    def _actions_last_hour(self) -> int:
        since = self._clock.now() - timedelta(hours=1)
        return sum(1 for i in self._store.list_incidents() for e in self._store.history(i.id)
                   if e.event_type is EventType.ACTION_EXECUTED and e.timestamp >= since
                   and e.data.get("rung") != "escalate")

    def _latest_approval(self, incident_id: str, action_id: str) -> Approval | None:
        found = None
        for e in self._store.history(incident_id):
            if e.event_type in (EventType.APPROVAL_GRANTED, EventType.APPROVAL_REJECTED) \
                    and e.data.get("action_id") == action_id:
                found = Approval(action_id, e.actor, str(e.data.get("role", "")), str(e.data.get("decision", "")),
                                 e.timestamp)
        return found

    def _expired(self, approval: Approval) -> bool:
        return self._clock.now() - approval.at > timedelta(minutes=self._policy().approval_timeout_minutes)

    def _refused(self, incident: Incident, req: ActionRequest, verdict: Any) -> Result:
        first = verdict.refusals[0]
        refusals = [{"guard": r.guard, "reason": r.reason, **dict(r.data)} for r in verdict.refusals]
        self._rec.event(incident.id, EventType.ACTION_REFUSED, req.actor, verdict.reason,
                        refused_by=first.guard, refusals=refusals, action_id=req.action_id, action=req.action,
                        target=req.target, idempotency_key=req.idempotency_key, status=incident.status.value)
        self._rec.event(req.action_id, EventType.ACTION_REFUSED, req.actor, verdict.reason,
                        incident_id=incident.id, refused_by=first.guard)
        code = {"human_recency": "HUMAN_CHANGE_TOO_RECENT", "approval": "APPROVAL_NOT_GRANTED"}.get(
            first.guard, "ACTION_REFUSED")
        detail = "prior state retained; action_refused written to history"
        if first.guard == "human_recency":
            detail += "; request a human review of the recent change"
        return Result.error(409, code, f"refused by {first.guard}: {first.reason}", detail,
                            refused_by=first.guard, refusals=refusals, current_status=incident.status.value,
                            autonomy=verdict.autonomy.value, incident_id=incident.id, action_id=req.action_id)

    def _state_problem(self, incident: Incident, req: ActionRequest, history: Sequence[HistoryEvent],
                       policy: SafetyPolicy) -> Result | None:
        allowed = _TO_ESCALATED if req.rung == "escalate" else _TO_EXECUTING
        if incident.status not in allowed:
            return invalid_transition(incident, f"run {req.action}")
        if req.rung == "escalate" or req.dry_run:
            return None
        failed = failures(history)
        if len(failed) >= policy.max_failed_attempts:
            return Result.error(409, "RETRY_BUDGET_EXHAUSTED",
                                f"{len(failed)} remediation attempts already failed (limit "
                                f"{policy.max_failed_attempts})", "a human owns this incident; escalate",
                                current_status=incident.status.value, next_rung="escalate")
        if (req.rung, req.target) in failed_actions(history):
            tried = [e.data.get("rung", "") for e in history if e.event_type in _OUTCOME_EVENTS]
            return Result.error(409, "ACTION_ALREADY_FAILED", f"{req.rung} on {req.target} already failed",
                                "move up the recovery ladder instead of repeating it",
                                current_status=incident.status.value, next_rung=next_rung(tried))
        return None

    def _payload(self, incident: Incident, req: ActionRequest) -> dict[str, Any]:
        a = incident.attribution
        payload: dict[str, Any] = {
            "incident_id": incident.id, "plan_id": req.plan_id, "action_id": req.action_id, "action": req.action,
            "rung": req.rung, "target": req.target, "actor": req.actor, "channel": req.channel,
            "idempotency_key": req.idempotency_key, "revert_of": req.revert_of, "dry_run": req.dry_run,
        }
        if req.rung == "roll_back" and a is not None and f"{a.object_kind}/{a.object_name}" == req.target:
            payload.update(field=a.field, from_value=a.current_value, to_value=a.previous_value,
                           revision_id=a.revision_id, change_event=a.change_event)
        approval = self._latest_approval(incident.id, req.action_id)
        if approval is not None and approval.decision == "approve":
            payload["approved_by"] = approval.approver
        elif not needs_approval(req, self._policy()):
            # L3 (act within guardrails): the gate already ran and needs no human; policy is the merge approval.
            payload["approved_by"] = f"policy:{autonomy_for(req, self._policy()).value}"
        return payload

    def _dispatch(self, incident: Incident, req: ActionRequest) -> Result:
        payload = self._payload(incident, req)
        if req.dry_run:
            outcome = self._call(payload, req)
            self._rec.event(incident.id, EventType.ACTION_DRY_RUN, req.actor, f"dry run of {req.action}",
                            action_id=req.action_id, outcome=outcome)
            return Result(200, {"incident_id": incident.id, "action_id": req.action_id, "dry_run": True,
                                "outcome": outcome, "status": incident.status.value, "replayed": False})

        self._rec.move(incident, _TO_EXECUTING[incident.status], req.actor)
        outcome = self._call(payload, req)
        common = dict(idempotency_key=req.idempotency_key, fingerprint=list(req.fingerprint), action=req.action,
                      rung=req.rung, target=req.target, action_id=req.action_id, plan_id=req.plan_id)
        if outcome.get("ok"):
            self._rec.move(incident, (Status.VERIFYING,), req.actor)
            response = {"incident_id": incident.id, "action_id": req.action_id, "result": "applied",
                        "outcome": outcome, "status": incident.status.value}
            self._rec.event(incident.id, EventType.ACTION_EXECUTED, req.actor, f"{req.action} applied to {req.target}",
                            response=response, **common)
            self._rec.event(req.action_id, EventType.ACTION_EXECUTED, req.actor, f"applied on {incident.id}",
                            idempotency_key=req.idempotency_key)
            if outcome.get("reverted_by"):
                # 14B alert (c): the adapter saw a self-healing controller undo the change it just applied.
                applied = outcome.get("applied") or {}
                self._rec.event(incident.id, EventType.ACTION_REVERTED, str(outcome["reverted_by"]),
                                f"{outcome['reverted_by']} reverted {req.action} on {req.target}",
                                controller=str(outcome["reverted_by"]), target=req.target,
                                field=applied.get("field") or payload.get("field"),
                                applied=applied.get("to") or payload.get("to_value"),
                                restored=outcome.get("restored"), idempotency_key=req.idempotency_key,
                                action_id=req.action_id, channel=req.channel)
        else:
            history = list(self._store.history(incident.id))
            tried = [e.data.get("rung", "") for e in history if e.event_type in _OUTCOME_EVENTS] + [req.rung]
            suggestion = next_rung(tried)
            # Status is set before the response is recorded so a replay reports the final state.
            reason = f"{req.action} on {req.target} failed: {outcome.get('error', 'unknown error')}"
            escalate(self._rec, self._notifier, incident, req.actor, reason, next_rung=suggestion,
                     action_id=req.action_id)
            response = {"incident_id": incident.id, "action_id": req.action_id, "result": "failed",
                        "outcome": outcome, "status": incident.status.value, "next_rung": suggestion}
            self._rec.event(incident.id, EventType.ACTION_FAILED, req.actor, reason, response=response, **common)
            self._rec.event(req.action_id, EventType.ACTION_FAILED, req.actor, reason,
                            idempotency_key=req.idempotency_key)
        self._store.save_incident(incident)
        return Result(200, {**response, "replayed": False})

    def _escalate(self, incident: Incident, req: ActionRequest) -> Result:
        if req.dry_run:
            return Result(200, {"incident_id": incident.id, "action_id": req.action_id, "dry_run": True,
                                "outcome": {"ok": True, "would": "escalate to a human"},
                                "status": incident.status.value, "replayed": False})
        reason = f"escalated by {req.actor}"
        escalate(self._rec, self._notifier, incident, req.actor, reason, action_id=req.action_id)
        response = {"incident_id": incident.id, "action_id": req.action_id, "result": "escalated",
                    "status": incident.status.value}
        self._rec.event(incident.id, EventType.ACTION_EXECUTED, req.actor, reason, response=response,
                        idempotency_key=req.idempotency_key, fingerprint=list(req.fingerprint), action=req.action,
                        rung="escalate", target=req.target, action_id=req.action_id, plan_id=req.plan_id)
        self._store.save_incident(incident)
        return Result(200, {**response, "replayed": False})

    def _call(self, payload: Mapping[str, Any], req: ActionRequest) -> dict[str, Any]:
        try:
            return dict(self._port.execute(payload, req.idempotency_key, req.dry_run))
        except Exception as exc:  # adapter failure is an action failure, never a crash
            return {"ok": False, "error": f"remediation adapter error: {exc}"}


__all__ = ["RemediationEngine", "Result", "Recorder", "rung_of"]
