"""R1-R3 against tests/acceptance/cases-part1.json using the corrected fixtures."""
import json
from pathlib import Path

import pytest

from backend.adapters.config.settings import SloConfigProvider
from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.storage.memory_store import MemoryAuditStore
from backend.adapters.system.basic import LogNotification, SystemClock
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry
from backend.core.services.incident_service import IncidentService

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests/acceptance/cases-part1.json").read_text(encoding="utf-8"))["cases"]


@pytest.fixture(scope="module")
def service():
    telemetry = FixtureTelemetry(ROOT / "fixtures")
    return IncidentService(
        telemetry, telemetry, telemetry, telemetry, RulesReasoning(), LogNotification(),
        MemoryAuditStore(), SystemClock(), SloConfigProvider(ROOT / "config/slo.yaml"),
    )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(service, case):
    incident, _ = service.run_scenario(f"corrected/{case['id']}", "test")
    assert incident is not None
    corrected = case.get("corrected", {})
    path = incident.indicator.requests_path
    excluded = {**case.get("excluded", {}), **corrected.get("excluded", {})}
    expected = {**case.get("user_visible", {}), **corrected.get("user_visible", {})}
    expected_raw_errors = (
        sum(excluded.values()) + expected["errors"]
        if corrected and "errors" in expected
        else case["raw_errors"]
    )
    assert (path.raw.errors, path.raw.total) == (expected_raw_errors, case["requests"])
    removed = {e.id: e.removed for e in path.exclusions}
    for rule, count in excluded.items():
        assert removed[rule] == count
    if expected:
        assert (incident.indicator.primary.errors, incident.indicator.primary.total) == (
            expected["errors"], expected["total"])
        assert incident.indicator.primary.burn_rate == pytest.approx(expected["burn_rate"], rel=0.05)
    assert incident.indicator.paths_agree is not False
    if "severity" in case:
        assert incident.severity.value == case["severity"]
    if "attribution" in case:
        want, got = case["attribution"], incident.attribution
        assert got.decision == "ATTRIBUTED"
        assert f"{got.object_kind}/{got.object_name}" == want["object"]
        for key in ("field", "previous_value", "current_value", "change_event"):
            assert getattr(got, key) == want[key]
        assert {"metric", "log", "trace"} <= {e.kind for e in got.evidence}
        assert got.ruled_out