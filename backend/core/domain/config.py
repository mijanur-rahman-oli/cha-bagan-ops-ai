"""SLO configuration model. Parsed from a plain mapping; file formats live in adapters."""
from __future__ import annotations

from dataclasses import dataclass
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
class SloConfig:
    services: Mapping[str, ServiceSlo]
    exclusions: tuple[ExclusionRule, ...]
    ladder: tuple[BurnTier, ...]
    history_assumption: str = "sustained"  # sustained | clean (Section 17 item 5)
    sev1_burn_factor: float = 14.4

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
                if method != "occurrences":
                    raise ConfigError("budgeting_method", "only 'occurrences' is implemented")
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
        return SloConfig(services, tuple(exclusions), tuple(ladder), assumption, sev1)
