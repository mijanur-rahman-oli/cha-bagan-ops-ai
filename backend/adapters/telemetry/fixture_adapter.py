"""MetricsQuery, LogQuery, TraceQuery and ChangeEvent over the compact Part I fixtures.

A scenario ref is "<reading>/<id>", e.g. "corrected/A" or "part1/A".
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Sequence

from backend.core.domain.models import (
    ConfigRevision, LogLine, MetricSeries, Observation, ScenarioInfo, Service, TraceSpan, to_utc,
)
from backend.core.services.incident_service import UnknownRecord

FOLDERS = {"corrected": "corrected", "part1": "."}
SCENARIO_IDS = tuple("ABCDEFGH")


@dataclass(frozen=True)
class _Loaded:
    info: ScenarioInfo
    observations: tuple[Observation, ...]
    series: tuple[MetricSeries, ...]
    logs: tuple[LogLine, ...]
    spans: tuple[TraceSpan, ...]
    revisions: tuple[ConfigRevision, ...]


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


class FixtureTelemetry:
    def __init__(self, fixtures_dir: Path) -> None:
        self._root = Path(fixtures_dir)
        self._cache: dict[str, _Loaded] = {}

    def _load(self, ref: str) -> _Loaded:
        if ref not in self._cache:
            reading, _, sid = ref.partition("/")
            if reading not in FOLDERS or sid not in SCENARIO_IDS:
                raise UnknownRecord("scenario", ref)
            path = self._root / FOLDERS[reading] / f"scenario-{sid}.compact.json"
            if not path.is_file():
                raise UnknownRecord("scenario", ref)
            self._cache[ref] = decode(json.loads(path.read_text(encoding="utf-8")), ref, reading)
        return self._cache[ref]

    def available(self) -> bool:
        return (self._root / "corrected" / "scenario-A.compact.json").is_file()

    def scenario(self, ref: str) -> ScenarioInfo:
        return self._load(ref).info

    def observations(self, ref: str) -> Sequence[Observation]:
        return self._load(ref).observations

    def series(self, ref: str) -> Sequence[MetricSeries]:
        return self._load(ref).series

    def logs(self, ref: str) -> Sequence[LogLine]:
        return self._load(ref).logs

    def spans(self, ref: str) -> Sequence[TraceSpan]:
        return self._load(ref).spans

    def revisions(self, ref: str) -> Sequence[ConfigRevision]:
        return self._load(ref).revisions
