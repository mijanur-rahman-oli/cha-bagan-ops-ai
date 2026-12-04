"""MetricsQuery, LogQuery, TraceQuery and ChangeEvent over the shipped fixtures.

A scenario ref is "<reading>/<id>":
- "corrected/A", "part1/A"      Part I compact fixtures (A-H)
- "advanced/I" ... "advanced/Q"  Part II 72 h fixtures (counters + OTLP/JSON + four change sources)
- "variant/stats-missing"        Part II variants under fixtures/advanced/variants/
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from backend.core.domain.models import (
    AdvancedWindow, ChangeRecord, ConfigRevision, CounterSeries, LogLine, MetricSeries, Observation, ScenarioInfo,
    Service, TraceSpan, to_utc,
)
from backend.core.services.incident_service import UnknownRecord

FOLDERS = {"corrected": "corrected", "part1": ".", "advanced": "advanced", "variant": "advanced/variants"}
SCENARIO_IDS = tuple("ABCDEFGH")
_ADVANCED_ID = re.compile(r"^[A-Z]$")
_VARIANT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

# OTLP SpanKind numbers -> names used by TraceSpan.span_kind
_SPAN_KINDS = {0: "UNSPECIFIED", 1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}
_STATUS = {0: "UNSET", 1: "OK", 2: "ERROR"}
# Git paths "<dir>/<name>.yaml" -> Kubernetes kind
_KINDS = {"destinationrules": "DestinationRule", "virtualservices": "VirtualService", "deployments": "Deployment",
          "configmaps": "ConfigMap", "services": "Service", "peerauthentications": "PeerAuthentication",
          "envoyfilters": "EnvoyFilter", "sidecars": "Sidecar", "hpas": "HorizontalPodAutoscaler"}
_READ_ONLY_VERBS = frozenset({"get", "list", "watch"})


@dataclass(frozen=True)
class _Loaded:
    info: ScenarioInfo
    observations: tuple[Observation, ...]
    series: tuple[MetricSeries, ...]
    logs: tuple[LogLine, ...]
    spans: tuple[TraceSpan, ...]
    revisions: tuple[ConfigRevision, ...]
    counters: tuple[CounterSeries, ...] = ()
    changes: tuple[ChangeRecord, ...] = ()


# ------------------------------------------------------------------------------------------------ Part I (compact)


def _revision(raw: dict[str, Any]) -> ConfigRevision:
    data = dict(raw)
    for key in ("committed_at", "merged_at", "synced_at"):
        if data.get(key):
            data[key] = to_utc(data[key])
    known = ConfigRevision.__dataclass_fields__
    return ConfigRevision(**{k: v for k, v in data.items() if k in known})


def _applied_remediation(context: dict[str, Any], revisions: list[ConfigRevision]) -> ConfigRevision | None:
    """An already-applied remediation is a change to live state, so it enters the change history."""
    attempt = context.get("remediation_attempt")
    if not attempt:
        return None
    kind, name = attempt["target"].split("/", 1)
    history = sorted((r for r in revisions if r.object_kind == kind and r.object_name == name),
                     key=lambda r: r.committed_at)
    if not history:
        return None
    last = history[-1]
    at = to_utc(attempt["at"])
    return ConfigRevision(
        "ACT-" + attempt["action"], last.repository, last.path, kind, name, last.field, last.current_value,
        str(attempt["applied_value"]), f"remediation:{attempt['action']}@{attempt['at']}", "platform-remediation",
        at, attempt.get("note", ""), False, source="remediation",
    )


def decode(raw: dict[str, Any], ref: str, reading: str) -> _Loaded:
    start = to_utc(raw["window"]["start"])
    columns = raw["request_observations"]["columns"]
    observations = []
    for number, row in enumerate(raw["request_observations"]["rows"], start=1):
        item = dict(zip(columns, row))
        item["timestamp"] = start + timedelta(seconds=item["timestamp"])
        observations.append(Observation(id=f"REQ-{number:05d}", **item))
    context = raw.get("context", {})
    revisions = [_revision(r) for r in raw.get("config_revisions", [])]
    applied = _applied_remediation(context, revisions)
    if applied:
        revisions.append(applied)
    info = ScenarioInfo(
        ref, raw["scenario"], raw["title"], reading, start, to_utc(raw["window"]["end"]),
        tuple(Service(s["id"], s["owner"], s["edge_path"]) for s in context.get("services", [])), context,
    )
    log_fields = LogLine.__dataclass_fields__
    return _Loaded(
        info,
        tuple(observations),
        tuple(MetricSeries(m["id"], m["name"], m.get("labels", {}), to_utc(m["window_start"]),
                           to_utc(m["window_end"]), m["value"]) for m in raw.get("metric_series", [])),
        tuple(LogLine(**{**{k: v for k, v in line.items() if k in log_fields},
                         "timestamp": to_utc(line["timestamp"])}) for line in raw.get("log_lines", [])),
        tuple(TraceSpan(**s) for s in raw.get("trace_spans", [])),
        tuple(revisions),
    )


# ------------------------------------------------------------------------------------------------ Part II (advanced)


def _nano(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value) / 1e9, tz=timezone.utc)


def _attr_value(value: dict[str, Any]) -> Any:
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in value:
            return value[key]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return value["intValue"]
    if "arrayValue" in value:
        return [_attr_value(v) for v in value["arrayValue"].get("values", [])]
    return None


def _attrs(items: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {a["key"]: _attr_value(a.get("value") or {}) for a in items or [] if "key" in a}


def _resource_service(resource: dict[str, Any]) -> str:
    return str(_attrs(resource.get("attributes")).get("service.name") or "unknown")


def _spans(otlp: dict[str, Any]) -> tuple[TraceSpan, ...]:
    out: list[TraceSpan] = []
    for rs in otlp.get("resourceSpans", []) or []:
        service = _resource_service(rs.get("resource") or {})
        for ss in rs.get("scopeSpans", []) or []:
            for sp in ss.get("spans", []) or []:
                attrs = _attrs(sp.get("attributes"))
                # Envoy writes http.status_code, the stable SDK http.response.status_code: one name for the core.
                status = attrs.get("http.response.status_code", attrs.get("http.status_code"))
                begin, end = _nano(sp["startTimeUnixNano"]), _nano(sp["endTimeUnixNano"])
                attrs.update({
                    "name": sp.get("name", ""),
                    "http.status": int(status) if isinstance(status, (int, str)) and str(status).isdigit() else None,
                    "start": begin.isoformat(),
                    "duration_ms": round((end - begin).total_seconds() * 1000.0, 3),
                })
                out.append(TraceSpan(
                    f"SPAN-{len(out) + 1:04d}", sp.get("traceId", ""), sp.get("spanId", ""),
                    sp.get("parentSpanId") or None, service, _SPAN_KINDS.get(int(sp.get("kind", 0)), "UNSPECIFIED"),
                    _STATUS.get(int((sp.get("status") or {}).get("code", 0)), "UNSET"), attrs,
                ))
    return tuple(out)


def _logs(otlp: dict[str, Any]) -> tuple[LogLine, ...]:
    out: list[LogLine] = []
    for rl in otlp.get("resourceLogs", []) or []:
        service = _resource_service(rl.get("resource") or {})
        for sl in rl.get("scopeLogs", []) or []:
            for rec in sl.get("logRecords", []) or []:
                attrs = _attrs(rec.get("attributes"))
                body = _attr_value(rec.get("body") or {})
                out.append(LogLine(
                    f"LOG-{len(out) + 1:04d}", _nano(rec.get("timeUnixNano", 0)), service,
                    str(rec.get("severityText") or ""), str(body if body is not None else ""),
                    rec.get("traceId") or None,
                    response_flags=str(attrs.get("response_flags") or ""),
                    upstream_cluster=attrs.get("upstream_cluster"),
                    request_id=attrs.get("x-request-id") or attrs.get("request_id") or attrs.get("http.request.id"),
                    reporter=str(attrs.get("reporter") or ""),
                    attributes=attrs,
                ))
    return tuple(out)


def _counters(raw: list[dict[str, Any]]) -> tuple[CounterSeries, ...]:
    return tuple(
        CounterSeries(f"CTR-{n:03d}", c["name"], dict(c.get("labels") or {}), str(c.get("type") or "counter"),
                      tuple(None if v is None else float(v) for v in c.get("values", [])))
        for n, c in enumerate(raw, start=1)
    )


def _git_object(path: str) -> tuple[str, str]:
    folder, _, file = (path or "").rpartition("/")
    name = file.rsplit(".", 1)[0] if file else ""
    if not folder or not name:
        return "Unknown", path or "unknown"
    base = folder.rsplit("/", 1)[-1]
    return _KINDS.get(base, base[:1].upper() + base[1:]), name


def _change(n: int, e: dict[str, Any]) -> ChangeRecord:
    source = str(e.get("source") or "unknown")
    at = to_utc(e["at"])
    cid = f"CHG-{source.upper().replace('_', '-')}-{n:02d}"
    raw = {k: v for k, v in e.items() if k != "message"}
    if source == "git":
        kind, name = _git_object(str(e.get("path") or ""))
        return ChangeRecord(cid, source, at, kind, name, e.get("field"), _text(e.get("previous")),
                            _text(e.get("current")), str(e.get("author") or "unknown"),
                            mutating=True,  # a commit is a change even when history no longer says what it did
                            message=str(e.get("message") or ""), merged_by=e.get("merged_by"),
                            signed=e.get("signed"), revision=e.get("sha"), raw=raw)
    if source == "gitops":
        ok = str(e.get("result", "Succeeded")).lower() == "succeeded"
        image = e.get("image")
        if image:
            workload, _, tag = str(image).partition(":")
            return ChangeRecord(cid, source, at, "Deployment", workload, "spec.template.spec.containers[].image",
                                None, tag or str(image), str(e.get("initiated_by") or e.get("controller") or ""),
                                mutating=ok, revision=e.get("revision"), raw=raw)
        return ChangeRecord(cid, source, at, "Application", str(e.get("app") or "unknown"), None, None, None,
                            str(e.get("initiated_by") or e.get("controller") or ""), mutating=ok,
                            revision=e.get("revision"), raw=raw)
    if source == "k8s_audit":
        kind, _, name = str(e.get("resource") or "unknown/unknown").partition("/")
        verb = str(e.get("verb") or "").lower()
        return ChangeRecord(cid, source, at, _KINDS.get(kind.lower() + "s", kind[:1].upper() + kind[1:]),
                            name or "unknown", e.get("field"), _text(e.get("previous")), _text(e.get("current")),
                            str(e.get("user") or "unknown"), mutating=verb not in _READ_ONLY_VERBS,
                            message=str(e.get("note") or ""), raw=raw)
    if source == "feature_flag":
        return ChangeRecord(cid, source, at, "FeatureFlag", str(e.get("flag") or "unknown"), "state",
                            _text(e.get("previous")), _text(e.get("current")), str(e.get("actor") or "unknown"),
                            mutating=e.get("previous") != e.get("current"), raw=raw)
    return ChangeRecord(cid, source, at, "Unknown", "unknown", None, None, None, "unknown", mutating=False, raw=raw)


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _as_revision(c: ChangeRecord) -> ConfigRevision | None:
    """Mutating changes with a known field, in the Part I shape the remediation and safety engines read."""
    if not c.mutating or not c.field:
        return None
    repo = str(c.raw.get("repo") or c.source)
    path = str(c.raw.get("path") or c.raw.get("resource") or c.raw.get("flag") or c.target)
    return ConfigRevision(c.id, repo, path, c.object_kind, c.object_name, c.field, c.previous_value or "",
                          c.current_value or "", c.revision or c.id, c.actor, c.at, c.message,
                          bool(c.raw.get("is_emergency", False)), source=c.source)


def decode_advanced(raw: dict[str, Any], ref: str, reading: str) -> _Loaded:
    w = raw["window"]
    start, end = to_utc(w["start"]), to_utc(w["end"])
    step = int(w.get("step_seconds", 60))
    points = int(w.get("points") or int((end - start).total_seconds() // step))
    otlp = raw.get("otlp") or {}
    changes = tuple(_change(n, e) for n, e in enumerate(
        sorted(raw.get("change_events", []), key=lambda e: to_utc(e["at"])), start=1))
    info = ScenarioInfo(ref, str(raw.get("scenario") or ref.rsplit("/", 1)[-1]), str(raw.get("title") or ""),
                        reading, start, end, (), dict(raw.get("context") or {}),
                        AdvancedWindow(start, end, step, points))
    return _Loaded(info, (), (), _logs(otlp.get("logs") or {}), _spans(otlp.get("traces") or {}),
                   tuple(r for r in (_as_revision(c) for c in changes) if r is not None),
                   _counters(raw.get("counters", [])), changes)


# ------------------------------------------------------------------------------------------------ adapter


class FixtureTelemetry:
    def __init__(self, fixtures_dir: Path) -> None:
        self._root = Path(fixtures_dir)
        self._cache: dict[str, _Loaded] = {}

    def _path(self, reading: str, sid: str) -> Path | None:
        if reading in ("corrected", "part1"):
            return self._root / FOLDERS[reading] / f"scenario-{sid}.compact.json" if sid in SCENARIO_IDS else None
        if reading == "advanced":
            return self._root / FOLDERS[reading] / f"scenario-{sid}.json" if _ADVANCED_ID.match(sid) else None
        if reading == "variant":
            return self._root / FOLDERS[reading] / f"{sid}.json" if _VARIANT_ID.match(sid) else None
        return None

    def _load(self, ref: str) -> _Loaded:
        if ref not in self._cache:
            reading, _, sid = ref.partition("/")
            path = self._path(reading, sid)
            if path is None or not path.is_file():
                raise UnknownRecord("scenario", ref)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._cache[ref] = decode(raw, ref, reading) if reading in ("corrected", "part1") \
                else decode_advanced(raw, ref, reading)
        return self._cache[ref]

    def available(self) -> bool:
        return (self._root / "corrected" / "scenario-A.compact.json").is_file()

    def scenario(self, ref: str) -> ScenarioInfo:
        return self._load(ref).info

    def observations(self, ref: str) -> Sequence[Observation]:
        return self._load(ref).observations

    def series(self, ref: str) -> Sequence[MetricSeries]:
        return self._load(ref).series

    def counters(self, ref: str) -> Sequence[CounterSeries]:
        return self._load(ref).counters

    def logs(self, ref: str) -> Sequence[LogLine]:
        return self._load(ref).logs

    def spans(self, ref: str) -> Sequence[TraceSpan]:
        return self._load(ref).spans

    def revisions(self, ref: str) -> Sequence[ConfigRevision]:
        return self._load(ref).revisions

    def change_events(self, ref: str) -> Sequence[ChangeRecord]:
        return self._load(ref).changes
