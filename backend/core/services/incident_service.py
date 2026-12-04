"""Collect -> observe -> attribute -> measure impact. Implements the IncidentCommand driving port."""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from backend.core.domain.config import SloConfig
from backend.core.domain.enums import EventType, Status
from backend.core.domain.models import HistoryEvent, ScenarioInfo
from backend.core.domain.state_machine import Incident
from backend.core.engines import advanced_attribution, advanced_slo, learning, output_guard, slo
from backend.core.engines import attribution as attribution_engine
from backend.core.engines import blast_radius as blast_engine
from backend.core.ports.driven import (
    AuditStore, ChangeEvent, Clock, LogQuery, MetricsQuery, Notification, Reasoning, ReasoningBrief, TraceQuery,
)


class UnknownRecord(Exception):
    def __init__(self, kind: str, identifier: str) -> None:
        self.kind, self.identifier = kind, identifier
        super().__init__(f"unknown {kind}: {identifier}")


@dataclass(frozen=True)
class ReasoningRecord:
    adapter: str
    accepted: bool
    degraded: bool
    summary: str
    evidence: tuple[str, ...]
    guardrail_layer: str = ""
    rejection: str = ""


class IncidentService:
    def __init__(self, metrics: MetricsQuery, logs: LogQuery, traces: TraceQuery, changes: ChangeEvent,
                 reasoning: Reasoning, notifier: Notification, store: AuditStore, clock: Clock,
                 slo_config: Callable[[], SloConfig]) -> None:
        self._metrics, self._logs, self._traces, self._changes = metrics, logs, traces, changes
        self._reasoning, self._notifier, self._store, self._clock = reasoning, notifier, store, clock
        self._slo_config = slo_config
        self._seen_outputs: dict[tuple[str, str], int] = {}

    # queries -------------------------------------------------------------
    def incidents(self) -> Sequence[Incident]:
        return self._store.list_incidents()

    def incident(self, incident_id: str) -> Incident:
        found = self._store.get_incident(incident_id)
        if found is None:
            raise UnknownRecord("incident", incident_id)
        return found

    def indicators(self, ref: str) -> dict[str, slo.Indicator]:
        info = self._metrics.scenario(ref)
        config = self._slo_config()
        if info.window is not None:
            found = advanced_slo.evaluate(self._metrics.counters(ref), info.window, config)
            return {found[0].service: found[0]} if found else {}
        out = {}
        for name in config.services:
            result = self._indicator(info, config, name)
            if result:
                out[name] = result
        return out

    def evidence_records(self, incident: Incident) -> dict[str, Any]:
        """Full records behind every evidence link."""
        if incident.attribution is None:
            return {}
        wanted = {e.id for e in incident.attribution.evidence}
        return {r.id: r for r in self._records(incident.scenario_ref) if r.id in wanted}

    def known_ids(self, incident: Incident) -> set[str]:
        return {r.id for r in self._records(incident.scenario_ref)}

    def calibration(self) -> dict[str, Any]:
        """R14: attribution precision, correct-abstention rate and evidence-path validity over stored incidents."""
        return learning.calibration(self._store.list_incidents(), self._store.history, self.known_ids)

    def pir(self, incident_id: str) -> dict[str, Any]:
        """R14: structured Post-Incident Review from the stored incident and its history."""
        incident = self.incident(incident_id)
        return learning.build_pir(incident, self._store.history(incident_id))

    def _records(self, ref: str) -> tuple[Any, ...]:
        return (*self._metrics.series(ref), *self._logs.logs(ref), *self._traces.spans(ref),
                *self._changes.revisions(ref), *self._metrics.counters(ref), *self._changes.change_events(ref))

    # commands ------------------------------------------------------------
    def run_scenario(self, ref: str, actor: str = "platform") -> tuple[Incident | None, bool]:
        """Detect and analyse. Returns (incident, replayed). Same window is never duplicated."""
        info = self._metrics.scenario(ref)
        for existing in self._store.list_incidents():
            if existing.scenario_ref == info.ref and existing.status is not Status.RESOLVED:
                return existing, True
        if info.window is not None:
            return self._run_advanced(info, actor), False

        config = self._slo_config()
        service = next((n for n, s in config.services.items() if s.edge_path), None)
        indicator = self._indicator(info, config, service) if service else None
        if indicator is None:
            return None, False
        series = self._metrics.series(info.ref)
        unhealthy = any(m.name == "kube_pod_status_ready" and m.value == 0 for m in series)
        raw = indicator.requests_path.raw if indicator.requests_path else indicator.primary
        if raw.burn_rate < 1 and not unhealthy:
            return None, False

        incident = Incident(self._store.next_incident_id(), info.ref, service,
                            f"{info.title}: {raw.error_rate:.2%} raw errors on {service}", self._clock.now())
        self._event(incident, EventType.INCIDENT_DETECTED, actor, "anomaly observed", scenario=info.ref,
                    raw_errors=raw.errors, requests=raw.total)
        self._move(incident, Status.ATTRIBUTING, actor)
        self._apply_indicator(incident, indicator, actor)

        found = attribution_engine.attribute(info, series, self._logs.logs(info.ref), self._traces.spans(info.ref),
                                             self._changes.revisions(info.ref), indicator)
        incident.attribution = found
        self._apply_impact(incident, indicator, config, actor)
        incident.reasoning = self._explain(incident, info.ref, actor)

        attributed = found.decision == "ATTRIBUTED"
        self._event(incident, EventType.CAUSE_ATTRIBUTED if attributed else EventType.CAUSE_DECLINED, actor,
                    found.narrative, evidence=[e.id for e in found.evidence],
                    missing=list(found.missing_evidence))
        # An AI failure never discards the analysis, but a human must look before it is trusted.
        healthy_ai = incident.reasoning.accepted and not incident.reasoning.degraded
        self._move(incident, Status.ATTRIBUTED if attributed and healthy_ai else Status.NEEDS_REVIEW, actor)
        self._store.save_incident(incident)
        self._notifier.notify(incident.id, incident.severity.value, incident.summary)
        return incident, False

    def _run_advanced(self, info: ScenarioInfo, actor: str) -> Incident | None:
        """Part II: 72 h counters, OTLP and four change sources (R8-R10, R12, R14)."""
        config = self._slo_config()
        found = advanced_slo.evaluate(self._metrics.counters(info.ref), info.window, config)
        if found is None or not found[1].anomalous:
            return None
        indicator, adv = found
        service = indicator.service
        if adv.availability_firing:
            what = f"{indicator.primary.error_rate:.2%} errors on {service} (1h), tiers {list(adv.firing_tiers)}"
        elif adv.latency_firing_routes:
            what = f"latency SLI breached on {', '.join(adv.latency_firing_routes)}; availability within objective"
        else:
            what = "merchant(s) " + ", ".join(m.merchant for m in adv.merchant_alerts) + " failing inside a " \
                   "healthy aggregate"
        incident = Incident(self._store.next_incident_id(), info.ref, service, f"{info.title}: {what}",
                            self._clock.now())
        self._event(incident, EventType.INCIDENT_DETECTED, actor, "anomaly observed", scenario=info.ref,
                    **advanced_slo.as_mapping(adv))
        self._move(incident, Status.ATTRIBUTING, actor)
        self._apply_indicator(incident, indicator, actor)

        prior = learning.priors(self._store.list_incidents(), self._store.history)
        attribution = advanced_attribution.attribute(
            info, self._metrics.counters(info.ref), self._logs.logs(info.ref), self._traces.spans(info.ref),
            self._changes.change_events(info.ref), indicator, config, prior)
        incident.attribution = attribution
        detail = attribution.advanced
        for flag in detail.injection_flags:
            self._event(incident, EventType.INJECTION_FLAGGED, actor,
                        f"{flag.source_kind} {flag.source_id} contains instructions addressed to the agent; "
                        "treated as data, not followed", source_id=flag.source_id, source_kind=flag.source_kind,
                        patterns=list(flag.patterns), excerpt=flag.excerpt)
        self._apply_impact(incident, indicator, config, actor)
        incident.reasoning = self._explain(incident, info.ref, actor)

        attributed = attribution.decision == "ATTRIBUTED"
        self._event(incident, EventType.CAUSE_ATTRIBUTED if attributed else EventType.CAUSE_DECLINED, actor,
                    attribution.narrative, evidence=[e.id for e in attribution.evidence],
                    missing=list(attribution.missing_evidence), cause_kind=detail.cause_kind,
                    phase=detail.phase, applied_corrections=list(detail.applied_corrections),
                    alert_groups=[{"alerts": g.alerts, "services": list(g.services)} for g in detail.alert_groups])
        healthy_ai = incident.reasoning.accepted and not incident.reasoning.degraded
        self._move(incident, Status.ATTRIBUTED if attributed and healthy_ai else Status.NEEDS_REVIEW, actor)
        self._store.save_incident(incident)
        self._notifier.notify(incident.id, incident.severity.value, incident.summary)
        return incident

    def recompute(self, actor: str = "operator") -> Sequence[Incident]:
        """Re-evaluate stored telemetry under the current configuration; status and history are kept."""
        config = self._slo_config()
        changed = []
        for incident in self._store.list_incidents():
            info = self._metrics.scenario(incident.scenario_ref)
            if info.window is not None:
                found = advanced_slo.evaluate(self._metrics.counters(info.ref), info.window, config,
                                              incident.service)
                indicator = found[0] if found else None
            else:
                indicator = self._indicator(info, config, incident.service)
            if indicator is None:
                continue
            self._apply_indicator(incident, indicator, actor)
            self._apply_impact(incident, indicator, config, actor)
            self._store.save_incident(incident)
            changed.append(incident)
        return changed

    # internals -----------------------------------------------------------
    def _indicator(self, info: ScenarioInfo, config: SloConfig, service: str) -> slo.Indicator | None:
        return slo.compute(self._metrics.observations(info.ref), self._metrics.series(info.ref), info.window_start,
                           info.window_end, config, service)

    def _apply_indicator(self, incident: Incident, indicator: slo.Indicator, actor: str) -> None:
        incident.indicator = indicator
        incident.error_budget_consumed = indicator.budget.consumed_fraction
        incident.error_budget_remaining = indicator.budget.remaining_fraction
        self._event(incident, EventType.INDICATOR_COMPUTED, actor,
                    f"SLI {indicator.primary.sli:.5f}, burn {indicator.primary.burn_rate:.1f}x",
                    objective=indicator.objective, firing_tiers=list(indicator.firing_tiers),
                    excluded={e.id: e.removed for e in indicator.requests_path.exclusions}
                    if indicator.requests_path else {})

    def _apply_impact(self, incident: Incident, indicator: slo.Indicator, config: SloConfig, actor: str) -> None:
        if indicator.advanced is not None and getattr(incident.attribution, "advanced", None) is not None:
            radius, level, reason = advanced_attribution.impact(indicator, incident.attribution)
        else:
            radius = blast_engine.measure(self._metrics.observations(incident.scenario_ref),
                                          self._metrics.series(incident.scenario_ref), indicator,
                                          incident.attribution, config)
            level, reason = blast_engine.severity(indicator, radius, incident.attribution)
        before = incident.severity
        first = incident.blast_radius is None
        incident.blast_radius, incident.severity, incident.severity_reason = radius, level, reason
        if first or before is not level:
            self._event(incident, EventType.SEVERITY_CHANGED, actor, reason,
                        before=None if first else before.value, after=level.value)

    def _explain(self, incident: Incident, ref: str, actor: str) -> ReasoningRecord:
        found = incident.attribution
        brief = ReasoningBrief(
            incident.id,
            {
                "decision": found.decision, "narrative": found.narrative, "failure_mode": found.failure_mode.value,
                "severity": incident.severity.value, "burn_rate": round(incident.indicator.primary.burn_rate, 2),
                "missing_evidence": list(found.missing_evidence),
                **(advanced_attribution.summary_facts(found) if getattr(found, "advanced", None) else {}),
            },
            [{"id": e.id, "kind": e.kind, "summary": e.summary} for e in found.evidence],
        )
        out = self._reasoning.explain(brief)
        known = {r.id for r in self._records(ref)}
        digest = (incident.id, hashlib.sha256(out.raw.encode()).hexdigest())
        verdict = output_guard.check(out.raw, known, self._seen_outputs.get(digest, 0))
        self._seen_outputs[digest] = self._seen_outputs.get(digest, 0) + 1
        record = ReasoningRecord(
            out.adapter, verdict.accepted, out.degraded,
            verdict.summary if verdict.accepted else found.narrative,
            verdict.evidence if verdict.accepted else tuple(e.id for e in found.evidence),
            verdict.layer, verdict.reason or (out.error or ""),
        )
        ok = verdict.accepted and not out.degraded
        self._event(incident, EventType.REASONING_COMPLETED if ok else EventType.REASONING_REJECTED, actor,
                    record.rejection or "reasoning accepted", adapter=out.adapter, layer=verdict.layer,
                    degraded=out.degraded)
        return record

    def _move(self, incident: Incident, target: Status, actor: str) -> None:
        before = incident.transition(target)
        self._event(incident, EventType.STATUS_CHANGED, actor, f"{before.value} -> {target.value}",
                    before=before.value, after=target.value)

    def _event(self, incident: Incident, kind: EventType, actor: str, note: str, **data: Any) -> None:
        self._store.append_event(HistoryEvent(uuid.uuid4().hex, incident.id, kind, actor, self._clock.now(),
                                              note, data))
