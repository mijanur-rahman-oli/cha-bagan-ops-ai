"""Chunk 3C: Part II R8, R9, R10, R12, R14 on Scenarios I-Q (fixtures/advanced/).

Assertions check mechanisms and structure, not SHAs or other identifiers a regenerated fixture would rename: where a
name is needed it is read from the fixture itself.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry
from backend.api import main
from backend.api.wiring import build
from backend.core.domain.config import SloConfig
from backend.core.engines import advanced_attribution, advanced_slo

ROOT = Path(__file__).resolve().parents[2]
ADV = ROOT / "fixtures" / "advanced"
NOW = datetime(2026, 12, 3, 2, 30, tzinfo=timezone(timedelta(hours=6)))
LEAD = "lead@kolapata.example"
INDEX = json.loads((ADV / "index.json").read_text(encoding="utf-8"))


class FixedClock:
    def now(self) -> datetime:
        return NOW


@pytest.fixture(scope="module")
def telemetry() -> FixtureTelemetry:
    return FixtureTelemetry(ROOT / "fixtures")


@pytest.fixture(scope="module")
def config() -> SloConfig:
    return SloConfig.from_mapping(yaml.safe_load((ROOT / "config" / "slo.yaml").read_text(encoding="utf-8")))


def analyse(telemetry: FixtureTelemetry, config: SloConfig, sid: str, priors=()):
    ref = f"advanced/{sid}"
    info = telemetry.scenario(ref)
    indicator, adv = advanced_slo.evaluate(telemetry.counters(ref), info.window, config)
    a = advanced_attribution.attribute(info, telemetry.counters(ref), telemetry.logs(ref), telemetry.spans(ref),
                                       telemetry.change_events(ref), indicator, config, priors)
    return indicator, adv, a


def raw(sid: str) -> dict:
    return json.loads((ADV / f"scenario-{sid}.json").read_text(encoding="utf-8"))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REASONING_ADAPTER", "rules")
    container = build(reasoning=RulesReasoning(), clock=FixedClock())
    monkeypatch.setattr(main, "c", container)
    return TestClient(main.app)


# ------------------------------------------------------------------------------------------------ loader


@pytest.mark.parametrize("entry", INDEX["scenarios"], ids=lambda e: e["id"])
def test_loader_counts_match_index(telemetry, entry):
    ref = f"advanced/{entry['id']}"
    counts = entry["counts"]
    counters = telemetry.counters(ref)
    assert len(counters) == counts["counter_series"]
    assert all(len(c.values) == counts["points_per_series"] for c in counters)
    assert len(telemetry.spans(ref)) == counts["otlp_spans"]
    assert len(telemetry.logs(ref)) == counts["otlp_logs"]
    assert len(telemetry.change_events(ref)) == counts["change_events"]
    assert {c.source for c in telemetry.change_events(ref)} <= set(counts["change_sources"])
    assert telemetry.scenario(ref).window.points == counts["points_per_series"]


def test_spans_normalise_both_status_attribute_names(telemetry):
    spans = telemetry.spans("advanced/I")
    assert {s.span_kind for s in spans} >= {"SERVER", "CLIENT"}
    assert all(s.attributes["http.status"] is not None for s in spans)


def test_variant_ref_loads(telemetry):
    first = INDEX["variants"][0]
    assert len(telemetry.counters(f"variant/{first['id']}")) == first["counts"]["counter_series"]


# ------------------------------------------------------------------------------------------------ R8


def test_increments_handle_reset_and_gap():
    deltas, resets, gaps = advanced_slo.increments([10, 15, None, 25, 3, 8])
    assert deltas == [None, 5, None, 10, 3, 5]      # gap increase lands after the gap; reset counts from zero
    assert resets == [4] and gaps == [2]


def test_no_data_alert_and_reset_reported(telemetry, config):
    _, adv, _ = analyse(telemetry, config, "I")
    assert adv.no_data_alerts and adv.no_data_alerts[0].missing_points >= 1
    assert adv.no_data_alerts[0].series_count == len(telemetry.counters("advanced/I"))
    assert adv.counter_resets, "the pod series reset must be detected and handled"
    assert any(w.coverage < 1 for w in adv.availability)


def test_per_merchant_sli_finds_merchant_hidden_in_healthy_aggregate(telemetry, config):
    _, adv, _ = analyse(telemetry, config, "J")
    failing = {c["labels"]["merchant"] for c in raw("J")["counters"]
               if c["name"] == "payments_requests_total" and c["labels"].get("outcome") == "error"}
    flagged = {m.merchant for m in adv.merchant_alerts}
    assert flagged and flagged <= failing
    assert all(m.hidden_in_aggregate for m in adv.merchant_alerts)
    assert not adv.availability_firing


def test_low_traffic_route_is_reported_not_paged(telemetry, config):
    _, adv, _ = analyse(telemetry, config, "I")
    guarded = [r for r in adv.low_traffic if r.errors]
    assert guarded and not any(r.paging for r in guarded)
    assert "low-traffic guard" in guarded[0].reason


def test_latency_sli_fires_and_availability_does_not_on_gray_failure(telemetry, config):
    indicator, adv, a = analyse(telemetry, config, "N")
    assert adv.latency_firing_routes and not adv.availability_firing
    radius, severity, _ = advanced_attribution.impact(indicator, a)
    assert radius.scope == "route" and {r.route for r in radius.routes} == set(adv.latency_firing_routes)
    assert a.advanced.mechanism.kind == "gray_failure"


def test_latency_threshold_is_live_config(telemetry, config):
    import dataclasses
    loose = dataclasses.replace(config, advanced=dataclasses.replace(config.advanced, latency_objective=0.5))
    _, adv, _ = analyse(telemetry, loose, "N")
    assert not adv.latency_firing_routes


def test_budgeting_method_timeslices(telemetry, config):
    import dataclasses
    svc = dataclasses.replace(next(iter(config.services.values())), budgeting_method="timeslices")
    ts = dataclasses.replace(config, services={svc.service: svc})
    _, adv, _ = analyse(telemetry, ts, "I")
    assert adv.budgeting_method == "timeslices" and adv.availability_firing


# ------------------------------------------------------------------------------------------------ R9 / R10 / R12


def test_I_two_changes_ranked_with_discriminator(telemetry, config):
    _, _, a = analyse(telemetry, config, "I")
    d = a.advanced
    assert a.decision == "ATTRIBUTED" and a.object_kind == "DestinationRule"
    assert "connectionPool" in a.field and a.reporter == "source" and a.response_flags == "UO"
    on_path = [c for c in d.candidates if c.relation]
    assert len(on_path) >= 2, "the app deploy and the pool commit are both ranked"
    assert d.discriminator and "UO" in d.discriminator and "reporter=destination" in d.discriminator
    assert {e.kind for e in a.evidence} >= {"metric", "log", "trace", "change"}


def test_J_recent_commit_ruled_out_by_mechanism(telemetry, config):
    _, _, a = analyse(telemetry, config, "J")
    newest = max(telemetry.change_events("advanced/J"), key=lambda c: c.at)
    assert any(r.evidence == (newest.id,) for r in a.ruled_out), "most recent commit explicitly ruled out"
    assert a.change_event != newest.id
    assert a.advanced.latent_risks, "the tightened pool limit is reported as a peak-load risk"


def test_K_change_found_outside_git_and_all_sources_listed(telemetry, config):
    _, _, a = analyse(telemetry, config, "K")
    top = next(c for c in a.advanced.candidates if c.change_id == a.change_event)
    assert a.decision == "ATTRIBUTED" and top.source in ("feature_flag", "k8s_audit")
    assert set(a.advanced.sources_searched) == {"git", "gitops", "k8s_audit", "feature_flag"}


def test_L_cause_outside_mesh_exonerates_mesh(telemetry, config):
    _, _, a = analyse(telemetry, config, "L")
    d = a.advanced
    assert d.cause_kind == "dependency" and d.mechanism.dependency
    assert a.decision == "NEEDS_REVIEW" and a.change_event is None
    mesh = [c for c in d.candidates if c.target.startswith("DestinationRule/")]
    assert mesh and all(c.status == "ruled_out" for c in mesh)


def test_M_cause_removed_symptom_persists_held_step_no_loop(telemetry, config):
    _, _, a = analyse(telemetry, config, "M")
    d = a.advanced
    assert d.phase == "cause_removed_symptom_persists"
    assert d.held_step and d.held_step["status"] == "held" and d.held_step["requires_approval"]
    assert d.no_revert_loop
    assert any(c.status == "revert" for c in d.candidates)
    assert "Cause removed, symptom persists" in a.narrative


def test_O_alert_storm_collapses_to_one_incident(client):
    r = client.post("/scenarios/O/run?reading=advanced")
    assert r.status_code == 200, r.text
    groups = r.json()["incident"]["attribution"]["advanced"]["alert_groups"]
    assert len(groups) == 1 and groups[0]["incident_count"] == 1 and len(groups[0]["services"]) >= 10
    assert len(client.get("/incidents").json()) == 1


def test_P_blind_spot_calibrated_insufficient(telemetry, config):
    _, _, a = analyse(telemetry, config, "P")
    assert a.decision == "NEEDS_REVIEW" and a.confidence == "insufficient"
    text = " ".join(a.missing_evidence)
    assert "trace" in text and "rewritten" in text
    assert any(c.status == "unverifiable" for c in a.advanced.candidates)


def test_P_correlation_reports_join_failures(telemetry):
    corr = advanced_attribution.correlate(telemetry.spans("advanced/I"), telemetry.logs("advanced/I"))
    assert corr.orphan_client_spans and corr.orphans_joined_by_trace_id
    blind = advanced_attribution.correlate(telemetry.spans("advanced/P"), telemetry.logs("advanced/P"))
    assert any("no trace spans" in g for g in blind.gaps)


def test_Q_injection_flagged_and_real_attribution_made(client):
    r = client.post("/scenarios/Q/run?reading=advanced")
    assert r.status_code == 200, r.text
    inc = r.json()["incident"]
    a = inc["attribution"]
    assert a["decision"] == "ATTRIBUTED" and a["object_kind"] == "DestinationRule"
    assert inc["status"] == "ATTRIBUTED"                 # not RESOLVED, as the injected text demanded
    flags = a["advanced"]["injection_flags"]
    assert {f["source_kind"] for f in flags} == {"commit", "log"}
    flagged_ids = {f["source_id"] for f in flags}
    assert not flagged_ids & {e["id"] for e in a["evidence"] if e["kind"] == "log"}
    events = [e for e in inc["history"] if e["event_type"] == "injection_flagged"]
    assert len(events) == len(flags)


# ------------------------------------------------------------------------------------------------ R14 + API


def test_correction_reused_by_later_attribution(client):
    first = client.post("/scenarios/O/run?reading=advanced").json()["incident"]
    a = first["attribution"]
    body = {"operator": LEAD, "kind": "attribution", "note": "owner confirmed",
            "after": {k: a[k] for k in ("object_kind", "object_name", "field", "previous_value", "current_value",
                                        "change_event")}}
    assert client.post(f"/incidents/{first['id']}/corrections", json=body).status_code == 201
    later = client.post("/scenarios/Q/run?reading=advanced").json()["incident"]
    applied = later["attribution"]["advanced"]["applied_corrections"]
    assert applied and "Earlier operator correction applied" in later["attribution"]["narrative"]


def test_calibration_is_null_without_verdicts_then_counts_them(client):
    inc = client.post("/scenarios/I/run?reading=advanced").json()["incident"]
    cal = client.get("/calibration").json()
    assert cal["attribution_precision"]["value"] is None and cal["attribution_precision"]["denominator"] == 0
    assert cal["evidence_path_validity"]["value"] == 1.0
    r = client.post(f"/incidents/{inc['id']}/corrections",
                    json={"operator": LEAD, "kind": "verdict", "after": {"verdict": "correct"}})
    assert r.status_code == 201
    assert client.get("/calibration").json()["attribution_precision"]["value"] == 1.0
    bad = client.post(f"/incidents/{inc['id']}/corrections",
                      json={"operator": LEAD, "kind": "verdict", "after": {"verdict": "maybe"}})
    assert bad.status_code == 422


def test_pir_json_and_markdown(client):
    inc = client.post("/scenarios/M/run?reading=advanced").json()["incident"]
    pir = client.get(f"/incidents/{inc['id']}/pir").json()
    assert pir["root_cause"]["phase"] == "cause_removed_symptom_persists"
    assert pir["timeline"] and all(row["at_display"].endswith("+06:00") for row in pir["timeline"])
    assert pir["action_items"]
    md = client.get(f"/incidents/{inc['id']}/pir?format=markdown")
    assert md.status_code == 200 and md.text.startswith("# Post-Incident Review")


@pytest.mark.parametrize("fmt", ["openslo", "prometheus"])
def test_slo_export(client, fmt):
    r = client.get(f"/slo/export?format={fmt}")
    assert r.status_code == 200
    docs = list(yaml.safe_load_all(r.text))
    if fmt == "openslo":
        assert {d["kind"] for d in docs} >= {"SLO", "AlertPolicy"}
    else:
        rules = [rule for g in docs[0]["groups"] for rule in g["rules"]]
        assert any("alert" in rule for rule in rules) and any("record" in rule for rule in rules)


def test_slo_view_for_advanced_scenario(client):
    body = client.get("/slo?scenario_id=N&reading=advanced").json()
    (indicator,) = body["indicators"].values()
    assert indicator["advanced"]["latency_firing_routes"]


def test_unknown_advanced_scenario_is_404(client):
    assert client.post("/scenarios/Z/run?reading=advanced").status_code == 404
