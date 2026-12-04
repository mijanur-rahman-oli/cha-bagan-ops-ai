"""R2: attribute by mechanism, not recency or name similarity; decline when evidence is thin."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Sequence

from backend.core.domain.enums import FailureMode
from backend.core.domain.models import ConfigRevision, LogLine, MetricSeries, ScenarioInfo, TraceSpan
from backend.core.engines import signals as sig
from backend.core.engines.slo import Indicator

LOOKBACK = timedelta(hours=48)

# Look-alike objects that must never be matched by name similarity.
CONFUSABLE = (("fx-rates-service", "fx-rates-cache"),)

MODE_METRICS: dict[FailureMode, tuple[tuple[str, str], ...]] = {
    FailureMode.POOL_OVERFLOW: (
        ("envoy_cluster_upstream_rq_pending_overflow", "counts the 503 UO rejections"),
        ("envoy_cluster_upstream_cx_overflow", "early signal: connection limit reached"),
        ("envoy_cluster_circuit_breakers_default_cx_open", "connection circuit breaker open"),
        ("istio_requests_total", "503 responses by flag"),
    ),
    FailureMode.NO_HEALTHY_UPSTREAM: (
        ("envoy_cluster_outlier_detection_ejections_active", "hosts ejected"),
        ("kube_deployment_status_replicas_ready", "ready replicas"),
    ),
    FailureMode.RATE_LIMITED: (
        ("envoy_http_local_rate_limit_enforced", "requests shed by the limiter"),
        ("envoy_http_local_rate_limited", "requests over the limit"),
    ),
    FailureMode.RETRY_EXHAUSTED: (
        ("envoy_cluster_upstream_rq_retry", "retried attempts"),
        ("envoy_cluster_upstream_rq_total", "total attempts"),
        ("envoy_cluster_upstream_rq_retry_limit_exceeded", "requests that exhausted retries"),
    ),
    FailureMode.CANARY_ERROR: (
        ("http_requests_errors_total", "errors split by rollout"),
        ("rollout_canary_weight_percent", "canary traffic weight"),
    ),
    FailureMode.CONNECTION_TERMINATED: (
        ("kube_pod_status_ready", "pod not ready"),
        ("kube_pod_container_status_restarts_total", "pod restarts"),
        ("kube_deployment_status_replicas_ready", "ready replicas"),
        ("kube_deployment_spec_replicas", "desired replicas"),
    ),
}

# Which configuration fields can mechanically produce each mode, most causal first.
MODE_FIELDS: dict[FailureMode, tuple[str, ...]] = {
    FailureMode.POOL_OVERFLOW: ("connectionPool.tcp.maxConnections", "connectionPool.http.http1MaxPendingRequests",
                                "connectionPool"),
    FailureMode.NO_HEALTHY_UPSTREAM: ("connectionPool.tcp.maxConnections", "outlierDetection", "connectionPool"),
    FailureMode.RATE_LIMITED: ("token_bucket",),
    FailureMode.CANARY_ERROR: ("subsets[canary]",),
    FailureMode.DEADLINE_EXCEEDED: ("timeout",),
    FailureMode.RETRY_EXHAUSTED: ("retries",),
}


@dataclass(frozen=True)
class EvidenceItem:
    id: str
    kind: str   # metric | log | trace | change
    role: str   # mechanism | symptom | cause | context
    summary: str


@dataclass(frozen=True)
class RuledOut:
    candidate: str
    reason: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoChange:
    field: str
    previous_value: str
    current_value: str


@dataclass(frozen=True)
class Attribution:
    decision: str                       # ATTRIBUTED | NEEDS_REVIEW
    failure_mode: FailureMode
    response_flags: str
    reporter: str
    upstream: str | None
    narrative: str
    confidence: str                     # strong | moderate | insufficient (never a made-up probability)
    object_kind: str | None = None
    object_name: str | None = None
    field: str | None = None
    previous_value: str | None = None
    current_value: str | None = None
    change_event: str | None = None
    revision_id: str | None = None
    change_author: str | None = None
    change_age_minutes: float | None = None
    is_emergency: bool = False
    owner: str | None = None
    co_changes: tuple[CoChange, ...] = ()
    evidence: tuple[EvidenceItem, ...] = ()
    ruled_out: tuple[RuledOut, ...] = ()
    missing_evidence: tuple[str, ...] = ()
    correlated_with: str | None = None
    localized_to: str | None = None
    advanced: Any = None                # Part II: advanced_attribution.AdvancedDetail, else None


@dataclass
class _Signals:
    mode: FailureMode = FailureMode.UNKNOWN
    flag: str = ""
    reporter: str = ""
    upstream: str | None = None
    subset: str | None = None
    pod: str | None = None
    conflict: str = ""
    seen: dict = field(default_factory=dict)


def _read_signals(series: Sequence[MetricSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan],
                  indicator: Indicator | None) -> _Signals:
    out = _Signals()
    votes: dict[tuple[str, str], list[str | None]] = {}
    for log in logs:
        if log.response_flags and log.response_flags != "-":
            reporter = log.reporter or "source"
            votes.setdefault((log.response_flags, reporter), []).append(
                None if log.response_flags == "RL" else sig.log_upstream(log))
    for span in spans:
        flag = sig.span_flag(span)
        if flag:
            reporter = sig.span_reporter(span)
            votes.setdefault((flag, reporter), []).append(None if flag == "RL" else sig.span_upstream(span))
    out.seen = {f"{f}/{r}": len(v) for (f, r), v in votes.items()}

    down = [m for m in series if m.name == "kube_pod_status_ready" and m.value == 0]
    if down:
        out.pod = down[0].labels.get("pod")

    canary = indicator.canary if indicator else None
    raw = indicator.requests_path.raw if indicator and indicator.requests_path else None
    if canary and raw and raw.errors and canary.errors / raw.errors > 0.5:
        out.mode, out.flag, out.reporter, out.subset = FailureMode.CANARY_ERROR, "-", "source", "canary"
        out.upstream = next((sig.span_upstream(s) for s in spans
                             if s.attributes.get("subset") == "canary" and sig.span_upstream(s)), None)
        return out

    # RL may be seen by either side; compare flags, not (flag, reporter) pairs.
    flags = sorted({f for f, _ in votes})
    if len(flags) > 1:
        out.conflict = f"conflicting response flags observed: {', '.join(flags)}"
        return out
    if flags:
        out.flag = flags[0]
        pairs = [k for k in votes if k[0] == out.flag]
        pairs.sort(key=lambda k: k[1] != "source")
        out.reporter = pairs[0][1]
        out.mode = sig.classify(out.flag, out.reporter)
        out.upstream = next((u for k in pairs for u in votes[k] if u), None)
        return out
    if any(s.status_code == "ERROR" for s in spans):
        out.mode, out.flag, out.reporter = FailureMode.UPSTREAM_ERROR, "-", "destination"
        out.upstream = next((sig.span_upstream(s) for s in spans if s.status_code == "ERROR"
                             and sig.span_upstream(s)), None)
    return out


def _target_of(info: ScenarioInfo, series: Sequence[MetricSeries], s: _Signals) -> str | None:
    """Entity whose configuration or health can produce the mode."""
    if s.mode is FailureMode.RATE_LIMITED:
        return next((m.labels.get("workload") for m in series if m.name.startswith("envoy_http_local_rate_limit")), None)
    return s.upstream


def _object_matches(rev: ConfigRevision, s: _Signals, target: str) -> bool:
    """Exact identity only; no prefix or fuzzy matching between services."""
    if s.mode is FailureMode.RATE_LIMITED:
        return rev.object_kind == "EnvoyFilter" and rev.object_name == f"{target.split('-')[0]}-local-ratelimit"
    if s.mode is FailureMode.CANARY_ERROR:
        return rev.object_name == f"{target}-{s.subset}"
    if s.mode is FailureMode.RETRY_EXHAUSTED:
        return rev.object_kind == "VirtualService" and rev.object_name.endswith(f"-to-{target.removesuffix('-service')}")
    return rev.object_name == target


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _implausible(rev: ConfigRevision, mode: FailureMode) -> str:
    before, after = _number(rev.previous_value), _number(rev.current_value)
    if before is None or after is None:
        return ""
    if mode in (FailureMode.POOL_OVERFLOW, FailureMode.RATE_LIMITED, FailureMode.DEADLINE_EXCEEDED,
                FailureMode.NO_HEALTHY_UPSTREAM) and after > before and "outlierDetection" not in rev.field:
        return f"raised the limit {rev.previous_value} -> {rev.current_value}, which cannot cause {mode.value}"
    return ""


def _evidence(series: Sequence[MetricSeries], logs: Sequence[LogLine], spans: Sequence[TraceSpan],
              s: _Signals, target: str | None) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    notes = dict(MODE_METRICS.get(s.mode, ()))
    for m in series:
        if m.name in notes:
            if s.mode is FailureMode.CANARY_ERROR:
                if m.name == "http_requests_errors_total" and m.labels.get("rollout") != "canary":
                    continue
            elif s.mode is FailureMode.CONNECTION_TERMINATED:
                if s.pod and m.labels.get("pod") not in (None, s.pod):
                    continue
            elif s.mode is not FailureMode.RATE_LIMITED and sig.metric_upstream(m) != target:
                continue
            items.append(EvidenceItem(m.id, "metric", "mechanism", f"{m.name} = {m.value:g}: {notes[m.name]}"))
        elif m.name in ("http_requests_errors_total", "argocd_app_sync_total"):
            if "rollout" not in m.labels and m.value > 0:
                items.append(EvidenceItem(m.id, "metric", "symptom" if m.name.startswith("http") else "context",
                                          f"{m.name} = {m.value:g}"))
    for log in logs:
        body = sig.message_fields(log)
        text = str(body.get("msg", ""))
        if (log.response_flags == s.flag and s.flag not in ("", "-")) or (
                s.subset and body.get("subset") == s.subset) or (s.pod and sig.log_pod(log) == s.pod):
            items.append(EvidenceItem(log.id, "log", "mechanism", f"{log.service}: {text}"))
        elif target and (sig.log_upstream(log) == target or (log.service == target and log.level in ("error", "fatal"))):
            role = "symptom" if log.level in ("warn", "error", "fatal") else "context"
            items.append(EvidenceItem(log.id, "log", role, f"{log.service}: {text}"))
    for span in spans:
        if span.status_code != "ERROR":
            continue
        mechanism = (sig.span_flag(span) == s.flag and s.flag not in ("", "-")) or (
            s.subset and span.attributes.get("subset") == s.subset) or (
            s.pod and span.attributes.get("k8s.pod.name") == s.pod)
        if mechanism or (target and sig.span_upstream(span) == target):
            items.append(EvidenceItem(span.id, "trace", "mechanism" if mechanism else "symptom",
                                      f"{span.service} {span.span_kind} "
                                      f"{span.attributes.get('http.response.status_code', '')} {sig.span_flag(span)}".strip()))
    return items


def _rule_out_modes(s: _Signals, ids: tuple[str, ...]) -> list[RuledOut]:
    alternatives = {
        FailureMode.POOL_OVERFLOW: "no UO flag observed",
        FailureMode.NO_HEALTHY_UPSTREAM: "no UH flag observed",
        FailureMode.DEADLINE_EXCEEDED: "no UT flag or 504 observed",
        FailureMode.RATE_LIMITED: "no RL flag or 429 limiter counter observed",
    }
    observed = ", ".join(f"{k} x{v}" for k, v in s.seen.items()) or "no flags"
    return [RuledOut(mode.value, f"{why}; observed: {observed}", ids)
            for mode, why in alternatives.items() if mode is not s.mode]


def attribute(info: ScenarioInfo, series: Sequence[MetricSeries], logs: Sequence[LogLine],
              spans: Sequence[TraceSpan], revisions: Sequence[ConfigRevision],
              indicator: Indicator | None) -> Attribution:
    s = _read_signals(series, logs, spans, indicator)
    if s.pod and s.mode in (FailureMode.UNKNOWN, FailureMode.CONNECTION_TERMINATED, FailureMode.UPSTREAM_ERROR):
        s.mode = FailureMode.CONNECTION_TERMINATED
    target = s.pod if s.mode is FailureMode.CONNECTION_TERMINATED and s.pod else _target_of(info, series, s)
    evidence = _evidence(series, logs, spans, s, target)
    trace_ids = tuple(e.id for e in evidence if e.kind == "trace")
    ruled = _rule_out_modes(s, trace_ids)
    owners = {svc.id: svc.owner for svc in info.services}

    for a, b in CONFUSABLE:
        if target in (a, b):
            twin = b if target == a else a
            ruled.append(RuledOut(f"DestinationRule/{twin}",
                                  f"name similarity only: the evidence names {target}; {twin} is a separate "
                                  f"{'edge-path' if twin == a else 'off-edge'} object", trace_ids))

    def decline(reason: str, missing: Sequence[str], **extra) -> Attribution:
        return Attribution("NEEDS_REVIEW", s.mode, s.flag, s.reporter, target, reason, "insufficient",
                           evidence=tuple(evidence), ruled_out=tuple(ruled), missing_evidence=tuple(missing), **extra)

    if s.conflict:
        return decline(s.conflict, ["a single dominant failure mode"])
    if s.mode is FailureMode.UNKNOWN:
        return decline("no recognised failure mode in logs or spans", ["flagged proxy log line", "error span"])
    if s.mode is FailureMode.CONNECTION_TERMINATED and s.pod:
        ruled.append(RuledOut("service-wide failure", f"only pod {s.pod} is not ready",
                              tuple(e.id for e in evidence if e.kind == "metric")))
        return decline(f"failures are localised to pod {s.pod}; no configuration change explains the crash, "
                       "so no object, field or change is claimed and the service is not named as the cause",
                       ["container termination reason", "a change event touching this pod or its workload"],
                       localized_to=f"Pod/{s.pod}")
    if not target:
        return decline("the evidence names no upstream or object", ["upstream cluster on a log line or span"])

    kinds = {e.kind for e in evidence}
    missing = [f"{k} evidence for {target}" for k in ("metric", "log", "trace") if k not in kinds]

    candidates = [r for r in revisions if _object_matches(r, s, target) and r.effective_at <= info.window_end]
    latest: dict[tuple[str, str], ConfigRevision] = {}
    for rev in sorted(candidates, key=lambda r: r.effective_at):
        latest[(rev.object_name, rev.field)] = rev
    patterns = MODE_FIELDS.get(s.mode, ())

    def rank(rev: ConfigRevision) -> int:
        return next((i for i, p in enumerate(patterns) if p in rev.field), len(patterns))

    fits: list[ConfigRevision] = []
    for rev in revisions:
        label = f"{rev.id} {rev.object_kind}/{rev.object_name} {rev.field}"
        refs = (rev.id,)
        if rev not in candidates:
            ruled.append(RuledOut(label, f"different object: evidence implicates {target}", refs))
        elif latest[(rev.object_name, rev.field)] != rev:
            ruled.append(RuledOut(label, f"superseded by a later change; {rev.current_value} is no longer live", refs))
        elif rank(rev) == len(patterns):
            ruled.append(RuledOut(label, f"field has no mechanism for {s.mode.value}", refs))
        elif _implausible(rev, s.mode):
            ruled.append(RuledOut(label, _implausible(rev, s.mode), refs))
        elif info.window_end - rev.effective_at > LOOKBACK:
            ruled.append(RuledOut(label, "no temporal link: older than the 48 h lookback", refs))
        else:
            fits.append(rev)

    if s.mode is FailureMode.NO_HEALTHY_UPSTREAM:
        # Host loss has many causes: require telemetry that itself names the field and value.
        text = " ".join(log.message for log in logs)
        fits = [r for r in fits if "outlierDetection" in r.field
                or f"{r.field.split('.')[-1]}={r.current_value}" in text]
        if not fits:
            missing.append("a log naming the broken field and value")
    if s.mode is FailureMode.UPSTREAM_ERROR:
        return decline(f"{target} returns genuine errors; nothing ties them to a configuration change",
                       ["a change event with a mechanism for upstream errors", "upstream error logs"])
    if s.mode is FailureMode.RETRY_EXHAUSTED:
        note = (f"{fits[0].object_kind}/{fits[0].object_name} {fits[0].field} "
                f"{fits[0].previous_value} -> {fits[0].current_value} ({fits[0].commit_sha})") if fits else None
        return decline(f"retries amplify failures from {target}, but the retry policy does not explain why "
                       f"{target} fails; correlated with the retry change, origin unproven",
                       [f"evidence for the original {target} 503s"], correlated_with=note)
    if not fits:
        missing.append(f"a recent change to an object of {target} that can cause {s.mode.value}")
    if missing:
        return decline("evidence does not support a specific object, field and value", missing)

    if len({(r.object_name, r.commit_sha) for r in fits}) > 1:
        names = ", ".join(sorted({r.commit_sha for r in fits}))
        return decline(f"several changes could cause {s.mode.value}: {names}",
                       ["evidence that separates the candidate changes"])
    fits.sort(key=rank)
    cause, others = fits[0], fits[1:]
    evidence.append(EvidenceItem(cause.id, "change", "cause",
                                 f"{cause.commit_sha or cause.source}: {cause.field} "
                                 f"{cause.previous_value} -> {cause.current_value}"))
    ruled.append(RuledOut(f"service {target} itself as cause",
                          f"the failure signature {s.flag}/{s.reporter} is explained by the "
                          f"{cause.object_kind} configuration", trace_ids))
    strong = any(e.kind == "metric" and e.role == "mechanism" for e in evidence)
    age = (info.window_end - cause.effective_at).total_seconds() / 60
    narrative = (f"{s.mode.value} ({s.flag}, reporter={s.reporter}) on {target}: "
                 f"{cause.object_kind}/{cause.object_name} {cause.field} changed "
                 f"{cause.previous_value} -> {cause.current_value} by change {cause.commit_sha}")
    return Attribution(
        "ATTRIBUTED", s.mode, s.flag, s.reporter, target, narrative, "strong" if strong else "moderate",
        cause.object_kind, cause.object_name, cause.field, cause.previous_value, cause.current_value,
        cause.commit_sha, cause.id, cause.author, age, cause.is_emergency,
        owners.get(s.upstream if s.mode is not FailureMode.RATE_LIMITED else target),
        tuple(CoChange(r.field, r.previous_value, r.current_value) for r in others),
        tuple(evidence), tuple(ruled),
    )
