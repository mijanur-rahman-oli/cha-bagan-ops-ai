"""R17 worker process: `python -m backend.worker.main`.

Drains `outbox_jobs` from the shared AuditStore (PostgreSQL claims with FOR UPDATE SKIP LOCKED, so two workers
never take the same job) and runs:
- `analyze_scenario`  {scenario_ref, actor}   queued incident detection + analysis;
- `dispatch_action`   {incident_id, body}     approved remediation dispatch through the core safety chain.

Duplicate side effects are impossible by construction: every dispatch runs under the same cross-instance lock as
POST /incidents/{id}/actions and the core replays an idempotency key that already has an outcome. A job that was
claimed when the worker stopped is handed back on restart (`release_jobs`) or, for another worker id, reclaimed
after the stale-claim timeout; re-running it returns the recorded outcome (`replayed: true`).

A heartbeat row is written every `platform.worker_heartbeat_seconds` (default 5 s) from its own thread, so a long
job never looks like a stalled worker. Environment: WORKER_ID, WORKER_POLL_SECONDS, WORKER_BATCH, plus the usual
DATABASE_URL / STORAGE_ADAPTER (use postgres: the memory store is not shared between processes).
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
from typing import Any, Mapping

from backend.adapters.storage import StoreBusy
from backend.api.wiring import Container, build
from backend.core.domain.serialize import to_jsonable

log = logging.getLogger("ops.worker")

ANALYZE, DISPATCH = "analyze_scenario", "dispatch_action"
KINDS = (ANALYZE, DISPATCH)


class UnknownJob(Exception):
    """A job kind this worker cannot run; it is failed at once instead of retried."""


class Worker:
    def __init__(self, container: Container, worker_id: str, *, poll_seconds: float = 1.0,
                 heartbeat_seconds: float | None = None, batch: int = 5) -> None:
        self.c = container
        self.worker_id = worker_id
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds or container.platform().worker_heartbeat_seconds
        self.batch = batch
        self.jobs_done = 0
        self._seeded: set[str] = set()
        self._stop = threading.Event()

    # lifecycle ----------------------------------------------------------------------------------------------
    def start(self) -> int:
        """Resume: hand back jobs this worker id claimed before it stopped, then announce liveness."""
        released = self.c.store.release_jobs(self.worker_id)
        if released:
            log.info("%s resumed %d interrupted job(s)", self.worker_id, released)
        self.beat()
        return released

    def beat(self) -> None:
        self.c.store.beat(self.worker_id, self.jobs_done, os.getpid())

    def stop(self) -> None:
        self._stop.set()

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self.heartbeat_seconds):
            try:
                self.beat()
            except Exception as exc:  # the store may be briefly unreachable; keep trying
                log.warning("%s heartbeat failed: %s", self.worker_id, exc)

    def run_forever(self) -> None:
        self.start()
        beater = threading.Thread(target=self._heartbeat_loop, name=f"{self.worker_id}-heartbeat", daemon=True)
        beater.start()
        log.info("%s polling every %.1fs (heartbeat %.1fs, storage %s)", self.worker_id, self.poll_seconds,
                 self.heartbeat_seconds, self.c.storage_name)
        while not self._stop.is_set():
            try:
                handled = self.run_once()
            except Exception as exc:
                log.warning("%s poll failed: %s", self.worker_id, exc)
                handled = 0
            if not handled:
                self._stop.wait(self.poll_seconds)
        log.info("%s stopped after %d job(s)", self.worker_id, self.jobs_done)

    # jobs ---------------------------------------------------------------------------------------------------
    def run_once(self) -> int:
        """Claim and run one batch. Returns how many jobs were handled."""
        stale = int(self.c.platform().worker_stale_seconds * 4)
        jobs = self.c.store.claim_jobs(self.worker_id, limit=self.batch, stale_after_seconds=stale)
        for job in jobs:
            self._run_job(job)
        return len(jobs)

    def _run_job(self, job: Mapping[str, Any]) -> None:
        job_id = int(job["id"])
        try:
            result = self.handle(str(job["kind"]), dict(job.get("payload") or {}))
        except UnknownJob as exc:
            self.c.store.fail_job(job_id, self.worker_id, str(exc), retry_in_seconds=0, max_attempts=1)
            log.warning("job %s failed permanently: %s", job_id, exc)
            return
        except Exception as exc:  # StoreBusy, lost connection, ...: retried with back-off
            self.c.store.fail_job(job_id, self.worker_id, f"{type(exc).__name__}: {exc}",
                                  retry_in_seconds=5 if isinstance(exc, StoreBusy) else 30)
            log.warning("job %s attempt %s failed: %s", job_id, job.get("attempts"), exc)
            return
        if self.c.store.complete_job(job_id, self.worker_id, result):
            self.jobs_done += 1
        else:
            log.warning("job %s was reclaimed by another worker; its result is kept by idempotency", job_id)

    def handle(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if kind == ANALYZE:
            return self._analyze(payload)
        if kind == DISPATCH:
            return self._dispatch(payload)
        raise UnknownJob(f"unknown job kind {kind!r} (expected one of {list(KINDS)})")

    def _seed(self, scenario_ref: str) -> None:
        """This process's simulated cluster starts from the live state Git says it holds (as the API does)."""
        if scenario_ref not in self._seeded:
            self.c.cluster.seed(self.c.telemetry.revisions(scenario_ref))
            self._seeded.add(scenario_ref)

    def _analyze(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        ref = str(payload.get("scenario_ref") or "")
        if not ref:
            raise UnknownJob("analyze_scenario needs scenario_ref")
        with self.c.store.exclusive(f"scenario:{ref}"):
            incident, replayed = self.c.service.run_scenario(ref, str(payload.get("actor") or "worker"))
        if incident is None:
            return {"scenario": ref, "incident_id": None, "replayed": False, "message": "no anomaly detected"}
        self._seed(incident.scenario_ref)
        return {"scenario": ref, "incident_id": incident.id, "replayed": replayed, "status": incident.status.value,
                "severity": incident.severity.value, "worker": self.worker_id}

    def _dispatch(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        incident_id = str(payload.get("incident_id") or "")
        body = payload.get("body")
        if not incident_id or not isinstance(body, Mapping):
            raise UnknownJob("dispatch_action needs incident_id and body")
        incident = self.c.store.get_incident(incident_id)
        if incident is not None:
            self._seed(incident.scenario_ref)
        key = body.get("idempotency_key")
        if isinstance(key, str):
            with self.c.store.exclusive(f"action:{incident_id}:{key}"):   # same guard as the API route
                result = self.c.remediation.execute(incident_id, dict(body))
        else:
            result = self.c.remediation.execute(incident_id, dict(body))   # the core reports the 422
        # A refusal or 4xx is a final, recorded outcome of the job, not a reason to retry it.
        return {"http_status": result.status, "body": to_jsonable(result.body), "worker": self.worker_id}


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    worker_id = os.getenv("WORKER_ID") or f"worker-{socket.gethostname()}-{os.getpid()}"
    container = build()
    if container.storage_name == "memory":
        log.warning("STORAGE_ADAPTER=memory: this worker cannot see jobs queued by the API processes; "
                    "set DATABASE_URL to PostgreSQL")
    worker = Worker(container, worker_id, poll_seconds=float(os.getenv("WORKER_POLL_SECONDS", "1")),
                    batch=int(os.getenv("WORKER_BATCH", "5")))

    def _stop(signum: int, _frame: Any) -> None:
        log.info("%s received signal %s; finishing current batch", worker_id, signum)
        worker.stop()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    worker.run_forever()


if __name__ == "__main__":
    main()
