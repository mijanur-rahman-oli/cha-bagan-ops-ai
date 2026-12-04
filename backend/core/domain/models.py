"""Records from Section 10. All datetimes are timezone-aware UTC."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.core.domain.enums import EventType

BST = timezone(timedelta(hours=6), "BST")  # Bangladesh Standard Time


def to_utc(value: str | datetime) -> datetime:
    """Parse an ISO 8601 timestamp that carries an offset and normalise to UTC."""
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp without UTC offset: {value}")
    return parsed.astimezone(timezone.utc)


def to_display(value: datetime) -> str:
    return value.astimezone(BST).isoformat()


@dataclass(frozen=True)
class Service:
    id: str
    owner: str
    edge_path: bool


@dataclass(frozen=True)
class Observation:
    id: str
    timestamp: datetime
    route: str
    service: str
    outcome: str
    attempt_number: int
    is_canary: bool
    mesh_rejected: bool
    latency_ms: int

    @property
    def is_error(self) -> bool:
        return self.outcome == "error"


@dataclass(frozen=True)
class MetricSeries:
    id: str
    name: str
    labels: dict[str, str]
    window_start: datetime
    window_end: datetime
    value: float


@dataclass(frozen=True)
class LogLine:
    id: str
    timestamp: datetime
    service: str
    level: str
    message: str  # untrusted data: parsed, never obeyed
    trace_id: str | None
    response_flags: str = ""
    upstream_cluster: str | None = None
    request_id: str | None = None
    reporter: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)  # Part II OTLP attributes (untrusted values)


@dataclass(frozen=True)
class TraceSpan:
    id: str
    trace_id: str
    span_id: str
    parent_span_id: str | None
    service: str
    span_kind: str
    status_code: str
    attributes: dict[str, Any]


@dataclass(frozen=True)
class ConfigRevision:
    id: str
    repository: str
    path: str
    object_kind: str
    object_name: str
    field: str
    previous_value: str
    current_value: str
    commit_sha: str
    author: str
    committed_at: datetime
    message: str  # untrusted data
    is_emergency: bool = False
    merged_at: datetime | None = None
    synced_at: datetime | None = None
    source: str = "git"  # git | remediation

    @property
    def effective_at(self) -> datetime:
        return self.synced_at or self.committed_at


@dataclass(frozen=True)
class AdvancedWindow:
    """Part II: a long window of fixed-step points (72 h of 1-minute points in the shipped fixtures)."""

    start: datetime
    end: datetime
    step_seconds: int
    points: int

    def at(self, index: int) -> datetime:
        return self.start + timedelta(seconds=self.step_seconds * index)


@dataclass(frozen=True)
class CounterSeries:
    """Part II: one Prometheus series as points. Cumulative unless kind == "gauge"; None marks a scrape gap."""

    id: str
    name: str
    labels: dict[str, str]
    kind: str                               # counter | gauge
    values: tuple[float | None, ...]


@dataclass(frozen=True)
class ChangeRecord:
    """Part II: a change from any of the four sources (git | gitops | k8s_audit | feature_flag)."""

    id: str
    source: str
    at: datetime
    object_kind: str
    object_name: str
    field: str | None
    previous_value: str | None
    current_value: str | None
    actor: str
    mutating: bool
    message: str = ""                       # untrusted data
    merged_by: str | None = None
    signed: bool | None = None
    revision: str | None = None             # commit sha or synced revision
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def target(self) -> str:
        return f"{self.object_kind}/{self.object_name}"


@dataclass(frozen=True)
class ScenarioInfo:
    ref: str
    scenario_id: str
    title: str
    reading: str
    window_start: datetime
    window_end: datetime
    services: tuple[Service, ...]
    context: dict[str, Any]
    window: AdvancedWindow | None = None    # set for Part II scenarios only


@dataclass(frozen=True)
class HistoryEvent:
    id: str
    entity_id: str
    event_type: EventType
    actor: str
    timestamp: datetime
    note: str
    data: dict[str, Any] = field(default_factory=dict)
