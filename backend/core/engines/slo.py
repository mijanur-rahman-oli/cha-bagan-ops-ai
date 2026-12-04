"""R1: honest edge SLI from request observations AND metric series, exclusions, budget, burn rate."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Sequence

from backend.core.domain.config import BurnTier, ExclusionRule, ServiceSlo, SloConfig, parse_duration
from backend.core.domain.models import MetricSeries, Observation


@dataclass(frozen=True)
class Ratio:
    errors: int
    total: int
    error_rate: float
    sli: float
    burn_rate: float


def ratio(errors: float, total: float, slo: ServiceSlo) -> Ratio:
    rate = errors / total if total else 0.0
    return Ratio(int(errors), int(total), rate, 1.0 - rate, rate / slo.allowed_error_ratio)


@dataclass(frozen=True)
class ExclusionEffect:
    id: str
    enabled: bool
    rule: str
    removed: int          # requests this rule matches
    removed_errors: int
    without: Ratio        # indicator with every enabled exclusion except this one
    explanation: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class PathResult:
    source: str           # request_observations | metric_series
    raw: Ratio
    indicator: Ratio
    removed_total: int
    exclusions: tuple[ExclusionEffect, ...]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class WindowBurn:
    window: str
    burn_rate: float
    observed_coverage: float
    burn_if_sustained: float
    burn_if_clean_history: float


@dataclass(frozen=True)
class TierResult:
    tier: int
    factor: float
    action: str
    long: WindowBurn
    short: WindowBurn
    firing: bool
    firing_under_other_assumption: bool


@dataclass(frozen=True)
class Budget:
    window_days: int
    objective: float
    requests_per_second: float
    window_requests: float
    budget_requests: float
    consumed_requests: int
    consumed_fraction: float
    remaining_fraction: float


@dataclass(frozen=True)
class Indicator:
    service: str
    measured_at: str
    objective: float
    window_start: datetime
    window_end: datetime
    requests_path: PathResult | None
    metrics_path: PathResult | None
    paths_agree: bool | None
    primary: Ratio
    single_window: WindowBurn
    tiers: tuple[TierResult, ...]
    history_assumption: str
    budget: Budget
    shed_rate: float
    canary: Ratio | None
    page_threshold: float
    notes: tuple[str, ...] = field(default_factory=tuple)
    advanced: Any = None                # Part II: advanced_slo.AdvancedIndicator (72 h counters), else None

    @property
    def firing_tiers(self) -> tuple[int, ...]:
        return tuple(t.tier for t in self.tiers if t.firing)


def _eligible(obs: Sequence[Observation], rules: Sequence[ExclusionRule]) -> list[Observation]:
    return [o for o in obs if not any(r.matches(o) for r in rules)]


def _count(obs: Sequence[Observation], slo: ServiceSlo) -> Ratio:
    return ratio(sum(o.is_error for o in obs), len(obs), slo)


def from_requests(obs: Sequence[Observation], config: SloConfig, slo: ServiceSlo) -> PathResult | None:
    mine = [o for o in obs if o.service == slo.service]
    if not mine:
        return None
    active = [r for r in config.exclusions if r.enabled]
    kept = _eligible(mine, active)
    effects = []
    for rule in config.exclusions:
        matched = [o for o in mine if rule.matches(o)]
        others = [r for r in active if r.id != rule.id]
        errors = sum(o.is_error for o in matched)
        state = "removed" if rule.enabled else "disabled; would remove"
        effects.append(ExclusionEffect(
            rule.id, rule.enabled, rule.describe(), len(matched), errors, _count(_eligible(mine, others), slo),
            f"{state} {len(matched):,} requests ({errors:,} errors): {rule.describe()}",
        ))
    return PathResult("request_observations", _count(mine, slo), _count(kept, slo), len(mine) - len(kept),
                      tuple(effects))


def _sum(series: Sequence[MetricSeries]) -> float:
    return sum(m.value for m in series)


def from_metrics(series: Sequence[MetricSeries], config: SloConfig, slo: ServiceSlo) -> PathResult | None:
    edge = [m for m in series
            if m.labels.get("service") == slo.service and m.labels.get("source") == slo.measured_at]

    def aggregate(name: str) -> list[MetricSeries]:
        named = [m for m in edge if m.name == name]
        whole = [m for m in named if "rollout" not in m.labels]
        return whole or named  # never add partitions on top of the aggregate

    totals = aggregate("http_requests_total")
    if not totals:
        return None
    total = _sum(totals)
    errors = _sum(aggregate("http_requests_errors_total"))
    notes: list[str] = []

    def removal(rule: ExclusionRule) -> tuple[float, float, tuple[str, ...]]:
        keys = set(rule.match)
        if keys == {"is_canary"}:
            t = [m for m in edge if m.name == "http_requests_total" and m.labels.get("rollout") == "canary"]
            e = [m for m in edge if m.name == "http_requests_errors_total" and m.labels.get("rollout") == "canary"]
            return _sum(t), _sum(e), tuple(m.id for m in t + e)
        if keys == {"mesh_rejected"}:
            for name in ("envoy_http_local_rate_limit_enforced", "envoy_http_local_rate_limited"):
                found = [m for m in series if m.name == name and m.labels.get("workload") == slo.measured_at]
                if found:
                    shed = _sum(found)  # every shed request is an error response (429)
                    return shed, shed, tuple(m.id for m in found)
            return 0, 0, ()
        if keys == {"attempt_number_gt"}:
            retries = [m for m in series if m.name == "envoy_cluster_upstream_rq_retry"]
            if retries:
                notes.append(f"edge counters count each request once; {int(_sum(retries)):,} upstream retries "
                             f"({', '.join(m.id for m in retries)}) were never added to the edge total")
            return 0, 0, tuple(m.id for m in retries)
        notes.append(f"exclusion {rule.id!r} cannot be evaluated from metric labels")
        return 0, 0, ()

    removals = {r.id: removal(r) for r in config.exclusions}

    def indicator(skip: str | None) -> Ratio:
        t, e = total, errors
        for rule in config.exclusions:
            if rule.enabled and rule.id != skip:
                dt, de, _ = removals[rule.id]
                t, e = t - dt, e - de
        return ratio(max(e, 0), max(t, 0), slo)

    effects = []
    for rule in config.exclusions:
        dt, de, ids = removals[rule.id]
        state = "removed" if rule.enabled else "disabled; would remove"
        effects.append(ExclusionEffect(
            rule.id, rule.enabled, rule.describe(), int(dt), int(de), indicator(rule.id),
            f"{state} {int(dt):,} requests ({int(de):,} errors) per metric series", ids,
        ))
    kept = indicator(None)
    return PathResult("metric_series", ratio(errors, total, slo), kept, int(total) - kept.total, tuple(effects),
                      tuple(dict.fromkeys(notes)))


def _window_burn(label: str, seconds: int, eligible: Sequence[Observation], fallback: Ratio,
                 start: datetime, end: datetime, slo: ServiceSlo, assumption: str) -> WindowBurn:
    span = max((end - start).total_seconds(), 1.0)
    coverage = min(1.0, span / seconds)
    if eligible:
        cutoff = end - timedelta(seconds=seconds)
        inside = [o for o in eligible if cutoff <= o.timestamp < end]
        observed = _count(inside, slo).burn_rate
    else:
        observed = fallback.burn_rate
    clean = observed * coverage  # unobserved time carried the same traffic with zero errors
    return WindowBurn(label, observed if assumption == "sustained" else clean, coverage, observed, clean)


def compute(observations: Sequence[Observation], series: Sequence[MetricSeries], window_start: datetime,
            window_end: datetime, config: SloConfig, service: str,
            requests_per_second: float | None = None) -> Indicator | None:
    """Return the indicator for an edge-path service, or None when there is nothing to measure."""
    slo = config.services.get(service)
    if slo is None or not slo.edge_path:
        return None
    by_request = from_requests(observations, config, slo)
    by_metric = from_metrics(series, config, slo)
    best = by_request or by_metric
    if best is None:
        return None
    agree = None
    if by_request and by_metric:
        agree = (by_request.indicator.errors, by_request.indicator.total) == (
            by_metric.indicator.errors, by_metric.indicator.total)

    mine = [o for o in observations if o.service == service]
    eligible = _eligible(mine, [r for r in config.exclusions if r.enabled])
    primary = best.indicator
    span = max((window_end - window_start).total_seconds(), 1.0)

    def window(label: str, seconds: int, assumption: str) -> WindowBurn:
        return _window_burn(label, seconds, eligible, primary, window_start, window_end, slo, assumption)

    other = "clean" if config.history_assumption == "sustained" else "sustained"

    def fires(tier: BurnTier, assumption: str) -> bool:
        return all(window(label, parse_duration(label), assumption).burn_rate >= tier.factor
                   for label in (tier.long, tier.short))

    tiers = tuple(
        TierResult(t.tier, t.factor, t.action,
                   window(t.long, t.long_seconds, config.history_assumption),
                   window(t.short, t.short_seconds, config.history_assumption),
                   fires(t, config.history_assumption), fires(t, other))
        for t in config.ladder
    )

    rps = requests_per_second or primary.total / span
    window_requests = rps * slo.window_days * 86400
    budget_requests = window_requests * slo.allowed_error_ratio
    consumed = primary.errors / budget_requests if budget_requests else 0.0
    budget = Budget(slo.window_days, slo.objective, rps, window_requests, budget_requests, primary.errors,
                    consumed, 1.0 - consumed)

    shed = sum(o.mesh_rejected for o in mine)
    canary = [o for o in mine if o.is_canary]
    notes = [
        f"history assumption '{config.history_assumption}': observed span is {int(span)} s; longer windows "
        + ("assume the observed error rate held" if config.history_assumption == "sustained"
           else "assume error-free traffic outside the observed span"),
        f"budget assumes {rps:g} requests/s over {slo.window_days} days and covers this observed window only",
    ]
    if agree is False:
        notes.append("request and metric paths disagree; the request path is primary")
    return Indicator(
        service, slo.measured_at, slo.objective, window_start, window_end, by_request, by_metric, agree, primary,
        window(f"{int(span)}s", int(span), config.history_assumption), tiers, config.history_assumption, budget,
        shed / len(mine) if mine else 0.0, _count(canary, slo) if canary else None, config.sev1_burn_factor,
        tuple(notes),
    )
