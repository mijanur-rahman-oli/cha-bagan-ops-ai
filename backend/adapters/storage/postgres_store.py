"""PostgreSQL AuditStore (R17 shared store). Works with local PostgreSQL, Supabase or Neon via DATABASE_URL.

Two API instances (:8001, :8002) and the worker process share one database:
- incident ids come from a database SEQUENCE, so instances never hand out the same id;
- history_events is append-only and ordered by a BIGSERIAL, so every instance sees one order;
- idempotency_keys has UNIQUE(scope, idempotency_key): the first recorded outcome of a key wins;
- `exclusive(name)` takes a session advisory lock so check-then-act code in the core (idempotency replay,
  scenario de-duplication) runs one instance at a time per key;
- outbox_jobs is claimed with FOR UPDATE SKIP LOCKED, so two workers never take the same job;
- worker_heartbeat holds one row per worker id, refreshed every few seconds (14B alert b).

Incidents and events are stored as pickled domain objects (`payload`) next to readable columns/JSONB. The pickle
is only ever written by this application; anyone with write access to the database can run code in the app, so
keep DATABASE_URL credentials private.

Supabase: use the direct connection or the *session* pooler (port 5432). The transaction pooler (port 6543) does
not keep session advisory locks.
"""
from __future__ import annotations

import json
import logging
import pickle
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Iterator, Mapping, Sequence, TypeVar

import psycopg
from psycopg.types.json import Jsonb

from backend.adapters.storage import StoreBusy
from backend.core.domain.enums import EventType
from backend.core.domain.models import HistoryEvent
from backend.core.domain.serialize import to_jsonable
from backend.core.domain.state_machine import Incident
from backend.core.engines.agent_loop import CONTROL_ENTITY
from backend.core.engines.platform_alerts import Heartbeat, QueueStats

log = logging.getLogger(__name__)
T = TypeVar("T")

_SCHEMA_LOCK = 0x43484142  # constant advisory lock id: one instance creates the schema at a time
_OUTCOME_EVENTS = frozenset({EventType.ACTION_EXECUTED, EventType.ACTION_FAILED})
_DEMO_TABLES = ("incidents", "history_events", "idempotency_keys", "autonomy_state", "operator_corrections",
                "outbox_jobs")

SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS incident_seq START 1;

CREATE TABLE IF NOT EXISTS incidents (
    id                      TEXT PRIMARY KEY,
    scenario_ref            TEXT NOT NULL,
    service                 TEXT NOT NULL,
    status                  TEXT NOT NULL,
    severity                TEXT NOT NULL,
    error_budget_consumed   DOUBLE PRECISION NOT NULL DEFAULT 0,
    error_budget_remaining  DOUBLE PRECISION NOT NULL DEFAULT 1,
    created_at              TIMESTAMPTZ NOT NULL,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by_instance     TEXT,
    payload                 BYTEA NOT NULL
);

CREATE TABLE IF NOT EXISTS history_events (
    seq          BIGSERIAL PRIMARY KEY,
    id           TEXT NOT NULL UNIQUE,
    entity_id    TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    actor        TEXT NOT NULL,
    ts           TIMESTAMPTZ NOT NULL,
    note         TEXT NOT NULL,
    data         JSONB NOT NULL,
    instance_id  TEXT,
    payload      BYTEA NOT NULL
);
CREATE INDEX IF NOT EXISTS history_events_entity_seq ON history_events (entity_id, seq);
CREATE INDEX IF NOT EXISTS history_events_type ON history_events (event_type);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    scope            TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,
    event_id         TEXT NOT NULL,
    event_type       TEXT NOT NULL,
    fingerprint      JSONB,
    instance_id      TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT idempotency_keys_scope_key UNIQUE (scope, idempotency_key)
);

CREATE TABLE IF NOT EXISTS autonomy_state (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    actor       TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS operator_corrections (
    id           TEXT PRIMARY KEY,
    incident_id  TEXT NOT NULL,
    operator     TEXT NOT NULL,
    kind         TEXT,
    data         JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS operator_corrections_incident ON operator_corrections (incident_id, created_at);

CREATE TABLE IF NOT EXISTS outbox_jobs (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT NOT NULL,
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    dedupe_key    TEXT UNIQUE,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    available_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_by     TEXT,
    locked_at     TIMESTAMPTZ,
    last_error    TEXT,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outbox_jobs_ready ON outbox_jobs (available_at) WHERE status = 'pending';
ALTER TABLE outbox_jobs ADD COLUMN IF NOT EXISTS result JSONB;

CREATE TABLE IF NOT EXISTS worker_heartbeat (
    worker_id   TEXT PRIMARY KEY,
    beat_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    jobs_done   INTEGER NOT NULL DEFAULT 0,
    pid         INTEGER
);
"""


def _value(x: Any) -> str:
    return str(getattr(x, "value", x))


def _json(value: Any) -> Jsonb:
    """Readable JSONB copy of domain data; the pickled payload stays the source of truth."""
    return Jsonb(json.loads(json.dumps(to_jsonable(value), default=str)))


class PostgresAuditStore:
    """AuditStore port over psycopg 3. One shared connection per process, serialised by a lock; locks that must
    be held across several store calls (`exclusive`) use their own short-lived connection."""

    def __init__(self, dsn: str, instance_id: str = "api-1", connect_timeout: int = 5,
                 lock_timeout_seconds: float = 30.0) -> None:
        if not dsn:
            raise ValueError("DATABASE_URL is required for STORAGE_ADAPTER=postgres")
        self._dsn = dsn
        self._instance = instance_id
        self._connect_timeout = connect_timeout
        self._lock_timeout_ms = int(lock_timeout_seconds * 1000)
        self._lock = threading.RLock()
        self._conn: psycopg.Connection | None = None
        self._schema_ready = False

    # connection ---------------------------------------------------------------------------------------------
    def _connect(self) -> psycopg.Connection:
        # prepare_threshold=None keeps it working behind PgBouncer-style poolers (Supabase, Neon).
        return psycopg.connect(self._dsn, connect_timeout=self._connect_timeout, autocommit=False,
                               prepare_threshold=None, application_name=f"chabagan-{self._instance}")

    def _ensure_schema(self, conn: psycopg.Connection) -> None:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
            conn.execute(SCHEMA)
        self._schema_ready = True

    def _run(self, work: Callable[[psycopg.Connection], T]) -> T:
        """Run `work` in one transaction; reconnect once if the shared connection was dropped."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = self._connect()
                        self._schema_ready = False
                    if not self._schema_ready:
                        self._ensure_schema(self._conn)
                    with self._conn.transaction():
                        return work(self._conn)
                except psycopg.OperationalError:
                    self._close()
                    if attempt == 2:
                        raise
                    log.warning("postgres connection lost; reconnecting")
        raise RuntimeError("unreachable")

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except psycopg.Error:
                pass
        self._conn = None

    def close(self) -> None:
        with self._lock:
            self._close()

    # AuditStore port ----------------------------------------------------------------------------------------
    def next_incident_id(self) -> str:
        n = self._run(lambda conn: conn.execute("SELECT nextval('incident_seq')").fetchone()[0])
        return f"INC-{int(n):03d}"

    def save_incident(self, incident: Incident) -> None:
        payload = pickle.dumps(incident, protocol=pickle.HIGHEST_PROTOCOL)
        row = (incident.id, incident.scenario_ref, incident.service, _value(incident.status),
               _value(incident.severity), float(incident.error_budget_consumed),
               float(incident.error_budget_remaining), incident.created_at, self._instance, payload)
        self._run(lambda conn: conn.execute(
            """INSERT INTO incidents (id, scenario_ref, service, status, severity, error_budget_consumed,
                                      error_budget_remaining, created_at, updated_by_instance, payload)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO UPDATE SET
                   scenario_ref = EXCLUDED.scenario_ref, service = EXCLUDED.service, status = EXCLUDED.status,
                   severity = EXCLUDED.severity, error_budget_consumed = EXCLUDED.error_budget_consumed,
                   error_budget_remaining = EXCLUDED.error_budget_remaining, updated_at = now(),
                   updated_by_instance = EXCLUDED.updated_by_instance, payload = EXCLUDED.payload""", row))

    def get_incident(self, incident_id: str) -> Incident | None:
        row = self._run(lambda conn: conn.execute(
            "SELECT payload FROM incidents WHERE id = %s", (incident_id,)).fetchone())
        return pickle.loads(row[0]) if row else None

    def list_incidents(self) -> Sequence[Incident]:
        rows = self._run(lambda conn: conn.execute(
            "SELECT payload FROM incidents ORDER BY created_at, id").fetchall())
        return [pickle.loads(r[0]) for r in rows]

    def append_event(self, event: HistoryEvent) -> None:
        payload = pickle.dumps(event, protocol=pickle.HIGHEST_PROTOCOL)

        def work(conn: psycopg.Connection) -> None:
            conn.execute(
                """INSERT INTO history_events (id, entity_id, event_type, actor, ts, note, data, instance_id, payload)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (event.id, event.entity_id, _value(event.event_type), event.actor, event.timestamp, event.note,
                 _json(event.data), self._instance, payload))
            self._project(conn, event)

        self._run(work)

    def history(self, entity_id: str) -> Sequence[HistoryEvent]:
        rows = self._run(lambda conn: conn.execute(
            "SELECT payload FROM history_events WHERE entity_id = %s ORDER BY seq", (entity_id,)).fetchall())
        return [pickle.loads(r[0]) for r in rows]

    def ping(self) -> bool:
        try:
            return self._run(lambda conn: conn.execute("SELECT 1").fetchone()[0]) == 1
        except psycopg.Error as exc:
            log.warning("postgres ping failed: %s", exc)
            return False

    # projections (same transaction as the event) ------------------------------------------------------------
    def _project(self, conn: psycopg.Connection, event: HistoryEvent) -> None:
        data: Mapping[str, Any] = event.data or {}
        kind = event.event_type
        if kind in _OUTCOME_EVENTS and data.get("idempotency_key"):
            # First recorded outcome per (scope, key) wins; a racing duplicate leaves the original row untouched.
            conn.execute(
                """INSERT INTO idempotency_keys (scope, idempotency_key, event_id, event_type, fingerprint, instance_id)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT ON CONSTRAINT idempotency_keys_scope_key DO NOTHING""",
                (event.entity_id, str(data["idempotency_key"]), event.id, _value(kind),
                 _json(data.get("fingerprint")), self._instance))
        elif kind is EventType.KILL_SWITCH_CHANGED:
            self._upsert_autonomy(conn, "kill_switch", {"engaged": bool(data.get("engaged"))}, event)
        elif kind is EventType.AUTONOMY_CHANGED:
            scope = f"action:{data['action']}" if data.get("action") else "global"
            key = scope if event.entity_id == CONTROL_ENTITY else f"incident:{event.entity_id}"
            self._upsert_autonomy(conn, key, dict(data), event)
        elif kind is EventType.OPERATOR_CORRECTION:
            conn.execute(
                """INSERT INTO operator_corrections (id, incident_id, operator, kind, data, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (event.id, event.entity_id, event.actor, data.get("correction_kind"), _json(data), event.timestamp))

    @staticmethod
    def _upsert_autonomy(conn: psycopg.Connection, key: str, value: Mapping[str, Any], event: HistoryEvent) -> None:
        conn.execute(
            """INSERT INTO autonomy_state (key, value, actor, event_id, updated_at) VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, actor = EXCLUDED.actor,
                   event_id = EXCLUDED.event_id, updated_at = EXCLUDED.updated_at""",
            (key, _json(value), event.actor, event.id, event.timestamp))

    # cross-instance locking ---------------------------------------------------------------------------------
    @contextmanager
    def exclusive(self, name: str) -> Iterator[None]:
        """Hold a session advisory lock on `name` for the block, across every instance sharing the database.
        Raises StoreBusy if another holder keeps it longer than the lock timeout."""
        conn = psycopg.connect(self._dsn, connect_timeout=self._connect_timeout, autocommit=True,
                               prepare_threshold=None, application_name=f"chabagan-{self._instance}-lock")
        try:
            conn.execute(f"SET statement_timeout = {self._lock_timeout_ms}")
            try:
                conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (name,))
            except psycopg.errors.QueryCanceled as exc:
                raise StoreBusy(f"lock {name!r} is held by another instance; retry") from exc
            try:
                yield
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (name,))
        finally:
            conn.close()

    # demo reset ---------------------------------------------------------------------------------------------
    def reset(self) -> None:
        """Empty every demo table and restart incident numbering (judge resets). Schema is kept."""
        def work(conn: psycopg.Connection) -> None:
            conn.execute(f"TRUNCATE {', '.join(_DEMO_TABLES)} RESTART IDENTITY")
            conn.execute("ALTER SEQUENCE incident_seq RESTART WITH 1")

        self._run(work)

    # R17 outbox (consumed by backend/worker) ----------------------------------------------------------------
    def enqueue_job(self, kind: str, payload: Mapping[str, Any], dedupe_key: str | None = None) -> int | None:
        """Queue a job; returns its id, or None if a job with the same dedupe_key already exists."""
        row = self._run(lambda conn: conn.execute(
            """INSERT INTO outbox_jobs (kind, payload, dedupe_key, created_by) VALUES (%s, %s, %s, %s)
               ON CONFLICT (dedupe_key) DO NOTHING RETURNING id""",
            (kind, _json(dict(payload)), dedupe_key, self._instance)).fetchone())
        return int(row[0]) if row else None

    def claim_jobs(self, worker_id: str, limit: int = 10, stale_after_seconds: int = 300) -> list[dict[str, Any]]:
        """Atomically claim ready jobs (and jobs whose worker died) for `worker_id`. Never double-claims."""
        rows = self._run(lambda conn: conn.execute(
            """UPDATE outbox_jobs SET status = 'running', attempts = attempts + 1, locked_by = %s,
                      locked_at = now(), updated_at = now()
               WHERE id IN (
                   SELECT id FROM outbox_jobs
                   WHERE (status = 'pending' AND available_at <= now())
                      OR (status = 'running' AND locked_at < now() - make_interval(secs => %s))
                   ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED)
               RETURNING id, kind, payload, attempts""",
            (worker_id, stale_after_seconds, limit)).fetchall())
        return [{"id": r[0], "kind": r[1], "payload": r[2], "attempts": r[3]} for r in rows]

    def complete_job(self, job_id: int, worker_id: str, result: Mapping[str, Any] | None = None) -> bool:
        n = self._run(lambda conn: conn.execute(
            """UPDATE outbox_jobs SET status = 'done', updated_at = now(), last_error = NULL, result = %s
               WHERE id = %s AND locked_by = %s AND status = 'running'""",
            (_json(dict(result)) if result is not None else None, job_id, worker_id)).rowcount)
        return n == 1

    def fail_job(self, job_id: int, worker_id: str, error: str, retry_in_seconds: int = 30,
                 max_attempts: int = 5) -> bool:
        n = self._run(lambda conn: conn.execute(
            """UPDATE outbox_jobs
               SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'pending' END,
                   available_at = now() + make_interval(secs => %s), last_error = %s,
                   locked_by = NULL, locked_at = NULL, updated_at = now()
               WHERE id = %s AND locked_by = %s AND status = 'running'""",
            (max_attempts, retry_in_seconds, error[:2000], job_id, worker_id)).rowcount)
        return n == 1

    _JOB_COLUMNS = ("id, kind, payload, dedupe_key, status, attempts, available_at, locked_by, locked_at, last_error, "
                    "created_by, created_at, updated_at, result")

    def _job_row(self, row: Sequence[Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        keys = [k.strip() for k in self._JOB_COLUMNS.split(",")]
        return dict(zip(keys, row))

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        return self._job_row(self._run(lambda conn: conn.execute(
            f"SELECT {self._JOB_COLUMNS} FROM outbox_jobs WHERE id = %s", (job_id,)).fetchone()))

    def job_by_dedupe(self, dedupe_key: str) -> dict[str, Any] | None:
        return self._job_row(self._run(lambda conn: conn.execute(
            f"SELECT {self._JOB_COLUMNS} FROM outbox_jobs WHERE dedupe_key = %s", (dedupe_key,)).fetchone()))

    def release_jobs(self, worker_id: str) -> int:
        """On worker restart: hand back the jobs this worker id had claimed but not finished, so they resume now
        instead of waiting for the stale-claim timeout. Their side effects are guarded by idempotency keys."""
        return self._run(lambda conn: conn.execute(
            """UPDATE outbox_jobs SET status = 'pending', locked_by = NULL, locked_at = NULL, updated_at = now(),
                      available_at = now()
               WHERE locked_by = %s AND status = 'running'""", (worker_id,)).rowcount)

    def queue_stats(self) -> QueueStats:
        def work(conn: psycopg.Connection) -> QueueStats:
            counts = dict(conn.execute("SELECT status, count(*) FROM outbox_jobs GROUP BY status").fetchall())
            oldest = conn.execute(
                """SELECT id, EXTRACT(EPOCH FROM now() - created_at) FROM outbox_jobs
                   WHERE status = 'pending' ORDER BY created_at, id LIMIT 1""").fetchone()
            return QueueStats(int(counts.get("pending", 0)), int(counts.get("running", 0)),
                              int(counts.get("failed", 0)), int(counts.get("done", 0)),
                              int(oldest[0]) if oldest else None, float(oldest[1]) if oldest else None)

        return self._run(work)

    # R17 worker heartbeat ---------------------------------------------------------------------------------
    def beat(self, worker_id: str, jobs_done: int = 0, pid: int | None = None) -> None:
        self._run(lambda conn: conn.execute(
            """INSERT INTO worker_heartbeat (worker_id, beat_at, started_at, jobs_done, pid)
               VALUES (%s, now(), now(), %s, %s)
               ON CONFLICT (worker_id) DO UPDATE SET beat_at = now(), jobs_done = EXCLUDED.jobs_done,
                   pid = EXCLUDED.pid""", (worker_id, jobs_done, pid)))

    def heartbeats(self) -> list[Heartbeat]:
        rows = self._run(lambda conn: conn.execute(
            """SELECT worker_id, beat_at, EXTRACT(EPOCH FROM now() - beat_at), jobs_done, pid
               FROM worker_heartbeat ORDER BY beat_at DESC""").fetchall())
        return [Heartbeat(r[0], r[1] if isinstance(r[1], datetime) else datetime.fromisoformat(str(r[1])),
                          float(r[2]), int(r[3]), r[4]) for r in rows]
