"""R2/R3/R4 operator workflow: attribution decisions, severity/review patches, recovery-ladder plans, escalation.

Validation order (Section 12): field/type -> identifier -> idempotency -> auth/approval -> state precondition.
Every outcome is a transport-neutral `Result`; status follows HTTP semantics so the API passes it through.
Standard library only.
"""
from __future__ import annotations

import dataclasses
import json
from typing import Any, Callable, Mapping, Sequence

from backend.core.domain.enums import EventType, Severity, Status
from backend.core.domain.models import ConfigRevision, HistoryEvent
from backend.core.domain.state_machine import TRANSITIONS, Incident
from backend.core.engines.attribution import EvidenceItem, RuledOut
from backend.core.engines.remediation import (
    Recorder, Result, escalate, failed_actions, invalid_transition, require_str, unknown_incident,
)
from backend.core.engines.safety_chain import (
    KNOWN_ACTIONS, ActionRequest, SafetyPolicy, autonomy_for, is_agent, ladder_from, needs_approval,
    parse_controllers, target_of,
)
from backend.core.ports.driven import (
    AuditStore, ChangeEvent, Clock, LogQuery, MetricsQuery, Notification, TraceQuery,
)

ATTRIBUTION_FIELDS = ("object_kind", "object_name", "field", "previous_value", "current_value", "change_event")
DECISIONS = ("confirm", "override", "decline")
REQUIRED_EVIDENCE_KINDS = ("metric", "log", "trace")
_SEVERITIES = tuple(s.value for s in Severity if s is not Severity.UNATTRIBUTED)
_PLANNABLE = (Status.ATTRIBUTED, Status.PLANNING, Status.AWAITING_APPROVAL, Status.ESCALATED)


def _fingerprint(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _string_list(body: Mapping[str, Any], name: str) -> list[str] | Result:
    value = body.get(name, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return Result.error(422, "INVALID_FIELD", f"{name} must be a list of non-empty strings", f"set {name}",
                            field=name)
    return [v.strip() for v in value]


def _ruled_out(items: Sequence[str]) -> tuple[RuledOut, ...]:
    out = []
    for text in items:
        candidate, _, reason = text.partition(":")
        out.append(RuledOut(candidate.strip(), reason.strip() or "ruled out by operator"))
    return tuple(out)


class IncidentWorkflow:
    def __init__(self, store: AuditStore, clock: Clock, metrics: MetricsQuery, logs: LogQuery, traces: TraceQuery,
                 changes: ChangeEvent, notifier: Notification, policy: Callable[[], SafetyPolicy]) -> None:
        self._store, self._clock, self._notifier, self._policy = store, clock, notifier, policy
        self._metrics, self._logs, self._traces, self._changes = metrics, logs, traces, changes
        self._rec = Recorder(store, clock)

    # ------------------------------------------------------------------ attribution (R2/R10)
    def attribution(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor")
        if isinstance(actor, Result):
            return actor
        decision = body.get("decision")
        if decision is not None and decision not in DECISIONS:
            return Result.error(422, "INVALID_FIELD", f"decision must be one of {list(DECISIONS)}", "set decision",
                                field="decision")
        given: dict[str, str] = {}
        for name in ATTRIBUTION_FIELDS:
            if body.get(name) is None:
                continue
            v = require_str(body, name)
            if isinstance(v, Result):
                return v
            given[name] = v
        if decision == "override" or (decision is None and given):
            missing = [n for n in ATTRIBUTION_FIELDS if n not in given]
            if missing:
                return Result.error(422, "INVALID_FIELD", f"{missing[0]} is required to name an attributed cause",
                                    f"send every field: {', '.join(ATTRIBUTION_FIELDS)}", field=missing[0])
        reason = require_str(body, "reason", optional=decision != "decline")
        if isinstance(reason, Result):
            return reason
        ruled_out = _string_list(body, "ruled_out")
        if isinstance(ruled_out, Result):
            return ruled_out
        if decision == "override" and not ruled_out:
            return Result.error(422, "INVALID_FIELD", "an override must list what was ruled out",
                                "set ruled_out to a non-empty list", field="ruled_out")
        evidence_ids = _string_list(body, "evidence")
        if isinstance(evidence_ids, Result):
            return evidence_ids

        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        revision: ConfigRevision | None = None
        if given:
            found = self._resolve_revision(incident, given)
            if isinstance(found, Result):
                return found
            revision = found
        evidence: tuple[EvidenceItem, ...] = ()
        if evidence_ids:
            resolved = self._resolve_evidence(incident, evidence_ids, actor)
            if isinstance(resolved, Result):
                return resolved
            evidence = resolved
        current = incident.attribution
        if decision is None:
            decision = "confirm" if revision is None or self._matches(current, revision) else "override"
        elif decision == "confirm" and revision is not None and not self._matches(current, revision):
            return Result.error(409, "ATTRIBUTION_MISMATCH",
                                "the named cause differs from the current attribution",
                                "send decision=override to replace it; prior state retained",
                                current_status=incident.status.value)

        # 3. idempotency: the same operator decision with the same content is a replay
        fp = _fingerprint({"decision": decision, "given": given, "ruled_out": ruled_out, "reason": reason,
                           "evidence": evidence_ids})
        last = self._last_operator_decision(incident_id)
        if last is not None and last.data.get("fingerprint") == fp:
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, "attribution decision replayed",
                            replay_kind="attribution", original_event=last.id)
            return Result(200, {**self._attribution_view(incident, decision), "replayed": True})

        # 4. auth: attribution decisions belong to humans; the agent may only propose
        if is_agent(actor):
            return Result.error(403, "FORBIDDEN", "the agent cannot decide an attribution",
                                "a human operator must confirm, override or decline; the agent may use "
                                "propose_attribution")

        # 5. state precondition
        if incident.status not in (Status.ATTRIBUTED, Status.NEEDS_REVIEW):
            return invalid_transition(incident, f"{decision} the attribution")
        common = dict(operator_decision=decision, fingerprint=fp, ruled_out=ruled_out, reason=reason or "")

        if decision == "decline":
            if incident.status is Status.ATTRIBUTED:
                self._move(incident, Status.NEEDS_REVIEW, actor, reason or "declined")
            self._rec.event(incident_id, EventType.CAUSE_DECLINED, actor, f"declined by {actor}: {reason}", **common)
            self._store.save_incident(incident)
            return Result(200, {**self._attribution_view(incident, decision), "replayed": False})

        if decision == "confirm":
            if current is None or current.decision != "ATTRIBUTED" or not current.object_kind:
                return Result.error(409, "NOTHING_TO_CONFIRM", "the engine declined this incident; there is no "
                                    "attributed cause to confirm",
                                    "send decision=override with the full attribution, or decline",
                                    current_status=incident.status.value)
            items = tuple(current.evidence) + tuple(e for e in evidence if e.id not in {x.id for x in current.evidence})
            thin = self._thin(items)
            if thin:
                return Result.error(409, "EVIDENCE_INSUFFICIENT", f"no {', '.join(thin)} evidence is linked",
                                    "decline and request review instead of confirming thin evidence",
                                    current_status=incident.status.value, missing_kinds=thin)
            extra = tuple(r for r in _ruled_out(ruled_out) if r.candidate not in {x.candidate for x in current.ruled_out})
            incident.attribution = dataclasses.replace(current, evidence=items,
                                                       ruled_out=tuple(current.ruled_out) + extra)
        else:  # override
            assert revision is not None
            if current is None:
                return Result.error(409, "NO_ANALYSIS", "the incident has no analysis to override",
                                    "re-run the scenario first", current_status=incident.status.value)
            items = evidence or tuple(current.evidence)
            thin = self._thin(items)
            if thin:
                return Result.error(422, "EVIDENCE_INSUFFICIENT", f"no {', '.join(thin)} evidence is cited",
                                    "cite metric, log and trace record ids in evidence, or decline",
                                    field="evidence", missing_kinds=thin)
            incident.attribution = dataclasses.replace(
                current, decision="ATTRIBUTED", object_kind=revision.object_kind, object_name=revision.object_name,
                field=revision.field, previous_value=revision.previous_value, current_value=revision.current_value,
                change_event=revision.commit_sha, revision_id=revision.id, change_author=revision.author,
                is_emergency=revision.is_emergency, evidence=items, ruled_out=_ruled_out(ruled_out),
                missing_evidence=(), confidence="operator",
                narrative=f"operator {actor} attributed {target_of(revision)} {revision.field} "
                          f"{revision.previous_value} -> {revision.current_value} ({revision.commit_sha})",
            )
        if incident.status is Status.NEEDS_REVIEW:
            self._move(incident, Status.ATTRIBUTING, actor, f"{decision} by {actor}")
            self._move(incident, Status.ATTRIBUTED, actor, f"{decision} by {actor}")
        a = incident.attribution
        self._rec.event(incident_id, EventType.CAUSE_ATTRIBUTED, actor, f"{decision}ed by {actor}: {a.narrative}",
                        object=f"{a.object_kind}/{a.object_name}", field=a.field, previous_value=a.previous_value,
                        current_value=a.current_value, change_event=a.change_event,
                        evidence=[e.id for e in a.evidence], **common)
        self._store.save_incident(incident)
        return Result(200, {**self._attribution_view(incident, decision), "replayed": False})

    # ------------------------------------------------------------------ PATCH (R3 severity, back to review)
    def patch(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor")
        if isinstance(actor, Result):
            return actor
        severity, status = body.get("severity"), body.get("status")
        if severity is None and status is None:
            return Result.error(422, "INVALID_FIELD", "send severity and/or status", "set severity or status",
                                field="severity")
        if severity is not None and severity not in _SEVERITIES:
            return Result.error(422, "INVALID_FIELD", f"severity must be one of {list(_SEVERITIES)}",
                                "set severity", field="severity")
        if status is not None and status != Status.NEEDS_REVIEW.value:
            return Result.error(422, "INVALID_FIELD", "status can only be set to NEEDS_REVIEW here",
                                "other statuses change through attribution, plans, actions and verification",
                                field="status")
        reason = require_str(body, "reason")
        if isinstance(reason, Result):
            return reason
        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        # 3. idempotency: nothing would change
        sev_change = severity is not None and incident.severity.value != severity
        status_change = status is not None and incident.status is not Status.NEEDS_REVIEW
        if not sev_change and not status_change:
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, "patch replayed; nothing changed",
                            kind="patch")
            return Result(200, {**self._incident_view(incident), "replayed": True})
        # 4. auth
        if is_agent(actor):
            return Result.error(403, "FORBIDDEN", "the agent cannot change severity or status",
                                "a human operator must do this")
        # 5. state precondition
        if incident.status is Status.RESOLVED and sev_change:
            return invalid_transition(incident, "change severity")
        if status_change and Status.NEEDS_REVIEW not in TRANSITIONS[incident.status]:
            return invalid_transition(incident, "move back to review")
        if sev_change:
            before = incident.severity
            incident.severity = Severity(severity)
            incident.severity_reason = f"set by {actor}: {reason}"
            self._rec.event(incident_id, EventType.SEVERITY_CHANGED, actor, f"{before.value} -> {severity}: {reason}",
                            before=before.value, after=severity, manual=True, reason=reason)
        if status_change:
            self._move(incident, Status.NEEDS_REVIEW, actor, reason)
        self._store.save_incident(incident)
        return Result(200, {**self._incident_view(incident), "replayed": False})

    # ------------------------------------------------------------------ plans (R4 recovery ladder)
    def create_plan(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        # 1. field/type
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor")
        if isinstance(actor, Result):
            return actor
        start = require_str(body, "start_rung", optional=True)
        if isinstance(start, Result):
            return start
        if start is not None and start not in KNOWN_ACTIONS:
            return Result.error(422, "INVALID_FIELD", f"unknown rung {start!r}", f"use one of {sorted(KNOWN_ACTIONS)}",
                                field="start_rung")
        key = require_str(body, "idempotency_key", optional=True)
        if isinstance(key, Result):
            return key
        # 2. identifier
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        # 3. idempotency
        history = list(self._store.history(incident_id))
        if key is not None:
            prior = next((e for e in history if e.event_type is EventType.PLAN_PROPOSED
                          and e.data.get("idempotency_key") == key), None)
            if prior is not None:
                self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, f"plan {prior.data['plan_id']} replayed",
                                replay_kind="plan", plan_id=prior.data["plan_id"])
                return Result(200, {**dict(prior.data), "status": incident.status.value, "replayed": True})
        # 4. auth: a plan is a proposal; any identified actor may draft one. Execution is gated separately.
        # 5. state precondition
        a = incident.attribution
        if a is None or a.decision != "ATTRIBUTED" or not a.object_kind:
            return Result.error(409, "ATTRIBUTION_REQUIRED", "a plan needs an attributed cause",
                                "confirm or override the attribution first (POST /incidents/{id}/attribution)",
                                current_status=incident.status.value)
        if incident.status not in _PLANNABLE:
            return invalid_transition(incident, "create a plan")

        policy = self._policy()
        target = f"{a.object_kind}/{a.object_name}"
        start = start or ("roll_back" if a.previous_value is not None else "retry_with_backoff")
        plan_no = 1 + sum(1 for e in history if e.event_type is EventType.PLAN_PROPOSED)
        plan_id = f"PLAN-{incident.id}-{plan_no}"
        failed = failed_actions(history)
        gitops = self._gitops_owned(incident, target, policy)
        steps: list[dict[str, Any]] = []
        for rung in ladder_from(start):
            if rung != "escalate" and (rung, target) in failed:
                continue
            channel = "gitops" if rung == "roll_back" and gitops else "cluster"
            action_id = f"{plan_id}-A{len(steps) + 1}"
            req = ActionRequest(incident.id, plan_id, action_id, rung, target, actor, action_id, False, channel)
            approval = rung != "escalate" and needs_approval(req, policy)
            step: dict[str, Any] = {
                "action_id": action_id, "rung": rung, "action": rung, "target": target, "channel": channel,
                "autonomy": autonomy_for(req, policy).value, "needs_approval": approval,
                "approver_roles": list(policy.approver_roles) if approval else [],
                "suggested_idempotency_key": action_id, "recommended": not steps,
            }
            if rung == "roll_back":
                step.update(field=a.field, from_value=a.current_value, to_value=a.previous_value,
                            revision_id=a.revision_id, change_event=a.change_event)
            steps.append(step)

        if incident.status in (Status.ATTRIBUTED, Status.ESCALATED):
            self._move(incident, Status.PLANNING, actor, f"plan {plan_id}")
        if steps[0]["needs_approval"] and incident.status is Status.PLANNING:
            self._move(incident, Status.AWAITING_APPROVAL, actor, f"{steps[0]['action_id']} needs approval")
        plan = {"plan_id": plan_id, "incident_id": incident.id, "created_by": actor, "target": target,
                "steps": steps, "idempotency_key": key, "note": str(body.get("note") or "")}
        self._rec.event(incident_id, EventType.PLAN_PROPOSED, actor, f"{plan_id}: {' -> '.join(s['rung'] for s in steps)}",
                        **{k: v for k, v in plan.items() if k != "note"}, plan_note=plan["note"])
        self._rec.event(plan_id, EventType.PLAN_PROPOSED, actor, f"plan for {incident.id}", incident_id=incident.id)
        if steps[0]["needs_approval"]:
            self._rec.event(incident_id, EventType.APPROVAL_REQUESTED, actor,
                            f"{steps[0]['action_id']} needs one of {list(policy.approver_roles)}",
                            action_id=steps[0]["action_id"], plan_id=plan_id, approver_roles=list(policy.approver_roles))
        self._store.save_incident(incident)
        return Result(201, {**plan, "status": incident.status.value, "replayed": False})

    def plans(self, incident_id: str) -> list[dict[str, Any]]:
        return [dict(e.data) for e in self._store.history(incident_id) if e.event_type is EventType.PLAN_PROPOSED]

    # ------------------------------------------------------------------ escalate (approvals decision=escalate)
    def escalate(self, incident_id: str, body: Mapping[str, Any]) -> Result:
        if not isinstance(body, Mapping):
            return Result.error(422, "INVALID_BODY", "request body must be a JSON object", "send a JSON object")
        actor = require_str(body, "actor") if "actor" in body else require_str(body, "approver")
        if isinstance(actor, Result):
            return actor
        reason = str(body.get("note") or body.get("reason") or f"escalated by {actor}")
        incident = self._store.get_incident(incident_id)
        if incident is None:
            return unknown_incident(incident_id)
        if incident.status is Status.ESCALATED:
            self._rec.event(incident_id, EventType.ACTION_REPLAYED, actor, "escalation replayed", kind="escalation")
            return Result(200, {**self._incident_view(incident), "replayed": True})
        before = incident.status
        escalate(self._rec, self._notifier, incident, actor, reason, action_id=body.get("action_id"))
        if incident.status is before:
            return invalid_transition(incident, "escalate")
        self._store.save_incident(incident)
        return Result(200, {**self._incident_view(incident), "replayed": False})

    # ------------------------------------------------------------------ internals
    def _move(self, incident: Incident, target: Status, actor: str, reason: str) -> None:
        before = incident.transition(target)
        self._rec.event(incident.id, EventType.STATUS_CHANGED, actor, f"{before.value} -> {target.value}: {reason}",
                        before=before.value, after=target.value, reason=reason)

    def _resolve_revision(self, incident: Incident, given: Mapping[str, str]) -> ConfigRevision | Result:
        revisions = list(self._changes.revisions(incident.scenario_ref))
        event = given["change_event"]
        candidates = [r for r in revisions if event in (r.commit_sha, r.id)]
        if not candidates:
            return Result.error(404, "UNKNOWN_REVISION", f"change_event {event} not found",
                                "use a commit sha or revision id from GET /revisions; none is substituted",
                                revision=event)
        target = f"{given['object_kind']}/{given['object_name']}"
        on_object = [r for r in candidates if target_of(r) == target]
        if not on_object:
            return Result.error(404, "UNKNOWN_OBJECT", f"{target} is not changed by {event}",
                                "name the mesh object that change touched; none is substituted", target=target)
        match = next((r for r in on_object if r.field == given["field"]), None)
        if match is None:
            return Result.error(404, "UNKNOWN_FIELD", f"{event} does not change {given['field']} on {target}",
                                f"fields changed: {sorted(r.field for r in on_object)}", field="field")
        for name, actual in (("previous_value", match.previous_value), ("current_value", match.current_value)):
            if given[name] != actual:
                return Result.error(422, "VALUE_MISMATCH", f"{name} {given[name]!r} does not match revision {match.id}",
                                    f"revision {match.id} records {match.previous_value} -> {match.current_value}",
                                    field=name)
        return match

    def _resolve_evidence(self, incident: Incident, ids: Sequence[str], actor: str) -> tuple[EvidenceItem, ...] | Result:
        ref = incident.scenario_ref
        kinds: dict[str, str] = {}
        kinds.update({m.id: "metric" for m in self._metrics.series(ref)})
        kinds.update({x.id: "log" for x in self._logs.logs(ref)})
        kinds.update({s.id: "trace" for s in self._traces.spans(ref)})
        kinds.update({r.id: "change" for r in self._changes.revisions(ref)})
        unknown = [i for i in ids if i not in kinds]
        if unknown:
            return Result.error(404, "UNKNOWN_EVIDENCE", f"evidence ids not found: {', '.join(unknown)}",
                                "cite ids from GET /observations or GET /revisions; none are invented", unknown=unknown)
        return tuple(EvidenceItem(i, kinds[i], "cited", f"cited by {actor}") for i in dict.fromkeys(ids))

    @staticmethod
    def _thin(items: Sequence[EvidenceItem]) -> list[str]:
        have = {e.kind for e in items}
        return [k for k in REQUIRED_EVIDENCE_KINDS if k not in have]

    @staticmethod
    def _matches(current: Any, revision: ConfigRevision) -> bool:
        return (current is not None and current.decision == "ATTRIBUTED"
                and (current.object_kind, current.object_name, current.field) ==
                (revision.object_kind, revision.object_name, revision.field)
                and current.change_event in (revision.commit_sha, revision.id))

    def _last_operator_decision(self, incident_id: str) -> HistoryEvent | None:
        found = None
        for e in self._store.history(incident_id):
            if e.event_type in (EventType.CAUSE_ATTRIBUTED, EventType.CAUSE_DECLINED) and e.data.get("operator_decision"):
                found = e
        return found

    def _gitops_owned(self, incident: Incident, target: str, policy: SafetyPolicy) -> bool:
        context = self._metrics.scenario(incident.scenario_ref).context or {}
        controllers = (*policy.controllers, *parse_controllers(context.get("controllers")))
        repos = {r.repository for r in self._changes.revisions(incident.scenario_ref) if target_of(r) == target}
        return any(repo == c.path or repo.startswith(c.path.rstrip("/") + "/") for c in controllers for repo in repos)

    @staticmethod
    def _incident_view(incident: Incident) -> dict[str, Any]:
        return {"incident_id": incident.id, "status": incident.status.value, "severity": incident.severity.value,
                "severity_reason": incident.severity_reason}

    @staticmethod
    def _attribution_view(incident: Incident, decision: str) -> dict[str, Any]:
        a = incident.attribution
        return {
            "incident_id": incident.id, "status": incident.status.value, "decision": decision,
            "attribution": None if a is None else {
                "decision": a.decision, "object_kind": a.object_kind, "object_name": a.object_name, "field": a.field,
                "previous_value": a.previous_value, "current_value": a.current_value,
                "change_event": a.change_event, "revision_id": a.revision_id,
                "evidence": [e.id for e in a.evidence],
                "ruled_out": [{"candidate": r.candidate, "reason": r.reason} for r in a.ruled_out],
            },
        }


__all__ = ["ATTRIBUTION_FIELDS", "DECISIONS", "IncidentWorkflow"]
