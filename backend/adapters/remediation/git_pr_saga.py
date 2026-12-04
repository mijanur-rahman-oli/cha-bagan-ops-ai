"""R11: roll back through Git as a compensable Saga (channel `gitops`).

Steps, in order:  safety_chain -> revert_pr -> approval_ci -> sync_confirmed -> verify
On a failure every completed step is compensated in reverse order, so Git and the cluster end where
they started. The Git host and GitOps controller here are in-memory simulations; a real adapter would
swap them for a forge API and an Argo CD client without touching the core.
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from backend.adapters.remediation.simulated_cluster import SimulatedCluster

SafetyCheck = Callable[[Mapping[str, Any]], tuple[bool, str]]
STEPS = ("safety_chain", "revert_pr", "approval_ci", "sync_confirmed", "verify")


@dataclass
class PullRequest:
    id: str
    repo: str
    target: str
    field: str
    from_value: str | None
    to_value: str
    title: str
    state: str = "open"            # open | merged | closed
    approved_by: str | None = None
    ci: str = "pending"            # pending | success | failure
    merge_sha: str | None = None


class SimulatedGitHost:
    def __init__(self, ci_failures: set[str] | None = None) -> None:
        self._prs: dict[str, PullRequest] = {}
        self._seq = itertools.count(1)
        self.ci_failures = set(ci_failures or ())   # targets whose CI fails, to rehearse compensation
        self.reverted: list[str] = []

    def open_revert_pr(self, repo: str, target: str, field: str, from_value: str | None, to_value: str,
                       title: str) -> PullRequest:
        pr = PullRequest(f"PR-{next(self._seq)}", repo, target, field, from_value, to_value, title)
        self._prs[pr.id] = pr
        return pr

    def get(self, pr_id: str) -> PullRequest:
        return self._prs[pr_id]

    def approve(self, pr_id: str, approver: str) -> None:
        self._prs[pr_id].approved_by = approver

    def run_ci(self, pr_id: str) -> str:
        pr = self._prs[pr_id]
        pr.ci = "failure" if pr.target in self.ci_failures else "success"
        return pr.ci

    def merge(self, pr_id: str) -> str:
        pr = self._prs[pr_id]
        if pr.state != "open" or not pr.approved_by or pr.ci != "success":
            raise RuntimeError(f"{pr_id} is not mergeable (state={pr.state}, approved={bool(pr.approved_by)}, "
                               f"ci={pr.ci})")
        pr.state = "merged"
        pr.merge_sha = hashlib.sha1(f"{pr.id}:{pr.to_value}".encode()).hexdigest()[:7]
        return pr.merge_sha

    def close(self, pr_id: str) -> None:
        pr = self._prs[pr_id]
        if pr.state == "open":
            pr.state = "closed"

    def revert_merge(self, sha: str) -> str:
        self.reverted.append(sha)
        return hashlib.sha1(f"revert:{sha}".encode()).hexdigest()[:7]


class SimulatedGitOps:
    """Argo CD stand-in: syncs a merged revision into the simulated cluster unless a deny window is active."""

    def __init__(self, cluster: SimulatedCluster, deny_windows: set[str] | None = None) -> None:
        self.cluster = cluster
        self.deny_windows = set(deny_windows or ())   # apps with an active deny window

    def sync(self, app: str, pr: PullRequest) -> dict[str, Any]:
        if app in self.deny_windows:
            return {"synced": False, "reason": f"deny sync window active on {app}"}
        previous = self.cluster.set_live(pr.target, pr.field, pr.to_value)
        return {"synced": True, "revision": pr.merge_sha, "previous": previous}

    def restore(self, target: str, field: str, value: str | None) -> None:
        self.cluster.set_live(target, field, value)


@dataclass
class _SagaRun:
    action: dict[str, Any]
    done: list[str] = field(default_factory=list)
    log: list[dict[str, Any]] = field(default_factory=list)
    pr_id: str | None = None
    merge_sha: str | None = None
    previous_live: str | None = None
    synced: bool = False
    result: dict[str, Any] | None = None
    undone: bool = False


class GitPrSaga:
    def __init__(self, cluster: SimulatedCluster | None = None, git: SimulatedGitHost | None = None,
                 gitops: SimulatedGitOps | None = None, safety_check: SafetyCheck | None = None,
                 app: str = "infra-mesh", repo: str = "infra/mesh") -> None:
        self.cluster = cluster or SimulatedCluster()
        self.git = git or SimulatedGitHost()
        self.gitops = gitops or SimulatedGitOps(self.cluster)
        self._safety = safety_check
        self._app, self._repo = app, repo
        self._runs: dict[str, _SagaRun] = {}
        self._lock = threading.RLock()

    def bind_safety_check(self, check: SafetyCheck) -> None:
        """Wire the core safety gate in after construction (it needs this adapter to exist first)."""
        self._safety = check

    # Remediation port ---------------------------------------------------------
    def execute(self, action: Mapping[str, Any], idempotency_key: str, dry_run: bool) -> Mapping[str, Any]:
        with self._lock:
            run = self._runs.get(idempotency_key)
            if run is not None and run.result is not None and not dry_run:
                return {**copy.deepcopy(run.result), "replayed": True}
            run = _SagaRun(dict(action))
            if dry_run:
                ok, note = self._step_safety(run)
                return {"ok": ok, "channel": "gitops", "dry_run": True, "steps": list(STEPS),
                        "safety_chain": note}
            self._runs[idempotency_key] = run
            for name in STEPS:
                ok, note = getattr(self, f"_step_{name.split('_')[0]}")(run)
                run.log.append({"step": name, "ok": ok, "note": note})
                if not ok:
                    compensations = self._compensate(run)
                    run.result = {"ok": False, "channel": "gitops", "error": f"{name} failed: {note}",
                                  "failed_step": name, "steps": run.log, "compensations": compensations,
                                  "pr": run.pr_id, "replayed": False}
                    return copy.deepcopy(run.result)
                run.done.append(name)
            run.result = {"ok": True, "channel": "gitops", "steps": run.log, "pr": run.pr_id,
                          "merge_sha": run.merge_sha, "live_value": self.cluster.live_value(
                              str(action.get("target")), str(action.get("field"))), "replayed": False}
            return copy.deepcopy(run.result)

    def undo(self, idempotency_key: str) -> Mapping[str, Any]:
        with self._lock:
            run = self._runs.get(idempotency_key)
            if run is None:
                return {"ok": False, "error": f"unknown idempotency key {idempotency_key!r}"}
            if run.undone:
                return {"ok": True, "replayed": True}
            return {"ok": True, "replayed": False, "compensations": self._compensate(run)}

    # steps ---------------------------------------------------------------------
    def _step_safety(self, run: _SagaRun) -> tuple[bool, str]:
        if self._safety is None:
            return False, "safety chain is not bound; refusing to act"
        try:
            return self._safety(run.action)
        except Exception as exc:  # a broken check is a refusal, never a pass
            return False, f"safety chain error: {exc}"

    def _step_revert(self, run: _SagaRun) -> tuple[bool, str]:
        a = run.action
        if not a.get("field") or a.get("to_value") is None:
            return False, "no attributed field and previous value to revert to"
        pr = self.git.open_revert_pr(self._repo, str(a["target"]), str(a["field"]), a.get("from_value"),
                                     str(a["to_value"]), f"revert {a.get('revision_id') or a.get('change_event')}: "
                                     f"{a['field']} {a.get('from_value')} -> {a['to_value']} ({a.get('incident_id')})")
        run.pr_id = pr.id
        return True, f"opened {pr.id}"

    def _step_approval(self, run: _SagaRun) -> tuple[bool, str]:
        approver = run.action.get("approved_by")
        if not approver:
            return False, f"{run.pr_id} has no recorded approval"
        self.git.approve(run.pr_id, str(approver))
        if self.git.run_ci(run.pr_id) != "success":
            return False, f"CI failed on {run.pr_id}"
        try:
            run.merge_sha = self.git.merge(run.pr_id)
        except RuntimeError as exc:
            return False, str(exc)
        return True, f"approved by {approver}, CI green, merged {run.merge_sha}"

    def _step_sync(self, run: _SagaRun) -> tuple[bool, str]:
        pr = self.git.get(run.pr_id)
        res = self.gitops.sync(self._app, pr)
        if not res["synced"]:
            return False, res["reason"]
        run.previous_live, run.synced = res["previous"], True
        live = self.cluster.live_value(pr.target, pr.field)
        if live != pr.to_value:
            return False, f"sync reported done but live {pr.field}={live!r}"
        return True, f"synced {run.merge_sha}; live {pr.field}={live}"

    def _step_verify(self, run: _SagaRun) -> tuple[bool, str]:
        pr = self.git.get(run.pr_id)
        live = self.cluster.live_value(pr.target, pr.field)
        if self.cluster.is_broken(live):
            return False, f"live {pr.field}={live!r} is not serviceable; the prior revision is also broken"
        return True, f"live {pr.field}={live} is serviceable"

    # compensation ---------------------------------------------------------------
    def _compensate(self, run: _SagaRun) -> list[str]:
        """Undo completed steps in reverse. Also covers a sync that applied before its own check failed."""
        notes = []
        a = run.action
        if run.synced:
            self.gitops.restore(str(a["target"]), str(a["field"]), run.previous_live)
            notes.append(f"sync_confirmed: restored live {a['field']}={run.previous_live!r}")
            run.synced = False
        if run.merge_sha:
            notes.append(f"approval_ci: reverted merge {run.merge_sha} as {self.git.revert_merge(run.merge_sha)}")
            run.merge_sha = None
        if run.pr_id and self.git.get(run.pr_id).state == "open":
            self.git.close(run.pr_id)
            notes.append(f"revert_pr: closed {run.pr_id}")
        notes.append("safety_chain: nothing to undo")
        run.undone = True
        return notes
