"""SLO configuration model. Parsed from a plain mapping; file formats live in adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

MATCHABLE_FIELDS = ("route", "service", "outcome", "attempt_number", "is_canary", "mesh_rejected", "latency_ms")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class ConfigError(ValueError):
    def __init__(self, field_name: str, message: str) -> None:
        self.field_name = field_name
        super().__init__(f"{field_name}: {message}")


def parse_duration(text: str) -> int:
    try:
        seconds = int(text[:-1]) * _UNITS[text[-1]]
    except (KeyError, ValueError, IndexError, TypeError):
        raise ConfigError("burn_rate_ladder", f"invalid duration {text!r}") from None
    if seconds <= 0:
        raise ConfigError("burn_rate_ladder", f"duration must be positive: {text!r}")
    return seconds


@dataclass(frozen=True)
class ExclusionRule:
    """Specification: a named, configurable predicate over a request observation."""

    id: str
    enabled: bool
    match: Mapping[str, Any]

    def matches(self, obs: Any) -> bool:
        for key, expected in self.match.items():
            if key.endswith("_gt"):
                if not getattr(obs, key[:-3]) > expected:
                    return False
            elif key.endswith("_lt"):
                if not getattr(obs, key[:-3]) < expected:
                    return False
            elif getattr(obs, key) != expected:
                return False
        return True

    def describe(self) -> str:
        return " and ".join(
            f"{k[:-3]} > {v}" if k.endswith("_gt") else f"{k[:-3]} < {v}" if k.endswith("_lt") else f"{k} = {v}"
            for k, v in self.match.items()
        )


@dataclass(frozen=True)
class BurnTier:
    tier: int
    long: str
    short: str
    factor: float
    action: str

    @property
    def long_seconds(self) -> int:
        return parse_duration(self.long)

    @property
    def short_seconds(self) -> int:
        return parse_duration(self.short)


@dataclass(frozen=True)
class ServiceSlo:
    service: str
    edge_path: bool
    measured_at: str
    objective: float
    window_days: int
    budgeting_method: str = "occurrences"

    @property
    def allowed_error_ratio(self) -> float:
        return 1.0 - self.objective


@dataclass(frozen=True)
class Selector:
    """Picks counter series by name and labels. A value "5xx" matches a status class; "$edge" is the edge service."""

    metric: str
    match: Mapping[str, str]

    def matches(self, name: str, labels: Mapping[str, str], edge: str) -> bool:
        if name != self.metric:
            return False
        for key, want in self.match.items():
            have = str(labels.get(key, ""))
            want = edge if want == "$edge" else str(want)
            if len(want) == 3 and want.endswith("xx") and want[0].isdigit():
                if not (len(have) == 3 and have[0] == want[0]):
                    return False
            elif have != want:
                return False
        return True

    def describe(self, edge: str) -> str:
        inner = ",".join(f'{k}="{edge if v == "$edge" else v}"' if not str(v).endswith("xx")
                         else f'{k}=~"{str(v)[0]}.."' for k, v in self.match.items())
        return f"{self.metric}{{{inner}}}"


_DEFAULT_TOTAL = (
    Selector("istio_requests_total", {"reporter": "destination", "destination_service": "$edge"}),
    Selector("istio_requests_total", {"reporter": "source", "source_workload": "$edge", "response_code": "5xx"}),
)
_DEFAULT_BAD = (
    Selector("istio_requests_total", {"reporter": "destination", "destination_service": "$edge",
                                      "response_code": "5xx"}),
    Selector("istio_requests_total", {"reporter": "source", "source_workload": "$edge", "response_code": "5xx"}),
)


@dataclass(frozen=True)
class AdvancedSloConfig:
    """Part II (R8) settings for 72 h counter evaluation. Every value has a default; slo.yaml `advanced:` overrides."""

    total: tuple[Selector, ...] = _DEFAULT_TOTAL
    bad: tuple[Selector, ...] = _DEFAULT_BAD
    breakdown_labels: tuple[str, ...] = ("pod", "route")   # series with these labels are breakdowns, not totals
    route_label: str = "route"
    latency_metric: str = "istio_request_duration_milliseconds_bucket"
    latency_threshold_ms: float = 300.0
    latency_objective: float = 0.99                         # 0.99 at 300 ms == "p99 <= 300 ms"
    latency_alert_windows: tuple[str, ...] = ("5m", "30m")  # p99 must breach in every one of these windows
    merchant_metric: str = "payments_requests_total"
    merchant_label: str = "merchant"
    merchant_error_outcome: str = "error"
    merchant_alert_ratio: float = 0.5
    merchant_min_events: int = 20
    merchant_window: str = "2h"
    low_traffic_min_events: int = 100
    low_traffic_window: str = "1h"
    onset_burn_factor: float = 3.0
    onset_sustain_minutes: int = 3
    alert_storm_window_seconds: int = 120
    latency_alert_burn: float = 2.0                         # slow share must be >= this x (1 - objective)

    @staticmethod
    def from_mapping(raw: Mapping[str, Any] | None) -> "AdvancedSloConfig":
        if not raw:
            return AdvancedSloConfig()
        if not isinstance(raw, Mapping):
            raise ConfigError("advanced", "must be a mapping")
        try:
            avail = raw.get("availability") or {}
            lat = raw.get("latency") or {}
            mer = raw.get("per_merchant") or {}
            low = raw.get("low_traffic") or {}
            ons = raw.get("onset") or {}

            def selectors(items: Any, default: tuple[Selector, ...]) -> tuple[Selector, ...]:
                if not items:
                    return default
                return tuple(Selector(str(i["metric"]), {str(k): str(v) for k, v in (i.get("match") or {}).items()})
                             for i in items)

            cfg = AdvancedSloConfig(
                selectors(avail.get("total"), _DEFAULT_TOTAL), selectors(avail.get("bad"), _DEFAULT_BAD),
                tuple(str(x) for x in avail.get("breakdown_labels", ("pod", "route"))),
                str(avail.get("route_label", "route")),
                str(lat.get("metric", "istio_request_duration_milliseconds_bucket")),
                float(lat.get("threshold_ms", 300)), float(lat.get("objective", 0.99)),
                tuple(str(x) for x in lat.get("alert_windows", ("5m", "30m"))),
                str(mer.get("metric", "payments_requests_total")), str(mer.get("label", "merchant")),
                str(mer.get("error_outcome", "error")), float(mer.get("alert_ratio", 0.5)),
                int(mer.get("min_events", 20)), str(mer.get("window", "2h")),
                int(low.get("min_events", 100)), str(low.get("window", "1h")),
                float(ons.get("burn_factor", 3.0)), int(ons.get("sustain_minutes", 3)),
                int((raw.get("alert_storm") or {}).get("window_seconds", 120)),
                float(lat.get("alert_burn_factor", 2.0)),
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ConfigError("advanced", f"missing or invalid value: {exc}") from None
        if not 0 < cfg.latency_objective < 1:
            raise ConfigError("advanced.latency.objective", "must be between 0 and 1 (exclusive)")
        if cfg.latency_threshold_ms <= 0:
            raise ConfigError("advanced.latency.threshold_ms", "must be positive")
        if not 0 < cfg.merchant_alert_ratio <= 1:
            raise ConfigError("advanced.per_merchant.alert_ratio", "must be in (0, 1]")
        for label in (*cfg.latency_alert_windows, cfg.merchant_window, cfg.low_traffic_window):
            parse_duration(label)
        return cfg


@dataclass(frozen=True)
class SloConfig:
    services: Mapping[str, ServiceSlo]
    exclusions: tuple[ExclusionRule, ...]
    ladder: tuple[BurnTier, ...]
    history_assumption: str = "sustained"  # sustained | clean (Section 17 item 5)
    sev1_burn_factor: float = 14.4
    advanced: AdvancedSloConfig = field(default_factory=AdvancedSloConfig)

    @property
    def edge_service(self) -> str | None:
        return next((n for n, s in self.services.items() if s.edge_path), None)

    @staticmethod
    def from_mapping(raw: Mapping[str, Any]) -> "SloConfig":
        try:
            services = {}
            for name, s in raw["services"].items():
                objective = float(s["objective"])
                if not 0 < objective < 1:
                    raise ConfigError("objective", "must be between 0 and 1 (exclusive), e.g. 0.999")
                window_days = int(s["window_days"])
                if window_days <= 0:
                    raise ConfigError("window_days", "must be positive")
                method = s.get("budgeting_method", "occurrences")
                if method not in ("occurrences", "timeslices"):
                    raise ConfigError("budgeting_method", "must be 'occurrences' or 'timeslices' (Part II counters; "
                                                          "the Part I request path always counts occurrences)")
                services[name] = ServiceSlo(name, bool(s.get("edge_path", False)),
                                            s.get("measured_at", "gateway-edge"), objective, window_days, method)

            exclusions = []
            for e in raw.get("exclusions", []):
                match = dict(e["match"])
                for key in match:
                    base = key[:-3] if key.endswith(("_gt", "_lt")) else key
                    if base not in MATCHABLE_FIELDS:
                        raise ConfigError("exclusions", f"unknown match field {key!r}")
                exclusions.append(ExclusionRule(str(e["id"]), bool(e.get("enabled", True)), match))
            if len({e.id for e in exclusions}) != len(exclusions):
                raise ConfigError("exclusions", "ids must be unique")

            ladder = []
            for t in raw["burn_rate_ladder"]:
                tier = BurnTier(int(t["tier"]), str(t["long"]), str(t["short"]), float(t["factor"]),
                                str(t.get("action", "page")))
                if tier.factor <= 0 or tier.short_seconds > tier.long_seconds:
                    raise ConfigError("burn_rate_ladder", f"tier {tier.tier}: factor > 0 and short <= long required")
                ladder.append(tier)
        except ConfigError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ConfigError("slo", f"missing or invalid value: {exc}") from None

        assumption = raw.get("history_assumption", "sustained")
        if assumption not in ("sustained", "clean"):
            raise ConfigError("history_assumption", "must be 'sustained' or 'clean'")
        try:
            sev1 = float((raw.get("severity") or {}).get("sev1_burn_factor", 14.4))
        except (TypeError, ValueError, AttributeError):
            raise ConfigError("severity.sev1_burn_factor", "must be a number") from None
        return SloConfig(services, tuple(exclusions), tuple(ladder), assumption, sev1,
                         AdvancedSloConfig.from_mapping(raw.get("advanced")))
