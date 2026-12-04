"""R14: learn from operators. Calibration metrics, Post-Incident Reviews, and reuse of earlier corrections.

Ground truth for calibration is held by the organisers, so this module never invents it: precision and abstention
rates are computed only from operator verdicts recorded on incidents, and report null with their denominators when
no verdict exists. Evidence-path validity needs no labels: every cited evidence ID must resolve to a real record.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from backend.core.domain.enums import EventType, FailureMode
from backend.core.domain.models import HistoryEvent, to_display
from backend.core.domain.state_machine import Incident
from backend.core.engines.advanced_attribution import Prior

VERDICTS = ("correct", "incorrect", "abstain_correct", "abstain_wrong")
_MODE_TO_MECHANISM = {
    FailureMode.POOL_OVERFLOW: "pool_overflow",
    FailureMode.NO_HEALTHY_UPSTREAM: "outlier_ejection",
    FailureMode.UPSTREAM_ERROR: "upstream_error",
}

History = Callable[[str], Sequence[HistoryEvent]]


def mechanism_key(incident: Incident) -> tuple[str, str | None]:
    a = incident.attribution
    detail = getattr(a, "advanced", None)
    if detail is not None:
        return detail.mechanism.kind, detail.mechanism.upstream
    mode = getattr(a, "failure_mode", None)
    return _MODE_TO_MECHANISM.get(mode, "unknown"), getattr(a, "upstream", None)


def _corrections(history: Sequence[HistoryEvent], kind: str) -> list[HistoryEvent]:
    return [e for e in history if e.event_type is EventType.OPERATOR_CORRECTION
            and e.data.get("correction_kind") == kind]


# --------------------------------------------------------------------------------------------- correction reuse


def priors(incidents: Sequence[Incident], history: History, exclude: str | None = None) -> list[Prior]:
    """Operator attribution corrections from other incidents, newest last, keyed by mechanism signature."""
    out: list[Prior] = []
    for incident in incidents:
        if incident.id == exclude or incident.attribution is None:
            continue
        mech, upstream = mechanism_key(incident)
        for e in _corrections(history(incident.id), "attribution"):
            after = e.data.get("after") or {}
            if after.get("object_kind") and after.get("object_name"):
                out.append(Prior(e.id, incident.id, mech, upstream, str(after["object_kind"]),
                                 str(after["object_name"]), str(after.get("field") or "")))
    return out


# --------------------------------------------------------------------------------------------- calibration


def _verdict(incident: Incident, history: Sequence[HistoryEvent]) -> str | None:
    explicit = _corrections(history, "verdict")
    if explicit:
        return str((explicit[-1].data.get("after") or {}).get("verdict") or "") or None
    if incident.attribution is not None and incident.attribution.decision == "ATTRIBUTED" \
            and _corrections(history, "attribution"):
        return "incorrect"          # an operator replaced the attribution
    return None


def _metric(numerator: int, denominator: int, definition: str) -> dict[str, Any]:
    return {"value": round(numerator / denominator, 4) if denominator else None, "numerator": numerator,
            "denominator": denominator, "definition": definition}


def calibration(incidents: Sequence[Incident], history: History,
                known_ids: Callable[[Incident], set[str]]) -> dict[str, Any]:
    attributed = attributed_ok = abstained = abstained_ok = cited = valid = 0
    rows = []
    for incident in incidents:
        a = incident.attribution
        if a is None:
            continue
        events = history(incident.id)
        verdict = _verdict(incident, events)
        if a.decision == "ATTRIBUTED" and verdict in ("correct", "incorrect"):
            attributed += 1
            attributed_ok += verdict == "correct"
        if a.decision != "ATTRIBUTED" and verdict in ("abstain_correct", "abstain_wrong"):
            abstained += 1
            abstained_ok += verdict == "abstain_correct"
        ids = [e.id for e in a.evidence]
        ids += list(getattr(incident.reasoning, "evidence", ()) or ())
        known = known_ids(incident)
        bad = sorted({i for i in ids if i not in known})
        cited += len(ids)
        valid += len(ids) - sum(1 for i in ids if i not in known)
        rows.append({"incident_id": incident.id, "scenario": incident.scenario_ref, "decision": a.decision,
                     "confidence": a.confidence, "verdict": verdict, "evidence_cited": len(ids),
                     "evidence_unresolved": bad})
    return {
        "attribution_precision": _metric(attributed_ok, attributed,
                                         "ATTRIBUTED incidents an operator marked correct / ATTRIBUTED with a verdict"),
        "correct_abstention_rate": _metric(abstained_ok, abstained,
                                           "declined incidents an operator marked abstain_correct / declined with a "
                                           "verdict"),
        "evidence_path_validity": _metric(valid, cited,
                                          "cited evidence IDs that resolve to a stored record / all cited IDs"),
        "incidents": rows,
        "note": "verdicts come from POST /incidents/{id}/corrections with kind=verdict; no verdict -> null, never "
                "a guessed number (organiser ground truth is not in this repository)",
    }


# --------------------------------------------------------------------------------------------- PIR


def _event_row(e: HistoryEvent) -> dict[str, Any]:
    return {"at": e.timestamp.isoformat(), "at_display": to_display(e.timestamp), "event": e.event_type.value,
            "actor": e.actor, "note": e.note}


def _action_items(incident: Incident) -> list[str]:
    a = incident.attribution
    d = getattr(a, "advanced", None)
    items: list[str] = []
    gaps = list(getattr(d, "evidence_gaps", ()) or ()) + list(getattr(a, "missing_evidence", ()) or ())
    text = " ".join(gaps).lower()
    if "no trace spans" in text or "no trace evidence" in text:
        items.append("Keep error traces: tail-sample every 5xx/UO span so attribution has trace evidence")
    if "orphan client" in text:
        items.append("Fix trace-context propagation on the edge: CLIENT spans arrive without a parent")
    if "neither a known trace_id nor an x-request-id" in text:
        items.append("Add trace_id and x-request-id to proxy access logs so logs join to requests")
    if "proxystatsmatcher" in text:
        items.append("Add the missing upstream_rq_* stats to proxyStatsMatcher.inclusionRegexps")
    if "rewritten" in text:
        items.append("Protect infra branches from force-push and mirror the Kubernetes audit log off-cluster")
    if "overlaps" in text:
        items.append("Alert on absent_over_time() for SLI series; a scrape gap hid the change window")
    if d is not None:
        if d.phase == "cause_removed_symptom_persists":
            items.append("Bound retries (retry budget / circuit breaker) so a removed cause cannot leave a "
                         "metastable retry storm; pre-approve load shedding")
        if d.latent_risks:
            items.append("Load-test tightened pool limits against the 72 h peak before merging")
        if d.injection_flags:
            items.append("Review the authors of records carrying agent-directed instructions; keep them as data")
        if d.alert_groups:
            items.append("Route per-service error alerts through dependency-aware grouping (one page per cause)")
        if d.mechanism.kind == "merchant_isolated":
            items.append("Page on the per-merchant SLI; the aggregate hides a merchant failing 100%")
    if a is not None and a.decision != "ATTRIBUTED" and not items:
        items.append("Close the evidence gaps listed above before the next occurrence")
    return items


def build_pir(incident: Incident, history: Sequence[HistoryEvent]) -> dict[str, Any]:
    a, ind = incident.attribution, incident.indicator
    d = getattr(a, "advanced", None)
    adv = getattr(ind, "advanced", None)
    v = incident.verification
    timeline = []
    if d is not None:
        for c in d.candidates:
            if c.status in ("leading", "revert", "unverifiable") or c.reverted_by:
                timeline.append({"at": c.effective_at.isoformat(), "at_display": to_display(c.effective_at),
                                 "event": f"change:{c.status}", "actor": c.actor,
                                 "note": f"{c.change_id} {c.source} {c.target} {c.field or ''} "
                                         f"{c.previous_value} -> {c.current_value}"})
        if d.onset is not None:
            timeline.append({"at": d.onset.isoformat(), "at_display": to_display(d.onset), "event": "symptom_onset",
                             "actor": "telemetry", "note": d.mechanism.summary})
    timeline += [_event_row(e) for e in history]
    timeline.sort(key=lambda r: r["at"])
    corrections = [{"id": e.id, "operator": e.actor, "kind": e.data.get("correction_kind"),
                    "after": e.data.get("after"), "note": e.data.get("operator_note")}
                   for e in history if e.event_type is EventType.OPERATOR_CORRECTION]
    impact: dict[str, Any] = {
        "severity": incident.severity.value, "severity_reason": incident.severity_reason,
        "sli_1h": getattr(getattr(ind, "primary", None), "sli", None),
        "burn_rate_1h": getattr(getattr(ind, "primary", None), "burn_rate", None),
        "error_budget_consumed": incident.error_budget_consumed,
        "blast_radius": {"scope": getattr(incident.blast_radius, "scope", None),
                         "services": list(getattr(incident.blast_radius, "services", ()) or ()),
                         "routes": [r.route for r in getattr(incident.blast_radius, "routes", ()) or ()]},
    }
    detection: dict[str, Any] = {"firing_tiers": list(getattr(ind, "firing_tiers", ()) or ())}
    if adv is not None:
        impact["latency_routes"] = list(adv.latency_firing_routes)
        impact["merchants"] = [{"merchant": m.merchant, "error_ratio": m.error_ratio,
                                "hidden_in_aggregate": m.hidden_in_aggregate} for m in adv.merchant_alerts]
        detection.update({
            "availability_firing": adv.availability_firing, "latency_firing_routes": list(adv.latency_firing_routes),
            "merchant_alerts": [m.merchant for m in adv.merchant_alerts],
            "no_data_alerts": [{"from": n.start_display, "to": n.end_display, "series": n.series_count}
                               for n in adv.no_data_alerts],
            "counter_resets_handled": len(adv.counter_resets),
            "low_traffic_guarded": [r.route for r in adv.low_traffic if not r.paging and r.errors],
        })
    root = {
        "decision": getattr(a, "decision", None), "confidence": getattr(a, "confidence", None),
        "narrative": getattr(a, "narrative", None),
        "object": f"{a.object_kind}/{a.object_name}" if a is not None and a.object_kind else None,
        "field": getattr(a, "field", None), "previous_value": getattr(a, "previous_value", None),
        "current_value": getattr(a, "current_value", None), "change_event": getattr(a, "change_event", None),
        "ruled_out": [{"candidate": r.candidate, "reason": r.reason} for r in getattr(a, "ruled_out", ()) or ()],
    }
    if d is not None:
        root.update({"cause_kind": d.cause_kind, "mechanism": d.mechanism.kind, "upstream": d.mechanism.upstream,
                     "dependency": d.mechanism.dependency, "discriminator": d.discriminator, "phase": d.phase,
                     "held_step": d.held_step, "sources_searched": d.sources_searched,
                     "latent_risks": list(d.latent_risks)})
    gaps = list(getattr(d, "evidence_gaps", ()) or ()) or list(getattr(a, "missing_evidence", ()) or ())
    went_well, went_poorly = [], []
    if a is not None and a.decision == "ATTRIBUTED":
        went_well.append("cause attributed by mechanism with linked metric, log and trace evidence")
    elif a is not None:
        went_well.append("declined to guess: the incident was routed to review with the missing evidence listed")
    if d is not None and d.injection_flags:
        went_well.append(f"{len(d.injection_flags)} agent-directed instruction(s) flagged and ignored")
    if d is not None and d.alert_groups:
        went_well.append("alert storm collapsed into one incident")
    if gaps:
        went_poorly.append(f"{len(gaps)} evidence gap(s) limited certainty")
    if d is not None and d.phase == "cause_removed_symptom_persists":
        went_poorly.append("removing the cause did not end the outage (metastable retry load)")
    return {
        "incident_id": incident.id, "scenario": incident.scenario_ref, "title": incident.summary,
        "status": incident.status.value, "created_at": incident.created_at.isoformat(),
        "created_at_display": to_display(incident.created_at),
        "impact": impact, "detection": detection, "root_cause": root, "evidence_gaps": gaps,
        "verification": None if v is None else {"cause_removed": v.cause_removed,
                                                 "symptom_resolved": v.symptom_resolved, "by": v.actor,
                                                 "at_display": to_display(v.at)},
        "injection_flags": [{"source": f.source_id, "kind": f.source_kind, "patterns": list(f.patterns)}
                            for f in (getattr(d, "injection_flags", ()) or ())],
        "corrections": corrections,
        "corrections_applied": list(getattr(d, "applied_corrections", ()) or ()),
        "timeline": timeline, "what_went_well": went_well, "what_went_poorly": went_poorly,
        "action_items": _action_items(incident),
        "note": "times are stored in UTC and displayed in Bangladesh Standard Time (UTC+6)",
    }


def pir_markdown(pir: Mapping[str, Any]) -> str:
    root, impact = pir["root_cause"], pir["impact"]
    lines = [f"# Post-Incident Review: {pir['incident_id']}", "", f"**{pir['title']}**", "",
             f"- Scenario: `{pir['scenario']}`  Status: {pir['status']}  Opened: {pir['created_at_display']}",
             f"- Severity: {impact['severity']} ({impact['severity_reason']})", "", "## Root cause", "",
             str(root.get("narrative") or "not determined"), "",
             f"- Decision: {root.get('decision')} ({root.get('confidence')})"]
    if root.get("object"):
        lines.append(f"- Change: `{root['object']}` `{root.get('field')}` {root.get('previous_value')} -> "
                     f"{root.get('current_value')} ({root.get('change_event')})")
    for r in root.get("ruled_out") or []:
        lines.append(f"- Ruled out: {r['candidate']}: {r['reason']}")
    lines += ["", "## Evidence gaps", ""] + [f"- {g}" for g in pir["evidence_gaps"] or ["none"]]
    lines += ["", "## Timeline (BST)", ""] + [f"- {r['at_display']} `{r['event']}` {r['actor']}: {r['note']}"
                                              for r in pir["timeline"]]
    lines += ["", "## What went well", ""] + [f"- {x}" for x in pir["what_went_well"] or ["-"]]
    lines += ["", "## What went poorly", ""] + [f"- {x}" for x in pir["what_went_poorly"] or ["-"]]
    lines += ["", "## Action items", ""] + [f"- [ ] {x}" for x in pir["action_items"] or ["none"]]
    if pir["corrections_applied"]:
        lines += ["", "## Earlier corrections reused", ""] + [
            f"- {c['correction_id']} -> {c['target']}" for c in pir["corrections_applied"]]
    return "\n".join(lines) + "\n"
