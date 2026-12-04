"""Chunk 3A: PostgreSQL AuditStore + R17 shared store.

Runs when DATABASE_URL (or TEST_DATABASE_URL) is a postgresql:// URL, from the environment or .env; skips otherwise.
Tables live in their own schema (`chabagan_test`) so the tests never wipe demo data in the default schema.
Two "instances" are two containers built against the same database, each with its own store connection,
simulated cluster and INSTANCE_ID; "rebuild" means closing a store and building a new container from scratch.
"""
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.adapters.config.settings import load_env

ROOT = Path(__file__).resolve().parents[2]
load_env(ROOT / ".env")
URL = (os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()

pytestmark = pytest.mark.skipif(
    not URL.startswith(("postgres://", "postgresql://")),
    reason="DATABASE_URL is not set to a postgresql:// URL; PostgreSQL persistence tests skipped",
)

psycopg = pytest.importorskip("psycopg", reason="psycopg is not installed (pip install -r backend/requirements.txt)")

from fastapi.testclient import TestClient  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from backend.adapters.reasoning.rules_adapter import RulesReasoning  # noqa: E402
from backend.adapters.storage.postgres_store import PostgresAuditStore  # noqa: E402
from backend.api import main  # noqa: E402
from backend.api.wiring import build  # noqa: E402
from backend.core.domain.enums import EventType  # noqa: E402

SCHEMA = "chabagan_test"
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=timezone(timedelta(hours=6)))   # 65+ min after scenario A's commit
LEAD = "lead@kolapata.example"
ONCALL = "oncall@kolapata.example"


class FixedClock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class Instance:
    """One API instance: its own container and store connection; requests go through the real FastAPI app."""

    def __init__(self, dsn: str, instance_id: str, monkeypatch) -> None:
        monkeypatch.setenv("INSTANCE_ID", instance_id)
        self.store = PostgresAuditStore(dsn, instance_id=instance_id)
        self.c = build(reasoning=RulesReasoning(), clock=FixedClock(NOW), store=self.store)
        self._client = TestClient(main.app)
        self._mp = monkeypatch

    def _use(self) -> TestClient:
        self._mp.setattr(main, "c", self.c)
        return self._client

    def get(self, url: str, **kw):
        return self._use().get(url, **kw)

    def post(self, url: str, **kw):
        return self._use().post(url, **kw)

    def close(self) -> None:
        self.store.close()


@pytest.fixture
def dsn(monkeypatch):
    monkeypatch.setenv("SAFETY_REFERENCE_TIME", "decision_time")
    monkeypatch.setenv("STORAGE_ADAPTER", "postgres")
    try:
        with psycopg.connect(URL, connect_timeout=5, autocommit=True) as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL at DATABASE_URL is unreachable: {exc}")
    scoped = make_conninfo(URL, options=f"-c search_path={SCHEMA}")
    setup = PostgresAuditStore(scoped, instance_id="test-setup")
    setup.reset()
    setup.close()
    return scoped


@pytest.fixture
def instances(dsn, monkeypatch):
    made: list[Instance] = []

    def factory(instance_id: str) -> Instance:
        inst = Instance(dsn, instance_id, monkeypatch)
        made.append(inst)
        return inst

    yield factory
    for inst in made:
        inst.close()


def _sql(dsn: str, query: str, *args):
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()


def _run_a(inst: Instance) -> dict:
    r = inst.post("/scenarios/A/run?reading=corrected")
    assert r.status_code == 200, r.text
    return r.json()["incident"]


def _rollback(target: str, key: str = "revert-ledger-maxconn") -> dict:
    return {"plan_id": "PLAN-T", "action_id": "ACT-T", "action": "roll_back", "channel": "gitops",
            "target": target, "actor": ONCALL, "idempotency_key": key}


def _target(incident: dict) -> str:
    a = incident["attribution"]
    return f"{a['object_kind']}/{a['object_name']}"


def _approve(inst: Instance, incident_id: str) -> None:
    r = inst.post(f"/incidents/{incident_id}/approvals", json={
        "action_id": "ACT-T", "approver": LEAD, "role": "incident-commander", "decision": "approve"})
    assert r.status_code == 200, r.text


def _executed(inst: Instance, incident_id: str) -> list:
    return [e for e in inst.c.store.history(incident_id) if e.event_type is EventType.ACTION_EXECUTED]


# ------------------------------------------------------------------------------------------------ tests


def test_ready_health_and_instance_header(instances):
    api1 = instances("api-1")
    r = api1.get("/ready")
    assert r.status_code == 200, r.text
    assert r.json()["checks"]["store"] is True and r.json()["storage"] == "postgres"
    assert r.json()["instance"] == "api-1" and r.headers["X-Instance-Id"] == "api-1"
    h = api1.get("/health")
    assert h.json() == {"status": "ok", "instance": "api-1", "instance_id": "api-1", "storage": "postgres",
                        "db": "up"}
    assert h.headers["X-Instance-Id"] == "api-1"


def test_ready_is_503_when_postgres_is_unreachable(monkeypatch):
    monkeypatch.setenv("INSTANCE_ID", "api-dead")
    dead = PostgresAuditStore("postgresql://nobody:nothing@127.0.0.1:1/none", instance_id="api-dead",
                              connect_timeout=1)
    monkeypatch.setattr(main, "c", build(reasoning=RulesReasoning(), clock=FixedClock(NOW), store=dead))
    r = TestClient(main.app).get("/ready")
    assert r.status_code == 503 and r.json()["checks"]["store"] is False
    assert r.headers["X-Instance-Id"] == "api-dead"


def test_state_survives_rebuild_and_is_shared_between_instances(dsn, instances):
    api1 = instances("api-1")
    inc = _run_a(api1)
    iid, target = inc["id"], _target(inc)
    budget = (inc["error_budget_consumed"], inc["error_budget_remaining"])
    _approve(api1, iid)
    first = api1.post(f"/incidents/{iid}/actions", json=_rollback(target))
    assert first.status_code == 200 and first.json()["replayed"] is False, first.text
    ks = api1.post("/autonomy/kill-switch", json={"operator": LEAD, "engaged": True, "reason": "persistence drill"})
    assert ks.status_code == 200, ks.text
    history_before = [e["id"] for e in api1.get(f"/history/{iid}").json()]
    api1.close()

    # full rebuild as a different instance: fresh container, fresh connection, same database
    api2 = instances("api-2")
    got = api2.get(f"/incidents/{iid}")
    assert got.status_code == 200 and got.headers["X-Instance-Id"] == "api-2"
    body = got.json()
    assert body["status"] == "VERIFYING"
    assert (body["error_budget_consumed"], body["error_budget_remaining"]) == budget
    assert [i["id"] for i in api2.get("/incidents").json()] == [iid]
    assert [e["id"] for e in api2.get(f"/history/{iid}").json()][:len(history_before)] == history_before
    assert api2.get("/autonomy").json()["kill_switch"] is True

    # replay through the other instance returns the original outcome and applies nothing again
    replay = api2.post(f"/incidents/{iid}/actions", json=_rollback(target))
    assert replay.status_code == 200 and replay.json()["replayed"] is True, replay.text
    assert len(_executed(api2, iid)) == 1
    assert _sql(dsn, "SELECT count(*) FROM idempotency_keys WHERE scope = %s", iid) == [(1,)]
    assert _sql(dsn, "SELECT value->>'engaged' FROM autonomy_state WHERE key = 'kill_switch'") == [("true",)]

    # scenario de-duplication also holds across instances, and ids keep counting from the shared sequence
    again = api2.post("/scenarios/A/run?reading=corrected").json()
    assert again["replayed"] is True and again["incident"]["id"] == iid
    assert api2.store.next_incident_id() != iid


def test_concurrent_duplicate_action_on_two_instances_applies_once(instances):
    api1, api2 = instances("api-1"), instances("api-2")
    inc = _run_a(api1)
    iid, target = inc["id"], _target(inc)
    api2.c.cluster.seed(api2.c.telemetry.revisions(inc["scenario_ref"]))
    _approve(api1, iid)
    body = _rollback(target, key="race-key")
    results: dict[str, object] = {}
    start = threading.Barrier(2)

    def fire(inst: Instance) -> None:
        start.wait()
        with inst.c.store.exclusive(f"action:{iid}:race-key"):     # same guard as POST /incidents/{id}/actions
            results[inst.c.instance] = inst.c.remediation.execute(iid, body)

    threads = [threading.Thread(target=fire, args=(i,)) for i in (api1, api2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert set(results) == {"api-1", "api-2"}
    statuses = sorted(r.status for r in results.values())
    assert statuses == [200, 200], [r.body for r in results.values()]
    assert sorted(bool(r.body.get("replayed")) for r in results.values()) == [False, True]
    assert len(_executed(api1, iid)) == 1


def test_admin_reset_clears_shared_state(dsn, instances):
    api1 = instances("api-1")
    _run_a(api1)
    api1.post("/autonomy/kill-switch", json={"operator": LEAD, "engaged": True, "reason": "x"})
    assert api1.post("/admin/reset", json={}).status_code == 422
    r = api1.post("/admin/reset", json={"confirm": "RESET", "actor": LEAD})
    assert r.status_code == 200 and r.json()["reset"] is True
    api2 = instances("api-2")
    assert api2.get("/incidents").json() == []
    assert api2.get("/autonomy").json()["kill_switch"] is False
    for table in ("incidents", "history_events", "idempotency_keys", "autonomy_state", "operator_corrections",
                  "outbox_jobs"):
        assert _sql(dsn, f"SELECT count(*) FROM {table}") == [(0,)], table
    assert api2.store.next_incident_id() == "INC-001"


def test_outbox_dedupes_and_never_double_claims(instances):
    store = instances("api-1").store
    first = store.enqueue_job("verify", {"incident_id": "INC-001"}, dedupe_key="verify:INC-001")
    assert first is not None
    assert store.enqueue_job("verify", {"incident_id": "INC-001"}, dedupe_key="verify:INC-001") is None
    store.enqueue_job("notify", {"incident_id": "INC-001"})
    a = store.claim_jobs("worker-1", limit=1)
    b = store.claim_jobs("worker-2", limit=10)
    assert len(a) == 1 and len(b) == 1 and a[0]["id"] != b[0]["id"]
    assert store.claim_jobs("worker-3") == []
    assert store.complete_job(a[0]["id"], "worker-2") is False       # only the claimer may complete
    assert store.complete_job(a[0]["id"], "worker-1") is True
    assert store.fail_job(b[0]["id"], "worker-2", "boom", retry_in_seconds=0) is True
    assert [j["id"] for j in store.claim_jobs("worker-3")] == [b[0]["id"]]
