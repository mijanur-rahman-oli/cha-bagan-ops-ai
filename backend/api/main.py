"""FastAPI driving adapter."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from backend.api.wiring import build
from backend.core.domain.config import ConfigError
from backend.core.domain.models import to_display
from backend.core.domain.serialize import to_jsonable
from backend.core.domain.state_machine import Incident, InvalidTransition
from backend.core.services.incident_service import UnknownRecord

app = FastAPI(title="CHA-BAGAN OPS AI", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])
c = build()


def _error(status: int, code: str, message: str, detail: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, "detail": detail}, status_code=status)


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


@app.exception_handler(InvalidTransition)
async def _transition(_: Request, exc: InvalidTransition) -> JSONResponse:
    return _error(409, "INVALID_TRANSITION", str(exc), f"current status {exc.current.value} retained")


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
    return f"{reading or c.reading}/{scenario_id.upper()}"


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
    body["history"] = to_jsonable(c.store.history(i.id))
    return body


def _slo_view(scenario: str | None, reading: str | None) -> dict[str, Any]:
    config = c.slo()
    indicators: dict[str, Any] = {}
    if scenario:
        for name, value in c.service.indicators(_ref(scenario, reading)).items():
            indicators[name] = {**to_jsonable(value), "firing_tiers": list(value.firing_tiers)}
    return {"source": c.slo.source(), "config": to_jsonable(config), "scenario": scenario, "indicators": indicators}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "instance": c.instance}


@app.get("/ready")
def ready() -> JSONResponse:
    checks = {"store": c.store.ping(), "fixtures": c.telemetry.available()}
    try:
        c.slo()
        checks["slo_config"] = True
    except (ConfigError, OSError):
        checks["slo_config"] = False
    ok = all(checks.values())
    return JSONResponse({"ready": ok, "checks": checks, "reasoning": c.reasoning_name, "instance": c.instance},
                        status_code=200 if ok else 503)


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


@app.put("/slo")
def put_slo(patch: SloPatch, scenario_id: str | None = None, reading: str | None = None) -> dict[str, Any]:
    data = patch.model_dump(exclude={"actor"}, exclude_none=True)
    try:
        c.slo.update(data)
    except KeyError:
        raise UnknownRecord("service", str(patch.service)) from None
    updated = c.service.recompute(patch.actor)
    return {**_slo_view(scenario_id, reading), "recomputed_incidents": [_summary(i) for i in updated]}


@app.post("/scenarios/{scenario_id}/run")
def run_scenario(scenario_id: str, reading: str | None = None, actor: str = "operator") -> dict[str, Any]:
    ref = _ref(scenario_id, reading)
    incident, replayed = c.service.run_scenario(ref, actor)
    if incident is None:
        return {"scenario": ref, "incident": None, "replayed": False, "message": "no anomaly detected"}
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


@app.get("/history/{entity_id}")
def history(entity_id: str) -> list[dict]:
    events = c.store.history(entity_id)
    if not events:
        raise UnknownRecord("entity", entity_id)
    return to_jsonable(events)
