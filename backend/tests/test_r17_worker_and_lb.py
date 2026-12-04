"""Chunk 3B: R17 outbox worker, async dispatch, instance-visible health, and the three 14B platform alerts.

Runs on the in-memory store (conftest forces STORAGE_ADAPTER=memory). The API container and the worker share one
store object here; in production they are separate processes sharing PostgreSQL (see TESTING.md, Chunk 3B).
"""
import copy
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.remediation.simulated_cluster import SimulatedCluster
from backend.adapters.storage.memory_store import MemoryAuditStore
from backend.api import main
from backend.api.wiring import build
from backend.core.domain.enums import EventType, Status
from backend.core.engines.platform_alerts import (
    CLEARED, FIRING, Heartbeat, PlatformSnapshot, PlatformThresholds, QueueStats, evaluate,
)
from backend.worker.main import Worker

NOW = datetime(2026, 12, 3, 3, 0, tzinfo=timezone(timedelta(hours=6)))   # 65+ min after scenario A's commit
LEAD = "lead@kolapata.example"
ONCALL = "oncall@kolapata.example"
T = PlatformThresholds()          # defaults: beat 5s, stale 15s, queue age 60s, revert window 60m


class FixedClock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class MovingClock(FixedClock):
    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


class SelfHealingPort:
    """Wraps the real Remediation port: the change applies, then a self-healing controller restores the old value."""

    def __init__(self, inner, controller: str = "argocd") -> None:
        self.inner, self.controller = inner, controller

    def execute(self, action, idempotency_key, dry_run):
        out = dict(self.inner.execute(action, idempotency_key, dry_run))
        if out.get("ok") and not dry_run:
            out.update(reverted_by=self.controller, restored=action.get("from_value"))
        return out

    def undo(self, idempotency_key):
        return self.inner.undo(idempotency_key)


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setenv("SAFETY_REFERENCE_TIME", "decision_time")
    monkeypatch.setenv("INSTANCE_ID", "api-1")
    monkeypatch.delenv("SIMULATED_SELF_HEAL", raising=False)

    def factory(platform_now: datetime | None = None):
        container = build(reasoning=RulesReasoning(), clock=FixedClock(NOW),
                          platform_clock=FixedClock(platform_now) if platform_now else None)
        monkeypatch.setattr(main, "c", container)
        return TestClient(main.app), container

    return factory


# ------------------------------------------------------------------------------------------------ helpers


def run(client: TestClient, scenario: str = "A") -> dict:
    r = client.post(f"/scenarios/{scenario}/run?reading=corrected")
    assert r.status_code == 200, r.text
    return r.json()["incident"]


def target_of(incident: dict) -> str:
    a = incident["attribution"]
    return f"{a['object_kind']}/{a['object_name']}"


def rollback(target: str, key: str = "revert-ledger-maxconn") -> dict:
    return {"plan_id": "PLAN-T", "action_id": "ACT-T", "action": "roll_back", "channel": "gitops",
            "target": target, "actor": ONCALL, "idempotency_key": key}


def approve(client: TestClient, incident_id: str) -> None:
    r = client.post(f"/incidents/{incident_id}/approvals", json={
        "action_id": "ACT-T", "approver": LEAD, "role": "incident-commander", "decision": "approve"})
    assert r.status_code == 200, r.text


def executed(c, incident_id: str) -> list:
    return [e for e in c.store.history(incident_id)
            if e.event_type is EventType.ACTION_EXECUTED and e.data.get("rung") != "escalate"]


def snapshot(c, **overrides) -> PlatformSnapshot:
    incidents = list(c.service.incidents())
    base = dict(instance_id=c.instance, db_ok=True, heartbeats=(), queue=QueueStats(), incidents=incidents,
                events=[e for i in incidents for e in c.store.history(i.id)])
    base.update(overrides)
    return PlatformSnapshot(**base)


def alert(alerts, alert_id: str):
    return next(a for a in alerts if a.id == alert_id)


# ------------------------------------------------------------------------------------------------ outbox + worker


def test_async_action_is_queued_then_run_once_by_the_worker(make):
    client, c = make()
    inc = run(client)
    iid, target = inc["id"], target_of(inc)
    approve(client, iid)

    # field/type and identifier still answer synchronously, and nothing is queued for them
    bad = {k: v for k, v in rollback(target).items() if k != "idempotency_key"}
    assert client.post(f"/incidents/{iid}/actions?async_mode=true", json=bad).status_code == 422
    assert client.post("/incidents/INC-999/actions?async_mode=true", json=rollback(target)).status_code == 404
    assert c.store.queue_stats().depth == 0

    first = client.post(f"/incidents/{iid}/actions?async_mode=true", json=rollback(target))
    assert first.status_code == 202, first.text
    assert first.json()["queued"] is True and first.headers["X-Instance-Id"] == "api-1"
    job_id = first.json()["job_id"]
    again = client.post(f"/incidents/{iid}/actions?async_mode=true", json=rollback(target))
    assert again.status_code == 202 and again.json()["job_id"] == job_id and again.json()["queued"] is False
    assert executed(c, iid) == [] and c.store.queue_stats().pending == 1

    worker = Worker(c, "worker-1")
    assert worker.start() == 0
    assert worker.run_once() == 1
    assert worker.run_once() == 0

    job = client.get(f"/platform/jobs/{job_id}").json()
    assert job["status"] == "done" and job["attempts"] == 1
    assert job["result"]["http_status"] == 200 and job["result"]["body"]["replayed"] is False
    assert len(executed(c, iid)) == 1
    assert client.get(f"/incidents/{iid}").json()["status"] == "VERIFYING"
    assert client.get("/platform/jobs/9999").status_code == 404


def test_default_sync_mode_is_unchanged(make):
    client, c = make()
    inc = run(client)
    approve(client, inc["id"])
    r = client.post(f"/incidents/{inc['id']}/actions", json=rollback(target_of(inc)))
    assert r.status_code == 200 and r.json()["replayed"] is False, r.text
    assert c.store.queue_stats().depth == 0


def test_async_scenario_analysis_runs_in_the_worker(make):
    client, c = make()
    r = client.post("/scenarios/A/run?reading=corrected&async_mode=true")
    assert r.status_code == 202, r.text
    assert client.get("/incidents").json() == []
    assert Worker(c, "worker-1").run_once() == 1
    job = c.store.get_job(r.json()["job_id"])
    assert job["status"] == "done" and job["result"]["incident_id"]
    assert [i["id"] for i in client.get("/incidents").json()] == [job["result"]["incident_id"]]


def test_outbox_never_double_claims():
    store = MemoryAuditStore()
    assert store.enqueue_job("dispatch_action", {"n": 1}, dedupe_key="k1") is not None
    assert store.enqueue_job("dispatch_action", {"n": 1}, dedupe_key="k1") is None
    store.enqueue_job("analyze_scenario", {"n": 2})
    a = store.claim_jobs("w1", limit=1)
    b = store.claim_jobs("w2", limit=10)
    assert len(a) == 1 and len(b) == 1 and a[0]["id"] != b[0]["id"]
    assert store.claim_jobs("w3") == []
    assert store.complete_job(a[0]["id"], "w2") is False          # only the claimer may complete
    assert store.complete_job(a[0]["id"], "w1") is True
    assert store.fail_job(b[0]["id"], "w2", "boom", retry_in_seconds=0) is True
    assert [j["id"] for j in store.claim_jobs("w3")] == [b[0]["id"]]

    # many workers racing over many jobs: every job is claimed exactly once
    racing = MemoryAuditStore()
    ids = {racing.enqueue_job("analyze_scenario", {"n": n}) for n in range(40)}
    claimed: list[int] = []
    guard = threading.Lock()
    start = threading.Barrier(8)

    def grab(worker_id: str) -> None:
        start.wait()
        while True:
            got = racing.claim_jobs(worker_id, limit=3)
            if not got:
                return
            with guard:
                claimed.extend(j["id"] for j in got)

    threads = [threading.Thread(target=grab, args=(f"w{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(claimed) == sorted(ids)


def test_worker_resumes_after_stop_without_duplicate_side_effects(make):
    client, c = make()
    inc = run(client)
    iid, target = inc["id"], target_of(inc)
    approve(client, iid)
    job_id = client.post(f"/incidents/{iid}/actions?async_mode=true", json=rollback(target)).json()["job_id"]

    # worker-A claims the job, then its process is stopped before it runs it
    assert [j["id"] for j in c.store.claim_jobs("worker-A")] == [job_id]
    assert Worker(c, "worker-B").run_once() == 0                    # a fresh claim is not stolen
    assert executed(c, iid) == []

    restarted = Worker(c, "worker-A")
    assert restarted.start() == 1                                    # hands its interrupted job back
    assert restarted.run_once() == 1
    assert c.store.get_job(job_id)["status"] == "done"
    assert len(executed(c, iid)) == 1

    # crash after the side effect but before `complete`: the job is delivered again -> replay, no second apply
    again = c.store.enqueue_job("dispatch_action", {"incident_id": iid, "body": rollback(target)},
                                dedupe_key="redelivery-1")
    assert restarted.run_once() == 1
    redo = c.store.get_job(again)
    assert redo["status"] == "done" and redo["result"]["body"]["replayed"] is True
    assert len(executed(c, iid)) == 1


def test_unknown_job_kind_fails_permanently(make):
    _, c = make()
    job_id = c.store.enqueue_job("mystery", {})
    assert Worker(c, "worker-1").run_once() == 1
    job = c.store.get_job(job_id)
    assert job["status"] == "failed" and "unknown job kind" in job["last_error"]


# ------------------------------------------------------------------------------------------------ health / LB


def test_health_and_ready_report_instance_and_db(make):
    client, c = make()
    h = client.get("/health")
    assert h.status_code == 200 and h.headers["X-Instance-Id"] == "api-1"
    assert h.json() == {"status": "ok", "instance": "api-1", "instance_id": "api-1", "storage": "memory",
                        "db": "up"}
    r = client.get("/ready")
    assert r.status_code == 200 and r.json()["instance_id"] == "api-1" and r.json()["db"] == "up"

    c.store.ping = lambda: False                                     # simulate the shared DB going away
    h = client.get("/health")
    assert h.status_code == 200 and h.json()["status"] == "degraded" and h.json()["db"] == "down"
    r = client.get("/ready")
    assert r.status_code == 503 and r.headers["X-Instance-Id"] == "api-1"
    obs = client.get("/platform/observability").json()
    assert obs["db"]["ok"] is False and obs["queue_depth"] is None
    assert "worker_stalled_or_queue_aged" in obs["firing"]


# ------------------------------------------------------------------------------------------------ 14B alerts


def test_alert_a_slo_page_burn_fires_and_clears(make):
    client, c = make()
    assert alert(evaluate(snapshot(c), T, NOW), "slo_page_burn").state == CLEARED     # no incidents
    inc = run(client)
    a = alert(evaluate(snapshot(c), T, NOW), "slo_page_burn")
    assert a.state == FIRING and a.evidence[0]["incident_id"] == inc["id"]
    assert a.evidence[0]["burn_rate"] > 0 and a.window and a.condition

    resolved = [copy.deepcopy(i) for i in c.service.incidents()]
    for i in resolved:
        i._status = Status.RESOLVED
    assert alert(evaluate(snapshot(c, incidents=resolved), T, NOW), "slo_page_burn").state == CLEARED


def test_alert_b_worker_stalled_or_queue_aged():
    t0 = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)

    def b(heartbeats=(), queue=QueueStats(), db_ok=True):
        snap = PlatformSnapshot("api-1", db_ok, heartbeats, queue)
        return alert(evaluate(snap, T, t0), "worker_stalled_or_queue_aged")

    assert b().state == CLEARED                                                    # no worker ever, no work
    assert b([Heartbeat("w1", t0, 2.0)]).state == CLEARED                          # healthy and idle
    stale = b([Heartbeat("w1", t0 - timedelta(seconds=20), 20.0)])
    assert stale.state == FIRING and stale.evidence[0]["reason"] == "worker heartbeat stale"
    aged = b([Heartbeat("w1", t0, 2.0)], QueueStats(pending=1, oldest_pending_id=7, oldest_pending_age_seconds=90))
    assert aged.state == FIRING and aged.evidence[0]["oldest_job_id"] == 7
    orphan = b((), QueueStats(pending=1, oldest_pending_id=8, oldest_pending_age_seconds=3))
    assert orphan.state == FIRING and orphan.evidence[0]["reason"] == "work queued with no live worker"
    assert b(db_ok=False).state == FIRING

    # the same rule over real store heartbeats: stalls after 3 missed beats, clears on the next beat
    clock = MovingClock(t0)
    store = MemoryAuditStore(now=clock.now)
    store.beat("worker-1")
    clock.advance(5)
    assert b(store.heartbeats(), store.queue_stats()).state == CLEARED
    clock.advance(15)
    assert b(store.heartbeats(), store.queue_stats()).state == FIRING
    store.beat("worker-1")
    assert b(store.heartbeats(), store.queue_stats()).state == CLEARED
    store.enqueue_job("dispatch_action", {})
    clock.advance(61)
    store.beat("worker-1")
    assert b(store.heartbeats(), store.queue_stats()).evidence[0]["reason"] == "action queue age exceeded"


def test_alert_c_self_heal_reverted_action(make):
    client, c = make(platform_now=NOW + timedelta(minutes=5))
    inc = run(client)
    iid, target = inc["id"], target_of(inc)
    approve(client, iid)
    assert alert(evaluate(snapshot(c), T, NOW), "self_heal_reverted_action").state == CLEARED

    c.remediation._port = SelfHealingPort(c.remediation._port)
    r = client.post(f"/incidents/{iid}/actions", json=rollback(target))
    assert r.status_code == 200, r.text
    reverts = [e for e in c.store.history(iid) if e.event_type is EventType.ACTION_REVERTED]
    assert len(reverts) == 1 and reverts[0].data["controller"] == "argocd" and reverts[0].data["target"] == target

    obs = client.get("/platform/observability").json()
    c_alert = next(a for a in obs["alerts"] if a["id"] == "self_heal_reverted_action")
    assert c_alert["state"] == FIRING and c_alert["evidence"][0]["incident_id"] == iid
    assert obs["actions"]["reverted"] == 1 and obs["actions"]["succeeded"] == 1
    # outside the window the alert clears
    later = NOW + timedelta(minutes=T.revert_window_minutes + 1)
    assert alert(evaluate(snapshot(c), T, later), "self_heal_reverted_action").state == CLEARED


def test_simulated_cluster_self_heal_restores_previous_value():
    cluster = SimulatedCluster()
    cluster.set_live("DestinationRule/ledger-service", "maxConnections", "100")
    cluster.enable_self_heal("DestinationRule/ledger-service", "argocd")
    out = cluster.execute({"target": "DestinationRule/ledger-service", "rung": "roll_back",
                           "field": "maxConnections", "to_value": "250"}, "k1", False)
    assert out["ok"] is True and out["reverted_by"] == "argocd" and out["restored"] == "100"
    assert cluster.live_value("DestinationRule/ledger-service", "maxConnections") == "100"


def test_platform_observability_shape(make):
    client, c = make()
    run(client)
    Worker(c, "worker-1").start()
    r = client.get("/platform/observability")
    assert r.status_code == 200 and r.headers["X-Instance-Id"] == "api-1"
    body = r.json()
    for key in ("instance_id", "db", "worker_alive", "worker_last_heartbeat", "queue_depth",
                "queue_oldest_age_seconds", "actions", "alerts", "thresholds"):
        assert key in body, key
    assert body["instance_id"] == "api-1" and body["db"]["ok"] is True and body["worker_alive"] is True
    assert body["queue_depth"] == 0 and body["queue_oldest_age_seconds"] == 0.0
    assert [a["id"] for a in body["alerts"]] == ["slo_page_burn", "worker_stalled_or_queue_aged",
                                                 "self_heal_reverted_action"]
    for a in body["alerts"]:
        assert a["state"] in (FIRING, CLEARED) and a["condition"] and a["window"] and isinstance(a["evidence"], list)
    assert "slo_page_burn" in body["firing"]
