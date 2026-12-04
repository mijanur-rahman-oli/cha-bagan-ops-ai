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
class ScenarioInfo:
    ref: str
    scenario_id: str
    title: str
    reading: str
    window_start: datetime
    window_end: datetime
    services: tuple[Service, ...]
    context: dict[str, Any]


@dataclass(frozen=True)
class HistoryEvent:
    id: str
    entity_id: str
    event_type: EventType
    actor: str
    timestamp: datetime
    note: str
    data: dict[str, Any] = field(default_factory=dict)
