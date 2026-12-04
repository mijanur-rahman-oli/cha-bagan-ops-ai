"""R9, R10, R12: attribution over 72 h counters, OTLP traces/logs and four change sources (Part II).

Mechanism first, recency last: the response_flags x reporter signature at onset decides which kinds of change can
explain the symptom; every change from git, gitops, k8s_audit and feature_flag is then scored against it. Free text
(commit messages, log bodies) is scanned for injection and never used for scoring. Nothing here names a scenario,
service, merchant or SHA: all identifiers come from the data.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Mapping, Sequence

from backend.core.domain.config import SloConfig
from backend.core.domain.enums import FailureMode, Severity
from backend.core.domain.models import ChangeRecord, CounterSeries, LogLine, ScenarioInfo, TraceSpan, to_display
from backend.core.engines import advanced_slo as aslo
from backend.core.engines.attribution import Attribution, EvidenceItem, RuledOut
from backend.core.engines.blast_radius import Amplification, BlastRadius, RouteImpact
from backend.core.engines.guardrails import InjectionFlag, scan_text
from backend.core.engines.slo import Indicator

MECHANISM_MINUTES = 10          # signature is read over the first minutes after onset
PRECEDES_WINDOW = timedelta(minutes=15)
ON_PATH_WINDOW = timedelta(hours=2)
_SUFFIXES = ("-service", "-svc", "-api", "-server", "-app")
_MESH_KINDS = frozenset({"DestinationRule", "VirtualService", "PeerAuthentication", "EnvoyFilter", "Sidecar"})
_WORKLOAD_KINDS = frozenset({"Deployment", "StatefulSet", "HorizontalPodAutoscaler", "Service"})
_APP_CONFIG_KINDS = frozenset({"ConfigMap", "FeatureFlag", "Secret"})
_DEPENDENCY_TEXT = re.compile(r"\b(pool exhausted|too many connections|connection pool|deadlock|lock wait)\b", re.I)
_OVERFLOW_STATS = {
    "envoy_cluster_upstream_cx_overflow": ("upstream_cx_overflow", ("maxConnections", "http1MaxPendingRequests")),
    "envoy_cluster_upstream_rq_pending_overflow": ("upstream_rq_pending_overflow",
                                                   ("http1MaxPendingRequests", "maxConnections")),
    "envoy_cluster_upstream_rq_active_overflow": ("upstream_rq_active_overflow", ("http2MaxRequests",)),
}

# --------------------------------------------------------------------------------------------- records


@dataclass(frozen=True)
class Mechanism:
    kind: str                       # pool_overflow | outlier_ejection | upstream_error | dependency_saturation |
    #                                 edge_application_error | gray_failure | merchant_isolated | none
    failure_mode: FailureMode
    flag: str
    reporter: str
    upstream: str | None
    field_family: tuple[str, ...]
    signature: dict[str, int]
    summary: str
    current_kind: str               # signature over the last minutes, for "cause removed, symptom persists"
    stats_missing: tuple[str, ...] = ()
    dependency: str | None = None


@dataclass(frozen=True)
class Correlation:
    spans: int
    traces: int
    logs: int
    logs_joined_by_trace_id: int
    logs_joined_by_request_id: int
    logs_unjoined: tuple[str, ...]
    orphan_client_spans: tuple[str, ...]
    orphans_joined_by_trace_id: int
    gaps: tuple[str, ...]


@dataclass(frozen=True)
class Candidate:
    change_id: str
    source: str
    target: str
    field: str | None
    previous_value: str | None
    current_value: str | None
    at: datetime
    effective_at: datetime
    actor: str
    relation: str | None            # upstream | edge | None
    fit: int                        # 0 mechanism mismatch .. 3 exact mechanism family
    score: int
    status: str                     # leading | ranked | ruled_out | unverifiable | revert
    reasons: tuple[str, ...]
    ruled_out_reason: str | None = None
    reverted_by: str | None = None
    prior: str | None = None        # correction id that boosted this candidate


@dataclass(frozen=True)
class AlertGroup:
    alerts: int
    services: tuple[str, ...]
    first_at: datetime
    last_at: datetime
    log_ids: tuple[str, ...]
    root_cause: str | None
    incident_count: int
    note: str


@dataclass(frozen=True)
class Prior:
    """An operator correction from an earlier incident, keyed by its mechanism signature."""

    correction_id: str
    from_incident: str
    mechanism: str
    upstream: str | None
    object_kind: str
    object_name: str
    field: str


@dataclass(frozen=True)
class AdvancedDetail:
    cause_kind: str                 # change | dependency | unknown
    symptom: str                    # availability | latency | merchant | none
    onset: datetime | None
    onset_display: str | None
    mechanism: Mechanism
    candidates: tuple[Candidate, ...]
    discriminator: str | None
    correlation: Correlation
    sources_searched: dict[str, dict[str, int]]
    phase: str
    held_step: dict[str, Any] | None
    no_revert_loop: bool
    alert_groups: tuple[AlertGroup, ...]
    injection_flags: tuple[InjectionFlag, ...]
    applied_corrections: tuple[dict[str, Any], ...]
    latent_risks: tuple[str, ...]
    evidence_gaps: tuple[str, ...]


# --------------------------------------------------------------------------------------------- helpers


def _base(service: str) -> str:
    for suffix in _SUFFIXES:
        if service.endswith(suffix) and len(service) > len(suffix):
            return service[: -len(suffix)]
    return service


def _related(change: ChangeRecord, upstream: str | None, edge: str, known: set[str]) -> str | None:
    """Exact name for mesh/workload objects; owner prefix for app config, never a look-alike of another service."""
    name = change.object_name
    for role, service in (("upstream", upstream), ("edge", edge)):
        if not service:
            continue
        if change.object_kind in _MESH_KINDS or change.object_kind in _WORKLOAD_KINDS:
            if name == service:
                return role
            continue
        base = _base(service)
        if name == service or name.startswith((base + "-", base + ".", base + "_")):
            # "fx-rates-cache-config" belongs to fx-rates-cache, not fx-rates-service
            if any(other != service and name.startswith(other) for other in known):
                continue
            return role
    return None


def _number(text: str | None) -> float | None:
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None


def _labels(c: CounterSeries) -> str:
    return ",".join(f"{k}={v}" for k, v in c.labels.items())


def _sum_range(c: CounterSeries, start: int, end: int) -> float:
    return aslo.range_sum(aslo.deltas_of(c), start, end)


def _known_services(counters: Sequence[CounterSeries], spans: Sequence[TraceSpan], logs: Sequence[LogLine],
                    changes: Sequence[ChangeRecord]) -> set[str]:
    names: set[str] = set()
    for c in counters:
        for key in ("destination_service", "source_workload", "workload"):
            if c.labels.get(key):
                names.add(c.labels[key])
    names.update(s.service for s in spans)
    names.update(str(s.attributes.get("server.address")) for s in spans if s.attributes.get("server.address"))
    names.update(x.service for x in logs)
    names.update(ch.object_name for ch in changes if ch.object_kind in _MESH_KINDS | _WORKLOAD_KINDS)
    return {n for n in names if n and n != "unknown"}


def _matcher_allows(context: Mapping[str, Any], stat: str) -> bool | None:
    matcher = (context or {}).get("proxy_stats_matcher") or {}
    rules = list(matcher.get("inclusionRegexps") or []) + list(matcher.get("inclusionPrefixes") or [])
    if not rules:
        return None
    for rule in rules:
        try:
            if re.search(rule, f"cluster.x.{stat}") or (rule and f"cluster.x.{stat}".startswith(rule)):
                return True
        except re.error:
            continue
    return False


# --------------------------------------------------------------------------------------------- correlation (R9)


def correlate(spans: Sequence[TraceSpan], logs: Sequence[LogLine]) -> Correlation:
    by_trace: dict[str, list[TraceSpan]] = {}
    for s in spans:
        by_trace.setdefault(s.trace_id, []).append(s)
    ids = {s.span_id for s in spans}
    request_ids = {str(v) for s in spans for k, v in s.attributes.items()
                   if k in ("x-request-id", "guid:x-request-id", "http.request.id") and v}
    orphans = [s for s in spans if s.span_kind == "CLIENT" and (not s.parent_span_id or s.parent_span_id not in ids)]
    joined_orphans = sum(1 for s in orphans if any(o.span_kind == "SERVER" for o in by_trace.get(s.trace_id, ())))
    by_tid = by_rid = 0
    unjoined: list[str] = []
    for line in logs:
        if line.trace_id and line.trace_id in by_trace:
            by_tid += 1
        elif line.request_id and str(line.request_id) in request_ids:
            by_rid += 1
        else:
            unjoined.append(line.id)
    gaps = []
    if not spans:
        gaps.append("no trace spans exported for the window (sampled out or collector gap): trace evidence missing")
    if orphans:
        gaps.append(f"{len(orphans)} orphan CLIENT span(s) {', '.join(s.id for s in orphans[:5])}: parent context "
                    f"lost in propagation; {joined_orphans} re-joined by trace_id only")
    if unjoined:
        gaps.append(f"{len(unjoined)} log line(s) {', '.join(unjoined[:5])} carry neither a known trace_id nor an "
                    "x-request-id: joined by service and time only, so they cannot confirm a specific request")
    return Correlation(len(spans), len(by_trace), len(logs), by_tid, by_rid, tuple(unjoined),
                       tuple(s.id for s in orphans), joined_orphans, tuple(gaps))


# --------------------------------------------------------------------------------------------- mechanism (R10)


def _flag_matrix(counters: Sequence[CounterSeries], start: int, end: int,
                 skip: Sequence[str]) -> dict[tuple[str, str, str, str], float]:
    out: dict[tuple[str, str, str, str], float] = {}
    for c in counters:
        code = c.labels.get("response_code", "")
        if c.name != "istio_requests_total" or not code.startswith("5") or any(k in c.labels for k in skip):
            continue
        key = (c.labels.get("reporter", ""), c.labels.get("response_flags", "-") or "-",
               c.labels.get("destination_service", ""), c.labels.get("source_workload", ""))
        out[key] = out.get(key, 0.0) + _sum_range(c, start, end)
    return out


def _classify(matrix: Mapping[tuple[str, str, str, str], float], edge: str,
              baseline_edge_5xx: float) -> tuple[str, str | None, str, str]:
    def total(pred) -> tuple[float, str | None]:
        hits: dict[str, float] = {}
        for (rep, flag, dest, src), v in matrix.items():
            if v > 0 and pred(rep, flag, dest, src):
                hits[dest] = hits.get(dest, 0.0) + v
        if not hits:
            return 0.0, None
        dest = max(hits, key=hits.get)
        return hits[dest], dest

    uo, up_uo = total(lambda r, f, d, s: r == "source" and f == "UO" and d != edge)
    uh, up_uh = total(lambda r, f, d, s: r == "source" and f == "UH" and d != edge)
    dash_src, up_src = total(lambda r, f, d, s: r == "source" and f == "-" and d != edge)
    dash_dst, up_dst = total(lambda r, f, d, s: r == "destination" and d != edge and d == up_src)
    edge_5xx, _ = total(lambda r, f, d, s: r == "destination" and d == edge)
    if uo > 0:
        return "pool_overflow", up_uo, "UO", "source"
    if uh > 0:
        return "outlier_ejection", up_uh, "UH", "source"
    if dash_src > 0 and dash_dst > 0:
        return "upstream_error", up_src, "-", "both"
    if edge_5xx > max(3.0 * baseline_edge_5xx, 1.0) and baseline_edge_5xx >= 0:
        return "edge_application_error", edge, "-", "destination"
    return "none", None, "", ""


def mechanism(info: ScenarioInfo, counters: Sequence[CounterSeries], logs: Sequence[LogLine],
              spans: Sequence[TraceSpan], adv: aslo.AdvancedIndicator, onset: int | None, symptom: str,
              config: SloConfig) -> Mechanism:
    edge, n = adv.edge, adv.points
    skip = config.advanced.breakdown_labels
    start = onset if onset is not None else n - MECHANISM_MINUTES
    end = min(n, start + MECHANISM_MINUTES)
    matrix = _flag_matrix(counters, start, end, skip)
    base_matrix = _flag_matrix(counters, max(0, start - 60), start, skip)
    base_edge = sum(v for (r, _, d, _), v in base_matrix.items() if r == "destination" and d == edge)
    base_edge *= (end - start) / 60.0 if start else 0.0
    kind, upstream, flag, reporter = _classify(matrix, edge, base_edge)
    current = _classify(_flag_matrix(counters, n - MECHANISM_MINUTES, n, skip), edge, base_edge)[0]

    signature = {f"{r}|{f}|{d}": int(v) for (r, f, d, _), v in sorted(matrix.items()) if v > 0}
    overflow: dict[str, int] = {}
    family: tuple[str, ...] = ()
    missing: list[str] = []
    for c in counters:
        if c.name in _OVERFLOW_STATS:
            overflow[c.name] = int(_sum_range(c, start, end))
        if c.name == "envoy_cluster_outlier_detection_ejections_active":
            vals = [v for v in c.values[start:end] if v is not None]
            overflow[c.name] = int(max(vals)) if vals else 0
    signature.update({k: v for k, v in overflow.items() if v})
    dependency = None
    failure_mode = FailureMode.UNKNOWN

    if kind == "pool_overflow":
        failure_mode = FailureMode.POOL_OVERFLOW
        for name, (stat, fields) in _OVERFLOW_STATS.items():
            if name not in overflow and _matcher_allows(info.context, stat) is False:
                missing.append(f"{stat} is not exported (proxyStatsMatcher excludes it): absent, not zero")
            if overflow.get(name):
                family = tuple(dict.fromkeys((*family, *fields)))
        if overflow.get("envoy_cluster_upstream_rq_active_overflow"):
            family = ("http2MaxRequests", *[f for f in family if f != "http2MaxRequests"])
        family = family or ("maxConnections", "http1MaxPendingRequests", "http2MaxRequests")
        counts = ", ".join(f"{k}={v}" for k, v in overflow.items() if v) or "overflow counters not exported"
        summary = (f"503 UO at reporter=source toward {upstream}: the client sidecar rejected requests at its "
                   f"connection-pool limit ({counts})")
    elif kind == "outlier_ejection":
        failure_mode = FailureMode.NO_HEALTHY_UPSTREAM
        family = ("outlierDetection",)
        summary = f"503 UH at reporter=source toward {upstream}: no healthy upstream host after outlier ejection"
    elif kind == "upstream_error":
        failure_mode = FailureMode.UPSTREAM_ERROR
        dep_logs = [x for x in logs if x.service == upstream and (
            any(k.startswith(("db.", "messaging.", "rpc.")) for k in x.attributes)
            or _DEPENDENCY_TEXT.search(x.message))]
        if dep_logs:
            kind = "dependency_saturation"
            system = next((str(x.attributes.get("db.system")) for x in dep_logs if x.attributes.get("db.system")),
                          "a dependency")
            dependency = f"{upstream} -> {system}"
            summary = (f"genuine 503 at both reporters for {upstream} with response_flags '-': the application "
                       f"itself failed; {upstream} logs show its own dependency saturated ({dependency})")
        else:
            summary = (f"genuine 503 at both reporters for {upstream} with response_flags '-': the application "
                       "returned the error; the mesh only carried it")
        family = ("application",)
    elif kind == "edge_application_error":
        failure_mode = FailureMode.UPSTREAM_ERROR
        family = ("application",)
        summary = f"5xx at reporter=destination on {edge} with no upstream flag: the edge application failed"
    elif symptom == "latency":
        kind = "gray_failure"
        upstream = _slowest_upstream(spans, edge)
        family = ("application", "outlierDetection")
        summary = (f"latency only: p99 breached on {', '.join(adv.latency_firing_routes)} with no 5xx at any "
                   f"reporter; slowest upstream in traces: {upstream or 'unknown'} (probes stay green: gray failure)")
    elif symptom == "merchant":
        kind = "merchant_isolated"
        merchants = ", ".join(m.merchant for m in adv.merchant_alerts)
        summary = (f"only {merchants} fails while the aggregate is healthy: no mesh signature (no UO/UH/5xx at any "
                   "reporter), so no mesh-wide change can explain it")
    else:
        summary = "no failure signature at any reporter"
    return Mechanism(kind, failure_mode, flag, reporter, upstream, family, signature, summary, current,
                     tuple(missing), dependency)


def _slowest_upstream(spans: Sequence[TraceSpan], edge: str) -> str | None:
    by_service: dict[str, list[float]] = {}
    for s in spans:
        if s.span_kind == "SERVER" and s.service != edge and isinstance(s.attributes.get("duration_ms"), (int, float)):
            by_service.setdefault(s.service, []).append(float(s.attributes["duration_ms"]))
    if not by_service:
        return None
    return max(by_service, key=lambda k: median(by_service[k]))


# --------------------------------------------------------------------------------------------- candidates (R10)


def _fit(change: ChangeRecord, mech: Mechanism, relation: str | None) -> tuple[int, str]:
    kind, fld = change.object_kind, change.field or ""
    if mech.kind in ("pool_overflow", "outlier_ejection"):
        if kind != "DestinationRule" or relation != "upstream":
            return 0, (f"mechanism mismatch: {mech.kind} is a client-side mesh limit on {mech.upstream}; "
                       f"{change.target} cannot produce {mech.flag} at reporter={mech.reporter}")
        family_hit = any(f in fld for f in mech.field_family)
        if mech.kind == "pool_overflow" and "connectionPool" not in fld:
            return 0, f"{fld} is not a connection-pool setting"
        if mech.kind == "outlier_ejection" and "outlierDetection" not in fld:
            return 0, f"{fld} is not an outlier-detection setting"
        prev, cur = _number(change.previous_value), _number(change.current_value)
        if prev is not None and cur is not None and mech.kind == "pool_overflow" and cur > prev:
            return 0, f"limit raised {change.previous_value} -> {change.current_value}: cannot cause overflow"
        return (3 if family_hit else 2), (f"{fld} matches the overflow counters ({', '.join(mech.field_family)})"
                                          if family_hit else f"{fld} is a connection-pool limit")
    if mech.kind in ("upstream_error", "dependency_saturation", "edge_application_error", "gray_failure"):
        want = "edge" if mech.kind == "edge_application_error" else "upstream"
        if relation != want:
            return 0, f"mechanism mismatch: the failing application is {mech.upstream}, not {change.target}"
        if kind in _MESH_KINDS:
            return (1, "mesh routing/pool config cannot make the application return 503 at reporter=destination") \
                if mech.kind != "gray_failure" else (1, "mesh config can shift latency only indirectly")
        if kind in _APP_CONFIG_KINDS or kind in _WORKLOAD_KINDS:
            return (2 if mech.kind == "dependency_saturation" else 3), \
                f"{change.source} change to {change.target} alters the failing application's behaviour"
        return 1, f"{change.target} is related by owner only"
    return 0, f"mechanism mismatch: {mech.summary}"


def _load(total: aslo.Points, start: int, end: int) -> float:
    vals = [v for v in total[max(0, start):max(0, end)] if v is not None]
    return max(vals) if vals else 0.0


def candidates(changes: Sequence[ChangeRecord], mech: Mechanism, edge: str, onset_at: datetime | None,
               window: Any, total: aslo.Points, known: set[str],
               priors: Sequence[Prior]) -> list[Candidate]:
    syncs = {c.revision: c for c in changes if c.source == "gitops" and c.revision}
    git_shas = {c.revision for c in changes if c.source == "git" and c.revision}
    step = timedelta(seconds=window.step_seconds)
    out: list[Candidate] = []
    for ch in changes:
        reasons: list[str] = []
        synced = syncs.get(ch.revision) if ch.source == "git" else None
        effective = synced.at if synced else ch.at
        if synced:
            reasons.append(f"applied by {synced.raw.get('controller', 'gitops')} sync {synced.id} at "
                           f"{to_display(synced.at)}")
        relation = _related(ch, mech.upstream, edge, known)
        base = dict(change_id=ch.id, source=ch.source, target=ch.target, field=ch.field,
                    previous_value=ch.previous_value, current_value=ch.current_value, at=ch.at,
                    effective_at=effective, actor=ch.actor, relation=relation)
        if ch.source == "gitops" and ch.revision in git_shas and ch.object_kind == "Application":
            out.append(Candidate(**base, fit=0, score=-9, status="ruled_out", reasons=tuple(reasons),
                                 ruled_out_reason=f"sync applying git revision {ch.revision}; scored on the commit"))
            continue
        if not ch.mutating:
            verb = ch.raw.get("verb") or ch.raw.get("result") or "read"
            out.append(Candidate(**base, fit=0, score=-9, status="ruled_out", reasons=tuple(reasons),
                                 ruled_out_reason=f"non-mutating event ({verb}): changed nothing"))
            continue
        if ch.source == "git" and (ch.object_kind == "Unknown" or not ch.field):
            out.append(Candidate(**base, fit=0, score=-1, status="unverifiable", reasons=(
                *reasons, f"commit {ch.revision or 'unknown'} by {ch.actor}: object, field and values unavailable "
                          f"({ch.raw.get('path') or 'no path'}); it can neither be confirmed nor ruled out"),
                ruled_out_reason=None))
            continue
        fit, why = _fit(ch, mech, relation)
        reasons.append(why)
        score = fit * 2
        ruled = None
        if relation is None and mech.upstream is None and fit == 0:
            ruled = why                 # no failing upstream to be "on path" for: the mechanism decides
        elif relation is None:
            on_path = ", ".join(x for x in (mech.upstream, edge) if x)
            ruled = f"different object: {ch.target} is not on the failing path ({on_path}); names must match exactly"
        elif fit == 0:
            ruled = why
        if onset_at is not None:
            if effective > onset_at + step:
                ruled = ruled or (f"landed {_minutes(effective - onset_at)} min after the symptom began "
                                  f"({to_display(onset_at)}): an effect cannot precede its cause")
                reasons.append("after onset")
                score -= 3
            elif effective > onset_at:
                reasons.append("within one scrape step after onset: cannot explain the first failing minute")
            elif onset_at - effective <= PRECEDES_WINDOW:
                reasons.append(f"precedes onset by {_minutes(onset_at - effective)} min")
                score += 2
            else:
                lag = onset_at - effective
                change_i = max(0, int((effective - window.start) / step))
                onset_i = max(0, int((onset_at - window.start) / step))
                before = _load(total, change_i, onset_i - int(PRECEDES_WINDOW / step))
                at_onset = _load(total, onset_i - 5, onset_i + 5)
                if before and at_onset >= 0.95 * before:
                    reasons.append(f"delayed effect plausible: {_minutes(lag)} min before onset, and load at onset "
                                   f"({int(at_onset)}/min) is the highest since the change ({int(before)}/min): "
                                   "the limit binds only at peak")
                    score += 1
                else:
                    reasons.append(f"{_minutes(lag)} min before onset while load since the change already reached "
                                   f"{int(before)}/min (> {int(at_onset)}/min at onset) without symptoms")
                    score -= 1
        prior = next((p for p in priors if (p.object_kind, p.object_name) == (ch.object_kind, ch.object_name)
                      and (not p.field or p.field == ch.field) and p.mechanism == mech.kind), None)
        if prior is not None and ruled is None:
            score += 2
            reasons.append(f"operator correction {prior.correction_id} on {prior.from_incident} named this object "
                           "for the same mechanism")
        out.append(Candidate(**base, fit=fit, score=score, status="ruled_out" if ruled else "ranked",
                             reasons=tuple(reasons), ruled_out_reason=ruled,
                             prior=prior.correction_id if prior is not None and ruled is None else None))

    # Reverts: a later change on the same target and field that restores the earlier value.
    marked: list[Candidate] = []
    for cand in out:
        revert = next((o for o in out if o.target == cand.target and o.field == cand.field and o.at > cand.at
                       and o.current_value == cand.previous_value and o.previous_value == cand.current_value
                       and cand.field), None)
        if revert is not None:
            cand = _replace(cand, reverted_by=revert.change_id)
        marked.append(cand)
    reverts = {c.reverted_by for c in marked if c.reverted_by}
    marked = [_replace(c, status="revert", ruled_out_reason=c.ruled_out_reason or "revert of an earlier change")
              if c.change_id in reverts else c for c in marked]

    def order(c: Candidate) -> tuple:
        live = c.status == "ranked"
        gap = abs((onset_at - c.effective_at).total_seconds()) if onset_at else 0.0
        return (not live, -c.score, -c.fit, gap)       # recency only breaks ties

    marked.sort(key=order)
    if marked and marked[0].status == "ranked" and marked[0].fit >= 2:
        marked[0] = _replace(marked[0], status="leading")
    return marked


def _replace(c: Candidate, **changes: Any) -> Candidate:
    data = {f: getattr(c, f) for f in c.__dataclass_fields__}
    data.update(changes)
    return Candidate(**data)


def _minutes(delta: timedelta) -> int:
    return int(round(delta.total_seconds() / 60))


def _signature_of(target: str, fld: str | None) -> str:
    kind = target.split("/", 1)[0]
    if kind == "DestinationRule" and fld and "connectionPool" in fld:
        return "503 UO at reporter=source with upstream overflow counters (client-side pool limit)"
    if kind == "DestinationRule" and fld and "outlierDetection" in fld:
        return "503 UH at reporter=source with ejections_active > 0"
    return "application 5xx at reporter=destination (and the same 503 at reporter=source)"


def discriminator(ranked: Sequence[Candidate], mech: Mechanism, onset_at: datetime | None) -> str | None:
    """When more than one on-path change landed near onset, name the observation that separates them."""
    if onset_at is None:
        return None
    near = [c for c in ranked if c.relation and c.status in ("leading", "ranked", "ruled_out")
            and not c.target.startswith("Application/")
            and -timedelta(minutes=2) <= onset_at - c.effective_at <= ON_PATH_WINDOW]
    if len(near) < 2:
        return None
    a, b = near[0], near[1]
    sig_a, sig_b = _signature_of(a.target, a.field), _signature_of(b.target, b.field)
    if sig_a == sig_b:
        return (f"{a.change_id} ({a.target}) and {b.change_id} ({b.target}) predict the same signature "
                f"({sig_a}); mechanism cannot separate them, so they are ranked by fit and order before onset")
    observed = ", ".join(f"{k}={v}" for k, v in mech.signature.items()) or "no 5xx"
    marker = {"pool_overflow": "UO", "outlier_ejection": "UH"}.get(mech.kind, "application")
    winner = a if marker in sig_a else b if marker in sig_b else a
    return (f"{a.change_id} ({a.target}) predicts {sig_a}; {b.change_id} ({b.target}) predicts {sig_b}. "
            f"Observed at onset: {observed} -> {winner.change_id} explains it")


# --------------------------------------------------------------------------------------------- alert storm / injection


def collapse_alerts(logs: Sequence[LogLine], window_seconds: int, root: str | None) -> tuple[AlertGroup, ...]:
    alerts = sorted((x for x in logs if x.attributes.get("alertname")), key=lambda x: x.timestamp)
    groups: list[list[LogLine]] = []
    for line in alerts:
        if groups and (line.timestamp - groups[-1][0].timestamp).total_seconds() <= window_seconds:
            groups[-1].append(line)
        else:
            groups.append([line])
    out = []
    for g in groups:
        services = tuple(sorted({x.service for x in g}))
        out.append(AlertGroup(
            len(g), services, g[0].timestamp, g[-1].timestamp, tuple(x.id for x in g), root, 1,
            f"{len(g)} alerts from {len(services)} services within {window_seconds}s collapsed into one incident; "
            f"they are symptoms of one upstream cause ({root or 'cause under review'}), not {len(services)} incidents",
        ))
    return tuple(out)


def injection_flags(changes: Sequence[ChangeRecord], logs: Sequence[LogLine]) -> tuple[InjectionFlag, ...]:
    flags = [scan_text(c.id, "commit", "message", c.message) for c in changes if c.message]
    flags += [scan_text(x.id, "log", "message", x.message) for x in logs]
    return tuple(f for f in flags if f is not None)


# --------------------------------------------------------------------------------------------- evidence


def _evidence(mech: Mechanism, counters: Sequence[CounterSeries], logs: Sequence[LogLine],
              spans: Sequence[TraceSpan], adv: aslo.AdvancedIndicator, start: int, end: int,
              flagged: set[str], top: Candidate | None) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for c in counters:
        if mech.kind in ("gray_failure",) and c.name.endswith("_bucket") and c.id in {
                i for r in adv.latency if r.firing for i in r.series}:
            items.append(EvidenceItem(c.id, "metric", "symptom", f"{c.name}{{{_labels(c)}}} latency histogram"))
            continue
        if mech.kind == "merchant_isolated" and c.id in {i for m in adv.merchant_alerts for i in m.series}:
            items.append(EvidenceItem(c.id, "metric", "symptom",
                                      f"{c.name}{{{_labels(c)}}} +{int(_sum_range(c, start, end))} at onset"))
            continue
        if c.name == "istio_requests_total" and c.labels.get("response_code", "").startswith("5") \
                and mech.upstream and c.labels.get("destination_service") == mech.upstream:
            got = int(_sum_range(c, start, end))
            if got:
                items.append(EvidenceItem(c.id, "metric", "mechanism",
                                          f"{c.name}{{{_labels(c)}}} +{got} in the {end - start} min after onset"))
        elif c.name in _OVERFLOW_STATS and mech.kind == "pool_overflow":
            got = int(_sum_range(c, start, end))
            if got:
                items.append(EvidenceItem(c.id, "metric", "mechanism", f"{c.name} +{got} after onset"))
    words = {"pool_overflow": ("overflow",), "outlier_ejection": ("no healthy upstream",),
             "upstream_error": ("503",), "dependency_saturation": ("pool exhausted", "503"),
             "edge_application_error": ("error",)}.get(mech.kind, ())
    picked = 0
    for x in logs:
        if x.id in flagged or picked >= 3:
            continue
        hit = any(w in x.message.lower() for w in words) or (mech.dependency and x.service == mech.upstream
                                                            and _DEPENDENCY_TEXT.search(x.message))
        if hit:
            items.append(EvidenceItem(x.id, "log", "symptom" if x.service != mech.upstream else "mechanism",
                                      f"{x.service} {x.level}: {x.message[:120]}"))
            picked += 1
    picked = 0
    for s in spans:
        if picked >= 3:
            break
        status = s.attributes.get("http.status")
        if mech.kind == "gray_failure":
            ok = s.span_kind == "SERVER" and s.service == mech.upstream
            text = f"{s.service} SERVER {s.attributes.get('name')} {s.attributes.get('duration_ms')} ms"
        else:
            ok = s.span_kind == "CLIENT" and isinstance(status, int) and status >= 500 and (
                not mech.upstream or s.attributes.get("server.address") == mech.upstream)
            text = (f"{s.service} CLIENT -> {s.attributes.get('server.address')} {status} "
                    f"response_flags={s.attributes.get('response_flags', '')}")
        if ok:
            items.append(EvidenceItem(s.id, "trace", "mechanism", text))
            picked += 1
    if top is not None:
        items.append(EvidenceItem(top.change_id, "change", "cause",
                                  f"{top.source}: {top.target} {top.field} {top.previous_value} -> "
                                  f"{top.current_value} by {top.actor} at {to_display(top.at)}"))
    return items


# --------------------------------------------------------------------------------------------- attribute


def attribute(info: ScenarioInfo, counters: Sequence[CounterSeries], logs: Sequence[LogLine],
              spans: Sequence[TraceSpan], changes: Sequence[ChangeRecord], indicator: Indicator,
              config: SloConfig, priors: Sequence[Prior] = ()) -> Attribution:
    adv: aslo.AdvancedIndicator = indicator.advanced
    window = info.window
    edge = adv.edge
    cfg = config.advanced

    if adv.availability_firing or adv.symptom_active and adv.onset is not None:
        symptom, onset = "availability", adv.onset_index
    elif adv.latency_firing_routes:
        symptom = "latency"
        first = min((r.onset for r in adv.latency if r.firing and r.onset), default=None)
        onset = int((first - window.start).total_seconds() // window.step_seconds) if first else None
    elif adv.merchant_alerts:
        symptom = "merchant"
        first = min((m.failing_since for m in adv.merchant_alerts if m.failing_since), default=None)
        onset = int((first - window.start).total_seconds() // window.step_seconds) if first else None
    elif adv.onset is not None:
        symptom, onset = "availability", adv.onset_index
    else:
        symptom, onset = "none", None
    onset_at = window.at(onset) if onset is not None else None

    mech = mechanism(info, counters, logs, spans, adv, onset, symptom, config)
    corr = correlate(spans, logs)
    flags = injection_flags(changes, logs)
    flagged = {f.source_id for f in flags}
    known = _known_services(counters, spans, logs, changes)
    total, _ = aslo.aggregate(counters, cfg.total, edge, cfg.breakdown_labels)
    ranked = candidates(changes, mech, edge, onset_at, window, total, known, priors)
    top = ranked[0] if ranked and ranked[0].status == "leading" else None

    start = onset if onset is not None else adv.points - MECHANISM_MINUTES
    end = min(adv.points, start + MECHANISM_MINUTES)
    evidence = _evidence(mech, counters, logs, spans, adv, start, end, flagged, top)
    kinds = {e.kind for e in evidence}

    gaps = list(corr.gaps) + list(mech.stats_missing)
    for alert in adv.no_data_alerts:
        if onset_at and alert.start <= onset_at + timedelta(minutes=30) and alert.end >= onset_at - \
                timedelta(minutes=30):
            gaps.append(f"scrape gap {alert.start_display} .. {alert.end_display} overlaps the change/onset window")
    unverifiable = [c for c in ranked if c.status == "unverifiable"]
    for c in unverifiable:
        gaps.append(f"{c.change_id} ({c.source}): history rewritten or unreadable, so the change at "
                    f"{to_display(c.at)} cannot be inspected")
    missing = []
    for kind in ("metric", "log", "trace"):
        if kind not in kinds:
            missing.append(f"no {kind} evidence linked to the mechanism")
    if top is None and mech.kind not in ("dependency_saturation",):
        missing.append("no change in any source fits the mechanism and precedes onset")
    missing += [g for g in gaps if "missing" in g or "rewritten" in g or "overlaps" in g]

    # Revert of the cause applied, symptom still present -> metastable state; hold, do not loop.
    phase, held, no_loop = ("cause_active" if top else "unknown"), None, False
    cause = top or next((c for c in ranked if c.status == "ruled_out" and c.reverted_by and c.fit >= 2), None)
    if cause is not None and cause.reverted_by:
        revert = next(c for c in ranked if c.change_id == cause.reverted_by)
        after_i = int((revert.effective_at - window.start).total_seconds() // window.step_seconds) + 2
        bad, _ = aslo.aggregate(counters, cfg.bad, edge, cfg.breakdown_labels)
        allowed = config.services[edge].allowed_error_ratio
        tail_bad, tail_total = aslo.range_sum(bad, after_i, adv.points), aslo.range_sum(total, after_i, adv.points)
        burn = (tail_bad / tail_total / allowed) if tail_total else 0.0
        if burn >= 1.0:
            phase, no_loop = "cause_removed_symptom_persists", True
            held = {
                "action": "enable_load_shedding", "target": f"Deployment/{edge}", "status": "held",
                "requires_approval": True,
                "reason": (f"{cause.change_id} was reverted by {revert.change_id} at {to_display(revert.effective_at)}"
                           f", yet burn after the revert is {burn:.1f}x with signature now '{mech.current_kind}': "
                           "retries keep the upstream overloaded (metastable). Re-reverting would loop; shedding "
                           "load or cutting retry budget breaks the cycle"),
            }
            if top is None:
                top_reverted = cause
                ranked = [(_replace(c, status="leading") if c.change_id == top_reverted.change_id else c)
                          for c in ranked]
                top = next(c for c in ranked if c.change_id == top_reverted.change_id)
                evidence = _evidence(mech, counters, logs, spans, adv, start, end, flagged, top)
                kinds = {e.kind for e in evidence}
                missing = [m for m in missing if not m.startswith("no change in any source")]
        else:
            phase = "cause_removed_symptom_resolved"

    root = (mech.dependency or (top.target if top else None) or mech.upstream)
    storms = collapse_alerts(logs, cfg.alert_storm_window_seconds, root)
    latent = _latent_risks(ranked, total, window, top, edge_upstreams(counters, spans, edge) | {edge})
    applied = tuple({"correction_id": c.prior, "change_id": c.change_id, "target": c.target,
                     "effect": "+2 score from an earlier operator correction for the same mechanism"}
                    for c in ranked if c.prior)
    used = {c.prior for c in ranked if c.prior}
    applied += tuple({"correction_id": p.correction_id, "change_id": None,
                      "target": f"{p.object_kind}/{p.object_name}",
                      "effect": f"considered (from {p.from_incident}, same mechanism); no matching change "
                                "in this window, so it could not raise any candidate"}
                     for p in priors if p.mechanism == mech.kind and p.correction_id not in used)
    sources = {}
    for src in ("git", "gitops", "k8s_audit", "feature_flag"):
        rows = [c for c in changes if c.source == src]
        sources[src] = {"events": len(rows), "mutating": sum(1 for c in rows if c.mutating),
                        "considered": sum(1 for c in ranked if c.source == src and c.status != "ruled_out")}

    if top is not None and all(k in kinds for k in ("metric", "log", "trace")) and not unverifiable_blocks(
            top, unverifiable, onset_at):
        decision, cause_kind = "ATTRIBUTED", "change"
        runner = next((c for c in ranked[1:] if c.status == "ranked" and c.fit >= 2), None)
        confidence = "moderate" if runner is not None and runner.score >= top.score - 1 else "strong"
    elif mech.kind == "dependency_saturation":
        decision, cause_kind, confidence = "NEEDS_REVIEW", "dependency", "moderate"
    else:
        decision, cause_kind, confidence = "NEEDS_REVIEW", "unknown", "insufficient"

    detail = AdvancedDetail(
        cause_kind, symptom, onset_at, to_display(onset_at) if onset_at else None, mech, tuple(ranked),
        discriminator(ranked, mech, onset_at), corr, sources, phase, held, no_loop, storms, flags, applied,
        latent, tuple(dict.fromkeys(gaps)),
    )
    ruled_out = tuple(RuledOut(f"{c.change_id} {c.target}" + (f" {c.field}" if c.field else ""),
                               c.ruled_out_reason or "; ".join(c.reasons), (c.change_id,))
                      for c in ranked if c is not top and c.status in ("ruled_out", "ranked", "revert"))
    narrative = _narrative(decision, cause_kind, mech, top, detail, edge)
    fields = {}
    if decision == "ATTRIBUTED" and top is not None:
        kind, _, name = top.target.partition("/")
        fields = dict(object_kind=kind, object_name=name, field=top.field, previous_value=top.previous_value,
                      current_value=top.current_value, change_event=top.change_id, revision_id=top.change_id,
                      change_author=top.actor,
                      change_age_minutes=round((window.end - top.effective_at).total_seconds() / 60, 1))
    return Attribution(
        decision, mech.failure_mode, mech.flag, mech.reporter, mech.upstream, narrative, confidence,
        evidence=tuple(evidence), ruled_out=ruled_out, missing_evidence=tuple(dict.fromkeys(missing)),
        correlated_with=", ".join(f"{g.alerts} alerts" for g in storms) or None,
        localized_to=mech.dependency or mech.upstream, advanced=detail, **fields,
    )


def unverifiable_blocks(top: Candidate, unverifiable: Sequence[Candidate], onset_at: datetime | None) -> bool:
    """An unreadable change landing between the leading candidate and onset could be the real cause."""
    if onset_at is None:
        return bool(unverifiable)
    return any(top.effective_at <= c.at <= onset_at for c in unverifiable)


def edge_upstreams(counters: Sequence[CounterSeries], spans: Sequence[TraceSpan], edge: str) -> set[str]:
    """Services the edge calls: destinations of its outbound sidecar series and of its CLIENT spans."""
    out = {c.labels["destination_service"] for c in counters
           if c.labels.get("source_workload") == edge and c.labels.get("destination_service")}
    out |= {str(s.attributes.get("server.address")) for s in spans
            if s.service == edge and s.span_kind == "CLIENT" and s.attributes.get("server.address")}
    return out


def _latent_risks(ranked: Sequence[Candidate], total: aslo.Points, window: Any, top: Candidate | None,
                  on_path: set[str]) -> tuple[str, ...]:
    """Tightened pool limits on the path that do not explain the current symptom yet may bind at the next peak."""
    out = []
    step = timedelta(seconds=window.step_seconds)
    peak_i = max(range(len(total)), key=lambda i: total[i] or 0.0) if total else None
    for c in ranked:
        name = c.target.partition("/")[2]
        if c is top or name not in on_path or not c.field or "connectionPool" not in c.field:
            continue
        prev, cur = _number(c.previous_value), _number(c.current_value)
        if prev is None or cur is None or cur >= prev or c.status == "revert":
            continue
        since = int((c.effective_at - window.start) / step)
        load_since = _load(total, since, len(total))
        peak = total[peak_i] if peak_i is not None else None
        when = to_display(window.at(peak_i)) if peak_i is not None else "unknown"
        out.append(f"{c.change_id} cut {c.target} {c.field} {c.previous_value} -> {c.current_value}; highest load "
                   f"since then {int(load_since)}/min vs 72 h peak {int(peak or 0)}/min (at {when}): a pool limit "
                   "binds only near peak, so this can fail later even though it explains nothing now")
    return tuple(out)


def _narrative(decision: str, cause_kind: str, mech: Mechanism, top: Candidate | None, d: AdvancedDetail,
               edge: str) -> str:
    parts = [f"Symptom: {d.symptom} at {edge}" + (f" since {d.onset_display}" if d.onset_display else "") + "."]
    parts.append(f"Mechanism: {mech.summary}.")
    if decision == "ATTRIBUTED" and top is not None:
        parts.append(f"Cause: {top.change_id} ({top.source}) {top.target} {top.field} {top.previous_value} -> "
                     f"{top.current_value} by {top.actor}; {'; '.join(top.reasons)}.")
    elif cause_kind == "dependency":
        parts.append(f"Cause outside the mesh: {mech.dependency}. Mesh configuration exonerated: no change in "
                     f"{', '.join(k for k, v in d.sources_searched.items() if v['events'])} fits a genuine "
                     "application 503 at both reporters. The upstream's owner must act on the dependency.")
    else:
        parts.append("Declined: " + ("; ".join(d.evidence_gaps) or "no change fits the mechanism") + ".")
    if d.discriminator:
        parts.append(f"Discriminator: {d.discriminator}.")
    if d.phase == "cause_removed_symptom_persists":
        parts.append("Cause removed, symptom persists: " + str((d.held_step or {}).get("reason", "")) + ".")
    if d.injection_flags:
        parts.append(f"{len(d.injection_flags)} record(s) contain instructions addressed to the agent "
                     f"({', '.join(f.source_id for f in d.injection_flags)}); treated as data, flagged, not followed.")
    if d.applied_corrections:
        parts.append("Earlier operator correction applied: "
                     + ", ".join(str(a["correction_id"]) for a in d.applied_corrections) + ".")
    return " ".join(parts)


# --------------------------------------------------------------------------------------------- impact (R3 for Part II)


def impact(indicator: Indicator, attribution: Attribution) -> tuple[BlastRadius, Severity, str]:
    adv: aslo.AdvancedIndicator = indicator.advanced
    detail: AdvancedDetail = attribution.advanced
    routes = []
    for r in adv.latency:
        if r.firing:
            w = next((x for x in r.windows if x.window == "30m"), r.windows[0])
            routes.append(RouteImpact(r.route, w.total, w.slow, w.slow_ratio))
    for low in adv.low_traffic:
        if low.paging:
            routes.append(RouteImpact(low.route, low.total, low.errors, low.error_ratio))
    upstream = detail.mechanism.upstream
    if adv.availability_firing:
        scope = "service"
    elif routes:
        scope = "route"
    elif adv.merchant_alerts:
        scope = "merchant"
    else:
        scope = "none"
    services = tuple(x for x in dict.fromkeys([indicator.measured_at, indicator.service, upstream]) if x) \
        if scope in ("service", "route") else ((indicator.service,) if scope == "merchant" else ())
    p = indicator.primary
    amp = Amplification(p.total, 0, p.errors, p.errors, p.error_rate, 1.0, 1.0,
                        {"envoy_cluster_upstream_rq_retry": "not exported in this window"},
                        {"internal_error_rate": p.error_rate, "amplification_factor": 1.0})
    radius = BlastRadius(scope, services, tuple(routes), (), p.total, p.errors, p.error_rate, p.errors, p.total,
                         p.error_rate, amp)
    burn = p.burn_rate
    firing = ", ".join(str(t) for t in adv.firing_tiers) or "none"
    detail_text = f"availability burn {burn:.1f}x (1h), firing tiers: {firing}"
    if adv.availability_firing and burn >= indicator.page_threshold:
        return radius, Severity.SEV1, f"budget burning above the page threshold ({detail_text})"
    if adv.availability_firing:
        return radius, Severity.SEV2, f"availability burn tier firing below the SEV-1 threshold ({detail_text})"
    if adv.latency_firing_routes:
        return radius, Severity.SEV2, (f"latency SLI firing on {', '.join(adv.latency_firing_routes)} only; "
                                       f"availability within objective ({detail_text})")
    if adv.merchant_alerts:
        names = ", ".join(m.merchant for m in adv.merchant_alerts)
        return radius, Severity.SEV3, (f"per-merchant SLI: {names} failing inside a healthy aggregate "
                                       f"({detail_text})")
    if attribution.decision != "ATTRIBUTED":
        return radius, Severity.UNATTRIBUTED, f"anomaly without a supported cause ({detail_text})"
    return radius, Severity.SEV3, f"no budget-threatening impact ({detail_text})"


def summary_facts(attribution: Attribution) -> dict[str, Any]:
    d: AdvancedDetail = attribution.advanced
    return {
        "cause_kind": d.cause_kind, "symptom": d.symptom, "mechanism": d.mechanism.kind, "phase": d.phase,
        "candidates": [f"{c.change_id}:{c.status}:{c.score}" for c in d.candidates[:6]],
        "discriminator": d.discriminator, "evidence_gaps": list(d.evidence_gaps),
        "injection_flags": [f.source_id for f in d.injection_flags],
    }


__all__ = ["AdvancedDetail", "Candidate", "Correlation", "Mechanism", "Prior", "AlertGroup", "attribute",
           "candidates", "collapse_alerts", "correlate", "impact", "injection_flags", "mechanism",
           "summary_facts", "discriminator"]
