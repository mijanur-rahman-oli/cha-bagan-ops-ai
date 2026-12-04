"""R13: the platform observes itself. A lightweight OpenTelemetry emitter (OTLP/HTTP JSON, no SDK dependency).

    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318     (the stack's Collector)
    OTEL_SDK_DISABLED=true                                (pure no-op; tests use this)
    OTEL_SERVICE_NAME=cha-bagan-ops-ai

Emits:
- one span per pipeline stage (HTTP route), tool call (telemetry port read) and LLM call (Reasoning port);
  nested calls share the trace through a context variable;
- metrics: chabagan_platform_operations_total{kind,outcome}, chabagan_platform_operation_duration_ms_sum,
  chabagan_platform_heartbeat_total and chabagan_platform_heartbeat_timestamp_seconds (the dead-man's switch);
- a log record for every failed operation.

Export is best-effort: a bounded buffer flushed by the heartbeat thread (or `flush()`), short timeout, and a breaker
that turns the exporter into a no-op for `reset_seconds` after a failure. An offline Collector never slows or breaks a
request; it is reported (`collector_ok: false`, dropped counts) instead.

Platform own-SLO: good operations / all operations over a rolling window (pipeline stages, tool calls, LLM calls;
an exception, HTTP 5xx or a degraded LLM answer is bad). The objective comes from config/agent.yaml
`platform.own_slo_objective`.
"""
from __future__ import annotations

import contextvars
import functools
import os
import secrets
import threading
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

import httpx

from backend.adapters.system.basic import SystemClock
from backend.core.ports.driven import Clock

_current: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar("meta_otel_span", default=None)


def _attr(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _attrs(items: dict[str, Any]) -> list[dict[str, Any]]:
    return [_attr(k, v) for k, v in items.items() if v is not None]


def _ns(at: datetime) -> str:
    return str(int(at.timestamp() * 1_000_000_000))


@dataclass
class SpanHandle:
    """Yielded by MetaOtel.span(); set `ok=False` or attributes before the block ends."""
    name: str
    kind: str
    trace_id: str
    span_id: str
    parent_id: str | None
    attributes: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    error: str | None = None


class MetaOtel:
    def __init__(self, endpoint: str | None = None, *, service_name: str = "cha-bagan-ops-ai",
                 instance: str = "api-1", enabled: bool = True, clock: Clock | None = None,
                 transport: httpx.BaseTransport | None = None, timeout_seconds: float = 0.5,
                 reset_seconds: float = 30.0, slo_window_seconds: float = 3600.0,
                 buffer_size: int = 2000) -> None:
        self.endpoint = (endpoint or "").rstrip("/")
        self.enabled = enabled and bool(self.endpoint)
        self.service_name, self.instance = service_name, instance
        self._clock = clock or SystemClock()
        self._http = httpx.Client(timeout=httpx.Timeout(timeout_seconds), transport=transport) if self.enabled else None
        self._reset = reset_seconds
        self._window = slo_window_seconds
        self._lock = threading.RLock()
        self._spans: deque[dict[str, Any]] = deque(maxlen=buffer_size)
        self._logs: deque[dict[str, Any]] = deque(maxlen=buffer_size)
        self._outcomes: deque[tuple[float, str, bool]] = deque(maxlen=50_000)
        self._counters: dict[tuple[str, str], int] = {}
        self._durations: dict[str, float] = {}
        self._started = self._clock.now()
        self.heartbeats = 0
        self.last_heartbeat: datetime | None = None
        self.last_heartbeat_exported: datetime | None = None
        self.collector_ok: bool | None = None          # None = never tried (or disabled)
        self.collector_down_since: datetime | None = None
        self.collector_error: str | None = None
        self._open_until: datetime | None = None
        self.exported = 0
        self.dropped = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @staticmethod
    def from_env(instance: str, clock: Clock | None = None) -> "MetaOtel":
        disabled = (os.getenv("OTEL_SDK_DISABLED") or "").strip().lower() in ("1", "true", "yes")
        return MetaOtel(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or "http://localhost:4318",
                        service_name=os.getenv("OTEL_SERVICE_NAME") or "cha-bagan-ops-ai", instance=instance,
                        enabled=not disabled, clock=clock,
                        timeout_seconds=float(os.getenv("META_OTEL_TIMEOUT_SECONDS") or 0.5))

    # ------------------------------------------------------------------------------------------- recording

    @contextmanager
    def span(self, name: str, kind: str, **attributes: Any) -> Iterator[SpanHandle]:
        parent = _current.get()
        handle = SpanHandle(name, kind, parent[0] if parent else secrets.token_hex(16), secrets.token_hex(8),
                            parent[1] if parent else None, dict(attributes))
        token = _current.set((handle.trace_id, handle.span_id))
        begin = self._clock.now()
        try:
            yield handle
        except BaseException as exc:
            handle.ok, handle.error = False, f"{type(exc).__name__}: {exc}"[:300]
            raise
        finally:
            _current.reset(token)
            self._finish(handle, begin, self._clock.now())

    def record(self, name: str, kind: str, begin: datetime, end: datetime, ok: bool, **attributes: Any) -> None:
        parent = _current.get()
        self._finish(SpanHandle(name, kind, parent[0] if parent else secrets.token_hex(16), secrets.token_hex(8),
                                parent[1] if parent else None, dict(attributes), ok), begin, end)

    def _finish(self, h: SpanHandle, begin: datetime, end: datetime) -> None:
        duration_ms = max(0.0, (end - begin).total_seconds() * 1000.0)
        outcome = "ok" if h.ok else "error"
        with self._lock:
            self._outcomes.append((end.timestamp(), h.kind, h.ok))
            self._counters[(h.kind, outcome)] = self._counters.get((h.kind, outcome), 0) + 1
            self._durations[h.kind] = self._durations.get(h.kind, 0.0) + duration_ms
            if not self.enabled:
                return
            if len(self._spans) == self._spans.maxlen:
                self.dropped += 1
            self._spans.append({
                "traceId": h.trace_id, "spanId": h.span_id, **({"parentSpanId": h.parent_id} if h.parent_id else {}),
                "name": h.name, "kind": 2 if h.kind == "stage" else 3 if h.kind in ("tool", "llm") else 1,
                "startTimeUnixNano": _ns(begin), "endTimeUnixNano": _ns(end),
                "attributes": _attrs({"chabagan.kind": h.kind, "service.instance.id": self.instance,
                                      **h.attributes, **({"error.message": h.error} if h.error else {})}),
                "status": {"code": 1 if h.ok else 2, **({"message": h.error} if h.error else {})},
            })
            if not h.ok:
                self._logs.append({"timeUnixNano": _ns(end), "severityText": "ERROR", "severityNumber": 17,
                                   "body": {"stringValue": f"{h.kind} {h.name} failed: {h.error or 'bad outcome'}"},
                                   "traceId": h.trace_id, "spanId": h.span_id,
                                   "attributes": _attrs({"chabagan.kind": h.kind})})

    # ------------------------------------------------------------------------------------------- port wrappers

    def wrap(self, target: Any, kind: str, prefix: str, methods: frozenset[str]) -> Any:
        """Proxy a port adapter: calls to `methods` become spans; everything else passes straight through."""
        return _Instrumented(target, self, kind, prefix, methods)

    # ------------------------------------------------------------------------------------------- dead-man's switch

    def heartbeat(self) -> None:
        with self._lock:
            self.heartbeats += 1
            self.last_heartbeat = self._clock.now()
        if self.flush():
            with self._lock:
                self.last_heartbeat_exported = self.last_heartbeat

    def start_heartbeat(self, interval_seconds: float = 10.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while True:
                try:
                    self.heartbeat()
                except Exception:   # noqa: BLE001 - the switch must keep beating; failures show as collector_ok
                    pass
                if self._stop.wait(interval_seconds):
                    return

        self._thread = threading.Thread(target=loop, name="meta-otel-heartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def dead_mans_switch(self, stale_seconds: float) -> dict[str, Any]:
        now = self._clock.now()
        with self._lock:
            age = (now - self.last_heartbeat).total_seconds() if self.last_heartbeat else None
            exported_age = (now - self.last_heartbeat_exported).total_seconds() \
                if self.last_heartbeat_exported else None
        return {"ok": age is not None and age <= stale_seconds, "stale_after_seconds": stale_seconds,
                "heartbeats": self.heartbeats,
                "last_heartbeat": self.last_heartbeat.isoformat() if self.last_heartbeat else None,
                "heartbeat_age_seconds": round(age, 1) if age is not None else None,
                "last_exported_age_seconds": round(exported_age, 1) if exported_age is not None else None,
                "metric": "chabagan_platform_heartbeat_timestamp_seconds",
                "promql_alert": f"time() - max(chabagan_platform_heartbeat_timestamp_seconds) > {stale_seconds:g}"}

    # ------------------------------------------------------------------------------------------- platform own SLO

    def platform_sli(self, objective: float) -> dict[str, Any]:
        cutoff = self._clock.now().timestamp() - self._window
        with self._lock:
            recent = [(k, ok) for at, k, ok in self._outcomes if at >= cutoff]
        total = len(recent)
        good = sum(1 for _, ok in recent if ok)
        sli = good / total if total else None
        budget = None
        if sli is not None and objective < 1:
            budget = round(1 - (1 - sli) / (1 - objective), 4)
        by_kind: dict[str, dict[str, int]] = {}
        for k, ok in recent:
            row = by_kind.setdefault(k, {"good": 0, "total": 0})
            row["total"] += 1
            row["good"] += int(ok)
        return {"sli": round(sli, 6) if sli is not None else None, "objective": objective, "good": good,
                "total": total, "window_seconds": self._window, "met": None if sli is None else sli >= objective,
                "error_budget_remaining": budget, "by_kind": by_kind,
                "note": "pipeline stages, tool calls and LLM calls of this instance; 5xx, exceptions and degraded "
                        "LLM answers are bad events"}

    # ------------------------------------------------------------------------------------------- export

    def _resource(self) -> dict[str, Any]:
        return {"attributes": _attrs({"service.name": self.service_name, "service.instance.id": self.instance,
                                      "deployment.environment": "cha-bagan-ops-local"})}

    def _metrics(self, now: datetime) -> dict[str, Any]:
        start, at = _ns(self._started), _ns(now)
        with self._lock:
            ops = [{"asInt": str(v), "startTimeUnixNano": start, "timeUnixNano": at,
                    "attributes": _attrs({"kind": k, "outcome": o})} for (k, o), v in sorted(self._counters.items())]
            durations = [{"asDouble": v, "startTimeUnixNano": start, "timeUnixNano": at,
                          "attributes": _attrs({"kind": k})} for k, v in sorted(self._durations.items())]
            beats, last = self.heartbeats, self.last_heartbeat
        metrics: list[dict[str, Any]] = [
            {"name": "chabagan_platform_operations_total", "sum": {"dataPoints": ops, "isMonotonic": True,
                                                                   "aggregationTemporality": 2}},
            {"name": "chabagan_platform_operation_duration_ms_sum",
             "sum": {"dataPoints": durations, "isMonotonic": True, "aggregationTemporality": 2}},
            {"name": "chabagan_platform_heartbeat_total",
             "sum": {"dataPoints": [{"asInt": str(beats), "startTimeUnixNano": start, "timeUnixNano": at}],
                     "isMonotonic": True, "aggregationTemporality": 2}},
        ]
        if last:
            metrics.append({"name": "chabagan_platform_heartbeat_timestamp_seconds", "unit": "s",
                            "gauge": {"dataPoints": [{"asDouble": last.timestamp(), "timeUnixNano": at}]}})
        return {"resourceMetrics": [{"resource": self._resource(),
                                     "scopeMetrics": [{"scope": {"name": "chabagan.meta"}, "metrics": metrics}]}]}

    def flush(self) -> bool:
        """Send buffered spans/logs and a metrics snapshot. Returns True when the Collector accepted them."""
        if not self.enabled or self._http is None:
            return False
        now = self._clock.now()
        with self._lock:
            if self._open_until and now < self._open_until:
                return False
            spans, logs = list(self._spans), list(self._logs)
            self._spans.clear()
            self._logs.clear()
        scope = {"name": "chabagan.meta"}
        try:
            if spans:
                self._post("/v1/traces", {"resourceSpans": [{"resource": self._resource(),
                                                             "scopeSpans": [{"scope": scope, "spans": spans}]}]})
            if logs:
                self._post("/v1/logs", {"resourceLogs": [{"resource": self._resource(),
                                                          "scopeLogs": [{"scope": scope, "logRecords": logs}]}]})
            self._post("/v1/metrics", self._metrics(now))
        except httpx.HTTPError as exc:
            with self._lock:
                self.dropped += len(spans) + len(logs)
                self.collector_ok = False
                self.collector_down_since = self.collector_down_since or now
                self.collector_error = f"{type(exc).__name__}: {exc}"[:300]
                self._open_until = datetime.fromtimestamp(now.timestamp() + self._reset, tz=timezone.utc)
            return False
        with self._lock:
            self.exported += len(spans) + len(logs)
            self.collector_ok, self.collector_down_since, self.collector_error, self._open_until = True, None, None, None
        return True

    def _post(self, path: str, body: dict[str, Any]) -> None:
        assert self._http is not None
        self._http.post(self.endpoint + path, json=body).raise_for_status()

    def status(self) -> dict[str, Any]:
        now = self._clock.now()
        with self._lock:
            down = (now - self.collector_down_since).total_seconds() if self.collector_down_since else 0.0
            return {"enabled": self.enabled, "endpoint": self.endpoint or None, "service_name": self.service_name,
                    "collector_ok": self.collector_ok, "collector_down_seconds": round(down, 1),
                    "collector_error": self.collector_error, "exporter": (
                        "disabled (no-op)" if not self.enabled else "no-op until Collector returns"
                        if self.collector_ok is False else "exporting"),
                    "buffered_spans": len(self._spans), "exported": self.exported, "dropped": self.dropped}


class _Instrumented:
    """Transparent proxy: callables become spans, everything else passes straight through."""

    def __init__(self, target: Any, meta: MetaOtel, kind: str, prefix: str, methods: frozenset[str]) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_methods", methods)
        object.__setattr__(self, "_meta", meta)
        object.__setattr__(self, "_kind", kind)
        object.__setattr__(self, "_prefix", prefix)

    @property
    def inner(self) -> Any:
        return self._target

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if name not in self._methods or not callable(value):
            return value
        meta, kind, prefix = self._meta, self._kind, self._prefix

        @functools.wraps(value)
        def call(*args: Any, **kwargs: Any) -> Any:
            with meta.span(f"{prefix}.{name}", kind) as span:
                result = value(*args, **kwargs)
                if getattr(result, "degraded", False):          # Reasoning fell back: a bad LLM event
                    span.ok, span.error = False, str(getattr(result, "error", "") or "degraded")
                adapter = getattr(result, "adapter", None)
                if isinstance(adapter, str):
                    span.attributes["gen_ai.system"] = adapter
                if args and isinstance(args[0], str):
                    span.attributes["chabagan.ref"] = args[0]
                return result

        return call

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._target, name, value)

