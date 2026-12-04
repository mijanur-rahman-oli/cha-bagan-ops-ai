"""R8: SLO evaluation over 72 h of 1-minute cumulative counters (Part II).

Handles counter resets, scrape gaps (no-data alerts), a latency SLI from histogram buckets, a per-merchant SLI that
finds a failing merchant inside a healthy aggregate, a low-traffic guard, both budgeting methods, and exports the
configured objectives as OpenSLO and Prometheus rules. Nothing here names a scenario, merchant or route: every
identifier comes from the counters and config/slo.yaml.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping, Sequence

from backend.core.domain.config import AdvancedSloConfig, Selector, ServiceSlo, SloConfig, parse_duration
from backend.core.domain.models import AdvancedWindow, CounterSeries, to_display
from backend.core.engines import slo as slo_engine

Points = list[float | None]

# --------------------------------------------------------------------------------------------- records


@dataclass(frozen=True)
class WindowRatio:
    window: str
    errors: int
    total: int
    error_rate: float
    sli: float
    burn_rate: float
    coverage: float                    # share of points in the window that had data


@dataclass(frozen=True)
class CounterReset:
    series_id: str
    name: str
    labels: dict[str, str]
    index: int
    at: datetime
    value_before: float
    value_after: float
    handling: str = "increase taken as the post-reset value (Prometheus rate() semantics)"


@dataclass(frozen=True)
class NoDataAlert:
    alert: str
    start: datetime
    end: datetime
    start_display: str
    end_display: str
    missing_points: int
    series_count: int
    series: tuple[str, ...]
    active: bool
    note: str


@dataclass(frozen=True)
class LatencyWindow:
    window: str
    total: int
    slow: int
    slow_ratio: float
    burn_rate: float
    p50_ms: float | None
    p99_ms: float | None
    coverage: float


@dataclass(frozen=True)
class LatencyRoute:
    route: str
    labels: dict[str, str]
    threshold_ms: float
    objective: float
    windows: tuple[LatencyWindow, ...]
    firing: bool
    onset: datetime | None
    series: tuple[str, ...]


@dataclass(frozen=True)
class MerchantResult:
    merchant: str
    window: str
    errors: int
    total: int
    error_ratio: float
    flagged: bool
    hidden_in_aggregate: bool
    aggregate_burn: float
    failing_since: datetime | None
    series: tuple[str, ...]


@dataclass(frozen=True)
class LowTrafficRoute:
    route: str
    window: str
    total: int
    errors: int
    error_ratio: float
    burn_rate: float
    paging: bool
    reason: str
    series: tuple[str, ...]


@dataclass(frozen=True)
class AdvancedIndicator:
    edge: str
    budgeting_method: str
    window_start: datetime
    window_end: datetime
    step_seconds: int
    points: int
    selectors: dict[str, tuple[str, ...]]
    availability: tuple[WindowRatio, ...]
    availability_firing: bool
    firing_tiers: tuple[int, ...]
    latency: tuple[LatencyRoute, ...]
    latency_firing_routes: tuple[str, ...]
    merchants: tuple[MerchantResult, ...]
    low_traffic: tuple[LowTrafficRoute, ...]
    no_data_alerts: tuple[NoDataAlert, ...]
    counter_resets: tuple[CounterReset, ...]
    onset: datetime | None
    onset_index: int | None
    symptom_active: bool
    series_used: tuple[str, ...]
    notes: tuple[str, ...]

    @property
    def merchant_alerts(self) -> tuple[MerchantResult, ...]:
        return tuple(m for m in self.merchants if m.flagged)

    @property
    def anomalous(self) -> bool:
        return self.availability_firing or bool(self.latency_firing_routes) or bool(self.merchant_alerts)


# --------------------------------------------------------------------------------------------- counter maths


def increments(values: Sequence[float | None]) -> tuple[Points, list[int], list[int]]:
    """Per-step increase of a cumulative counter. Returns (deltas, reset indexes, gap indexes).

    deltas[i] is the increase over (i-1, i]; deltas[0] and gap points are None. The first point after a gap carries
    the whole increase across the gap, so totals are not lost. A drop means the process restarted from zero, so the
    increase is the new value itself.
    """
    deltas: Points = [None] * len(values)
    resets: list[int] = []
    gaps: list[int] = []
    last: float | None = None
    for i, v in enumerate(values):
        if v is None:
            gaps.append(i)
            continue
        if last is not None:
            d = v - last
            if d < 0:
                resets.append(i)
                d = v
            deltas[i] = d
        last = v
    return deltas, resets, gaps


def deltas_of(series: CounterSeries) -> Points:
    if series.kind == "gauge":
        return list(series.values)
    return increments(series.values)[0]


def aggregate(counters: Iterable[CounterSeries], selectors: Sequence[Selector], edge: str,
              skip_labels: Sequence[str] = ()) -> tuple[Points, tuple[str, ...]]:
    """Point-wise sum of the increases of every matching series. A point is None when every matching series is."""
    picked = [c for c in counters
              if any(s.matches(c.name, c.labels, edge) for s in selectors)
              and not any(k in c.labels for k in skip_labels)]
    return sum_points([deltas_of(c) for c in picked]), tuple(c.id for c in picked)


def sum_points(rows: Sequence[Points]) -> Points:
    if not rows:
        return []
    out: Points = []
    for column in zip(*rows):
        present = [v for v in column if v is not None]
        out.append(sum(present) if present else None)
    return out


def window_sum(points: Points, n: int) -> tuple[float, float]:
    """(sum, coverage) of the last n points."""
    tail = points[-n:] if n else []
    present = [v for v in tail if v is not None]
    return float(sum(present)), (len(present) / len(tail) if tail else 0.0)


def range_sum(points: Points, start: int, end: int) -> float:
    return float(sum(v for v in points[max(start, 0):max(end, 0)] if v is not None))


def steps(label: str, step_seconds: int) -> int:
    return max(1, parse_duration(label) // step_seconds)


# --------------------------------------------------------------------------------------------- availability


def _window_ratio(label: str, bad: Points, total: Points, n: int, slo: ServiceSlo) -> WindowRatio:
    if slo.budgeting_method == "timeslices":
        allowed = slo.allowed_error_ratio
        minutes = [(b, t) for b, t in zip(bad[-n:], total[-n:]) if b is not None and t]
        bad_minutes = sum(1 for b, t in minutes if b / t > allowed)
        r = slo_engine.ratio(bad_minutes, len(minutes), slo)
        coverage = len(minutes) / n if n else 0.0
    else:
        errors, coverage = window_sum(bad, n)
        count, _ = window_sum(total, n)
        r = slo_engine.ratio(errors, count, slo)
    return WindowRatio(label, r.errors, r.total, r.error_rate, r.sli, r.burn_rate, round(coverage, 4))


def onset_run(bad: Points, total: Points, allowed: float, factor: float, sustain: int) -> tuple[int | None, bool]:
    """Start index of the latest sustained run of minutes burning at >= factor, and whether it is still running."""
    hot = [b is not None and bool(t) and (b / t) / allowed >= factor for b, t in zip(bad, total)]
    start = None
    best: tuple[int, int] | None = None
    for i, h in enumerate(hot + [False]):
        if h and start is None:
            start = i
        elif not h and start is not None:
            if i - start >= sustain:
                best = (start, i - 1)
            start = None
    if best is None:
        return None, False
    return best[0], best[1] >= len(hot) - 1 - sustain


# --------------------------------------------------------------------------------------------- latency


def _bucket_count(buckets: list[tuple[float, float]], threshold: float) -> float:
    """Requests at or under threshold, interpolating linearly inside the bucket that holds it."""
    lower_le, lower_count = 0.0, 0.0
    for le, count in buckets:
        if threshold <= le:
            if le == float("inf"):
                return lower_count
            span = le - lower_le
            return lower_count + (count - lower_count) * ((threshold - lower_le) / span if span else 1.0)
        lower_le, lower_count = le, count
    return lower_count


def _quantile(buckets: list[tuple[float, float]], q: float) -> float | None:
    """histogram_quantile(): linear interpolation inside the bucket; the +Inf bucket reports its lower bound."""
    if not buckets or buckets[-1][1] <= 0:
        return None
    rank = q * buckets[-1][1]
    lower_le, lower_count = 0.0, 0.0
    for le, count in buckets:
        if count >= rank:
            if le == float("inf"):
                return lower_le
            inside = count - lower_count
            return lower_le + (le - lower_le) * ((rank - lower_count) / inside if inside else 1.0)
        lower_le, lower_count = le, count
    return lower_le


def _le(value: str) -> float:
    return float("inf") if value in ("+Inf", "Inf", "inf") else float(value)


def _latency(counters: Sequence[CounterSeries], cfg: AdvancedSloConfig, edge: str, window: AdvancedWindow,
             alert_burn: float) -> tuple[LatencyRoute, ...]:
    groups: dict[tuple, list[CounterSeries]] = {}
    for c in counters:
        if c.name == cfg.latency_metric and "le" in c.labels and \
                c.labels.get("destination_service", edge) == edge:
            key = tuple(sorted((k, v) for k, v in c.labels.items() if k != "le"))
            groups.setdefault(key, []).append(c)
    allowed = 1.0 - cfg.latency_objective
    out = []
    for key, members in sorted(groups.items()):
        labels = dict(key)
        per_le = sorted(((_le(c.labels["le"]), deltas_of(c)) for c in members), key=lambda x: x[0])
        if not per_le or per_le[-1][0] != float("inf"):
            continue
        total_pts = per_le[-1][1]
        slow_pts: Points = []
        for i in range(len(total_pts)):
            row = [(le, pts[i]) for le, pts in per_le]
            if any(v is None for _, v in row):
                slow_pts.append(None)
                continue
            good = _bucket_count([(le, float(v)) for le, v in row], cfg.latency_threshold_ms)
            slow_pts.append(max(0.0, float(row[-1][1]) - good))

        def win(label: str) -> LatencyWindow:
            n = steps(label, window.step_seconds)
            sums = [(le, window_sum(pts, n)[0]) for le, pts in per_le]
            total, coverage = window_sum(total_pts, n)
            slow, _ = window_sum(slow_pts, n)
            ratio = slow / total if total else 0.0
            return LatencyWindow(label, int(total), int(round(slow)), ratio, ratio / allowed,
                                 _round(_quantile(sums, 0.50)), _round(_quantile(sums, 0.99)), round(coverage, 4))

        labels_used = list(dict.fromkeys([*cfg.latency_alert_windows, "5m", "30m", "1h", "6h", "1d", "3d"]))
        windows = tuple(win(label) for label in labels_used)
        alerting = [w for w in windows if w.window in cfg.latency_alert_windows]
        firing = bool(alerting) and all(w.total and w.burn_rate >= alert_burn for w in alerting)
        start, _ = onset_run(slow_pts, total_pts, allowed, alert_burn, cfg.onset_sustain_minutes)
        out.append(LatencyRoute(labels.get(cfg.route_label, "(all routes)"), labels, cfg.latency_threshold_ms,
                                cfg.latency_objective, windows, firing,
                                window.at(start) if firing and start is not None else None,
                                tuple(c.id for c in members)))
    return tuple(out)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


# --------------------------------------------------------------------------------------------- merchant / routes


def _merchants(counters: Sequence[CounterSeries], cfg: AdvancedSloConfig, window: AdvancedWindow,
               aggregate_burn: float) -> tuple[MerchantResult, ...]:
    by_merchant: dict[str, list[CounterSeries]] = {}
    for c in counters:
        if c.name == cfg.merchant_metric and cfg.merchant_label in c.labels:
            by_merchant.setdefault(c.labels[cfg.merchant_label], []).append(c)
    n = steps(cfg.merchant_window, window.step_seconds)
    out = []
    for merchant, members in sorted(by_merchant.items()):
        err_pts = sum_points([deltas_of(c) for c in members if c.labels.get("outcome") == cfg.merchant_error_outcome])
        all_pts = sum_points([deltas_of(c) for c in members])
        errors, _ = window_sum(err_pts, n) if err_pts else (0.0, 0.0)
        total, _ = window_sum(all_pts, n)
        ratio = errors / total if total else 0.0
        flagged = total >= cfg.merchant_min_events and ratio >= cfg.merchant_alert_ratio
        since = None
        if flagged and err_pts:
            start, _ = onset_run(err_pts, all_pts, 1.0, cfg.merchant_alert_ratio, 1)
            since = window.at(start) if start is not None else None
        out.append(MerchantResult(merchant, cfg.merchant_window, int(errors), int(total), round(ratio, 4), flagged,
                                  flagged and aggregate_burn < 1.0, round(aggregate_burn, 3), since,
                                  tuple(c.id for c in members)))
    return tuple(out)


def _low_traffic(counters: Sequence[CounterSeries], cfg: AdvancedSloConfig, edge: str, window: AdvancedWindow,
                 slo: ServiceSlo) -> tuple[LowTrafficRoute, ...]:
    by_route: dict[str, list[CounterSeries]] = {}
    for c in counters:
        if c.name == "istio_requests_total" and cfg.route_label in c.labels \
                and c.labels.get("destination_service") == edge and "response_code" in c.labels:
            by_route.setdefault(c.labels[cfg.route_label], []).append(c)
    n = steps(cfg.low_traffic_window, window.step_seconds)
    out = []
    for route, members in sorted(by_route.items()):
        total, _ = window_sum(sum_points([deltas_of(c) for c in members]), n)
        bad = [c for c in members if c.labels["response_code"].startswith("5")]
        errors, _ = window_sum(sum_points([deltas_of(c) for c in bad]), n) if bad else (0.0, 0.0)
        ratio = errors / total if total else 0.0
        burn = ratio / slo.allowed_error_ratio
        if total < cfg.low_traffic_min_events:
            paging = False
            reason = (f"low-traffic guard: {int(errors)} failure(s) of {int(total)} request(s) in "
                      f"{cfg.low_traffic_window} (< {cfg.low_traffic_min_events}); burn {burn:.1f}x is not "
                      "statistically meaningful, so it is reported, not paged")
        else:
            paging = burn >= 1.0
            reason = f"{int(errors)} of {int(total)} failed in {cfg.low_traffic_window}; burn {burn:.1f}x"
        out.append(LowTrafficRoute(route, cfg.low_traffic_window, int(total), int(errors), round(ratio, 4),
                                   round(burn, 2), paging, reason, tuple(c.id for c in members)))
    return tuple(out)


# --------------------------------------------------------------------------------------------- gaps / resets


def _gaps_and_resets(counters: Sequence[CounterSeries],
                     window: AdvancedWindow) -> tuple[tuple[NoDataAlert, ...], tuple[CounterReset, ...]]:
    resets: list[CounterReset] = []
    gap_series: dict[int, list[str]] = {}
    for c in counters:
        _, reset_idx, gap_idx = increments(c.values)
        if c.kind != "gauge":
            for i in reset_idx:
                before = next((v for v in reversed(c.values[:i]) if v is not None), 0.0)
                resets.append(CounterReset(c.id, c.name, c.labels, i, window.at(i), float(before),
                                           float(c.values[i] or 0.0)))
        for i in gap_idx:
            gap_series.setdefault(i, []).append(c.id)
    alerts = []
    run: list[int] = []
    for i in sorted(gap_series) + [None]:
        if i is not None and (not run or i == run[-1] + 1):
            run.append(i)
            continue
        if run:
            ids = sorted({s for k in run for s in gap_series[k]})
            start, end = window.at(run[0]), window.at(run[-1] + 1)
            active = run[-1] >= window.points - 1
            alerts.append(NoDataAlert(
                "SLONoData", start, end, to_display(start), to_display(end), len(run), len(ids), tuple(ids), active,
                f"no samples for {len(run)} point(s) on {len(ids)} series: the SLI is unknown here, not good; "
                "the increase across the gap is counted on the first point after it",
            ))
        run = [i] if i is not None else []
    return tuple(alerts), tuple(resets)


# --------------------------------------------------------------------------------------------- evaluate


def evaluate(counters: Sequence[CounterSeries], window: AdvancedWindow, config: SloConfig,
             service: str | None = None) -> tuple[slo_engine.Indicator, AdvancedIndicator] | None:
    """Evaluate the edge SLO over the counters. Returns (Part I-shaped Indicator, AdvancedIndicator) or None."""
    edge = service or config.edge_service
    slo = config.services.get(edge) if edge else None
    if slo is None or not counters:
        return None
    cfg = config.advanced
    bad, bad_ids = aggregate(counters, cfg.bad, edge, cfg.breakdown_labels)
    total, total_ids = aggregate(counters, cfg.total, edge, cfg.breakdown_labels)
    if not total:
        return None

    labels = list(dict.fromkeys(["5m", "30m", "1h", "2h", "6h", "1d", "3d",
                                 *(t.long for t in config.ladder), *(t.short for t in config.ladder)]))
    ratios = {label: _window_ratio(label, bad, total, steps(label, window.step_seconds), slo) for label in labels}
    full = _window_ratio(f"{window.points * window.step_seconds // 3600}h", bad, total, window.points, slo)

    def burn(label: str) -> slo_engine.WindowBurn:
        r = ratios[label]
        return slo_engine.WindowBurn(label, r.burn_rate, r.coverage, r.burn_rate, r.burn_rate * r.coverage)

    tiers = []
    for t in config.ladder:
        fires = ratios[t.long].burn_rate >= t.factor and ratios[t.short].burn_rate >= t.factor
        tiers.append(slo_engine.TierResult(t.tier, t.factor, t.action, burn(t.long), burn(t.short), fires, fires))
    firing = tuple(t.tier for t in tiers if t.firing)

    onset, active = onset_run(bad, total, slo.allowed_error_ratio, cfg.onset_burn_factor, cfg.onset_sustain_minutes)
    latency = _latency(counters, cfg, edge, window, alert_burn=cfg.latency_alert_burn)
    agg_merchant = ratios.get(cfg.merchant_window) or _window_ratio(
        cfg.merchant_window, bad, total, steps(cfg.merchant_window, window.step_seconds), slo)
    merchants = _merchants(counters, cfg, window, agg_merchant.burn_rate)
    low = _low_traffic(counters, cfg, edge, window, slo)
    gaps, resets = _gaps_and_resets(counters, window)

    notes = [
        "availability bad events: " + " + ".join(s.describe(edge) for s in cfg.bad)
        + "; a dependency 5xx reported by the edge's sidecar (reporter=source) is a failed user request at the "
          "edge (the edge SERVER span returns the same 503)",
        f"breakdown series carrying {', '.join(cfg.breakdown_labels)} are excluded from totals (no double count)",
        f"budgeting method: {slo.budgeting_method}",
    ]
    if resets:
        notes.append(f"{len(resets)} counter reset(s) handled; see counter_resets")
    if gaps:
        notes.append(f"{len(gaps)} scrape gap(s): no-data alert raised for each; windows over a gap show coverage < 1")
    adv = AdvancedIndicator(
        edge, slo.budgeting_method, window.start, window.end, window.step_seconds, window.points,
        {"bad": tuple(s.describe(edge) for s in cfg.bad), "total": tuple(s.describe(edge) for s in cfg.total)},
        (*ratios.values(), full), bool(firing), firing, latency,
        tuple(r.route for r in latency if r.firing), merchants, low, gaps, resets,
        window.at(onset) if onset is not None else None, onset, active,
        tuple(dict.fromkeys((*bad_ids, *total_ids))), tuple(notes),
    )

    primary_r = ratios["1h"]
    primary = slo_engine.Ratio(primary_r.errors, primary_r.total, primary_r.error_rate, primary_r.sli,
                               primary_r.burn_rate)
    seconds = window.points * window.step_seconds
    rps = full.total / seconds if seconds else 0.0
    window_requests = rps * slo.window_days * 86400
    budget_requests = window_requests * slo.allowed_error_ratio
    consumed = full.errors / budget_requests if budget_requests else 0.0
    budget = slo_engine.Budget(slo.window_days, slo.objective, rps, window_requests, budget_requests, full.errors,
                               consumed, 1.0 - consumed)
    indicator = slo_engine.Indicator(
        edge, slo.measured_at, slo.objective, window.start, window.end, None, None, None, primary,
        slo_engine.WindowBurn(full.window, full.burn_rate, full.coverage, full.burn_rate, full.burn_rate),
        tuple(tiers), "observed (72 h counters; no assumption needed)", budget, 0.0, None,
        config.sev1_burn_factor,
        (f"primary ratio is the last 1h at {edge}; budget uses the observed {full.window} rate over "
         f"{slo.window_days} days", *notes),
        adv,
    )
    return indicator, adv


# --------------------------------------------------------------------------------------------- export


def _promql(selectors: Sequence[Selector], edge: str, skip: Sequence[str], window: str) -> str:
    parts = []
    for s in selectors:
        matchers = [f'{k}="{edge if v == "$edge" else v}"' if not (len(v) == 3 and v.endswith("xx"))
                    else f'{k}=~"{v[0]}.."' for k, v in s.match.items()]
        matchers += [f'{k}=""' for k in skip]
        parts.append(f"sum(rate({s.metric}{{{','.join(matchers)}}}[{window}]))")
    return " + ".join(parts) if parts else "vector(0)"


def _latency_promql(cfg: AdvancedSloConfig, edge: str, le: str, window: str) -> str:
    return (f'sum(rate({cfg.latency_metric}{{reporter="destination",destination_service="{edge}",le="{le}"}}'
            f'[{window}]))')


def _threshold_le(cfg: AdvancedSloConfig) -> str:
    value = cfg.latency_threshold_ms
    return str(int(value)) if value == int(value) else str(value)


def _q(text: str) -> str:
    """YAML single-quoted scalar."""
    return "'" + text.replace("'", "''") + "'"


def export_openslo(config: SloConfig) -> str:
    cfg = config.advanced
    docs: list[str] = []
    for name, slo in config.services.items():
        method = "Timeslices" if slo.budgeting_method == "timeslices" else "Occurrences"
        docs.append("\n".join([
            "apiVersion: openslo/v1", "kind: SLO", "metadata:", f"  name: {name}-availability",
            f"  displayName: {_q(f'{name} availability at {slo.measured_at}')}", "spec:",
            f"  service: {name}", f"  description: {_q('Non-5xx share of user requests, measured at the edge')}",
            f"  budgetingMethod: {method}", "  timeWindow:", f"    - duration: {slo.window_days}d",
            "      isRolling: true", "  indicator:", "    metadata:", f"      name: {name}-availability-sli",
            "    spec:", "      ratioMetric:", "        counter: true", "        bad:", "          metricSource:",
            "            type: Prometheus", "            spec:",
            f"              query: {_q(_promql(cfg.bad, name, cfg.breakdown_labels, '1m'))}",
            "        total:", "          metricSource:", "            type: Prometheus", "            spec:",
            f"              query: {_q(_promql(cfg.total, name, cfg.breakdown_labels, '1m'))}",
            "  objectives:", f"    - displayName: {_q(f'{slo.objective:.4%} non-5xx')}",
            f"      target: {slo.objective}",
            "  alertPolicies:", *[f"    - {name}-burn-tier-{t.tier}" for t in config.ladder],
        ]))
        for t in config.ladder:
            docs.append("\n".join([
                "apiVersion: openslo/v1", "kind: AlertPolicy", "metadata:", f"  name: {name}-burn-tier-{t.tier}",
                "spec:", f"  description: {_q(f'tier {t.tier}: {t.factor}x over {t.long} and {t.short}')}",
                "  alertWhenBreaching: true", "  conditions:", "    - kind: AlertCondition", "      metadata:",
                f"        name: {name}-burn-{t.long}-{t.short}", "      spec:",
                f"        severity: {t.action}", "        condition:", "          kind: burnrate",
                "          op: gte", f"          threshold: {t.factor}",
                f"          lookbackWindow: {t.long}", f"          alertAfter: {t.short}",
            ]))
        if slo.edge_path:
            le = _threshold_le(cfg)
            docs.append("\n".join([
                "apiVersion: openslo/v1", "kind: SLO", "metadata:", f"  name: {name}-latency",
                f"  displayName: {_q(f'{name} requests under {le} ms')}", "spec:", f"  service: {name}",
                "  budgetingMethod: Occurrences", "  timeWindow:", f"    - duration: {slo.window_days}d",
                "      isRolling: true", "  indicator:", "    metadata:", f"      name: {name}-latency-sli",
                "    spec:", "      ratioMetric:", "        counter: true", "        good:", "          metricSource:",
                "            type: Prometheus", "            spec:",
                f"              query: {_q(_latency_promql(cfg, name, le, '1m'))}",
                "        total:", "          metricSource:", "            type: Prometheus", "            spec:",
                f"              query: {_q(_latency_promql(cfg, name, '+Inf', '1m'))}",
                "  objectives:", f"    - displayName: {_q(f'{cfg.latency_objective:.2%} under {le} ms')}",
                f"      target: {cfg.latency_objective}",
            ]))
    return "---\n".join(d + "\n" for d in docs)


def export_prometheus_rules(config: SloConfig) -> str:
    cfg = config.advanced
    lines = ["groups:"]
    for name, slo in config.services.items():
        allowed = slo.allowed_error_ratio
        windows = list(dict.fromkeys([*(t.long for t in config.ladder), *(t.short for t in config.ladder)]))
        lines += [f"  - name: slo-{name}-availability", "    rules:"]
        for w in windows:
            expr = (f"({_promql(cfg.bad, name, cfg.breakdown_labels, w)}) / "
                    f"({_promql(cfg.total, name, cfg.breakdown_labels, w)})")
            lines += [f"      - record: slo:sli_error:ratio_rate{w}", f"        expr: {_q(expr)}",
                      "        labels:", f"          service: {name}", "          slo: availability"]
        for t in config.ladder:
            sel = f'{{service="{name}",slo="availability"}}'
            limit = f"{t.factor * allowed:.6g}"
            expr = (f"slo:sli_error:ratio_rate{t.long}{sel} > {limit} and "
                    f"slo:sli_error:ratio_rate{t.short}{sel} > {limit}")
            lines += [f"      - alert: {_camel(name)}ErrorBudgetBurnTier{t.tier}", f"        expr: {_q(expr)}",
                      "        labels:", f"          severity: {t.action}", f'          tier: "{t.tier}"',
                      f"          service: {name}", "        annotations:",
                      f"          summary: {_q(_burn_summary(name, t.factor, t.long, t.short))}"]
        first = cfg.total[0] if cfg.total else None
        if first is not None:
            absent = _promql([first], name, (), "5m").replace("sum(rate(", "").rsplit("[", 1)[0]
            lines += [f"      - alert: {_camel(name)}SloNoData",
                      f"        expr: {_q(f'absent_over_time({absent}[2m])')}", "        for: 2m",
                      "        labels:", "          severity: ticket", f"          service: {name}",
                      "        annotations:",
                      f"          summary: {_q('no samples for the SLI: unknown, not good')}"]
        if slo.edge_path:
            le = _threshold_le(cfg)
            lines += [f"  - name: slo-{name}-latency", "    rules:"]
            for w in dict.fromkeys(cfg.latency_alert_windows):
                expr = (f"1 - ({_latency_promql(cfg, name, le, w)}) / "
                        f"({_latency_promql(cfg, name, '+Inf', w)})")
                lines += [f"      - record: slo:latency_slow:ratio_rate{w}", f"        expr: {_q(expr)}",
                          "        labels:", f"          service: {name}", "          slo: latency"]
            limit = f"{cfg.latency_alert_burn * (1 - cfg.latency_objective):.6g}"
            cond = " and ".join(f'slo:latency_slow:ratio_rate{w}{{service="{name}",slo="latency"}} > {limit}'
                                for w in dict.fromkeys(cfg.latency_alert_windows))
            lines += [f"      - alert: {_camel(name)}LatencySloBurn", f"        expr: {_q(cond)}",
                      "        labels:", "          severity: page", f"          service: {name}",
                      "        annotations:",
                      f"          summary: {_q(f'p{cfg.latency_objective * 100:g} above {le} ms on {name}')}"]
    return "\n".join(lines) + "\n"


def _burn_summary(name: str, factor: float, long: str, short: str) -> str:
    return f"{name} burning error budget at >= {factor}x over {long} and {short}"


def _camel(name: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in name.replace("_", "-").split("-"))


def as_mapping(adv: AdvancedIndicator) -> Mapping[str, object]:
    """Small summary for events and briefs."""
    return {
        "availability_firing": adv.availability_firing, "firing_tiers": list(adv.firing_tiers),
        "latency_firing_routes": list(adv.latency_firing_routes),
        "merchant_alerts": [m.merchant for m in adv.merchant_alerts],
        "no_data_alerts": len(adv.no_data_alerts), "counter_resets": len(adv.counter_resets),
        "onset": adv.onset.isoformat() if adv.onset else None,
    }
