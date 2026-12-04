"""Chunk 3D: R7 live telemetry adapter + R13 platform meta-observability.

No test needs the docker stack: the live backends are httpx.MockTransport stand-ins built from the shipped fixtures
(so live and fixture reads describe the same incident), or unreachable URLs with a short timeout.
"""
import base64
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.tests.test_architecture as architecture
from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.system.meta_otel import MetaOtel
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry, _attrs
from backend.adapters.telemetry.live_stack_adapter import LiveSettings, LiveStackTelemetry
from backend.api import main
from backend.api.wiring import build
from backend.core.engines import telemetry_quality

ROOT = Path(__file__).resolve().parents[2]
ADV = ROOT / "fixtures" / "advanced"
NOW = datetime(2026, 12, 3, 2, 30, tzinfo=timezone(timedelta(hours=6)))
DOWN = "http://127.0.0.1:9"          # nothing listens on the discard port: connection refused


class FixedClock:
    def now(self) -> datetime:
        return NOW


class MovingClock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def raw(sid: str) -> dict:
    return json.loads((ADV / f"scenario-{sid}.json").read_text(encoding="utf-8"))


def _b64(hex_id: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_id)).decode() if hex_id else hex_id


def fake_stack(sid: str = "I", *, split: bool = False, exemplar_storage: bool = False, calls: list | None = None):
    """Prometheus + Loki + Tempo serving one scenario, as after promtool backfill and tools/replay_otlp.py."""
    doc = raw(sid)
    start = datetime.fromisoformat(doc["window"]["start"]).timestamp()
    step = doc["window"]["step_seconds"]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        if calls is not None:
            calls.append(path)
        if path in ("/-/ready", "/ready"):
            return httpx.Response(200, text="ready")
        if path == "/api/v1/status/flags":
            return httpx.Response(200, json={"status": "success", "data": {
                "enable-feature": "exemplar-storage" if exemplar_storage else ""}})
        if path == "/api/v1/query_exemplars":
            return httpx.Response(200, json={"status": "success", "data": []})
        if path == "/api/v1/query_range":
            name = re.search(r'__name__="([^"]+)"', q["query"]).group(1)
            result = [{"metric": {"__name__": name, **c.get("labels", {})},
                       "values": [[start + i * step, str(v)] for i, v in enumerate(c["values"]) if v is not None]}
                      for c in doc["counters"] if c["name"] == name]
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})
        if path == "/loki/api/v1/query_range":
            streams = []
            for rl in doc["otlp"]["logs"].get("resourceLogs", []):
                service = _attrs(rl["resource"].get("attributes")).get("service.name")
                for sl in rl.get("scopeLogs", []):
                    for rec in sl.get("logRecords", []):
                        labels = {"service_name": service, "severity_text": rec.get("severityText", "")}
                        if rec.get("traceId"):
                            labels["trace_id"] = rec["traceId"]
                        for k, v in _attrs(rec.get("attributes")).items():
                            labels[k.replace(".", "_").replace("-", "_")] = str(v)
                        streams.append({"stream": labels, "values": [[rec["timeUnixNano"],
                                                                      rec["body"].get("stringValue", "")]]})
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "streams",
                                                                           "result": streams}})
        if path == "/api/search":
            ids = sorted({sp["traceId"] for rs in doc["otlp"]["traces"].get("resourceSpans", [])
                          for ss in rs["scopeSpans"] for sp in ss["spans"]})
            return httpx.Response(200, json={"traces": [{"traceID": t} for t in ids]})
        if path.startswith("/api/traces/"):
            tid = path.rsplit("/", 1)[-1]
            batches, n = [], 0
            for rs in doc["otlp"]["traces"].get("resourceSpans", []):
                spans = []
                for ss in rs["scopeSpans"]:
                    for sp in ss["spans"]:
                        if sp["traceId"] != tid:
                            continue
                        n += 1
                        if split and n % 2 == 1:       # the other half went to the second Collector replica
                            continue
                        spans.append({**sp, "traceId": _b64(sp["traceId"]), "spanId": _b64(sp["spanId"]),
                                      **({"parentSpanId": _b64(sp["parentSpanId"])} if sp.get("parentSpanId")
                                         else {})})
                if spans:
                    batches.append({"resource": rs["resource"], "scopeSpans": [{"scope": {}, "spans": spans}]})
            return httpx.Response(200, json={"batches": batches})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def unreachable(calls: list | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request.url.path)
        raise httpx.ConnectError("connection refused", request=request)
    return httpx.MockTransport(handler)


def live(transport, clock=None, **overrides) -> LiveStackTelemetry:
    return LiveStackTelemetry(FixtureTelemetry(ROOT / "fixtures"), LiveSettings(**overrides),
                              clock=clock or FixedClock(), transport=transport)


def verdict(incident: dict) -> tuple:
    a = incident["attribution"]
    return incident["status"], a["decision"], a.get("object_kind"), a.get("object_name"), a.get("field")


def run_I(container) -> dict:
    main.c = container
    r = TestClient(main.app).post("/scenarios/I/run?reading=advanced")
    assert r.status_code == 200, r.text
    return r.json()["incident"]


@pytest.fixture(autouse=True)
def restore_main():
    original = main.c
    yield
    main.c = original


@pytest.fixture
def baseline():
    """Scenario I through the fixture adapter and rules reasoning: the reference answer."""
    return verdict(run_I(build(reasoning=RulesReasoning(), clock=FixedClock())))


# ------------------------------------------------------------------------------------------------ Section 19 swap


def test_config_only_telemetry_swap_runs_the_same_incident(monkeypatch, baseline):
    monkeypatch.setenv("REASONING_ADAPTER", "rules")
    monkeypatch.setenv("TELEMETRY_ADAPTER", "fixture")
    fixture_c = build(clock=FixedClock())
    assert fixture_c.telemetry_name == "fixture" and isinstance(fixture_c.telemetry_raw, FixtureTelemetry)
    assert verdict(run_I(fixture_c)) == baseline

    # Only configuration changes: the stack is not running, so live degrades to the labelled fixture fallback.
    monkeypatch.setenv("TELEMETRY_ADAPTER", "live")
    for name in ("PROMETHEUS_URL", "LOKI_URL", "TEMPO_URL"):
        monkeypatch.setenv(name, DOWN)
    monkeypatch.setenv("LIVE_TIMEOUT_SECONDS", "0.3")
    monkeypatch.setenv("LIVE_BREAKER_FAILURES", "1")
    live_c = build(clock=FixedClock())
    assert live_c.telemetry_name == "live" and isinstance(live_c.telemetry_raw, LiveStackTelemetry)
    assert verdict(run_I(live_c)) == baseline

    obs = TestClient(main.app).get("/platform/observability").json()
    assert obs["telemetry_adapter"] == "live"
    assert obs["degraded_mode"] is True and obs["degraded_label"].startswith("DEGRADED (read-only)")
    assert obs["telemetry"]["read_only"] is True
    assert {b["ok"] for b in obs["telemetry"]["backends"].values()} == {False}


def test_live_adapter_over_a_running_stack_matches_fixture_answer(baseline):
    calls: list[str] = []
    telemetry = live(fake_stack("I", calls=calls))
    inc = run_I(build(reasoning=RulesReasoning(), clock=FixedClock(), telemetry=telemetry))
    assert verdict(inc) == baseline
    assert {"/api/v1/query_range", "/loki/api/v1/query_range", "/api/search"} <= set(calls)
    status = telemetry.status()
    assert status["adapter"] == "live" and status["degraded_mode"] is False
    assert {b["source"] for b in status["backends"].values()} == {"live"}
    # one source per read, never live + fixture merged: counts equal the fixture's, not double
    fixtures = FixtureTelemetry(ROOT / "fixtures")
    for read in ("counters", "logs", "spans"):
        assert len(getattr(telemetry, read)("advanced/I")) == len(getattr(fixtures, read)("advanced/I")), read


def test_config_only_reasoning_swap_rules_vs_fault(monkeypatch, baseline):
    monkeypatch.setenv("TELEMETRY_ADAPTER", "fixture")
    monkeypatch.delenv("FAULT_ID", raising=False)
    outcomes = {}
    for adapter in ("rules", "fault"):
        monkeypatch.setenv("REASONING_ADAPTER", adapter)
        c = build(clock=FixedClock())
        assert c.reasoning_name == adapter
        inc = run_I(c)
        outcomes[adapter] = inc
        assert verdict(inc)[1:] == baseline[1:]  # attribution is code; fault routes status to NEEDS_REVIEW
        assert verdict(inc)[0] == ('NEEDS_REVIEW' if adapter == 'fault' else 'ATTRIBUTED')
    assert outcomes["rules"]["reasoning"]["accepted"] is True
    assert outcomes["fault"]["reasoning"]["accepted"] is False          # guardrails rejected the faulty output
    assert outcomes["fault"]["reasoning"]["adapter"].startswith("fault:")
    assert outcomes["fault"]["status"] != "RESOLVED"


# ------------------------------------------------------------------------------------------------ degraded mode


def test_unreachable_backends_degrade_labelled_without_crash_or_double_count():
    clock = MovingClock()
    calls: list[str] = []
    telemetry = live(unreachable(calls), clock, breaker_failures=1, breaker_reset_seconds=30, outage_seconds=90)
    fixtures = FixtureTelemetry(ROOT / "fixtures")
    assert len(telemetry.logs("advanced/I")) == len(fixtures.logs("advanced/I"))
    assert len(telemetry.spans("advanced/I")) == len(fixtures.spans("advanced/I"))
    assert len(telemetry.counters("advanced/I")) == len(fixtures.counters("advanced/I"))
    status = telemetry.status()
    assert status["degraded_mode"] is True and status["read_only"] is True and "DEGRADED" in status["label"]
    assert all("degraded" in b["source"] for b in status["backends"].values())
    kinds = {g.kind for g in telemetry.quality("advanced/I")}
    assert "backend_unreachable" in kinds and "collector_outage" not in kinds

    # breaker open: further reads do not touch the network
    clock.advance(5)
    before = len(calls)
    telemetry.probe()
    assert len(calls) == before and {b.state for b in telemetry.breakers.values()} == {"open"}

    # 90 s of continuous failure -> labelled outage, still serving the fallback
    clock.advance(100)
    telemetry.probe()                                  # half-open probe fails again
    gaps = {g.kind: g for g in telemetry.quality("advanced/I")}
    assert gaps["collector_outage"].severity == "critical"
    assert "read-only" in gaps["collector_outage"].detail


def test_empty_fallback_still_runs_incident_without_crash():
    telemetry = live(unreachable(), fallback="empty")
    assert telemetry.logs("advanced/I") == () and telemetry.spans("advanced/I") == ()
    main.c = build(reasoning=RulesReasoning(), clock=FixedClock(), telemetry=telemetry)
    client = TestClient(main.app)
    r = client.post("/scenarios/I/run?reading=advanced")
    assert r.status_code == 200, r.text                # no data is not an anomaly, and never a 500
    assert r.json()["incident"] is None
    obs = client.get("/platform/observability").json()
    assert obs["degraded_mode"] is True and obs["telemetry"]["fallback"] == "empty"


def test_backend_recovers_after_breaker_reset():
    clock = MovingClock()
    state = {"up": False}
    up = fake_stack("I")

    def handler(request: httpx.Request) -> httpx.Response:
        if not state["up"]:
            raise httpx.ConnectError("refused", request=request)
        return up.handle_request(request)

    telemetry = live(httpx.MockTransport(handler), clock, cache_seconds=0, breaker_failures=1,
                     breaker_reset_seconds=30)
    telemetry.logs("advanced/I")
    assert telemetry.degraded
    state["up"] = True
    clock.advance(31)
    telemetry.logs("advanced/I")
    assert not telemetry.degraded and telemetry.status()["backends"]["loki"]["source"] == "live"


# ------------------------------------------------------------------------------------------------ R7 quality gaps


def test_pipeline_faults_reported_as_quality_gaps():
    telemetry = live(fake_stack("I", split=True))
    gaps = {g.kind: g for g in telemetry.quality("advanced/I")}
    assert "split_tail_sampler" in gaps and gaps["split_tail_sampler"].trace_ids
    assert "dropped_exemplars" in gaps                 # stack Prometheus runs without exemplar storage
    complete = {g.kind for g in live(fake_stack("I")).quality("advanced/I")}
    assert "broken_traceparent" in complete            # scenario I: a CLIENT span lost its parent
    assert "split_tail_sampler" not in complete


def test_quality_engine_on_fixture_spans():
    spans = FixtureTelemetry(ROOT / "fixtures").spans("advanced/I")
    assert telemetry_quality.broken_propagation(spans) is not None
    assert telemetry_quality.split_sampling(spans) is None
    assert telemetry_quality.dropped_exemplars(None, None, 3) is None      # fixture mode: no claim
    error_trace = next(s.trace_id for s in spans if s.status_code == "ERROR")
    partial = [s for s in spans if not (s.trace_id == error_trace and not s.parent_span_id)]
    assert telemetry_quality.split_sampling(partial) is not None


def test_quality_endpoint():
    main.c = build(reasoning=RulesReasoning(), clock=FixedClock())
    body = TestClient(main.app).get("/platform/telemetry/quality?scenario_id=I&reading=advanced").json()
    assert body["telemetry_adapter"] == "fixture" and "broken_traceparent" in body["kinds"]
    assert TestClient(main.app).get("/platform/telemetry/quality?scenario_id=Z&reading=advanced").status_code == 404


# ------------------------------------------------------------------------------------------------ R13 meta-OTel


def test_meta_otel_emits_stage_tool_and_llm_spans():
    posted: list[tuple[str, dict]] = []

    def collector(request: httpx.Request) -> httpx.Response:
        posted.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    meta = MetaOtel("http://collector:4318", clock=FixedClock(), transport=httpx.MockTransport(collector))
    run_I(build(reasoning=RulesReasoning(), clock=FixedClock(), meta=meta))
    meta.heartbeat()                                   # flushes
    paths = {p for p, _ in posted}
    assert {"/v1/traces", "/v1/metrics"} <= paths
    spans = [sp for p, body in posted if p == "/v1/traces" for rs in body["resourceSpans"]
             for ss in rs["scopeSpans"] for sp in ss["spans"]]
    kinds = {next(a["value"]["stringValue"] for a in sp["attributes"] if a["key"] == "chabagan.kind"): sp
             for sp in spans}
    assert {"stage", "tool", "llm"} <= set(kinds)
    stage = next(sp for sp in spans if sp["name"] == "POST /scenarios/{scenario_id}/run")
    assert any(sp["traceId"] == stage["traceId"] and sp.get("parentSpanId") for sp in spans if sp is not stage)
    metrics = {m["name"] for p, body in posted if p == "/v1/metrics" for rm in body["resourceMetrics"]
               for sm in rm["scopeMetrics"] for m in sm["metrics"]}
    assert "chabagan_platform_heartbeat_timestamp_seconds" in metrics
    assert meta.status()["collector_ok"] is True and meta.status()["exported"] > 0


def test_meta_otel_collector_offline_is_safe_noop_and_labelled():
    clock = MovingClock()
    calls: list[str] = []
    meta = MetaOtel("http://collector:4318", clock=clock, transport=unreachable(calls), reset_seconds=30)
    main.c = build(reasoning=RulesReasoning(), clock=FixedClock(), meta=meta, platform_clock=clock)
    client = TestClient(main.app)
    assert client.post("/scenarios/I/run?reading=advanced").status_code == 200
    meta.heartbeat()
    assert meta.status()["collector_ok"] is False and meta.status()["dropped"] > 0
    attempts = len(calls)
    meta.heartbeat()                                   # breaker open: no network call, no exception
    assert len(calls) == attempts

    obs = client.get("/platform/observability").json()
    assert obs["telemetry_adapter"] == "fixture"
    assert obs["degraded_mode"] is True and "otel-collector" in obs["degraded_label"]
    assert obs["meta_otel"]["exporter"] == "no-op until Collector returns"
    assert obs["dead_mans_switch_ok"] is True           # the platform still beats locally
    sli = obs["platform_sli"]
    assert sli["total"] > 0 and 0 <= sli["good"] <= sli["total"] and sli["objective"] == 0.99
    assert {"stage", "tool", "llm"} <= set(sli["by_kind"])

    clock.advance(120)                                 # no beat for 120 s > dead_mans_switch_seconds (30)
    obs = client.get("/platform/observability").json()
    assert obs["dead_mans_switch_ok"] is False
    assert any(g["kind"] == "collector_outage" for g in obs["telemetry_quality_gaps"])


def test_platform_sli_counts_failures():
    meta = MetaOtel(None, enabled=False, clock=FixedClock())
    for ok in (True, True, True, False):
        with meta.span("x", "tool") as span:
            span.ok = ok
    with pytest.raises(RuntimeError):
        with meta.span("boom", "llm"):
            raise RuntimeError("provider down")
    sli = meta.platform_sli(0.99)
    assert (sli["good"], sli["total"]) == (3, 5) and sli["met"] is False
    assert meta.flush() is False and meta.status()["exporter"] == "disabled (no-op)"


# ------------------------------------------------------------------------------------------------ Section 19 boundary


def test_core_is_still_stdlib_only():
    architecture.test_core_imports_only_stdlib_and_itself()
    assert (architecture.CORE / "engines" / "telemetry_quality.py").is_file()
