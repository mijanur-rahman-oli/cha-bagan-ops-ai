"""Anti-corruption helpers: normalise untrusted telemetry text into typed signals."""
from __future__ import annotations

import json
from typing import Any

from backend.core.domain.enums import FailureMode
from backend.core.domain.models import LogLine, MetricSeries, TraceSpan

# response_flags x reporter
FLAG_TABLE: dict[tuple[str, str], FailureMode] = {
    ("UO", "source"): FailureMode.POOL_OVERFLOW,
    ("UC", "source"): FailureMode.CONNECTION_TERMINATED,
    ("UC", "destination"): FailureMode.CONNECTION_TERMINATED,
    ("UH", "source"): FailureMode.NO_HEALTHY_UPSTREAM,
    ("UT", "source"): FailureMode.DEADLINE_EXCEEDED,
    ("UT", "destination"): FailureMode.DEADLINE_EXCEEDED,
    ("RL", "source"): FailureMode.RATE_LIMITED,
    ("RL", "destination"): FailureMode.RATE_LIMITED,
    ("URX", "source"): FailureMode.RETRY_EXHAUSTED,
}


def classify(flag: str, reporter: str) -> FailureMode:
    return FLAG_TABLE.get((flag, reporter), FailureMode.UNKNOWN)


def service_of(host: str | None) -> str | None:
    """'outbound|8080||x.ns.svc.cluster.local', 'x.ns.svc.cluster.local' and 'x' all become 'x'.

    The full first DNS label is kept: fx-rates-service and fx-rates-cache never merge.
    """
    if not host:
        return None
    return host.split("|")[-1].split(".")[0].strip().lower() or None


def message_fields(log: LogLine) -> dict[str, Any]:
    try:
        parsed = json.loads(log.message)
    except (ValueError, TypeError):
        return {"msg": log.message}
    return parsed if isinstance(parsed, dict) else {"msg": log.message}


def log_upstream(log: LogLine) -> str | None:
    body = message_fields(log)
    if body.get("upstream"):
        return service_of(str(body["upstream"]))
    if body.get("resource"):
        return str(body["resource"]).split("/")[-1]
    return service_of(log.upstream_cluster)


def span_flag(span: TraceSpan) -> str:
    flag = str(span.attributes.get("response_flags") or "")
    if not flag and span.attributes.get("x-envoy-ratelimited"):
        flag = "RL"
    return "" if flag == "-" else flag


def span_reporter(span: TraceSpan) -> str:
    return "source" if span.span_kind == "CLIENT" else "destination"


def span_upstream(span: TraceSpan) -> str | None:
    return service_of(span.attributes.get("upstream_cluster") or span.attributes.get("server.address"))


def metric_upstream(metric: MetricSeries) -> str | None:
    labels = metric.labels
    return service_of(labels.get("cluster") or labels.get("destination_service") or labels.get("deployment"))


def log_pod(log: LogLine) -> str | None:
    pod = message_fields(log).get("pod")
    return str(pod) if pod else None
