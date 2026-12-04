"""R7: MetricsQuery, LogQuery and TraceQuery over the free local stack (stack/docker-compose.yml).

    TELEMETRY_ADAPTER=live          (backend/api/wiring.py; default fixture)
    PROMETHEUS_URL=http://localhost:9090   PromQL  /api/v1/query_range, /api/v1/query_exemplars, /api/v1/status/flags
    LOKI_URL=http://localhost:3100         LogQL   /loki/api/v1/query_range
    TEMPO_URL=http://localhost:3200        TraceQL /api/search, /api/traces/<id>

What comes from where:
- counters (72 h Part II series)  Prometheus, after `promtool tsdb create-blocks-from openmetrics` (absolute timestamps)
- logs                            Loki, after `tools/replay_otlp.py <id> [--shift-to-now]`
- spans                           Tempo, same replay
- scenario metadata, Part I request observations, metric_series, revisions, change events: the fixture adapter.
  They describe the scenario and its change sources, which the observability stack does not hold.

Every signal comes from exactly one source per read: live data, or (when the backend is down or holds nothing for
the window) the fixture fallback. Never both, so nothing is counted twice. Logs are de-duplicated on
(time, service, body) and spans on (trace_id, span_id), which also absorbs the same span delivered by two Collector
replicas.

Failure handling: short timeouts, one circuit breaker per backend. A failure serves the fallback and labels the
signal `degraded`; after OUTAGE_SECONDS (90 s) of continuous failure the gap is reported as `collector_outage`.
Nothing here raises into the core: a broken backend is a labelled quality gap, not a crash.

`--shift-to-now` replays land at "now", not in the fixture window. When the window itself holds nothing, the adapter
reads the last LIVE_LOOKBACK_MINUTES and moves the timestamps back by the replay offset (newest live record vs newest
fixture record), so the core compares logs and changes on one time axis. The offset is reported, never hidden.
"""
from __future__ import annotations

import base64
import binascii
import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

import httpx

from backend.adapters.system.basic import SystemClock
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry, _spans
from backend.core.domain.models import (
    ChangeRecord, ConfigRevision, CounterSeries, LogLine, MetricSeries, Observation, ScenarioInfo, TraceSpan,
)
from backend.core.engines import telemetry_quality
from backend.core.ports.driven import Clock

# Loki turns OTLP attribute dots into underscores; the core reads these by their OTel names.
_LOKI_ALIASES = {"server_address": "server.address", "db_system": "db.system", "k8s_pod_name": "k8s.pod.name",
                 "x_envoy_ratelimited": "x-envoy-ratelimited", "x_request_id": "x-request-id",
                 "http_request_id": "http.request.id", "service_name": "service.name"}
_SIGNALS = {"prometheus": "metrics", "loki": "logs", "tempo": "traces"}


class BackendDown(Exception):
    """A backend call failed or its breaker is open."""


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class LiveSettings:
    prometheus_url: str = "http://localhost:9090"
    loki_url: str = "http://localhost:3100"
    tempo_url: str = "http://localhost:3200"
    timeout_seconds: float = 2.0
    cache_seconds: float = 15.0
    fallback: str = "fixture"            # fixture | empty   (what a degraded signal serves)
    trace_limit: int = 100
    log_limit: int = 5000
    lookback_minutes: float = 180.0
    outage_seconds: float = telemetry_quality.OUTAGE_SECONDS
    breaker_failures: int = 2
    breaker_reset_seconds: float = 30.0

    @staticmethod
    def from_env() -> "LiveSettings":
        fallback = (os.getenv("TELEMETRY_FALLBACK") or "fixture").strip().lower()
        return LiveSettings(
            prometheus_url=(os.getenv("PROMETHEUS_URL") or "http://localhost:9090").rstrip("/"),
            loki_url=(os.getenv("LOKI_URL") or "http://localhost:3100").rstrip("/"),
            tempo_url=(os.getenv("TEMPO_URL") or "http://localhost:3200").rstrip("/"),
            timeout_seconds=_env_float("LIVE_TIMEOUT_SECONDS", 2.0),
            cache_seconds=_env_float("LIVE_CACHE_SECONDS", 15.0),
            fallback=fallback if fallback in ("fixture", "empty") else "fixture",
            trace_limit=int(_env_float("LIVE_TRACE_LIMIT", 100)),
            log_limit=int(_env_float("LIVE_LOG_LIMIT", 5000)),
            lookback_minutes=_env_float("LIVE_LOOKBACK_MINUTES", 180.0),
            outage_seconds=_env_float("TELEMETRY_OUTAGE_SECONDS", telemetry_quality.OUTAGE_SECONDS),
            breaker_failures=max(1, int(_env_float("LIVE_BREAKER_FAILURES", 2))),
            breaker_reset_seconds=_env_float("LIVE_BREAKER_RESET_SECONDS", 30.0),
        )


class CircuitBreaker:
    """closed -> (N failures) -> open -> (reset_seconds) -> half_open -> one probe -> closed | open."""

    def __init__(self, name: str, clock: Clock, failures: int = 2, reset_seconds: float = 30.0) -> None:
        self.name, self._clock, self._max, self._reset = name, clock, failures, reset_seconds
        self.state = "closed"
        self.failures = 0
        self.opened_at: datetime | None = None
        self.down_since: datetime | None = None
        self.last_error: str | None = None
        self.last_success: datetime | None = None

    def allow(self) -> bool:
        if self.state == "open" and self.opened_at is not None \
                and (self._clock.now() - self.opened_at).total_seconds() >= self._reset:
            self.state = "half_open"
        return self.state != "open"

    def success(self) -> None:
        self.state, self.failures, self.opened_at, self.down_since, self.last_error = "closed", 0, None, None, None
        self.last_success = self._clock.now()

    def failure(self, error: str) -> None:
        now = self._clock.now()
        self.failures += 1
        self.last_error = error[:300]
        self.down_since = self.down_since or now
        if self.state == "half_open" or self.failures >= self._max:
            self.state, self.opened_at = "open", now

    @property
    def ok(self) -> bool:
        return self.down_since is None

    def down_seconds(self) -> float:
        return (self._clock.now() - self.down_since).total_seconds() if self.down_since else 0.0


def _hex_id(value: Any) -> str:
    """Tempo's /api/traces JSON carries base64 IDs; the fixtures and Loki carry hex."""
    text = str(value or "")
    if text and len(text) in (16, 32) and all(ch in "0123456789abcdefABCDEF" for ch in text):
        return text.lower()
    try:
        return base64.b64decode(text, validate=True).hex() if text else ""
    except (binascii.Error, ValueError):
        return text


def _normalise_ids(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: (_hex_id(v) if k in ("traceId", "spanId", "parentSpanId") and v else _normalise_ids(v))
                for k, v in node.items()}
    if isinstance(node, list):
        return [_normalise_ids(v) for v in node]
    return node


def _ns(at: datetime) -> int:
    return int(at.timestamp() * 1_000_000_000)


class LiveStackTelemetry:
    """Implements MetricsQuery, LogQuery, TraceQuery (and ChangeEvent via the fixture adapter)."""

    def __init__(self, fixtures: FixtureTelemetry, settings: LiveSettings | None = None, *,
                 clock: Clock | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self._fixtures = fixtures
        self.settings = settings or LiveSettings.from_env()
        self._clock = clock or SystemClock()
        self._http = httpx.Client(timeout=httpx.Timeout(self.settings.timeout_seconds), transport=transport)
        s = self.settings
        self.breakers = {name: CircuitBreaker(name, self._clock, s.breaker_failures, s.breaker_reset_seconds)
                         for name in _SIGNALS}
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str], tuple[datetime, Any]] = {}
        self._last: dict[str, dict[str, Any]] = {}       # signal -> {ref, source, count, shift_seconds}
        self._exemplars: dict[str, tuple[bool | None, int | None]] = {}

    # ------------------------------------------------------------------------------------------- HTTP + breaker

    def _get(self, backend: str, url: str, params: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None) -> Any:
        breaker = self.breakers[backend]
        with self._lock:
            if not breaker.allow():
                raise BackendDown(f"{backend} circuit open: {breaker.last_error}")
        try:
            response = self._http.get(url, params=params, headers=headers)
            response.raise_for_status()
            body = response.json() if response.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            with self._lock:
                breaker.failure(f"{type(exc).__name__}: {exc}")
            raise BackendDown(f"{backend}: {exc}") from exc
        with self._lock:
            breaker.success()
        return body

    def _cached(self, signal: str, ref: str, load: Callable[[], Any]) -> Any:
        key = (signal, ref)
        now = self._clock.now()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (now + timedelta(seconds=self.settings.cache_seconds), value)
        return value

    def _serve(self, backend: str, ref: str, live: Callable[[], tuple[Any, float]], fixture: Callable[[], Any],
               empty: Any) -> Any:
        """One source per read: live rows, or the labelled fallback. Never a merge of both."""
        signal = _SIGNALS[backend]

        def load() -> Any:
            try:
                rows, shift = live()
            except BackendDown as exc:
                rows = fixture() if self.settings.fallback == "fixture" else empty
                self._record(signal, ref, f"{self.settings.fallback}-fallback (degraded)", len(rows), 0.0, str(exc))
                return rows
            if not rows:
                rows = fixture() if self.settings.fallback == "fixture" else empty
                self._record(signal, ref, f"{self.settings.fallback} (no live data in window)", len(rows), 0.0)
                return rows
            self._record(signal, ref, "live", len(rows), shift)
            return rows

        return self._cached(signal, ref, load)

    def _record(self, signal: str, ref: str, source: str, count: int, shift: float, error: str | None = None) -> None:
        with self._lock:
            self._last[signal] = {"ref": ref, "source": source, "count": count,
                                  "time_shift_seconds": round(shift, 1), "error": error}

    # ------------------------------------------------------------------------------------------- fixture-backed

    def available(self) -> bool:
        return self._fixtures.available()

    def scenario(self, ref: str) -> ScenarioInfo:
        return self._fixtures.scenario(ref)

    def observations(self, ref: str) -> Sequence[Observation]:
        return self._fixtures.observations(ref)

    def series(self, ref: str) -> Sequence[MetricSeries]:
        return self._fixtures.series(ref)

    def revisions(self, ref: str) -> Sequence[ConfigRevision]:
        return self._fixtures.revisions(ref)

    def change_events(self, ref: str) -> Sequence[ChangeRecord]:
        return self._fixtures.change_events(ref)

    # ------------------------------------------------------------------------------------------- Prometheus (PromQL)

    def counters(self, ref: str) -> Sequence[CounterSeries]:
        declared = self._fixtures.counters(ref)
        info = self._fixtures.scenario(ref)
        if not declared or info.window is None:
            return declared                  # Part I: no point series anywhere, nothing to query
        return self._serve("prometheus", ref, lambda: (self._prom_counters(declared, info), 0.0),
                           lambda: declared, ())

    def _prom_counters(self, declared: Sequence[CounterSeries], info: ScenarioInfo) -> tuple[CounterSeries, ...]:
        w = info.window
        assert w is not None
        kinds = {c.name: c.kind for c in declared}
        out: list[CounterSeries] = []
        for name in sorted(kinds):
            # last_over_time over one step: a scrape gap stays a gap (plain selectors would fill it for 5 min).
            body = self._get("prometheus", f"{self.settings.prometheus_url}/api/v1/query_range", {
                "query": f'last_over_time({{__name__="{name}"}}[{w.step_seconds}s])',
                "start": w.start.timestamp(), "end": (w.start + timedelta(seconds=w.step_seconds * (w.points - 1)))
                .timestamp(), "step": w.step_seconds})
            for series in (body.get("data") or {}).get("result") or []:
                labels = {k: str(v) for k, v in (series.get("metric") or {}).items() if k != "__name__"}
                values: list[float | None] = [None] * w.points
                for ts, raw in series.get("values") or []:
                    index = int(round((float(ts) - w.start.timestamp()) / w.step_seconds))
                    if 0 <= index < w.points:
                        try:
                            values[index] = float(raw)
                        except (TypeError, ValueError):
                            values[index] = None
                out.append(CounterSeries(f"CTR-{len(out) + 1:03d}", name, labels, kinds[name], tuple(values)))
        self._probe_exemplars(info, sorted(kinds)[0] if kinds else "")
        return tuple(out)

    def _probe_exemplars(self, info: ScenarioInfo, name: str) -> None:
        """R7 dropped exemplars: is exemplar storage on, and does Prometheus hold any for this window?"""
        try:
            flags = (self._get("prometheus", f"{self.settings.prometheus_url}/api/v1/status/flags")
                     .get("data") or {})
            storage = "exemplar-storage" in str(flags.get("enable-feature") or "")
            seen: int | None = None
            if storage and name:
                body = self._get("prometheus", f"{self.settings.prometheus_url}/api/v1/query_exemplars", {
                    "query": name, "start": info.window_start.timestamp(), "end": info.window_end.timestamp()})
                seen = sum(len(r.get("exemplars") or []) for r in body.get("data") or [])
        except BackendDown:
            return
        with self._lock:
            self._exemplars[info.ref] = (storage, seen)

    # ------------------------------------------------------------------------------------------- Loki (LogQL)

    def logs(self, ref: str) -> Sequence[LogLine]:
        fixture = self._fixtures.logs(ref)
        return self._serve("loki", ref, lambda: self._live_logs(ref, fixture), lambda: fixture, ())

    def _loki(self, start: datetime, end: datetime) -> list[LogLine]:
        body = self._get("loki", f"{self.settings.loki_url}/loki/api/v1/query_range", {
            "query": '{service_name=~".+"}', "start": _ns(start), "end": _ns(end),
            "limit": self.settings.log_limit, "direction": "forward"})
        seen: set[tuple[int, str, str]] = set()
        rows: list[tuple[int, dict[str, Any], str]] = []
        for stream in (body.get("data") or {}).get("result") or []:
            labels = dict(stream.get("stream") or {})
            for value in stream.get("values") or []:
                ts, line = int(value[0]), str(value[1])
                attrs = {**labels, **(value[2] if len(value) > 2 and isinstance(value[2], dict) else {})}
                key = (ts, str(attrs.get("service_name", "")), line)
                if key not in seen:
                    seen.add(key)
                    rows.append((ts, attrs, line))
        out: list[LogLine] = []
        for ts, attrs, line in sorted(rows, key=lambda r: r[0]):
            for short, dotted in _LOKI_ALIASES.items():
                if short in attrs and dotted not in attrs:
                    attrs[dotted] = attrs[short]
            out.append(LogLine(
                f"LOG-{len(out) + 1:04d}", datetime.fromtimestamp(ts / 1e9, tz=timezone.utc),
                str(attrs.get("service_name") or "unknown"),
                str(attrs.get("severity_text") or attrs.get("detected_level") or "").upper(), line,
                _hex_id(attrs.get("trace_id")) or None,
                response_flags=str(attrs.get("response_flags") or ""), upstream_cluster=attrs.get("upstream_cluster"),
                request_id=attrs.get("x-request-id") or attrs.get("request_id") or attrs.get("http.request.id"),
                reporter=str(attrs.get("reporter") or ""), attributes=attrs))
        return out

    def _live_logs(self, ref: str, fixture: Sequence[LogLine]) -> tuple[list[LogLine], float]:
        info = self._fixtures.scenario(ref)
        rows = self._loki(info.window_start, info.window_end)
        if rows:
            return rows, 0.0
        now = self._clock.now()
        rows = self._loki(now - timedelta(minutes=self.settings.lookback_minutes), now)
        if not rows:
            return [], 0.0
        anchor = max((x.timestamp for x in fixture), default=info.window_end)
        shift = max(x.timestamp for x in rows) - anchor
        return [replace(x, timestamp=x.timestamp - shift) for x in rows], shift.total_seconds()

    # ------------------------------------------------------------------------------------------- Tempo (TraceQL)

    def spans(self, ref: str) -> Sequence[TraceSpan]:
        fixture = self._fixtures.spans(ref)
        return self._serve("tempo", ref, lambda: self._live_spans(ref, fixture), lambda: fixture, ())

    def _tempo(self, start: datetime, end: datetime) -> list[TraceSpan]:
        ids: list[str] = []
        for query in ("{ status = error }", "{ }"):     # error traces first: tail sampling keeps every one of them
            body = self._get("tempo", f"{self.settings.tempo_url}/api/search", {
                "q": query, "start": int(start.timestamp()), "end": int(end.timestamp()) + 1,
                "limit": self.settings.trace_limit})
            for t in body.get("traces") or []:
                tid = _hex_id(t.get("traceID"))
                if tid and tid not in ids:
                    ids.append(tid)
        resource_spans: list[Any] = []
        for tid in ids[: self.settings.trace_limit]:
            body = self._get("tempo", f"{self.settings.tempo_url}/api/traces/{tid}",
                             headers={"Accept": "application/json"})
            trace = body.get("trace") if isinstance(body.get("trace"), dict) else body
            resource_spans.extend(trace.get("batches") or trace.get("resourceSpans") or [])
        decoded = _spans({"resourceSpans": _normalise_ids(resource_spans)})
        unique: dict[tuple[str, str], TraceSpan] = {}
        for s in decoded:
            unique.setdefault((s.trace_id, s.span_id), s)
        return [replace(s, id=f"SPAN-{n:04d}") for n, s in enumerate(unique.values(), start=1)]

    def _live_spans(self, ref: str, fixture: Sequence[TraceSpan]) -> tuple[list[TraceSpan], float]:
        info = self._fixtures.scenario(ref)
        rows = self._tempo(info.window_start, info.window_end)
        if rows:
            return rows, 0.0
        now = self._clock.now()
        rows = self._tempo(now - timedelta(minutes=self.settings.lookback_minutes), now)
        if not rows:
            return [], 0.0

        def start(s: TraceSpan) -> datetime | None:
            try:
                return datetime.fromisoformat(str(s.attributes.get("start")))
            except ValueError:
                return None

        live_max = max((t for t in map(start, rows) if t), default=None)
        anchor = max((t for t in map(start, fixture) if t), default=info.window_end)
        if live_max is None:
            return rows, 0.0
        shift = live_max - anchor
        moved = []
        for s in rows:
            at = start(s)
            moved.append(replace(s, attributes={**s.attributes, "start": (at - shift).isoformat()}) if at else s)
        return moved, shift.total_seconds()

    # ------------------------------------------------------------------------------------------- R7 status

    def probe(self) -> None:
        """Cheap readiness probes (respecting the breakers) so status is fresh even with no incident running."""
        s = self.settings
        for backend, url in (("prometheus", f"{s.prometheus_url}/-/ready"), ("loki", f"{s.loki_url}/ready"),
                             ("tempo", f"{s.tempo_url}/ready")):
            breaker = self.breakers[backend]
            with self._lock:
                if not breaker.allow():
                    continue
            try:
                self._http.get(url).raise_for_status()
            except httpx.HTTPError as exc:
                with self._lock:
                    breaker.failure(f"{type(exc).__name__}: {exc}")
                continue
            with self._lock:
                breaker.success()

    def backends(self) -> dict[str, dict[str, Any]]:
        urls = {"prometheus": self.settings.prometheus_url, "loki": self.settings.loki_url,
                "tempo": self.settings.tempo_url}
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for name, b in self.breakers.items():
                signal = _SIGNALS[name]
                last = self._last.get(signal) or {}
                out[name] = {"signal": signal, "url": urls[name], "ok": b.ok, "breaker": b.state,
                             "down_seconds": round(b.down_seconds(), 1), "error": b.last_error,
                             "last_success": b.last_success.isoformat() if b.last_success else None,
                             "source": last.get("source") or ("live" if b.ok else f"{self.settings.fallback}-fallback"),
                             "last_read": dict(last) if last else None}
        return out

    @property
    def degraded(self) -> bool:
        with self._lock:
            return any(not b.ok for b in self.breakers.values())

    def quality(self, ref: str) -> list[telemetry_quality.QualityGap]:
        self.counters(ref)                               # runs the exemplar probe when Prometheus is reachable
        spans = self.spans(ref)
        with self._lock:
            storage, seen = self._exemplars.get(ref, (None, None))
        return telemetry_quality.assess(spans, exemplar_storage=storage, exemplars_seen=seen,
                                        backends=self.backends(), outage_seconds=self.settings.outage_seconds)

    def status(self) -> dict[str, Any]:
        backends = self.backends()
        degraded = any(not b["ok"] for b in backends.values())
        return {
            "adapter": "live", "degraded_mode": degraded, "read_only": degraded,
            "label": ("DEGRADED: telemetry backend unreachable; affected signals served from the "
                      f"{self.settings.fallback} fallback, read-only" if degraded else "LIVE: Prometheus, Loki, Tempo"),
            "fallback": self.settings.fallback, "outage_threshold_seconds": self.settings.outage_seconds,
            "backends": backends,
        }

    def close(self) -> None:
        self._http.close()
