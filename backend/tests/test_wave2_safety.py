"""R4-R6 / R11 / R16: safety chain, idempotent actions, verification, closure, revert-PR saga."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.adapters.config.settings import SloConfigProvider, load_yaml
from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.remediation.git_pr_saga import GitPrSaga
from backend.adapters.remediation.router import ChannelRouter
from backend.adapters.remediation.simulated_cluster import SimulatedCluster
from backend.adapters.storage.memory_store import MemoryAuditStore
from backend.adapters.system.basic import LogNotification
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry
from backend.core.domain.enums import EventType, Status
from backend.core.engines.remediation import RemediationEngine
from backend.core.engines.safety_chain import GUARD_ORDER, LADDER, SafetyPolicy, next_rung
from backend.core.engines.verification import VerificationEngine
from backend.core.services.incident_service import IncidentService

ROOT = Path(__file__).resolve().parents[2]


class FixedClock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class World:
    def __init__(self, scenario: str = "A", recent_human_minutes: float | None = None) -> None:
        self.clock = FixedClock(datetime(2026, 12, 3, 3, 0, tzinfo=timezone(timedelta(hours=6))))
        self.telemetry = FixtureTelemetry(ROOT / "fixtures")
        self.store = MemoryAuditStore()
        slo = SloConfigProvider(ROOT / "config/slo.yaml")
        policy = SafetyPolicy.from_mappings(slo.raw(), load_yaml(ROOT / "config/agent.yaml"))
        self.service = IncidentService(self.telemetry, self.telemetry, self.telemetry, self.telemetry,
                                       RulesReasoning(), LogNotification(), self.store, self.clock, slo)
        self.cluster = SimulatedCluster()
        self.saga = GitPrSaga(self.cluster)
        reference = None
        if recent_human_minutes is not None:
            def reference(incident):
                rev = next(r for r in self.telemetry.revisions(incident.scenario_ref)
                           if r.id == incident.attribution.revision_id)
                return rev.committed_at + timedelta(minutes=recent_human_minutes)
        self.engine = RemediationEngine(self.store, self.clock, ChannelRouter(self.cluster, self.saga),
                                        self.telemetry, self.telemetry, LogNotification(), lambda: policy,
                                        reference_time=reference)
        self.saga.bind_safety_check(self.engine.safety_check)
        self.verify = VerificationEngine(self.store, self.clock, LogNotification(), lambda: policy)
        incident, _ = self.service.run_scenario(f"corrected/{scenario}", "test")
        self.cluster.seed(self.telemetry.revisions(incident.scenario_ref))
        self.incident_id = incident.id

    def status(self) -> Status:
        return self.store.get_incident(self.incident_id).status

    def events(self, kind: EventType) -> list:
        return [e for e in self.store.history(self.incident_id) if e.event_type is kind]


def rollback(key: str = "revert-ledger-maxconn", actor: str = "oncall@kolapata.example", **extra) -> dict:
    return {"plan_id": "PLAN-001", "action_id": "ACT-001", "action": "roll_back", "channel": "gitops",
            "target": "DestinationRule/ledger-service", "actor": actor, "idempotency_key": key, **extra}


def approve(world: World, action_id: str = "ACT-001") -> None:
    res = world.engine.approve(world.incident_id, {"action_id": action_id, "approver": "lead@kolapata.example",
                                                   "role": "incident-commander", "decision": "approve"})
    assert res.status == 200, res.body


def test_ladder_and_guard_order():
    assert LADDER == ("retry_with_backoff", "refresh", "circuit_break", "fall_back", "roll_back", "quarantine",
                      "escalate")
    assert GUARD_ORDER[0] == "human_recency" and GUARD_ORDER[-1] == "approval"
    assert next_rung(["roll_back"]) == "quarantine"
    assert next_rung(["quarantine", "escalate"]) == "escalate"


def test_example_refusal_keeps_state_and_records_action_refused():
    world = World(recent_human_minutes=22)
    before = world.status()
    body = json.loads((ROOT / "examples/api/action-refused.json").read_text(encoding="utf-8"))["body"]
    res = world.engine.execute(world.incident_id, body)
    assert res.status == 409
    assert res.body["refused_by"] == "human_recency"
    assert res.body["error"] == "HUMAN_CHANGE_TOO_RECENT"
    guards = {r["guard"] for r in res.body["refusals"]}
    assert {"human_recency", "approval"} <= guards
    assert world.status() is before
    assert world.events(EventType.ACTION_REFUSED)


def test_validation_order_field_before_identifier():
    world = World()
    assert world.engine.execute("INC-999", {"action": "roll_back"}).status == 422
    assert world.engine.execute("INC-999", rollback()).status == 404
    assert world.engine.execute(world.incident_id, rollback(target="DestinationRule/nope")).status == 404


def test_self_heal_refuses_direct_cluster_edit():
    world = World()
    approve(world)
    res = world.engine.execute(world.incident_id, rollback(channel="cluster"))
    assert res.status == 409 and res.body["refused_by"] == "self_heal_ownership"


def test_full_path_replay_verify_close():
    world = World()
    approve(world)
    first = world.engine.execute(world.incident_id, rollback())
    assert first.status == 200 and first.body["result"] == "applied", first.body
    assert world.status() is Status.VERIFYING
    assert world.cluster.live_value("DestinationRule/ledger-service",
                                    "trafficPolicy.connectionPool.tcp.maxConnections") == "200"

    replay = world.engine.execute(world.incident_id, rollback())
    assert replay.status == 200 and replay.body["replayed"] is True
    assert len(world.events(EventType.ACTION_EXECUTED)) == 1
    assert world.events(EventType.ACTION_REPLAYED)

    refused = world.verify.close(world.incident_id, {"actor": "lead@kolapata.example", "recovery": "rollback"})
    assert refused.status == 409 and refused.body["error"] == "VERIFICATION_REQUIRED"

    ok = world.verify.record(world.incident_id, {"actor": "lead@kolapata.example", "cause_removed": True,
                                                 "symptom_resolved": True})
    assert ok.status == 200
    closed = world.verify.close(world.incident_id, {"actor": "lead@kolapata.example", "recovery": "rollback"})
    assert closed.status == 200 and world.status() is Status.RESOLVED
    assert closed.body["closure"]["budget_consumed"] >= 0

    after = world.engine.execute(world.incident_id, rollback())
    assert after.status == 200 and after.body["replayed"] is True and after.body["current_status"] == "RESOLVED"


def test_key_reused_for_different_action_is_refused():
    world = World()
    approve(world)
    assert world.engine.execute(world.incident_id, rollback()).status == 200
    other = world.engine.execute(world.incident_id, rollback(plan_id="PLAN-002"))
    assert other.status in (409,)


def test_failed_remediation_escalates_without_loop():
    world = World()
    approve(world)
    assert world.engine.execute(world.incident_id, rollback()).status == 200
    res = world.verify.record(world.incident_id, {"actor": "lead@kolapata.example", "cause_removed": True,
                                                  "symptom_resolved": False})
    assert res.status == 200 and world.status() is Status.ESCALATED
    again = world.engine.execute(world.incident_id, rollback(key="second-try"))
    assert again.status == 409  # no automatic retry loop


def test_saga_compensates_on_ci_failure():
    world = World()
    world.saga.git.ci_failures.add("DestinationRule/ledger-service")
    approve(world)
    res = world.engine.execute(world.incident_id, rollback())
    assert res.status == 200 and res.body["result"] == "failed"
    assert res.body["outcome"]["failed_step"] == "approval_ci"
    assert any("closed" in c for c in res.body["outcome"]["compensations"])
    assert world.status() is Status.ESCALATED


@pytest.mark.parametrize("missing", ["plan_id", "action_id", "actor", "idempotency_key"])
def test_each_required_field(missing):
    world = World()
    body = rollback()
    body.pop(missing)
    res = world.engine.execute(world.incident_id, body)
    assert res.status == 422 and res.body["field"] == missing
