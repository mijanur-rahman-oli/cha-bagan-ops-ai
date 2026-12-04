"""14B / R13: platform self-observability and the three required platform alerts.

(a) slo_page_burn                - an open incident's gateway-edge SLI crossed a paging burn-rate tier;
(b) worker_stalled_or_queue_aged - the outbox worker stopped heart-beating, or queued work is older than allowed;
(c) self_heal_reverted_action    - a self-healing controller reverted a platform action we applied.

Pure evaluation over a snapshot the driving layer collects from the AuditStore. Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from backend.core.domain.config import ConfigError
from backend.core.domain.enums import EventType, Status
from backend.core.domain.models import HistoryEvent, to_display
from backend.core.domain.state_machine import Incident

FIRING, CLEARED = "firing", "cleared"


@dataclass(frozen=True)
class PlatformThresholds:
    worker_heartbeat_seconds: float = 5.0
    worker_stale_seconds: float = 15.0          # three missed heartbeats
    queue_age_threshold_seconds: float = 60.0
    revert_window_minutes: float = 60.0

    @staticmethod
    def from_mapping(raw: Mapping[str, Any] | None) -> "PlatformThresholds":
        raw = raw or {}
        if not isinstance(raw, Mapping):
            raise ConfigError("platform", "platform must be a mapping of thresholds")
        values: dict[str, float] = {}
        for name in ("worker_heartbeat_seconds", "worker_stale_seconds", "queue_age_threshold_seconds",
                     "revert_window_minutes"):
            if name in raw:
                value = raw[name]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                    raise ConfigError(f"platform.{name}", f"platform.{name} must be a positive number")
                values[name] = float(value)
        return PlatformThresholds(**values)

    def as_dict(self) -> dict[str, float]:
        return {"worker_heartbeat_seconds": self.worker_heartbeat_seconds,
                "worker_stale_seconds": self.worker_stale_seconds,
                "queue_age_threshold_seconds": self.queue_age_threshold_seconds,
                "revert_window_minutes": self.revert_window_minutes}


@dataclass(frozen=True)
class Heartbeat:
    worker_id: str
    beat_at: datetime
    age_seconds: float          # measured by the store's clock, so API/DB clock skew does not matter
    jobs_done: int = 0
    pid: int | None = None


@dataclass(frozen=True)
class QueueStats:
    pending: int = 0
    running: int = 0
    failed: int = 0
    done: int = 0
    oldest_pending_id: int | None = None
    oldest_pending_age_seconds: float | None = None

    @property
    def depth(self) -> int:
        return self.pending + self.running


@dataclass(frozen=True)
class PlatformSnapshot:
    instance_id: str
    db_ok: bool
    heartbeats: Sequence[Heartbeat] = ()
    queue: QueueStats | None = None
    incidents: Sequence[Incident] = ()
    events: Sequence[HistoryEvent] = ()     # history of every incident (shared store)

    @property
    def newest_heartbeat(self) -> Heartbeat | None:
        return min(self.heartbeats, key=lambda h: h.age_seconds, default=None)


@dataclass(frozen=True)
class Alert:
    id: str
    name: str
    state: str
    condition: str
    window: str
    evidence: tuple[Mapping[str, Any], ...] = ()
    since: datetime | None = None

    @property
    def firing(self) -> bool:
        return self.state == FIRING

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "state": self.state, "condition": self.condition,
                "window": self.window, "evidence": [dict(e) for e in self.evidence],
                "since": self.since.isoformat() if self.since else None,
                "since_display": to_display(self.since) if self.since else None}


# --------------------------------------------------------------------------------------------- helpers


def worker_alive(snapshot: PlatformSnapshot, t: PlatformThresholds) -> bool:
    newest = snapshot.newest_heartbeat
    return snapshot.db_ok and newest is not None and newest.age_seconds <= t.worker_stale_seconds


def action_counts(events: Sequence[HistoryEvent]) -> dict[str, int]:
    """Platform action outcomes across every incident (escalations are not counted as remediations)."""
    counts = {"succeeded": 0, "failed": 0, "refused": 0, "replayed": 0, "reverted": 0}
    for e in events:
        kind = e.event_type
        if kind is EventType.ACTION_EXECUTED and e.data.get("rung") != "escalate":
            counts["succeeded"] += 1
        elif kind is EventType.ACTION_FAILED:
            counts["failed"] += 1
        elif kind is EventType.ACTION_REFUSED:
            counts["refused"] += 1
        elif kind is EventType.ACTION_REPLAYED and e.data.get("kind") != "approval":
            counts["replayed"] += 1
        elif kind is EventType.ACTION_REVERTED:
            counts["reverted"] += 1
    return counts


def _tier_window(tier: Any) -> str:
    return f"{tier.long.window}/{tier.short.window}"


# --------------------------------------------------------------------------------------------- alerts


def _slo_page_burn(s: PlatformSnapshot) -> Alert:
    evidence: list[dict[str, Any]] = []
    windows: list[str] = []
    since: datetime | None = None
    ladder = ""
    for i in s.incidents:
        ind = i.indicator
        if ind is None:
            continue
        ladder = ladder or ", ".join(f"{t.factor:g}x@{_tier_window(t)}" for t in ind.tiers)
        if i.status is Status.RESOLVED:
            continue
        firing = [t for t in ind.tiers if t.firing]
        burn = float(ind.primary.burn_rate)
        over_page = bool(ind.page_threshold) and burn >= float(ind.page_threshold)
        if not firing and not over_page:
            continue
        windows.extend(_tier_window(t) for t in firing if _tier_window(t) not in windows)
        since = i.created_at if since is None or i.created_at < since else since
        evidence.append({
            "incident_id": i.id, "service": i.service, "status": i.status.value, "measured_at": ind.measured_at,
            "burn_rate": round(burn, 3), "page_threshold": ind.page_threshold,
            "firing_tiers": [{"tier": t.tier, "factor": t.factor, "window": _tier_window(t),
                              "long_burn": round(t.long.burn_rate, 3), "short_burn": round(t.short.burn_rate, 3)}
                             for t in firing],
        })
    return Alert(
        "slo_page_burn", "SLO page burn threshold crossed", FIRING if evidence else CLEARED,
        "an unresolved incident's gateway-edge SLI burns at or above a paging tier on both its long and short "
        "window (multi-window ladder from config/slo.yaml)",
        ", ".join(windows) if windows else (ladder or "burn_rate_ladder in config/slo.yaml"),
        tuple(evidence), since)


def _worker_stalled(s: PlatformSnapshot, t: PlatformThresholds, now: datetime) -> Alert:
    evidence: list[dict[str, Any]] = []
    newest = s.newest_heartbeat
    alive = worker_alive(s, t)
    since: datetime | None = None
    if not s.db_ok:
        evidence.append({"reason": "store unreachable", "detail": "cannot read worker heartbeat or outbox"})
    else:
        if newest is not None and not alive:
            evidence.append({"reason": "worker heartbeat stale", "worker_id": newest.worker_id,
                             "last_heartbeat": newest.beat_at.isoformat(),
                             "age_seconds": round(newest.age_seconds, 1), "threshold_seconds": t.worker_stale_seconds})
            since = newest.beat_at + timedelta(seconds=t.worker_stale_seconds)
        q = s.queue
        if q is not None and q.depth > 0 and not alive:
            evidence.append({"reason": "work queued with no live worker", "queue_depth": q.depth,
                             "pending": q.pending, "running": q.running})
        if q is not None and q.oldest_pending_age_seconds is not None \
                and q.oldest_pending_age_seconds > t.queue_age_threshold_seconds:
            evidence.append({"reason": "action queue age exceeded", "oldest_job_id": q.oldest_pending_id,
                             "age_seconds": round(q.oldest_pending_age_seconds, 1),
                             "threshold_seconds": t.queue_age_threshold_seconds})
            aged_at = now - timedelta(seconds=q.oldest_pending_age_seconds - t.queue_age_threshold_seconds)
            since = aged_at if since is None or aged_at < since else since
    return Alert(
        "worker_stalled_or_queue_aged", "Worker stalled or action queue age exceeded", FIRING if evidence else CLEARED,
        f"no worker heartbeat for > {t.worker_stale_seconds:g}s (beat every {t.worker_heartbeat_seconds:g}s), or "
        f"queued jobs with no live worker, or oldest pending outbox job older than {t.queue_age_threshold_seconds:g}s",
        f"heartbeat {t.worker_stale_seconds:g}s / queue age {t.queue_age_threshold_seconds:g}s",
        tuple(evidence), since)


def _self_heal_reverted(s: PlatformSnapshot, t: PlatformThresholds, now: datetime) -> Alert:
    start = now - timedelta(minutes=t.revert_window_minutes)
    reverts = sorted((e for e in s.events if e.event_type is EventType.ACTION_REVERTED and e.timestamp >= start),
                     key=lambda e: e.timestamp)
    evidence = tuple({"event_id": e.id, "incident_id": e.entity_id, "at": e.timestamp.isoformat(),
                      "at_display": to_display(e.timestamp), "controller": e.data.get("controller"),
                      "target": e.data.get("target"), "field": e.data.get("field"),
                      "applied": e.data.get("applied"), "restored": e.data.get("restored"),
                      "action_id": e.data.get("action_id"), "idempotency_key": e.data.get("idempotency_key")}
                     for e in reverts)
    return Alert(
        "self_heal_reverted_action", "Self-healing controller reverted a platform action",
        FIRING if evidence else CLEARED,
        "an action_reverted event (a GitOps/self-healing controller restored the value an applied action changed) "
        f"in the last {t.revert_window_minutes:g} minutes",
        f"last {t.revert_window_minutes:g}m", evidence, reverts[0].timestamp if reverts else None)


def evaluate(snapshot: PlatformSnapshot, thresholds: PlatformThresholds, now: datetime) -> tuple[Alert, Alert, Alert]:
    return (_slo_page_burn(snapshot), _worker_stalled(snapshot, thresholds, now),
            _self_heal_reverted(snapshot, thresholds, now))


__all__ = ["Alert", "Heartbeat", "PlatformSnapshot", "PlatformThresholds", "QueueStats", "action_counts", "evaluate",
           "worker_alive", "FIRING", "CLEARED"]
