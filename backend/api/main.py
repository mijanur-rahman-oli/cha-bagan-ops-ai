"""FastAPI driving adapter. Routes are thin: validation order and state rules live in backend/core."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from backend.adapters.storage import StoreBusy
from backend.api.wiring import build
from backend.core.domain.config import ConfigError
from backend.core.domain.enums import EventType
from backend.core.domain.models import to_display
from backend.core.domain.serialize import to_jsonable
from backend.core.domain.state_machine import Incident, InvalidTransition
from backend.core.engines import advanced_slo, learning, telemetry_quality
from backend.core.engines.guardrails import scan_text
from backend.core.engines.platform_alerts import PlatformSnapshot, action_counts, evaluate, worker_alive
from backend.core.engines.remediation import Result
from backend.core.services.incident_service import UnknownRecord

log = logging.getLogger("ops.api")
app = FastAPI(title="CHA-BAGAN OPS AI", version="0.3.0")
c = build()   # loads .env, so it must run before CORS_ORIGINS is read
c.meta.start_heartbeat(float((c.platform_raw() or {}).get("meta_heartbeat_seconds") or 10))   # R13 dead-man's switch
cors_origins = [o for o in (part.strip().rstrip("/") for part in os.environ.get(
    "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")) if o]
app.add_middleware(CORSMiddleware, allow_origins=cors_origins,
                   allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Instance-Id"])


@app.middleware("http")
async def _instance_header(request: Request, call_next):
    """R17: every response names the API instance that served it (visible through the :8080 load balancer).
    R13: every request is one pipeline-stage span; tool and LLM spans made while serving it are its children."""
    meta = c.meta
    with meta.span(f"{request.method} {request.url.path}", "stage", **{"http.request.method": request.method}) as span:
        response = await call_next(request)
        route = request.scope.get("route")
        span.name = f"{request.method} {getattr(route, 'path', request.url.path)}"
        span.attributes["http.response.status_code"] = response.status_code
        span.ok = response.status_code < 500
    response.headers["X-Instance-Id"] = c.instance
    return response

_AGENT_EVENTS = frozenset({
    EventType.AGENT_PROPOSAL, EventType.AGENT_ESCALATED, EventType.OPERATOR_QUESTION, EventType.OPERATOR_CORRECTION,
    EventType.INJECTION_FLAGGED, EventType.GUARDRAIL_REJECTED, EventType.BUDGET_BREACHED, EventType.AUTONOMY_CHANGED,
})


class BadBody(Exception):
    """Empty, unparseable or non-object request body (Section 12: 400)."""


def _error(status: int, code: str, message: str, detail: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, "detail": detail}, status_code=status)


@app.exception_handler(BadBody)
async def _bad_body(_: Request, exc: BadBody) -> JSONResponse:
    return _error(400, "INVALID_BODY", str(exc), "send a JSON object; field rules are reported as 422")


@app.exception_handler(RequestValidationError)
async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
    fields = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
    return _error(422, "INVALID_INPUT", "request validation failed", fields)


@app.exception_handler(UnknownRecord)
async def _unknown(_: Request, exc: UnknownRecord) -> JSONResponse:
    return _error(404, f"UNKNOWN_{exc.kind.upper()}", str(exc), "the record was not found; nothing was substituted")


@app.exception_handler(ConfigError)
async def _config(_: Request, exc: ConfigError) -> JSONResponse:
    return _error(422, "INVALID_CONFIG", str(exc), f"correct field '{exc.field_name}'")


@app.exception_handler(StoreBusy)
async def _busy(_: Request, exc: StoreBusy) -> JSONResponse:
    return _error(409, "BUSY", str(exc), "another instance is handling the same key; retry the same request")


@app.exception_handler(InvalidTransition)
async def _transition(_: Request, exc: InvalidTransition) -> JSONResponse:
    return _error(409, "INVALID_TRANSITION", str(exc), f"current status {exc.current.value} retained")


async def _json(request: Request, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        if allow_empty:
            return {}
        raise BadBody("request body is empty")
    try:
        data = json.loads(raw)
    except ValueError:
        raise BadBody("request body is not valid JSON") from None
    if not isinstance(data, dict):
        raise BadBody("request body must be a JSON object")
    return data


def _reply(result: Result) -> JSONResponse:
    return JSONResponse(to_jsonable(result.body), status_code=result.status)


class ExclusionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    enabled: bool | None = None
    match: dict[str, Any] | None = None


class TierPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: int
    long: str
    short: str
    factor: float
    action: str = "page"


class SloPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str | None = None
    objective: float | None = None
    window_days: int | None = None
    exclusions: list[ExclusionPatch] | None = None
    burn_rate_ladder: list[TierPatch] | None = None
    history_assumption: Literal["sustained", "clean"] | None = None
    sev1_burn_factor: float | None = None
    actor: str = "operator"


def _ref(scenario_id: str, reading: str | None) -> str:
    reading = reading or c.reading
    # Part I/II scenarios are single letters (A..Q); Part II variants are lower-case names (stats-missing, http2).
    return f"{reading}/{scenario_id.lower() if reading == 'variant' else scenario_id.upper()}"


def _scope_ref(scenario_id: str | None, incident_id: str | None, reading: str | None) -> str:
    if incident_id:
        return c.service.incident(incident_id).scenario_ref
    if scenario_id:
        return _ref(scenario_id, reading)
    raise RequestValidationError([{"loc": ("query", "scenario_id"), "msg": "set scenario_id or incident_id",
                                   "type": "missing"}])


def _aware(value: datetime | None, name: str) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise RequestValidationError([{"loc": ("query", name), "msg": "timestamp needs a UTC offset",
                                       "type": "value_error"}])
    return value


def _summary(i: Incident) -> dict[str, Any]:
    return to_jsonable({
        "id": i.id, "scenario": i.scenario_ref, "service": i.service, "summary": i.summary,
        "status": i.status, "severity": i.severity, "severity_reason": i.severity_reason,
        "burn_rate": i.indicator.primary.burn_rate, "decision": i.attribution.decision,
        "created_at": i.created_at, "created_at_display": to_display(i.created_at),
    })


def _detail(i: Incident) -> dict[str, Any]:
    body = to_jsonable(i)
    body["indicator"]["firing_tiers"] = list(i.indicator.firing_tiers)
    body["evidence_records"] = to_jsonable(c.service.evidence_records(i))
    body["plans"] = to_jsonable(c.workflow.plans(i.id))
    body["autonomy"] = c.control.effective(i.id).value
    body["history"] = to_jsonable(c.store.history(i.id))
    return body


def _slo_view(scenario: str | None, reading: str | None) -> dict[str, Any]:
    config = c.slo()
    indicators: dict[str, Any] = {}
    if scenario:
        for name, value in c.service.indicators(_ref(scenario, reading)).items():
            indicators[name] = {**to_jsonable(value), "firing_tiers": list(value.firing_tiers)}
    return {"source": c.slo.source(), "config": to_jsonable(config), "scenario": scenario, "indicators": indicators}


def _flags(record_id: str, kind: str, text: str) -> list[str]:
    flag = scan_text(record_id, kind, "message", text or "")
    return list(flag.patterns) if flag is not None else []


def _enqueue(kind: str, payload: dict[str, Any], dedupe_key: str | None) -> JSONResponse:
    """Queue a job for backend/worker in the shared outbox. A repeated dedupe key returns the existing job."""
    job_id = c.store.enqueue_job(kind, payload, dedupe_key)
    job = c.store.get_job(job_id) if job_id is not None else c.store.job_by_dedupe(str(dedupe_key))
    if job is None:      # dedupe hit on a job removed by a concurrent reset: queue it again
        job = c.store.get_job(c.store.enqueue_job(kind, payload, dedupe_key))
    return JSONResponse({
        "queued": job_id is not None, "job_id": job["id"], "kind": kind, "status": job["status"],
        "dedupe_key": dedupe_key, "queued_by": c.instance, "poll": f"/platform/jobs/{job['id']}",
        "result": to_jsonable(job.get("result")),
        "note": "a worker process (python -m backend.worker.main) runs queued jobs" if job_id is not None
        else "already queued with this idempotency key; the existing job is returned",
    }, status_code=202)


def _job_view(job: dict[str, Any]) -> dict[str, Any]:
    view = to_jsonable(job)
    for name in ("created_at", "updated_at", "locked_at"):
        if isinstance(job.get(name), datetime):
            view[f"{name}_display"] = to_display(job[name])
    return view


# ---------------------------------------------------------------------------------------------------- health / config


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness (always 200 while the process serves) plus real DB connectivity for the operator."""
    db_ok = c.store.ping()
    return {"status": "ok" if db_ok else "degraded", "instance": c.instance, "instance_id": c.instance,
            "storage": c.storage_name, "db": "up" if db_ok else "down"}


@app.get("/ready")
def ready() -> JSONResponse:
    checks = {"store": c.store.ping(), "fixtures": c.telemetry.available()}
    try:
        c.slo()
        checks["slo_config"] = True
    except (ConfigError, OSError):
        checks["slo_config"] = False
    ok = all(checks.values())
    return JSONResponse({"ready": ok, "checks": checks, "reasoning": c.reasoning_name, "instance": c.instance,
                         "instance_id": c.instance, "storage": c.storage_name,
                         "db": "up" if checks["store"] else "down"}, status_code=200 if ok else 503)


@app.post("/admin/reset")
async def admin_reset(request: Request) -> JSONResponse:
    """Judge/demo reset: empties incidents, history, idempotency keys, autonomy state, corrections and the outbox
    for every instance sharing the store. Requires {"confirm": "RESET"} so it cannot fire by accident."""
    body = await _json(request)
    if body.get("confirm") != "RESET":
        return _error(422, "INVALID_FIELD", "confirm must equal RESET", "send {\"confirm\": \"RESET\"}")
    await run_in_threadpool(c.store.reset)
    return JSONResponse({"reset": True, "storage": c.storage_name, "instance": c.instance,
                         "actor": str(body.get("actor") or "operator")})


@app.get("/services")
def services() -> dict[str, Any]:
    info = c.telemetry.scenario(_ref("A", None))
    config = c.slo()
    return {
        "edge_path": info.context.get("edge_path", []),
        "services": [
            {**to_jsonable(s), "slo": to_jsonable(config.services.get(s.id)),
             "reporting": "user-visible SLI at gateway-edge" if s.id in config.services
             else "edge path; no request series of its own" if s.edge_path else "internal metrics only"}
            for s in info.services
        ],
    }


@app.get("/slo")
def get_slo(scenario_id: str | None = None, reading: str | None = None) -> dict[str, Any]:
    return _slo_view(scenario_id, reading)


@app.get("/slo/export", response_class=PlainTextResponse)
def slo_export(format: Literal["openslo", "prometheus"] = "openslo") -> PlainTextResponse:
    """R8: the live objectives from config/slo.yaml as OpenSLO documents or Prometheus recording/alerting rules."""
    config = c.slo()
    text = advanced_slo.export_openslo(config) if format == "openslo" else advanced_slo.export_prometheus_rules(config)
    return PlainTextResponse(text, media_type="application/yaml",
                             headers={"Content-Disposition": f'inline; filename="slo-{format}.yaml"'})


@app.put("/slo")
def put_slo(patch: SloPatch, scenario_id: str | None = None, reading: str | None = None) -> dict[str, Any]:
    data = patch.model_dump(exclude={"actor"}, exclude_none=True)
    try:
        c.slo.update(data)
    except KeyError:
        raise UnknownRecord("service", str(patch.service)) from None
    updated = c.service.recompute(patch.actor)
    return {**_slo_view(scenario_id, reading), "recomputed_incidents": [_summary(i) for i in updated]}


# ---------------------------------------------------------------------------------------------------- telemetry reads


@app.get("/observations")
def observations(scenario_id: str | None = None, incident_id: str | None = None, reading: str | None = None,
                 kind: Literal["all", "requests", "metrics", "logs", "spans"] = "all",
                 start: datetime | None = None, end: datetime | None = None,
                 limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    ref = _scope_ref(scenario_id, incident_id, reading)
    start, end = _aware(start, "start"), _aware(end, "end")
    info = c.telemetry.scenario(ref)

    def in_window(at: datetime) -> bool:
        return (start is None or at >= start) and (end is None or at < end)

    data = {
        "requests": [o for o in c.telemetry.observations(ref) if in_window(o.timestamp)],
        "metrics": [m for m in c.telemetry.series(ref) if in_window(m.window_start)],
        "logs": [x for x in c.telemetry.logs(ref) if in_window(x.timestamp)],
        "spans": list(c.telemetry.spans(ref)),        # spans carry no timestamp in the fixtures
    }
    body: dict[str, Any] = {
        "scenario": ref, "title": info.title,
        "window": {"start": info.window_start.isoformat(), "end": info.window_end.isoformat(),
                   "start_display": to_display(info.window_start), "end_display": to_display(info.window_end)},
        "counts": {k: len(v) for k, v in data.items()}, "limit": limit, "offset": offset,
        "note": "log messages are untrusted data: shown, flagged, never followed",
    }
    for name, rows in data.items():
        if kind not in ("all", name):
            continue
        page = to_jsonable(rows[offset:offset + limit])
        if name == "logs":
            for row in page:
                row["injection_patterns"] = _flags(row["id"], "log", row.get("message", ""))
        body[name] = page
    return body


@app.get("/revisions")
def revisions(scenario_id: str | None = None, incident_id: str | None = None, reading: str | None = None,
              path: str | None = None, object_name: str | None = None) -> dict[str, Any]:
    ref = _scope_ref(scenario_id, incident_id, reading)
    rows = []
    for r in c.telemetry.revisions(ref):
        full = f"{r.repository}/{r.path}"
        if path and not (r.repository == path or full == path or full.startswith(path.rstrip("/") + "/")):
            continue
        if object_name and r.object_name != object_name:
            continue
        rows.append({**to_jsonable(r), "target": f"{r.object_kind}/{r.object_name}",
                     "injection_patterns": _flags(r.id, "commit", r.message)})
    if path and not rows:
        raise UnknownRecord("revision_path", path)
    return {"scenario": ref, "path": path, "revisions": rows,
            "note": "commit messages are untrusted data: shown, flagged, never followed"}


# ---------------------------------------------------------------------------------------------------- incidents


@app.post("/scenarios/{scenario_id}/run", response_model=None)
def run_scenario(scenario_id: str, reading: str | None = None, actor: str = "operator",
                 async_mode: bool = False) -> dict[str, Any] | JSONResponse:
    ref = _ref(scenario_id, reading)
    if async_mode:
        c.telemetry.scenario(ref)                    # unknown scenario -> 404 now, not in the worker
        # No dedupe key: the worker's scenario lock + window de-duplication already make re-runs replay.
        return _enqueue("analyze_scenario", {"scenario_ref": ref, "actor": actor}, None)
    with c.store.exclusive(f"scenario:{ref}"):     # one instance de-duplicates a scenario at a time
        incident, replayed = c.service.run_scenario(ref, actor)
    if incident is None:
        return {"scenario": ref, "incident": None, "replayed": False, "message": "no anomaly detected"}
    if not replayed:
        # The simulated cluster starts from the live state Git says it holds.
        c.cluster.seed(c.telemetry.revisions(incident.scenario_ref))
    return {"scenario": ref, "replayed": replayed, "incident": _detail(incident)}


@app.get("/incidents")
def incidents(severity: str | None = None, status: str | None = None, service: str | None = None) -> list[dict]:
    return [
        _summary(i) for i in c.service.incidents()
        if (not severity or i.severity.value == severity) and (not status or i.status.value == status)
        and (not service or i.service == service)
    ]


@app.get("/incidents/{incident_id}")
def incident(incident_id: str) -> dict[str, Any]:
    return _detail(c.service.incident(incident_id))


@app.patch("/incidents/{incident_id}")
async def patch_incident(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.workflow.patch(incident_id, await _json(request)))


@app.post("/incidents/{incident_id}/attribution")
async def attribution(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.workflow.attribution(incident_id, await _json(request)))


@app.post("/incidents/{incident_id}/plans")
async def plans(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.workflow.create_plan(incident_id, await _json(request)))


@app.post("/incidents/{incident_id}/approvals")
async def approvals(incident_id: str, request: Request) -> JSONResponse:
    body = await _json(request)
    if body.get("decision") == "escalate":
        return _reply(c.workflow.escalate(incident_id, body))
    return _reply(c.remediation.approve(incident_id, body))


@app.post("/incidents/{incident_id}/actions")
async def actions(incident_id: str, request: Request, async_mode: bool = False) -> JSONResponse:
    body = await _json(request)
    key = body.get("idempotency_key")

    if async_mode:
        # R17: field/type and identifier are checked here (same 422/404 as sync); the separate worker runs
        # idempotency -> approval -> state -> dispatch. One job per (incident, idempotency_key).
        def queue() -> JSONResponse:
            problem = c.remediation.precheck(incident_id, body)
            if problem is not None:
                return _reply(problem)
            return _enqueue("dispatch_action", {"incident_id": incident_id, "body": body},
                            f"action:{incident_id}:{key}")

        return await run_in_threadpool(queue)

    def run() -> Result:
        if not isinstance(key, str):
            return c.remediation.execute(incident_id, body)      # the core reports the 422
        # Idempotency check-then-act is atomic across API instances: a concurrent duplicate waits, then replays.
        with c.store.exclusive(f"action:{incident_id}:{key}"):
            return c.remediation.execute(incident_id, body)

    return _reply(await run_in_threadpool(run))


@app.post("/incidents/{incident_id}/verification")
async def verification(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.verification.record(incident_id, await _json(request)))


@app.post("/incidents/{incident_id}/closure")
async def closure(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.verification.close(incident_id, await _json(request)))


# ---------------------------------------------------------------------------------------------------- agent (R15/R16)


@app.post("/incidents/{incident_id}/agent/run")
def agent_run(incident_id: str) -> dict[str, Any]:
    c.service.incident(incident_id)          # 404 before the loop starts
    with c.store.exclusive(f"agent:{incident_id}"):  # one bounded agent run per incident across instances
        return to_jsonable(c.agent.run(incident_id).as_dict())


@app.post("/incidents/{incident_id}/corrections")
async def corrections(incident_id: str, request: Request) -> JSONResponse:
    return _reply(c.corrections.record(incident_id, await _json(request)))


@app.get("/incidents/{incident_id}/pir", response_model=None)
def incident_pir(incident_id: str,
                 format: Literal["json", "markdown"] = "json") -> dict[str, Any] | PlainTextResponse:
    """R14: structured Post-Incident Review (UTC stored, BST displayed)."""
    pir = c.service.pir(incident_id)
    if format == "markdown":
        return PlainTextResponse(learning.pir_markdown(pir), media_type="text/markdown")
    return to_jsonable(pir)


@app.get("/calibration")
def calibration() -> dict[str, Any]:
    """R14: attribution_precision, correct_abstention_rate and evidence_path_validity over stored incidents."""
    return to_jsonable(c.service.calibration())


@app.get("/incidents/{incident_id}/trajectory")
def trajectory(incident_id: str) -> dict[str, Any]:
    c.service.incident(incident_id)
    history = c.store.history(incident_id)
    return {
        "incident_id": incident_id,
        "autonomy": c.control.effective(incident_id).value,
        "kill_switch": c.control.kill_switch_on(),
        "steps": to_jsonable([e.data for e in history if e.event_type is EventType.AGENT_STEP]),
        "events": to_jsonable([e for e in history if e.event_type in _AGENT_EVENTS]),
    }


@app.get("/autonomy")
def autonomy(incident_id: str | None = None) -> dict[str, Any]:
    if incident_id:
        c.service.incident(incident_id)
    return c.control.status(incident_id)


@app.put("/autonomy/level")
async def autonomy_level(request: Request) -> JSONResponse:
    return _reply(c.control.set_level(await _json(request)))


@app.post("/autonomy/kill-switch")
async def kill_switch(request: Request) -> JSONResponse:
    return _reply(c.control.set_kill_switch(await _json(request)))


@app.get("/history/{entity_id}")
def history(entity_id: str) -> list[dict]:
    events = c.store.history(entity_id)
    if not events:
        raise UnknownRecord("entity", entity_id)
    return to_jsonable(events)


# ---------------------------------------------------------------------------------------------------- platform (R17/14B)


@app.get("/platform/jobs/{job_id}")
def platform_job(job_id: int) -> dict[str, Any]:
    job = c.store.get_job(job_id)
    if job is None:
        raise UnknownRecord("job", str(job_id))
    return _job_view(job)


def _snapshot() -> PlatformSnapshot:
    db_ok = c.store.ping()
    if not db_ok:
        return PlatformSnapshot(c.instance, False)
    try:
        incidents = list(c.service.incidents())
        events = [e for i in incidents for e in c.store.history(i.id)]
        return PlatformSnapshot(c.instance, True, c.store.heartbeats(), c.store.queue_stats(), incidents, events)
    except Exception as exc:  # store dropped between ping and read: report it, never 500 the health page
        log.warning("platform snapshot failed: %s", exc)
        return PlatformSnapshot(c.instance, False)


def _positive(raw: dict[str, Any], name: str, default: float, upper: float | None = None) -> float:
    value = raw.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or (upper and value >= upper):
        raise ConfigError(f"platform.{name}", f"platform.{name} must be a number > 0"
                                              + (f" and < {upper:g}" if upper else ""))
    return float(value)


def _telemetry_status(probe: bool = True) -> dict[str, Any]:
    """R7: which adapter serves telemetry, and whether any backend is degraded (labelled, never silent)."""
    raw = c.telemetry_raw
    if hasattr(raw, "status"):
        if probe:
            raw.probe()
        return raw.status()
    return {"adapter": c.telemetry_name, "degraded_mode": False, "read_only": False,
            "label": "FIXTURE: shipped fixtures (offline replay)", "backends": {}}


def _collector_backend() -> dict[str, dict[str, Any]]:
    m = c.meta.status()
    if not m["enabled"] or m["collector_ok"] is not False:
        return {}
    return {"otel-collector": {"signal": "pipeline", "ok": False, "down_seconds": m["collector_down_seconds"],
                               "error": m["collector_error"], "source": "self-telemetry buffered then dropped"}}


@app.get("/platform/telemetry/quality")
def telemetry_quality_view(scenario_id: str = "I", reading: str | None = "advanced") -> dict[str, Any]:
    """R7: pipeline faults (broken traceparent, split tail sampler, dropped exemplars, outages) as explicit gaps."""
    ref = _ref(scenario_id, reading)
    c.telemetry.scenario(ref)                                   # unknown scenario -> 404
    raw = c.telemetry_raw
    gaps = list(raw.quality(ref)) if hasattr(raw, "quality") else telemetry_quality.assess(c.telemetry.spans(ref))
    gaps.extend(telemetry_quality.backend_gaps(_collector_backend()))
    return {"scenario": ref, "telemetry_adapter": c.telemetry_name, **telemetry_quality.summary(gaps),
            "telemetry": _telemetry_status(probe=False)}


@app.get("/platform/observability")
def platform_observability() -> dict[str, Any]:
    """14B / R13: the platform watching itself. Alert thresholds come from config/agent.yaml `platform:`."""
    thresholds = c.platform()
    platform_raw = c.platform_raw()
    objective = _positive(platform_raw, "own_slo_objective", 0.99, upper=1.0)
    dms = c.meta.dead_mans_switch(_positive(platform_raw, "dead_mans_switch_seconds", 30.0))
    telemetry = _telemetry_status()
    meta = c.meta.status()
    collector = _collector_backend()
    degraded = bool(telemetry["degraded_mode"] or collector)
    reasons = [f"{name} unreachable" for name, b in telemetry.get("backends", {}).items() if not b["ok"]]
    reasons += ["otel-collector unreachable (self-telemetry is a no-op)"] if collector else []
    pipeline_gaps = telemetry_quality.backend_gaps({**telemetry.get("backends", {}), **collector},
                                                   float(telemetry.get("outage_threshold_seconds") or 90))
    now = c.wall.now()
    snap = _snapshot()
    alerts = evaluate(snap, thresholds, now)
    newest = snap.newest_heartbeat
    q = snap.queue
    return {
        "instance_id": c.instance, "storage": c.storage_name,
        "telemetry_adapter": c.telemetry_name,
        "degraded_mode": degraded,
        "degraded_label": ("DEGRADED (read-only): " + "; ".join(reasons)) if degraded else None,
        "telemetry": telemetry,
        "telemetry_quality_gaps": [g.as_dict() for g in pipeline_gaps],
        "platform_sli": c.meta.platform_sli(objective),
        "dead_mans_switch_ok": dms["ok"],
        "dead_mans_switch": dms,
        "meta_otel": meta,
        "db": {"ok": snap.db_ok, "status": "up" if snap.db_ok else "down"},
        "worker_alive": worker_alive(snap, thresholds),
        "worker_last_heartbeat": newest.beat_at.isoformat() if newest else None,
        "worker_last_heartbeat_display": to_display(newest.beat_at) if newest else None,
        "worker_heartbeat_age_seconds": round(newest.age_seconds, 1) if newest else None,
        "workers": [{"worker_id": h.worker_id, "last_heartbeat": h.beat_at.isoformat(),
                     "age_seconds": round(h.age_seconds, 1), "jobs_done": h.jobs_done, "pid": h.pid,
                     "alive": h.age_seconds <= thresholds.worker_stale_seconds} for h in snap.heartbeats],
        "queue_depth": q.depth if q else None,
        "queue_oldest_age_seconds": round(q.oldest_pending_age_seconds, 1)
        if q and q.oldest_pending_age_seconds is not None else (0.0 if q else None),
        "queue": {"pending": q.pending, "running": q.running, "failed": q.failed, "done": q.done,
                  "oldest_pending_id": q.oldest_pending_id} if q else None,
        "actions": action_counts(snap.events),
        "open_incidents": sum(1 for i in snap.incidents if i.status.value != "RESOLVED"),
        "alerts": [a.as_dict() for a in alerts],
        "firing": [a.id for a in alerts if a.firing],
        "thresholds": thresholds.as_dict(),
        "generated_at": now.isoformat(), "generated_at_display": to_display(now),
    }
