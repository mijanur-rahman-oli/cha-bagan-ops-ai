from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Protocol, Sequence

from backend.core.domain.models import (
    ChangeRecord, ConfigRevision, CounterSeries, HistoryEvent, LogLine, MetricSeries, Observation, ScenarioInfo,
    TraceSpan,
)
from backend.core.domain.state_machine import Incident


class MetricsQuery(Protocol):
    def scenario(self, ref: str) -> ScenarioInfo: ...
    def observations(self, ref: str) -> Sequence[Observation]: ...
    def series(self, ref: str) -> Sequence[MetricSeries]: ...
    def counters(self, ref: str) -> Sequence[CounterSeries]: ...   # Part II point series; () for Part I


class LogQuery(Protocol):
    def logs(self, ref: str) -> Sequence[LogLine]: ...


class TraceQuery(Protocol):
    def spans(self, ref: str) -> Sequence[TraceSpan]: ...


class ChangeEvent(Protocol):
    def revisions(self, ref: str) -> Sequence[ConfigRevision]: ...
    def change_events(self, ref: str) -> Sequence[ChangeRecord]: ...  # Part II, all four sources; () for Part I


class Remediation(Protocol):
    def execute(self, action: Mapping[str, Any], idempotency_key: str, dry_run: bool) -> Mapping[str, Any]: ...
    def undo(self, idempotency_key: str) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class ReasoningBrief:
    """Everything a reasoning adapter may see. Telemetry text inside is untrusted data."""

    incident_id: str
    facts: Mapping[str, Any]
    evidence: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class ReasoningOutput:
    adapter: str
    raw: str  # unvalidated; core/engines/output_guard.py decides whether to accept
    degraded: bool = False
    error: str | None = None


class Reasoning(Protocol):
    def explain(self, brief: ReasoningBrief) -> ReasoningOutput: ...


class Notification(Protocol):
    def notify(self, incident_id: str, severity: str, message: str) -> None: ...


class AuditStore(Protocol):
    def next_incident_id(self) -> str: ...
    def save_incident(self, incident: Incident) -> None: ...
    def get_incident(self, incident_id: str) -> Incident | None: ...
    def list_incidents(self) -> Sequence[Incident]: ...
    def append_event(self, event: HistoryEvent) -> None: ...
    def history(self, entity_id: str) -> Sequence[HistoryEvent]: ...
    def ping(self) -> bool: ...


class Clock(Protocol):
    def now(self) -> datetime: ...
