"""One Remediation port over two channels: direct `cluster` actions and the `gitops` revert-PR saga."""
from __future__ import annotations

from typing import Any, Mapping

from backend.adapters.remediation.git_pr_saga import GitPrSaga
from backend.adapters.remediation.simulated_cluster import SimulatedCluster


class ChannelRouter:
    def __init__(self, cluster: SimulatedCluster, saga: GitPrSaga) -> None:
        self.cluster, self.saga = cluster, saga
        self._channel_of: dict[str, str] = {}

    def execute(self, action: Mapping[str, Any], idempotency_key: str, dry_run: bool) -> Mapping[str, Any]:
        channel = str(action.get("channel", "cluster"))
        if channel not in ("cluster", "gitops"):
            return {"ok": False, "error": f"unknown channel {channel!r}"}
        if not dry_run:
            self._channel_of.setdefault(idempotency_key, channel)
        port = self.saga if channel == "gitops" else self.cluster
        return port.execute(action, idempotency_key, dry_run)

    def undo(self, idempotency_key: str) -> Mapping[str, Any]:
        channel = self._channel_of.get(idempotency_key)
        if channel is None:
            return {"ok": False, "error": f"unknown idempotency key {idempotency_key!r}"}
        return (self.saga if channel == "gitops" else self.cluster).undo(idempotency_key)
