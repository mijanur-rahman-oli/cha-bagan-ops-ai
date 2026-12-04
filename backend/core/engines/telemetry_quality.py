"""R7: telemetry pipeline faults reported as explicit quality gaps, never silently absorbed.

Pure standard library. The telemetry adapter supplies the spans plus what it learned from the backends
(exemplar storage, outages); this module only decides what the gaps are and how much they weaken the evidence.

Gaps:
- broken_traceparent    a CLIENT span with no parent, or one trace with several roots: context was not propagated,
                        so the caller and callee cannot be joined on a trace ID.
- split_tail_sampler    a trace whose spans name a parent that never arrived, or an error trace without a root:
                        replicas sampled halves of the same trace (no trace-ID-aware routing in front of them).
- dropped_exemplars     the metrics backend discards exemplars, so a metric spike cannot be followed to a trace.
- backend_unreachable   a telemetry backend (or the Collector) is down; the signal is served from a fallback.
- collector_outage      the backend has been down for at least the outage threshold (default 90 s).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from backend.core.domain.models import TraceSpan

OUTAGE_SECONDS = 90.0


@dataclass(frozen=True)
class QualityGap:
    kind: str
    signal: str                  # traces | metrics | logs | pipeline
    severity: str                # info | warning | critical
    detail: str
    trace_ids: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "signal": self.signal, "severity": self.severity, "detail": self.detail,
                "trace_ids": list(self.trace_ids), "evidence": dict(self.evidence)}


def _by_trace(spans: Sequence[TraceSpan]) -> dict[str, list[TraceSpan]]:
    out: dict[str, list[TraceSpan]] = {}
    for s in spans:
        out.setdefault(s.trace_id, []).append(s)
    return out


def broken_propagation(spans: Sequence[TraceSpan]) -> QualityGap | None:
    bad: list[str] = []
    orphan_clients = 0
    for trace_id, items in _by_trace(spans).items():
        roots = [s for s in items if not s.parent_span_id]
        clients = [s for s in roots if s.span_kind == "CLIENT"]
        orphan_clients += len(clients)
        if clients or len(roots) > 1:
            bad.append(trace_id)
    if not bad:
        return None
    return QualityGap(
        "broken_traceparent", "traces", "warning",
        f"{len(bad)} trace(s) lost W3C traceparent: {orphan_clients} CLIENT span(s) have no parent; "
        "caller and callee cannot be joined on trace ID",
        tuple(sorted(bad)), {"orphan_client_spans": orphan_clients})


def split_sampling(spans: Sequence[TraceSpan]) -> QualityGap | None:
    partial: list[str] = []
    dangling_total = 0
    for trace_id, items in _by_trace(spans).items():
        ids = {s.span_id for s in items}
        dangling = [s for s in items if s.parent_span_id and s.parent_span_id not in ids]
        rootless_error = not any(not s.parent_span_id for s in items) and any(s.status_code == "ERROR" for s in items)
        if dangling or rootless_error:
            partial.append(trace_id)
            dangling_total += len(dangling)
    if not partial:
        return None
    return QualityGap(
        "split_tail_sampler", "traces", "critical",
        f"{len(partial)} trace(s) arrived incomplete ({dangling_total} span(s) reference a parent that never "
        "arrived): tail sampling ran on partial traces; error traces may be missing their cause span",
        tuple(sorted(partial)), {"dangling_parent_spans": dangling_total})


def dropped_exemplars(exemplar_storage: bool | None, exemplars_seen: int | None,
                      error_traces: int) -> QualityGap | None:
    """`exemplar_storage` None = unknown (fixture mode): no claim either way."""
    if exemplar_storage is False:
        return QualityGap("dropped_exemplars", "metrics", "warning",
                          "metrics backend runs without exemplar storage: metric spikes cannot be followed to traces",
                          evidence={"exemplar_storage": False, "error_traces": error_traces})
    if exemplar_storage and exemplars_seen == 0 and error_traces > 0:
        return QualityGap("dropped_exemplars", "metrics", "warning",
                          f"{error_traces} error trace(s) but 0 exemplars stored: exemplars dropped in the pipeline",
                          evidence={"exemplar_storage": True, "exemplars_seen": 0, "error_traces": error_traces})
    return None


def backend_gaps(backends: Mapping[str, Mapping[str, Any]], outage_seconds: float = OUTAGE_SECONDS) -> list[QualityGap]:
    """`backends` maps a backend name to {"signal", "ok", "down_seconds", "error", "source"}."""
    gaps: list[QualityGap] = []
    for name, b in sorted(backends.items()):
        if b.get("ok", True):
            continue
        down = float(b.get("down_seconds") or 0.0)
        signal = str(b.get("signal") or "pipeline")
        evidence = {"backend": name, "down_seconds": round(down, 1), "served_from": b.get("source"),
                    "error": b.get("error")}
        if down >= outage_seconds:
            gaps.append(QualityGap("collector_outage", signal, "critical",
                                   f"{name} unreachable for {down:.0f}s (>= {outage_seconds:.0f}s): degraded mode, "
                                   f"{signal} served from {b.get('source') or 'nothing'}; read-only", evidence=evidence))
        else:
            gaps.append(QualityGap("backend_unreachable", signal, "warning",
                                   f"{name} unreachable: {signal} served from {b.get('source') or 'nothing'}",
                                   evidence=evidence))
    return gaps


def assess(spans: Sequence[TraceSpan], *, exemplar_storage: bool | None = None, exemplars_seen: int | None = None,
           backends: Mapping[str, Mapping[str, Any]] | None = None,
           outage_seconds: float = OUTAGE_SECONDS) -> list[QualityGap]:
    error_traces = len({s.trace_id for s in spans if s.status_code == "ERROR"})
    found = [broken_propagation(spans), split_sampling(spans),
             dropped_exemplars(exemplar_storage, exemplars_seen, error_traces)]
    gaps = [g for g in found if g is not None]
    gaps.extend(backend_gaps(backends or {}, outage_seconds))
    return gaps


def summary(gaps: Sequence[QualityGap]) -> dict[str, Any]:
    worst = "ok"
    for g in gaps:
        if g.severity == "critical":
            worst = "critical"
        elif g.severity == "warning" and worst != "critical":
            worst = "warning"
    return {"status": worst, "gap_count": len(gaps), "kinds": sorted({g.kind for g in gaps}),
            "gaps": [g.as_dict() for g in gaps]}
