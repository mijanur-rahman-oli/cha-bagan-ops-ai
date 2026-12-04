"""Remediation adapter: an in-memory simulated cluster (channel `cluster`).

Second line of idempotency: a key already applied returns its stored result and never re-applies.
`undo` restores the value that was live before the key was applied.
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Iterable, Mapping

from backend.core.domain.models import ConfigRevision

# Values a connection-pool style field cannot run with (Scenario H: the prior revision held "0").
DEFAULT_BROKEN_VALUES = frozenset({"0", "", "null"})

# Fields each ladder rung writes when the action does not name one.
_RUNG_FIELDS: Mapping[str, tuple[str, str]] = {
    "retry_with_backoff": ("retryPolicy.backoff", "exponential"),
    "refresh": ("endpoints.refreshed", "true"),
    "circuit_break": ("trafficPolicy.outlierDetection.consecutive5xxErrors", "5"),
    "fall_back": ("routing.fallback", "enabled"),
    "quarantine": ("quarantined", "true"),
}


class SimulatedCluster:
    def __init__(self, faults: Mapping[str, str] | None = None,
                 broken_values: Iterable[str] = DEFAULT_BROKEN_VALUES) -> None:
        self._lock = threading.RLock()
        self._live: dict[tuple[str, str], str] = {}
        self._ledger: dict[str, dict[str, Any]] = {}
        self._faults = dict(faults or {})          # target -> error message, to rehearse failures
        self._broken = frozenset(broken_values)
        self._self_heal: dict[str, str] = {}       # target -> controller that restores Git state after a direct edit

    # setup / inspection -----------------------------------------------------
    def seed(self, revisions: Iterable[ConfigRevision]) -> None:
        """Load the live state Git says the cluster holds (latest revision per field wins)."""
        with self._lock:
            for r in sorted(revisions, key=lambda x: x.effective_at):
                self._live[(f"{r.object_kind}/{r.object_name}", r.field)] = r.current_value

    def inject_fault(self, target: str, error: str) -> None:
        with self._lock:
            self._faults[target] = error

    def enable_self_heal(self, target: str, controller: str = "argocd") -> None:
        """Rehearse 14B alert (c): a self-healing controller owns `target` and immediately restores the value
        that was live before any direct `cluster` edit (the safety chain normally refuses such edits first)."""
        with self._lock:
            self._self_heal[target] = controller

    def clear_fault(self, target: str) -> None:
        with self._lock:
            self._faults.pop(target, None)

    def live_value(self, target: str, field: str) -> str | None:
        with self._lock:
            return self._live.get((target, field))

    def set_live(self, target: str, field: str, value: str | None) -> str | None:
        """Used by the simulated GitOps controller on sync. Returns the value it replaced."""
        with self._lock:
            previous = self._live.get((target, field))
            if value is None:
                self._live.pop((target, field), None)
            else:
                self._live[(target, field)] = value
            return previous

    def is_broken(self, value: str | None) -> bool:
        return value is None or value in self._broken

    def healthy(self, target: str, field: str) -> bool:
        value = self.live_value(target, field)
        return value is not None and value not in self._broken

    # Remediation port ---------------------------------------------------------
    def execute(self, action: Mapping[str, Any], idempotency_key: str, dry_run: bool) -> Mapping[str, Any]:
        with self._lock:
            if idempotency_key in self._ledger and not dry_run:
                return {**copy.deepcopy(self._ledger[idempotency_key]["result"]), "replayed": True}
            target = str(action.get("target", ""))
            rung = str(action.get("rung") or action.get("action", ""))
            field, value, error = self._resolve(rung, action)
            if error:
                return {"ok": False, "channel": "cluster", "error": error, "target": target}
            if target in self._faults:
                return {"ok": False, "channel": "cluster", "target": target,
                        "error": f"apply failed: {self._faults[target]}"}
            previous = self._live.get((target, field), action.get("from_value"))
            change = {"target": target, "field": field, "from": previous, "to": value}
            if dry_run:
                return {"ok": True, "channel": "cluster", "dry_run": True, "would_change": change,
                        "would_be_healthy": value not in self._broken}
            self._live[(target, field)] = value
            result = {"ok": True, "channel": "cluster", "applied": change, "live_value": value,
                      "healthy": value not in self._broken, "replayed": False}
            if value in self._broken:
                result["warning"] = f"{field}={value!r} is not a serviceable value; expect the symptom to persist"
            controller = self._self_heal.get(target)
            if controller is not None:
                if previous is None:
                    self._live.pop((target, field), None)
                else:
                    self._live[(target, field)] = previous
                result.update(reverted_by=controller, restored=previous, live_value=previous,
                              healthy=previous is not None and previous not in self._broken)
            self._ledger[idempotency_key] = {"result": copy.deepcopy(result), "undo": (target, field, previous)}
            return result

    def undo(self, idempotency_key: str) -> Mapping[str, Any]:
        with self._lock:
            entry = self._ledger.get(idempotency_key)
            if entry is None:
                return {"ok": False, "error": f"unknown idempotency key {idempotency_key!r}"}
            if entry.get("undone"):
                return {"ok": True, "replayed": True, "restored": entry["undone"]}
            target, field, previous = entry["undo"]
            if previous is None:
                self._live.pop((target, field), None)
            else:
                self._live[(target, field)] = previous
            entry["undone"] = {"target": target, "field": field, "value": previous}
            return {"ok": True, "replayed": False, "restored": entry["undone"]}

    @staticmethod
    def _resolve(rung: str, action: Mapping[str, Any]) -> tuple[str, str, str]:
        if rung == "roll_back":
            field, value = action.get("field"), action.get("to_value")
            if not field or value is None:
                return "", "", "roll_back needs the attributed field and its previous value"
            return str(field), str(value), ""
        if rung in _RUNG_FIELDS:
            field, value = _RUNG_FIELDS[rung]
            return str(action.get("field") or field), str(action.get("to_value") or value), ""
        return "", "", f"the simulated cluster cannot run {rung!r}"
