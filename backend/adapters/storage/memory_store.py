"""In-process AuditStore. Not durable: data is lost on restart (Postgres adapter replaces it)."""
from __future__ import annotations

import copy
import threading
from contextlib import contextmanager
from typing import Iterator, Sequence

from backend.core.domain.models import HistoryEvent
from backend.core.domain.state_machine import Incident


class MemoryAuditStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._incidents: dict[str, Incident] = {}
        self._events: list[HistoryEvent] = []
        self._sequence = 0

    def next_incident_id(self) -> str:
        with self._lock:
            self._sequence += 1
            return f"INC-{self._sequence:03d}"

    def save_incident(self, incident: Incident) -> None:
        with self._lock:
            self._incidents[incident.id] = copy.deepcopy(incident)

    def get_incident(self, incident_id: str) -> Incident | None:
        with self._lock:
            return copy.deepcopy(self._incidents.get(incident_id))

    def list_incidents(self) -> Sequence[Incident]:
        with self._lock:
            return [copy.deepcopy(i) for i in self._incidents.values()]

    def append_event(self, event: HistoryEvent) -> None:
        with self._lock:
            self._events.append(event)  # append-only

    def history(self, entity_id: str) -> Sequence[HistoryEvent]:
        with self._lock:
            return [e for e in self._events if e.entity_id == entity_id]

    def ping(self) -> bool:
        return True

    @contextmanager
    def exclusive(self, name: str) -> Iterator[None]:
        """Same contract as PostgresAuditStore.exclusive; one process only, so one re-entrant lock is enough."""
        with self._lock:
            yield

    def reset(self) -> None:
        with self._lock:
            self._incidents.clear()
            self._events.clear()
            self._sequence = 0
