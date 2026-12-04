"""In-process AuditStore. Not durable: data is lost on restart (Postgres adapter replaces it).

Implements the same R17 outbox + worker heartbeat surface as PostgresAuditStore so the worker and the platform
alerts run in unit tests; it is shared only between threads of one process.
"""
from __future__ import annotations

import copy
import itertools
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Mapping, Sequence

from backend.core.domain.models import HistoryEvent
from backend.core.domain.state_machine import Incident
from backend.core.engines.platform_alerts import Heartbeat, QueueStats


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MemoryAuditStore:
    def __init__(self, now: Callable[[], datetime] = _utc_now) -> None:
        self._lock = threading.RLock()
        self._incidents: dict[str, Incident] = {}
        self._events: list[HistoryEvent] = []
        self._sequence = 0
        self._now = now
        self._jobs: dict[int, dict[str, Any]] = {}
        self._job_ids = itertools.count(1)
        self._beats: dict[str, dict[str, Any]] = {}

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
            self._jobs.clear()
            self._job_ids = itertools.count(1)

    # R17 outbox (same contract as PostgresAuditStore) -----------------------------------------------------
    def enqueue_job(self, kind: str, payload: Mapping[str, Any], dedupe_key: str | None = None) -> int | None:
        with self._lock:
            if dedupe_key is not None and any(j["dedupe_key"] == dedupe_key for j in self._jobs.values()):
                return None
            now = self._now()
            job_id = next(self._job_ids)
            self._jobs[job_id] = {
                "id": job_id, "kind": kind, "payload": copy.deepcopy(dict(payload)), "dedupe_key": dedupe_key,
                "status": "pending", "attempts": 0, "available_at": now, "locked_by": None, "locked_at": None,
                "last_error": None, "created_by": "memory", "created_at": now, "updated_at": now, "result": None,
            }
            return job_id

    def claim_jobs(self, worker_id: str, limit: int = 10, stale_after_seconds: int = 300) -> list[dict[str, Any]]:
        with self._lock:
            now = self._now()
            stale = now - timedelta(seconds=stale_after_seconds)
            ready = [j for j in sorted(self._jobs.values(), key=lambda j: j["id"])
                     if (j["status"] == "pending" and j["available_at"] <= now)
                     or (j["status"] == "running" and j["locked_at"] is not None and j["locked_at"] < stale)]
            claimed = []
            for j in ready[:limit]:
                j.update(status="running", attempts=j["attempts"] + 1, locked_by=worker_id, locked_at=now,
                         updated_at=now)
                claimed.append({"id": j["id"], "kind": j["kind"], "payload": copy.deepcopy(j["payload"]),
                                "attempts": j["attempts"]})
            return claimed

    def complete_job(self, job_id: int, worker_id: str, result: Mapping[str, Any] | None = None) -> bool:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None or j["locked_by"] != worker_id or j["status"] != "running":
                return False
            j.update(status="done", last_error=None, updated_at=self._now(),
                     result=copy.deepcopy(dict(result)) if result is not None else None)
            return True

    def fail_job(self, job_id: int, worker_id: str, error: str, retry_in_seconds: int = 30,
                 max_attempts: int = 5) -> bool:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None or j["locked_by"] != worker_id or j["status"] != "running":
                return False
            now = self._now()
            j.update(status="failed" if j["attempts"] >= max_attempts else "pending",
                     available_at=now + timedelta(seconds=retry_in_seconds), last_error=error[:2000],
                     locked_by=None, locked_at=None, updated_at=now)
            return True

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return copy.deepcopy(j) if j is not None else None

    def job_by_dedupe(self, dedupe_key: str) -> dict[str, Any] | None:
        with self._lock:
            j = next((j for j in self._jobs.values() if j["dedupe_key"] == dedupe_key), None)
            return copy.deepcopy(j) if j is not None else None

    def release_jobs(self, worker_id: str) -> int:
        with self._lock:
            now = self._now()
            mine = [j for j in self._jobs.values() if j["locked_by"] == worker_id and j["status"] == "running"]
            for j in mine:
                j.update(status="pending", locked_by=None, locked_at=None, available_at=now, updated_at=now)
            return len(mine)

    def queue_stats(self) -> QueueStats:
        with self._lock:
            now = self._now()
            jobs = list(self._jobs.values())
            pending = sorted((j for j in jobs if j["status"] == "pending"), key=lambda j: (j["created_at"], j["id"]))
            count = {s: sum(1 for j in jobs if j["status"] == s) for s in ("pending", "running", "failed", "done")}
            oldest = pending[0] if pending else None
            return QueueStats(count["pending"], count["running"], count["failed"], count["done"],
                              oldest["id"] if oldest else None,
                              (now - oldest["created_at"]).total_seconds() if oldest else None)

    # R17 worker heartbeat -----------------------------------------------------------------------------------
    def beat(self, worker_id: str, jobs_done: int = 0, pid: int | None = None) -> None:
        with self._lock:
            now = self._now()
            started = self._beats.get(worker_id, {}).get("started_at", now)
            self._beats[worker_id] = {"beat_at": now, "started_at": started, "jobs_done": jobs_done, "pid": pid}

    def heartbeats(self) -> list[Heartbeat]:
        with self._lock:
            now = self._now()
            return sorted((Heartbeat(w, b["beat_at"], (now - b["beat_at"]).total_seconds(), b["jobs_done"], b["pid"])
                           for w, b in self._beats.items()), key=lambda h: h.age_seconds)
