"""R3: affected set, internal vs user-visible errors, retry amplification, severity."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from backend.core.domain.config import SloConfig
from backend.core.domain.enums import FailureMode, Severity
from backend.core.domain.models import MetricSeries, Observation
from backend.core.engines.attribution import Attribution
from backend.core.engines.slo import Indicator


@dataclass(frozen=True)
class RouteImpact:
    route: str
    requests: int
    errors: int
    error_rate: float


@dataclass(frozen=True)
class Amplification:
    total_attempts: int
    retried_attempts: int
    failed_attempts: int
    failed_requests: int
    failed_attempt_rate: float
    attempts_per_failed_request: float
    load_amplification: float
    counters: dict[str, float]
    part1_reading: dict[str, float]


@dataclass(frozen=True)
class BlastRadius:
    scope: str                          # none | replica | canary | route | service
    services: tuple[str, ...]
    routes: tuple[RouteImpact, ...]
    pods: tuple[str, ...]
    user_visible_requests: int
    user_visible_errors: int
    user_visible_error_rate: float
    internal_errors: int
    internal_total: int
    internal_error_rate: float
    amplification: Amplification
    ready_replicas: int | None = None
    desired_replicas: int | None = None


def _metric(series: Sequence[MetricSeries], name: str) -> MetricSeries | None:
    return next((m for m in series if m.name == name), None)


def _amplification(obs: Sequence[Observation], series: Sequence[MetricSeries]) -> Amplification:
    total_m = _metric(series, "envoy_cluster_upstream_rq_total")
    retry_m = _metric(series, "envoy_cluster_upstream_rq_retry")
    total = int(total_m.value) if total_m else len(obs)
    retries = int(retry_m.value) if retry_m else sum(o.attempt_number > 1 for o in obs)
    failed_attempts = sum(o.is_error for o in obs)
    failed_requests = sum(o.is_error and o.attempt_number == 1 for o in obs)
    originals = total - retries
    attempt_rate = failed_attempts / len(obs) if obs else 0.0
    per_failed = failed_attempts / failed_requests if failed_requests else 0.0
    counters = {f"{m.id} {m.name}": m.value for m in (total_m, retry_m) if m}
    if not counters:
        counters = {"request_observations attempts": total, "request_observations retries": retries}
    user_rate = failed_requests / originals if originals else 0.0
    return Amplification(total, retries, failed_attempts, failed_requests, attempt_rate, per_failed,
                         total / originals if originals else 1.0, counters,
                         {"internal_error_rate": user_rate * per_failed, "amplification_factor": per_failed})


def measure(obs: Sequence[Observation], series: Sequence[MetricSeries], indicator: Indicator,
            attribution: Attribution, config: SloConfig) -> BlastRadius:
    mine = [o for o in obs if o.service == indicator.service]
    active = [r for r in config.exclusions if r.enabled]
    eligible = [o for o in mine if not any(r.matches(o) for r in active)]
    routes = []
    for route in sorted({o.route for o in eligible}):
        on = [o for o in eligible if o.route == route]
        errors = sum(o.is_error for o in on)
        if errors:
            routes.append(RouteImpact(route, len(on), errors, errors / len(on)))

    pods = tuple(sorted({m.labels["pod"] for m in series
                         if m.name == "kube_pod_status_ready" and m.value == 0 and "pod" in m.labels}))
    ready = desired = None
    for m in series:
        if m.labels.get("deployment") == indicator.service:
            if m.name == "kube_deployment_status_replicas_ready":
                ready = int(m.value)
            elif m.name == "kube_deployment_spec_replicas":
                desired = int(m.value)

    raw_errors = sum(o.is_error for o in mine)
    canary_confined = attribution.failure_mode is FailureMode.CANARY_ERROR
    if pods and (ready is None or ready > 0):
        scope = "replica"
    elif canary_confined:
        scope = "canary"
    elif len(routes) == 1:
        scope = "route"
    elif routes or raw_errors:
        scope = "service"
    else:
        scope = "none"

    # Only the measured path and the upstream the evidence implicates; no namespace or team widening.
    services: list[str] = []
    if routes or raw_errors:
        services = [indicator.measured_at, indicator.service]
        if attribution.upstream and attribution.upstream not in services and not pods:
            services.append(attribution.upstream)
    if scope == "replica":
        services = [indicator.service]

    return BlastRadius(
        scope, tuple(services), tuple(routes), pods, indicator.primary.total, indicator.primary.errors,
        indicator.primary.error_rate, raw_errors, len(mine), raw_errors / len(mine) if mine else 0.0,
        _amplification(mine, series), ready, desired,
    )


def severity(indicator: Indicator, radius: BlastRadius, attribution: Attribution) -> tuple[Severity, str]:
    """Severity from measured impact and burn rate; never from log volume."""
    burn = indicator.primary.burn_rate
    threshold = indicator.page_threshold
    firing = ", ".join(str(t) for t in indicator.firing_tiers) or "none"
    detail = f"user-visible burn {burn:.1f}x, SEV-1 threshold {threshold:g}x, firing tiers: {firing}"
    if burn >= threshold and indicator.firing_tiers:
        return Severity.SEV1, f"budget burning above the page threshold ({detail})"
    if radius.scope == "replica":
        return Severity.SEV2, f"degradation confined to pod {', '.join(radius.pods)} ({detail})"
    if radius.scope == "canary":
        return Severity.SEV2, f"degradation confined to the canary ({detail})"
    if burn >= 1:
        return Severity.SEV2, f"{radius.scope}-scoped degradation below the page threshold ({detail})"
    if attribution.decision != "ATTRIBUTED":
        return Severity.UNATTRIBUTED, f"anomaly without a supported cause ({detail})"
    return Severity.SEV3, f"anomaly with no budget-threatening user impact ({detail})"
