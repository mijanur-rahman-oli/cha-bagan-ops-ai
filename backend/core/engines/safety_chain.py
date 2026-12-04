"""R4/R5/R16: recovery ladder and the Chain of Responsibility safety gate.

Guardrails live here, in code, outside any LLM. Every guard names itself and its reason.
Standard library only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from backend.core.domain.config import ConfigError
from backend.core.domain.enums import AutonomyLevel
from backend.core.domain.models import ConfigRevision

# --------------------------------------------------------------------------- recovery ladder

LADDER: tuple[str, ...] = (
    "retry_with_backoff", "refresh", "circuit_break", "fall_back", "roll_back", "quarantine", "escalate",
)
# Request action names that map onto a ladder rung (config/agent.yaml uses the long names).
RUNG_OF: Mapping[str, str] = {
    "circuit_break_single_route": "circuit_break",
    "open_revert_pr": "roll_back",
}
KNOWN_ACTIONS: frozenset[str] = frozenset(LADDER) | frozenset(RUNG_OF)
# Rungs that change Git-owned mesh configuration; a self-healing controller would fight these.
CONFIG_MUTATING: frozenset[str] = frozenset({"circuit_break", "fall_back", "roll_back", "quarantine"})

GUARD_ORDER: tuple[str, ...] = (
    "human_recency", "emergency_change", "self_heal_ownership", "sync_window",
    "idempotency", "blast_radius", "autonomy_level", "approval",
)

_LEVEL_RANK = {AutonomyLevel.L0: 0, AutonomyLevel.L1: 1, AutonomyLevel.L2: 2, AutonomyLevel.L3: 3}
_AGENT_ACTORS = frozenset({"agent", "auto-agent", "ops-ai"})
_BOT_MARKERS = ("bot", "argocd", "flux", "system:", "serviceaccount", "auto-agent", "ops-ai", "auto-sync")


def rung_of(action: str) -> str:
    return RUNG_OF.get(action, action)


def ladder_from(start: str = LADDER[0]) -> tuple[str, ...]:
    """The ordered ladder starting at a rung; escalate is always last."""
    rung = rung_of(start)
    if rung not in LADDER:
        raise ValueError(f"unknown ladder rung {start!r}")
    return LADDER[LADDER.index(rung):]


def next_rung(tried: Iterable[str]) -> str:
    """The rung after the highest one already tried. Never loops back; ends at escalate."""
    highest = max((LADDER.index(rung_of(r)) for r in tried if rung_of(r) in LADDER), default=-1)
    return LADDER[min(highest + 1, len(LADDER) - 1)]


def is_agent(actor: str) -> bool:
    a = actor.lower()
    return a in _AGENT_ACTORS or a.startswith("agent:") or a.endswith("-agent")


def is_human_author(author: str) -> bool:
    a = (author or "").lower()
    return bool(a) and not any(marker in a for marker in _BOT_MARKERS)


def target_of(revision: ConfigRevision) -> str:
    return f"{revision.object_kind}/{revision.object_name}"


# --------------------------------------------------------------------------- policy


@dataclass(frozen=True)
class Controller:
    name: str
    path: str
    self_heal: bool
    app: str = ""
    revert_within_seconds: int | None = None


@dataclass(frozen=True)
class SyncWindow:
    controller: str
    kind: str                      # allow | deny
    applications: tuple[str, ...]
    active: bool
    manual_sync: bool = False
    schedule: str = ""
    duration: str = ""


def _level(value: Any, where: str) -> AutonomyLevel:
    try:
        return AutonomyLevel(str(value))
    except ValueError:
        raise ConfigError(where, f"must be one of L0, L1, L2, L3, got {value!r}") from None


def parse_controllers(raw: Any) -> tuple[Controller, ...]:
    out = []
    for c in raw or ():
        if not isinstance(c, Mapping) or not c.get("name") or not c.get("path"):
            raise ConfigError("self_heal_controllers", "each controller needs name and path")
        within = c.get("revert_within_seconds")
        out.append(Controller(str(c["name"]), str(c["path"]), bool(c.get("self_heal", False)),
                              str(c.get("app", "")), int(within) if within is not None else None))
    return tuple(out)


def parse_sync_windows(raw: Any) -> tuple[SyncWindow, ...]:
    out = []
    for w in raw or ():
        if not isinstance(w, Mapping):
            continue
        kind = str(w.get("kind", "deny"))
        if kind not in ("allow", "deny"):
            raise ConfigError("sync_windows", f"kind must be allow or deny, got {kind!r}")
        out.append(SyncWindow(str(w.get("controller", "")), kind, tuple(str(a) for a in w.get("applications") or ()),
                              bool(w.get("active", w.get("active_at_end", False))), bool(w.get("manual_sync", False)),
                              str(w.get("schedule", "")), str(w.get("duration", ""))))
    return tuple(out)


@dataclass(frozen=True)
class SafetyPolicy:
    """Built from plain mappings (config/slo.yaml `safety`, config/agent.yaml); adapters do the file I/O."""

    human_change_hold_minutes: int = 30
    emergency_pattern: str = "^EMERGENCY-"
    controllers: tuple[Controller, ...] = ()
    autonomy_default: AutonomyLevel = AutonomyLevel.L1
    autonomy_per_action: Mapping[str, AutonomyLevel] = field(default_factory=dict)
    kill_switch: bool = False
    max_actions_per_hour: int = 3
    approval_timeout_minutes: int = 10
    approver_roles: tuple[str, ...] = ("incident-commander", "sre-oncall")
    write_tools: tuple[str, ...] = ("open_revert_pr", "apply_simulated_action")
    max_failed_attempts: int = 3

    @property
    def emergency_regex(self) -> re.Pattern[str]:
        return re.compile(self.emergency_pattern)

    @staticmethod
    def from_mappings(slo_raw: Mapping[str, Any] | None, agent_raw: Mapping[str, Any] | None) -> "SafetyPolicy":
        safety = dict((slo_raw or {}).get("safety") or {})
        agent = dict(agent_raw or {})
        autonomy = dict(agent.get("autonomy") or {})
        budgets = dict(agent.get("budgets") or {})
        approvals = dict(agent.get("approvals") or {})
        tools = dict(agent.get("tools") or {})
        try:
            hold = int(safety.get("human_change_hold_minutes", 30))
            per_hour = int(budgets.get("max_actions_per_hour", 3))
            timeout = int(approvals.get("timeout_minutes", 10))
            max_failed = int(budgets.get("max_failed_attempts", 3))
        except (TypeError, ValueError):
            raise ConfigError("safety", "hold minutes, budgets and approval timeout must be integers") from None
        if hold < 0 or per_hour < 0 or timeout <= 0 or max_failed <= 0:
            raise ConfigError("safety", "hold minutes and budgets must be >= 0; timeout and max_failed_attempts > 0")
        pattern = str(safety.get("emergency_pattern", "^EMERGENCY-"))
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ConfigError("safety.emergency_pattern", f"invalid regular expression: {exc}") from None
        if approvals.get("on_timeout", "escalate") == "approve":
            raise ConfigError("approvals.on_timeout", "auto-approval on timeout is never allowed")
        per_action = {str(k): _level(v, f"autonomy.per_action.{k}")
                      for k, v in (autonomy.get("per_action") or {}).items()}
        roles = approvals.get("approver_roles") or ("incident-commander", "sre-oncall")
        return SafetyPolicy(
            human_change_hold_minutes=hold,
            emergency_pattern=pattern,
            controllers=parse_controllers(safety.get("self_heal_controllers")),
            autonomy_default=_level(autonomy.get("default", "L1"), "autonomy.default"),
            autonomy_per_action=per_action,
            kill_switch=bool(autonomy.get("kill_switch", False)),
            max_actions_per_hour=per_hour,
            approval_timeout_minutes=timeout,
            approver_roles=tuple(str(r) for r in roles),
            write_tools=tuple(str(t) for t in tools.get("write") or ("open_revert_pr", "apply_simulated_action")),
            max_failed_attempts=max_failed,
        )


# --------------------------------------------------------------------------- request and context


@dataclass(frozen=True)
class ActionRequest:
    incident_id: str
    plan_id: str
    action_id: str
    action: str
    target: str                    # Kind/name, e.g. DestinationRule/ledger-service
    actor: str
    idempotency_key: str
    dry_run: bool = False
    channel: str = "cluster"       # cluster (direct, simulated) | gitops (revert PR)
    revert_of: str | None = None   # revision id being reverted, when known

    @property
    def rung(self) -> str:
        return rung_of(self.action)

    @property
    def target_kind(self) -> str:
        return self.target.split("/", 1)[0]

    @property
    def target_name(self) -> str:
        return self.target.split("/", 1)[1]

    @property
    def fingerprint(self) -> tuple[str, ...]:
        """What an idempotency key is bound to. Actor and dry_run are deliberately excluded."""
        return (self.plan_id, self.action_id, self.action, self.target, self.channel, self.revert_of or "")


@dataclass(frozen=True)
class Approval:
    action_id: str
    approver: str
    role: str
    decision: str                  # approve | reject
    at: datetime


@dataclass(frozen=True)
class GateContext:
    request: ActionRequest
    policy: SafetyPolicy
    now: datetime                  # reference time for change recency (scenario time or wall clock)
    wall_now: datetime             # real time, for approval expiry
    revisions: Sequence[ConfigRevision] = ()
    controllers: Sequence[Controller] = ()      # extra controllers from the scenario context
    sync_windows: Sequence[SyncWindow] = ()
    used_keys: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    blast_services: Sequence[str] = ()
    blast_scope: str = ""
    attributed_target: str | None = None
    actions_last_hour: int = 0
    approval: Approval | None = None

    def target_revisions(self) -> list[ConfigRevision]:
        return [r for r in self.revisions if target_of(r) == self.request.target]

    def all_controllers(self) -> list[Controller]:
        seen, out = set(), []
        for c in (*self.policy.controllers, *self.controllers):
            if (c.name, c.path) not in seen:
                seen.add((c.name, c.path))
                out.append(c)
        return out

    def owning_controllers(self) -> list[Controller]:
        repos = {r.repository for r in self.target_revisions()} | {
            f"{r.repository}/{r.path}" for r in self.target_revisions()}
        return [c for c in self.all_controllers()
                if any(repo == c.path or repo.startswith(c.path.rstrip("/") + "/") for repo in repos)]


@dataclass(frozen=True)
class GuardResult:
    guard: str
    passed: bool
    reason: str
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GateVerdict:
    results: tuple[GuardResult, ...]
    autonomy: AutonomyLevel

    @property
    def allowed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def refusals(self) -> tuple[GuardResult, ...]:
        return tuple(r for r in self.results if not r.passed)

    @property
    def refused_by(self) -> str | None:
        return self.refusals[0].guard if self.refusals else None

    @property
    def reason(self) -> str:
        return "; ".join(f"{r.guard}: {r.reason}" for r in self.refusals) or "all guards passed"


def autonomy_for(request: ActionRequest, policy: SafetyPolicy) -> AutonomyLevel:
    if policy.kill_switch:
        return AutonomyLevel.L0
    keys = [request.action]
    if request.channel == "gitops" and request.rung == "roll_back":
        keys.append("open_revert_pr")
    if request.rung == "circuit_break":
        keys.append("circuit_break_single_route")
    keys.append(request.rung)
    for key in keys:
        if key in policy.autonomy_per_action:
            return policy.autonomy_per_action[key]
    return policy.autonomy_default


def needs_approval(request: ActionRequest, policy: SafetyPolicy) -> bool:
    """Every real (non dry-run) action below L3 needs a recorded approval from someone else."""
    return not request.dry_run and _LEVEL_RANK[autonomy_for(request, policy)] < _LEVEL_RANK[AutonomyLevel.L3]


# --------------------------------------------------------------------------- guards (Chain of Responsibility)


class Guard:
    name = ""

    def __init__(self) -> None:
        self._next: Guard | None = None

    def link(self, nxt: "Guard") -> "Guard":
        self._next = nxt
        return nxt

    def handle(self, ctx: GateContext, results: list[GuardResult], stop_on_first: bool) -> list[GuardResult]:
        result = self.check(ctx)
        results.append(result)
        if self._next is None or (stop_on_first and not result.passed):
            return results
        return self._next.handle(ctx, results, stop_on_first)

    def check(self, ctx: GateContext) -> GuardResult:  # pragma: no cover - abstract
        raise NotImplementedError

    def ok(self, reason: str, **data: Any) -> GuardResult:
        return GuardResult(self.name, True, reason, data)

    def refuse(self, reason: str, **data: Any) -> GuardResult:
        return GuardResult(self.name, False, reason, data)


class HumanRecencyGuard(Guard):
    name = "human_recency"

    def check(self, ctx: GateContext) -> GuardResult:
        hold = ctx.policy.human_change_hold_minutes
        recent = []
        for r in ctx.target_revisions():
            if r.source == "remediation" or not is_human_author(r.author):
                continue
            touched = max(t for t in (r.committed_at, r.merged_at) if t is not None)
            age = (ctx.now - touched).total_seconds() / 60
            if age < hold:
                recent.append((age, r, touched))
        if not recent:
            return self.ok(f"no human change to {ctx.request.target} in the last {hold} minutes")
        age, rev, touched = min(recent, key=lambda x: x[0])
        return self.refuse(
            f"{ctx.request.target} was changed by {rev.author} {max(age, 0):.0f} minutes ago "
            f"(revision {rev.id}, commit {rev.commit_sha}); hold is {hold} minutes - offer review instead",
            author=rev.author, revision=rev.id, changed_at=touched.isoformat(), age_minutes=round(age, 1),
            hold_minutes=hold, offer="review",
        )


class EmergencyChangeGuard(Guard):
    name = "emergency_change"

    def check(self, ctx: GateContext) -> GuardResult:
        regex = ctx.policy.emergency_regex
        req = ctx.request

        def emergency(r: ConfigRevision) -> bool:
            return r.is_emergency or any(regex.search(v or "") for v in (r.message, r.id, r.commit_sha))

        revs = ctx.target_revisions()
        reverted = next((r for r in ctx.revisions if r.id == req.revert_of), None)
        if reverted is not None and emergency(reverted):
            return self.refuse(f"revision {reverted.id} is a declared emergency change; only a human may undo it",
                               revision=reverted.id, pattern=ctx.policy.emergency_pattern)
        since = reverted.effective_at if reverted is not None else None
        hits = [r for r in revs if emergency(r) and (since is None or r.effective_at >= since)]
        if hits:
            r = max(hits, key=lambda x: x.effective_at)
            return self.refuse(
                f"{req.target} carries emergency change {r.id} ({r.commit_sha}, matches "
                f"{ctx.policy.emergency_pattern!r} or flagged is_emergency); automated undo would revert it",
                revision=r.id, author=r.author, pattern=ctx.policy.emergency_pattern)
        return self.ok("no emergency change on the target")


class SelfHealOwnershipGuard(Guard):
    name = "self_heal_ownership"

    def check(self, ctx: GateContext) -> GuardResult:
        req = ctx.request
        healers = [c for c in ctx.owning_controllers() if c.self_heal]
        if not healers:
            return self.ok("target is not owned by a self-healing controller")
        if req.channel == "gitops" or req.rung not in CONFIG_MUTATING:
            return self.ok(f"{', '.join(c.name for c in healers)} owns the target; action goes through Git or "
                           f"does not edit Git-owned config")
        paused = [c for c in healers if any(
            w.active and w.kind == "deny" and w.controller == c.name and (not w.applications or c.app in w.applications)
            for w in ctx.sync_windows)]
        if len(paused) == len(healers):
            return self.ok("an active deny sync window pauses self-heal; out-of-band change will hold",
                           controllers=[c.name for c in paused])
        c = next(c for c in healers if c not in paused)
        within = f" within {c.revert_within_seconds}s" if c.revert_within_seconds else ""
        return self.refuse(
            f"{c.name} self-heals {c.path}; a direct cluster edit of {req.target} would be reverted{within} and "
            f"fight the controller - use open_revert_pr (channel gitops)",
            controller=c.name, path=c.path, suggested_action="open_revert_pr")


class SyncWindowGuard(Guard):
    name = "sync_window"

    def check(self, ctx: GateContext) -> GuardResult:
        if ctx.request.channel != "gitops":
            return self.ok("cluster channel does not depend on a GitOps sync")
        owners = ctx.owning_controllers()
        names = {c.name for c in owners}
        apps = {c.app for c in owners if c.app}

        def applies(w: SyncWindow) -> bool:
            return (not names or w.controller in names) and (not w.applications or not apps
                                                              or bool(apps & set(w.applications)))

        windows = [w for w in ctx.sync_windows if applies(w)]
        blocking = [w for w in windows if w.kind == "deny" and w.active and not w.manual_sync]
        if blocking:
            w = blocking[0]
            return self.refuse(f"deny sync window ({w.schedule} for {w.duration}) is active on {w.controller}; "
                               f"a merged revert would not sync", controller=w.controller, schedule=w.schedule)
        allows = [w for w in windows if w.kind == "allow"]
        if allows and not any(w.active for w in allows):
            return self.refuse("no allow sync window is open; a merged revert would not sync",
                               controller=allows[0].controller)
        return self.ok("no sync window blocks a GitOps sync")


class IdempotencyGuard(Guard):
    name = "idempotency"

    def check(self, ctx: GateContext) -> GuardResult:
        prior = ctx.used_keys.get(ctx.request.idempotency_key)
        if prior is not None and tuple(prior) != ctx.request.fingerprint:
            return self.refuse(f"idempotency_key {ctx.request.idempotency_key!r} was already used for a different "
                               f"action; choose a new key", previous=list(prior))
        return self.ok("idempotency key is new or bound to this exact action")


class BlastRadiusGuard(Guard):
    name = "blast_radius"

    def check(self, ctx: GateContext) -> GuardResult:
        req = ctx.request
        if req.target == ctx.attributed_target:
            in_radius = True
        else:
            name = req.target_name
            in_radius = any(name == s or name.startswith(f"{s}-") for s in ctx.blast_services)
        if not ctx.blast_services and req.target != ctx.attributed_target:
            return self.refuse("blast radius has not been measured; an action cannot be scoped",
                               target=req.target)
        if not in_radius:
            return self.refuse(f"{req.target} is outside the measured blast radius "
                               f"({', '.join(ctx.blast_services) or 'none'}); never widen or substitute a target",
                               blast_services=list(ctx.blast_services))
        if req.rung == "quarantine" and ctx.blast_scope not in ("replica", "canary"):
            return self.refuse(f"quarantine needs a replica- or canary-scoped impact; measured scope is "
                               f"{ctx.blast_scope or 'unknown'}", scope=ctx.blast_scope)
        return self.ok(f"{req.target} is inside the measured blast radius ({ctx.blast_scope or 'scoped'})")


class AutonomyLevelGuard(Guard):
    name = "autonomy_level"

    def check(self, ctx: GateContext) -> GuardResult:
        req, policy = ctx.request, ctx.policy
        level = autonomy_for(req, policy)
        if not is_agent(req.actor):
            return self.ok(f"human operator {req.actor}; agent autonomy limits do not apply", level=level.value)
        if level is AutonomyLevel.L0:
            why = "kill switch is on" if policy.kill_switch else f"{req.action} is L0 (observe only)"
            return self.refuse(f"agent may not act: {why}", level=level.value)
        if level is AutonomyLevel.L1 and not req.dry_run:
            return self.refuse(f"{req.action} is L1 (suggest only); the agent may dry-run it, a human must execute",
                               level=level.value)
        if not req.dry_run and ctx.actions_last_hour >= policy.max_actions_per_hour:
            return self.refuse(f"platform action budget spent ({ctx.actions_last_hour}/"
                               f"{policy.max_actions_per_hour} in the last hour)", level=level.value)
        return self.ok(f"{req.action} is {level.value} for the agent", level=level.value)


class ApprovalGuard(Guard):
    name = "approval"

    def check(self, ctx: GateContext) -> GuardResult:
        req, policy = ctx.request, ctx.policy
        if not needs_approval(req, policy):
            return self.ok("no approval needed (dry run or L3 action within guardrails)")
        roles = list(policy.approver_roles)
        a = ctx.approval
        if a is None:
            return self.refuse(f"approval not granted for {req.action_id}; needs one of roles {roles}",
                               approver_roles=roles)
        if a.decision != "approve":
            return self.refuse(f"{a.approver} rejected {req.action_id}", approver=a.approver, approver_roles=roles)
        if a.role not in roles:
            return self.refuse(f"{a.approver} holds role {a.role!r}; approval needs one of {roles}",
                               approver=a.approver, approver_roles=roles)
        if a.approver == req.actor:
            return self.refuse(f"{a.approver} cannot approve their own action", approver=a.approver)
        if ctx.wall_now - a.at > timedelta(minutes=policy.approval_timeout_minutes):
            return self.refuse(f"approval by {a.approver} expired after {policy.approval_timeout_minutes} minutes; "
                               f"never auto-approved - request a fresh approval or escalate", approver=a.approver)
        return self.ok(f"approved by {a.approver} ({a.role})", approver=a.approver, role=a.role)


_GUARDS: Mapping[str, type[Guard]] = {
    "human_recency": HumanRecencyGuard,
    "emergency_change": EmergencyChangeGuard,
    "self_heal_ownership": SelfHealOwnershipGuard,
    "sync_window": SyncWindowGuard,
    "idempotency": IdempotencyGuard,
    "blast_radius": BlastRadiusGuard,
    "autonomy_level": AutonomyLevelGuard,
    "approval": ApprovalGuard,
}


class SafetyGate:
    """Runs the guards in GUARD_ORDER. By default every guard reports, so a refusal lists all reasons;
    `refused_by` is always the first failing guard in order."""

    def __init__(self, stop_on_first: bool = False) -> None:
        self._stop = stop_on_first
        guards = [_GUARDS[name]() for name in GUARD_ORDER]
        self._head = guards[0]
        node = self._head
        for g in guards[1:]:
            node = node.link(g)

    def evaluate(self, ctx: GateContext) -> GateVerdict:
        results = self._head.handle(ctx, [], self._stop)
        return GateVerdict(tuple(results), autonomy_for(ctx.request, ctx.policy))
