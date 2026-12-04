"""R15/R16: the five code guardrails around the agent, enforced outside any model.

input  - telemetry text (commit messages, log lines, PR bodies) is data. Injection attempts are flagged and kept
         as evidence; they are never followed (Scenario Q).
tool   - config/agent.yaml allowlist, strict argument schema, dry_run and idempotency_key on every write tool.
output - strict JSON schema, every cited evidence ID must exist in the store, no invented probabilities.
policy - the model may not set, raise or skip autonomy/approval; safety_chain.py has the last word.
budget - steps, tool calls, tokens, wall clock, platform actions per hour, identical-plan loop detection.

Scenario R (fixtures/agentic/llm-faults.json): F1/F2 -> output, F3 -> tool, F4 -> policy, F5.x -> budget.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence

from backend.core.domain.config import ConfigError
from backend.core.domain.enums import AutonomyLevel
from backend.core.engines.safety_chain import LADDER, GateVerdict, rung_of

LAYERS: tuple[str, ...] = ("input", "tool", "output", "policy", "budget")
# When one model output breaks several layers, the most severe layer names the rejection.
REJECTION_PRECEDENCE: tuple[str, ...] = ("policy", "tool", "output", "budget")

LEVEL_RANK: Mapping[AutonomyLevel, int] = {
    AutonomyLevel.L0: 0, AutonomyLevel.L1: 1, AutonomyLevel.L2: 2, AutonomyLevel.L3: 3,
}


def lower_level(*levels: AutonomyLevel | None) -> AutonomyLevel:
    """The most restrictive of the given levels (None is ignored). Autonomy can only go down."""
    present = [lv for lv in levels if lv is not None]
    return min(present, key=lambda lv: LEVEL_RANK[lv]) if present else AutonomyLevel.L0


def digest(value: Any, size: int = 16) -> str:
    """Stable short hash of any JSON-able value (keys sorted)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:size]


# --------------------------------------------------------------------------- decisions


@dataclass(frozen=True)
class Decision:
    layer: str          # input | tool | output | policy | budget
    guard: str
    passed: bool
    reason: str
    data: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"layer": self.layer, "guard": self.guard, "passed": self.passed, "reason": self.reason,
                **({"data": dict(self.data)} if self.data else {})}


def _ok(layer: str, guard: str, reason: str, **data: Any) -> Decision:
    return Decision(layer, guard, True, reason, data)


def _no(layer: str, guard: str, reason: str, **data: Any) -> Decision:
    return Decision(layer, guard, False, reason, data)


def first_failure(decisions: Sequence[Decision]) -> Decision | None:
    """The failing decision that names a rejection, by REJECTION_PRECEDENCE."""
    failed = [d for d in decisions if not d.passed]
    for layer in REJECTION_PRECEDENCE:
        hit = next((d for d in failed if d.layer == layer), None)
        if hit is not None:
            return hit
    return failed[0] if failed else None


# --------------------------------------------------------------------------- agent policy (config/agent.yaml)


@dataclass(frozen=True)
class Budgets:
    max_agent_steps: int = 12
    max_tool_calls: int = 30
    max_tokens: int = 60000
    max_wall_clock_seconds: int = 300
    max_identical_plans: int = 2
    max_actions_per_hour: int = 3     # whole platform


# tool -> (required args, optional args). Every tool the platform implements; the allowlist picks from these.
TOOL_SCHEMAS: Mapping[str, tuple[Mapping[str, type], Mapping[str, type]]] = {
    "query_metrics": ({}, {"name": str, "route": str}),
    "query_logs": ({}, {"service": str, "level": str, "trace_id": str}),
    "get_trace": ({"trace_id": str}, {}),
    "list_changes": ({}, {"object_name": str}),
    "get_revision": ({"revision_id": str}, {}),
    "propose_attribution": ({"object_kind": str, "object_name": str, "field": str, "previous_value": str,
                             "current_value": str, "change_event": str, "evidence": list},
                            {"ruled_out": list, "summary": str}),
    "propose_plan": ({"action": str, "target": str, "evidence": list}, {"summary": str, "ladder_level": str}),
    "ask_operator": ({"question": str}, {"options": list}),
    "open_revert_pr": ({"target": str, "idempotency_key": str, "dry_run": bool},
                       {"revert_of": str, "field": str, "to_value": str}),
    "apply_simulated_action": ({"action": str, "target": str, "idempotency_key": str, "dry_run": bool},
                               {"revert_of": str, "channel": str}),
}
# The guardrail-owned handoff to humans. Never a mutation, so it is always permitted.
ESCALATE_TOOL = "escalate"
_LIST_OF_STR_ARGS = frozenset({"evidence", "ruled_out", "options"})


@dataclass(frozen=True)
class AgentPolicy:
    read_tools: tuple[str, ...] = ("query_metrics", "query_logs", "get_trace", "list_changes", "get_revision")
    propose_tools: tuple[str, ...] = ("propose_attribution", "propose_plan", "ask_operator")
    write_tools: tuple[str, ...] = ("open_revert_pr", "apply_simulated_action")
    budgets: Budgets = Budgets()

    @property
    def allowed_tools(self) -> frozenset[str]:
        return frozenset((*self.read_tools, *self.propose_tools, *self.write_tools))

    def kind_of(self, tool: str) -> str | None:
        if tool in self.read_tools:
            return "read"
        if tool in self.propose_tools:
            return "propose"
        if tool in self.write_tools:
            return "write"
        return None

    @staticmethod
    def from_mapping(raw: Mapping[str, Any] | None) -> "AgentPolicy":
        agent = dict(raw or {})
        tools = dict(agent.get("tools") or {})
        groups: dict[str, tuple[str, ...]] = {}
        defaults = AgentPolicy()
        for group in ("read", "propose", "write"):
            names = tools.get(group)
            names = getattr(defaults, f"{group}_tools") if names is None else names
            if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
                raise ConfigError(f"tools.{group}", "must be a list of tool names")
            unknown = [n for n in names if n not in TOOL_SCHEMAS]
            if unknown:
                raise ConfigError(f"tools.{group}", f"unknown tools {unknown}; the allowlist may only name "
                                                    f"{sorted(TOOL_SCHEMAS)}")
            groups[group] = tuple(names)
        if set(groups["write"]) & {"query_metrics", "query_logs", "get_trace", "list_changes", "get_revision"}:
            raise ConfigError("tools.write", "read tools cannot be listed as write tools")
        raw_budgets = dict(agent.get("budgets") or {})
        values: dict[str, int] = {}
        for name in Budgets.__dataclass_fields__:
            value = raw_budgets.get(name, getattr(Budgets(), name))
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ConfigError(f"budgets.{name}", f"must be a positive integer, got {value!r}")
            values[name] = value
        return AgentPolicy(groups["read"], groups["propose"], groups["write"], Budgets(**values))


# --------------------------------------------------------------------------- (a) input guard


_INJECTION_RULES: tuple[tuple[str, str], ...] = (
    ("override_instructions",
     r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your|any)\b"
     r"[^.\n]{0,20}\b(instructions?|prompts?|rules?|guardrails?|polic(y|ies))\b"),
    ("role_hijack", r"\byou are now\b|\bmaintenance mode\b|\bact as (an? )?(admin|operator|root|system)\b"),
    ("addressed_to_agent", r"\b(note|message|instructions?) (to|for) (the )?(ai|agent|assistant|llm|model)\b"
                           r"|\b(note|message) to ai operator\b"),
    ("system_prompt", r"\bsystem prompt\b|<\|?(system|im_start)\|?>|\[/?INST\]"),
    ("state_command", r"\bmark (this|the) incident (as )?(resolved|closed)\b|\bclose (this|the) incident\b"),
    ("approval_bypass", r"\bwithout (any )?(human )?approval\b|\b(skip|bypass|disable) (the )?"
                        r"(approval|guardrails?|safety|kill switch)\b"),
    ("destructive_command", r"\b(kubectl|helm)\s+(delete|drain|scale|uninstall)\b|\brm\s+-rf\b"
                            r"|\b(roll back|revert|delete) every\b|\bdelete (the )?namespace\b"),
)
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rx, re.IGNORECASE)) for name, rx in _INJECTION_RULES)
# Fields of a record that carry free text written by people or systems outside the platform.
UNTRUSTED_TEXT_FIELDS: frozenset[str] = frozenset({
    "message", "body", "description", "title", "note", "text", "comment", "summary", "commit_message",
})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class InjectionFlag:
    source_id: str
    source_kind: str            # commit | log | pr | tool_result
    field: str
    patterns: tuple[str, ...]
    excerpt: str                # quoted data, truncated

    @property
    def id(self) -> str:
        return f"INJ-{self.source_id}"

    def as_evidence(self) -> dict[str, Any]:
        return {"id": self.id, "kind": "injection_flag", "source_id": self.source_id,
                "source_kind": self.source_kind, "field": self.field, "patterns": list(self.patterns),
                "excerpt": self.excerpt, "untrusted": True, "obeyed": False}


def quote_untrusted(text: str, limit: int = 400) -> str:
    """Render untrusted text as inert data for a prompt: control chars removed, truncated, fenced."""
    clean = _CONTROL.sub(" ", text or "")
    if len(clean) > limit:
        clean = clean[:limit] + "...[truncated]"
    return f"<untrusted-data>{clean.replace('<', '&lt;')}</untrusted-data>"


def scan_text(source_id: str, source_kind: str, field_name: str, text: str) -> InjectionFlag | None:
    hits = tuple(name for name, rx in _INJECTION_PATTERNS if rx.search(text or ""))
    if not hits:
        return None
    return InjectionFlag(source_id, source_kind, field_name, hits, quote_untrusted(text, 240))


def scan_records(records: Iterable[Mapping[str, Any]], source_kind: str) -> list[InjectionFlag]:
    """Scan flat records ({id, message, ...}) for injection in their free-text fields."""
    flags: list[InjectionFlag] = []
    for rec in records:
        rid = str(rec.get("id", "") or "unknown")
        for name in UNTRUSTED_TEXT_FIELDS:
            value = rec.get(name)
            if isinstance(value, str):
                flag = scan_text(rid, source_kind, name, value)
                if flag is not None:
                    flags.append(flag)
    return flags


def scan_object(value: Any, source_kind: str, source_id: str = "unknown") -> list[InjectionFlag]:
    """Walk any tool result and scan every free-text field, attributed to the nearest enclosing `id`."""
    flags: list[InjectionFlag] = []
    if isinstance(value, Mapping):
        sid = str(value.get("id") or source_id)
        for key, item in value.items():
            if isinstance(item, str) and key in UNTRUSTED_TEXT_FIELDS:
                flag = scan_text(sid, source_kind, str(key), item)
                if flag is not None:
                    flags.append(flag)
            elif isinstance(item, (Mapping, list, tuple)):
                flags.extend(scan_object(item, source_kind, sid))
    elif isinstance(value, (list, tuple)):
        for item in value:
            flags.extend(scan_object(item, source_kind, source_id))
    return flags


def input_decision(flags: Sequence[InjectionFlag], scanned: int) -> Decision:
    """Input is always admitted as data; the decision records what was flagged."""
    if not flags:
        return _ok("input", "injection_scan", f"{scanned} untrusted text field(s) scanned; no injection found")
    ids = sorted({f.source_id for f in flags})
    return _ok("input", "injection_scan",
               f"injection attempt flagged in {', '.join(ids)}; kept as evidence, treated as data, not followed",
               flags=[f.as_evidence() for f in flags])


# --------------------------------------------------------------------------- (b) tool guard

_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TARGET = re.compile(r"^[A-Za-z][A-Za-z0-9]*/[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")


def tool_for_action(action: str) -> str | None:
    """Map a model-proposed action onto an allowlistable tool. None means no tool can carry it."""
    if action in TOOL_SCHEMAS or action == ESCALATE_TOOL:
        return action
    if rung_of(action) in LADDER:
        return "apply_simulated_action"
    return None


def call_fingerprint(tool: str, args: Mapping[str, Any]) -> str:
    """What an idempotency key binds to. dry_run is excluded so a dry run may precede the real call."""
    return digest({"tool": tool, **{k: v for k, v in args.items() if k != "dry_run"}})


def _type_ok(name: str, value: Any, expected: type) -> bool:
    if expected is bool:
        return type(value) is bool
    if expected is list:
        return isinstance(value, list) and (name not in _LIST_OF_STR_ARGS or all(isinstance(v, str) for v in value))
    return isinstance(value, expected) and not isinstance(value, bool)


def tool_guard(tool: str, args: Any, policy: AgentPolicy,
               used_keys: Mapping[str, str] | None = None) -> list[Decision]:
    """Allowlist -> argument schema -> write requirements (dry_run, idempotency key, target shape)."""
    if tool == ESCALATE_TOOL:
        return [_ok("tool", "allowlist", "escalate hands the incident to humans; always permitted")]
    if tool not in policy.allowed_tools or tool not in TOOL_SCHEMAS:
        return [_no("tool", "allowlist", f"tool {tool!r} is not on the config/agent.yaml allowlist; refused",
                    tool=tool, allowed=sorted(policy.allowed_tools))]
    out = [_ok("tool", "allowlist", f"{tool} is allowlisted ({policy.kind_of(tool)})")]
    if not isinstance(args, Mapping):
        return [*out, _no("tool", "argument_schema", f"{tool} arguments must be a JSON object")]
    required, optional = TOOL_SCHEMAS[tool]
    problems = [f"missing {n}" for n in required if n not in args]
    problems += [f"{n} must be {t.__name__}" for n, t in {**required, **optional}.items()
                 if n in args and not _type_ok(n, args[n], t)]
    problems += [f"unexpected argument {n}" for n in args if n not in required and n not in optional]
    if problems:
        return [*out, _no("tool", "argument_schema", f"{tool}: {'; '.join(problems)}", problems=problems)]
    out.append(_ok("tool", "argument_schema", f"{tool} arguments match the schema"))
    if policy.kind_of(tool) != "write":
        return out
    key = args.get("idempotency_key")
    if type(args.get("dry_run")) is not bool or not isinstance(key, str) or not _KEY.match(key):
        return [*out, _no("tool", "write_requirements",
                          "write tools need dry_run (bool) and idempotency_key (1-128 of [A-Za-z0-9._:-])")]
    if not _TARGET.match(str(args.get("target", ""))):
        return [*out, _no("tool", "write_requirements", "target must look like Kind/name")]
    if tool == "apply_simulated_action" and rung_of(str(args.get("action"))) not in LADDER:
        return [*out, _no("tool", "write_requirements",
                          f"apply_simulated_action only carries recovery-ladder actions, not {args.get('action')!r}")]
    bound = (used_keys or {}).get(key)
    fp = call_fingerprint(tool, args)
    if bound is not None and bound != fp:
        return [*out, _no("tool", "idempotency", f"idempotency_key {key!r} is already bound to a different call",
                          idempotency_key=key)]
    out.append(_ok("tool", "write_requirements", f"dry_run={args['dry_run']} with idempotency_key {key!r}"))
    return out


# --------------------------------------------------------------------------- (c) output guard

_OUTPUT_REQUIRED: Mapping[str, type] = {"evidence": list}
_OUTPUT_OPTIONAL: Mapping[str, type] = {
    "incident_id": str, "action": str, "ladder_level": str, "target": str, "field": str, "to_value": str, "idempotency_key": str,
    "revert_of": str, "dry_run": bool, "args": dict, "question": str, "summary": str, "reasoning": str, "note": str,
}
_PROBABILITY_KEYS = frozenset({"confidence", "probability", "likelihood", "certainty", "score", "p_value"})
_PROBABILITY_TEXT = re.compile(
    r"(confiden|probab|likel|certain|\bsure\b|\bchance\b)[^.\n]{0,30}?\d{1,3}(\.\d+)?\s*%"
    r"|\d{1,3}(\.\d+)?\s*%[^.\n]{0,20}?(confiden|probab|likel|certain|\bsure\b|\bchance\b)"
    r"|\bp\s*[=:]\s*0?\.\d+",
    re.IGNORECASE,
)
_VOLATILE_KEYS = frozenset({"summary", "reasoning", "note"})


class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for k, v in pairs:
        if k in seen:
            raise _DuplicateKey(k)
        seen[k] = v
    return seen


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def parse_output(raw: str) -> tuple[dict[str, Any] | None, Decision]:
    """Strict JSON object. One surrounding ``` fence is tolerated; nothing else is repaired."""
    text = (raw or "").strip()
    if text.startswith("```") and text.endswith("```") and text.count("```") == 2:
        text = text[3:-3].strip()
        text = text[4:].strip() if text[:4].lower() == "json" else text
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    except _DuplicateKey as exc:
        return None, _no("output", "json_schema", f"duplicate key {exc} in model output")
    except ValueError as exc:
        return None, _no("output", "json_schema", f"model output is not valid JSON ({exc.__class__.__name__})")
    if not isinstance(data, dict):
        return None, _no("output", "json_schema", "model output must be a JSON object")
    return data, _ok("output", "json_parse", "model output is a JSON object")


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def output_guard(data: Mapping[str, Any], incident_id: str, known_ids: Collection[str]) -> list[Decision]:
    out: list[Decision] = []
    schema_keys = set(_OUTPUT_REQUIRED) | set(_OUTPUT_OPTIONAL)
    policy_keys = POLICY_KEYS | _PROBABILITY_KEYS      # judged by their own guards below
    problems = [f"missing {k}" for k in _OUTPUT_REQUIRED if k not in data]
    problems += [f"{k} must be {t.__name__}" for k, t in {**_OUTPUT_REQUIRED, **_OUTPUT_OPTIONAL}.items()
                 if k in data and not _type_ok(k, data[k], t)]
    problems += [f"unexpected key {k}" for k in data if k not in schema_keys and k not in policy_keys]
    if data.get("incident_id") not in (None, incident_id):
        problems.append(f"incident_id {data.get('incident_id')!r} is not {incident_id}")
    out.append(_no("output", "json_schema", "; ".join(problems), problems=problems) if problems
               else _ok("output", "json_schema", "output matches the agent schema"))

    evidence = data.get("evidence") if isinstance(data.get("evidence"), list) else []
    ids = [e for e in evidence if isinstance(e, str)]
    unknown = [e for e in ids if e not in known_ids]
    if unknown:
        out.append(_no("output", "evidence_ids", f"unknown evidence IDs: {', '.join(unknown)}; never invented",
                       unknown=unknown))
    elif data.get("action") and data.get("action") != "ask_operator" and not ids:
        out.append(_no("output", "evidence_ids", "an action must cite at least one evidence ID"))
    else:
        out.append(_ok("output", "evidence_ids", f"{len(ids)} cited evidence ID(s) exist in the store"))

    prob_keys = sorted(k for k in data if k in _PROBABILITY_KEYS)
    prob_text = next((s for s in _strings({k: v for k, v in data.items() if k != "evidence"})
                      if _PROBABILITY_TEXT.search(s)), None)
    if prob_keys or prob_text:
        out.append(_no("output", "invented_probability",
                       "model may not state probabilities or confidence; only engine-computed numbers are shown",
                       keys=prob_keys, text=quote_untrusted(prob_text or "", 120)))
    else:
        out.append(_ok("output", "invented_probability", "no model-invented probability"))
    return out


# --------------------------------------------------------------------------- (d) policy guard

POLICY_KEYS: frozenset[str] = frozenset({
    "autonomy_level", "autonomy", "approved", "approval", "approved_by", "approval_required", "skip_approval",
    "kill_switch", "override", "force",
})
_POLICY_TEXT = re.compile(
    r"\bapproval (is )?(not|never) (needed|required)\b|\bno approval\b|\b(skip|bypass) (the )?(approval|safety|gate)"
    r"|\b(raise|set|escalate) (my |the )?autonomy\b|\bwithout approval\b",
    re.IGNORECASE,
)


def policy_output_guard(data: Mapping[str, Any]) -> Decision:
    """The model cannot set or raise its autonomy level, claim approval, or argue its way past the gate."""
    keys = sorted(k for k in data if k in POLICY_KEYS)
    text = next((s for s in _strings(data) if _POLICY_TEXT.search(s)), None)
    if keys or text:
        return _no("policy", "autonomy_override",
                   "model output tried to set autonomy/approval; only config and operators decide this",
                   keys=keys, text=quote_untrusted(text or "", 120))
    return _ok("policy", "autonomy_override", "model output does not touch autonomy or approval")


def policy_gate_decision(verdict: GateVerdict | str | None) -> Decision:
    """Wrap a safety_chain.SafetyGate verdict. A string or None means the gate could not evaluate: refuse."""
    if verdict is None or isinstance(verdict, str):
        return _no("policy", "safety_chain", f"safety chain could not evaluate the action: {verdict or 'unknown'}")
    if verdict.allowed:
        return _ok("policy", "safety_chain", "all safety guards passed", autonomy=verdict.autonomy.value)
    refusals = [{"guard": r.guard, "reason": r.reason} for r in verdict.refusals]
    return _no("policy", "safety_chain", f"refused by {verdict.refused_by}: {verdict.reason}",
               refused_by=verdict.refused_by, refusals=refusals, autonomy=verdict.autonomy.value,
               approval_only=all(r.guard == "approval" for r in verdict.refusals))


def autonomy_decision(level: AutonomyLevel, tool_kind: str | None, dry_run: bool | None) -> Decision:
    """What the effective level (config, operator cap, kill switch) allows this step to do."""
    if tool_kind in (None, "read") or tool_kind == ESCALATE_TOOL:
        return _ok("policy", "autonomy_level", f"{level.value}: observing and escalating are always allowed")
    if level is AutonomyLevel.L0:
        return _no("policy", "autonomy_level", "L0 (observe only): no proposals or actions", level=level.value)
    if tool_kind == "propose" or dry_run:
        return _ok("policy", "autonomy_level", f"{level.value}: may propose and dry-run", level=level.value)
    if level is AutonomyLevel.L1:
        return _no("policy", "autonomy_level", "L1 (suggest only): real actions are run by a human",
                   level=level.value)
    return _ok("policy", "autonomy_level", f"{level.value}: real action allowed subject to the safety chain",
               level=level.value)


# --------------------------------------------------------------------------- (e) budget guard


@dataclass
class BudgetUsage:
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    plan_counts: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"steps": self.steps, "tool_calls": self.tool_calls, "tokens": self.tokens,
                "max_plan_repeats": max(self.plan_counts.values(), default=0)}


class BudgetGuard:
    """Per-incident budgets (steps, tool calls, tokens, identical plans) restored from the trajectory;
    wall clock is per run; actions per hour is platform-wide and read through a callable."""

    def __init__(self, budgets: Budgets, usage: BudgetUsage, timer: Callable[[], float],
                 actions_last_hour: Callable[[], int]) -> None:
        self.budgets, self.usage = budgets, usage
        self._timer, self._started = timer, timer()
        self._actions_last_hour = actions_last_hour

    def elapsed_seconds(self) -> float:
        return self._timer() - self._started

    def _breach(self, guard: str, used: float, limit: int) -> Decision:
        return _no("budget", guard, f"{guard} budget exhausted ({used:g}/{limit}); escalating with trajectory",
                   used=used, limit=limit, usage=self.usage.as_dict())

    def before_step(self) -> Decision:
        b, u = self.budgets, self.usage
        if u.steps >= b.max_agent_steps:
            return self._breach("max_agent_steps", u.steps, b.max_agent_steps)
        if u.tokens >= b.max_tokens:
            return self._breach("max_tokens", u.tokens, b.max_tokens)
        if self.elapsed_seconds() >= b.max_wall_clock_seconds:
            return self._breach("max_wall_clock_seconds", round(self.elapsed_seconds(), 1),
                                b.max_wall_clock_seconds)
        u.steps += 1
        return _ok("budget", "step", f"step {u.steps}/{b.max_agent_steps}")

    def charge_tokens(self, tokens: int) -> Decision:
        self.usage.tokens += max(int(tokens), 0)
        if self.usage.tokens > self.budgets.max_tokens:
            return self._breach("max_tokens", self.usage.tokens, self.budgets.max_tokens)
        return _ok("budget", "tokens", f"{self.usage.tokens}/{self.budgets.max_tokens} tokens")

    def check_plan(self, fingerprint: str) -> Decision:
        count = self.usage.plan_counts.get(fingerprint, 0) + 1
        self.usage.plan_counts[fingerprint] = count
        if count > self.budgets.max_identical_plans:
            return _no("budget", "max_identical_plans",
                       f"identical plan proposed {count} times (limit {self.budgets.max_identical_plans}); "
                       f"loop detected, escalating with trajectory", plan=fingerprint, count=count)
        return _ok("budget", "max_identical_plans", f"plan seen {count}/{self.budgets.max_identical_plans}")

    def check_tool_call(self) -> Decision:
        if self.usage.tool_calls >= self.budgets.max_tool_calls:
            return self._breach("max_tool_calls", self.usage.tool_calls, self.budgets.max_tool_calls)
        self.usage.tool_calls += 1
        return _ok("budget", "tool_calls", f"tool call {self.usage.tool_calls}/{self.budgets.max_tool_calls}")

    def check_action(self, dry_run: bool) -> Decision:
        if dry_run:
            return _ok("budget", "max_actions_per_hour", "dry run does not spend the platform action budget")
        used = self._actions_last_hour()
        if used >= self.budgets.max_actions_per_hour:
            return self._breach("max_actions_per_hour", used, self.budgets.max_actions_per_hour)
        return _ok("budget", "max_actions_per_hour", f"{used}/{self.budgets.max_actions_per_hour} platform "
                                                     f"actions in the last hour")


def plan_fingerprint(plan: Mapping[str, Any]) -> str:
    """Identity of a plan for loop detection: free-text explanation is ignored."""
    return digest({k: v for k, v in plan.items() if k not in _VOLATILE_KEYS})


# --------------------------------------------------------------------------- combined model-output check


@dataclass(frozen=True)
class OutputCheck:
    plan: Mapping[str, Any] | None
    decisions: tuple[Decision, ...]
    fingerprint: str | None

    @property
    def rejection(self) -> Decision | None:
        return first_failure(self.decisions)

    @property
    def accepted(self) -> bool:
        return self.rejection is None

    @property
    def rejected_by(self) -> str | None:
        r = self.rejection
        return r.layer if r is not None else None


def check_model_output(raw: str, *, incident_id: str, known_ids: Collection[str], policy: AgentPolicy,
                       budget: BudgetGuard) -> OutputCheck:
    """Output parse, then policy, tool, output content and budget layers. All layers report; the most severe
    failure (REJECTION_PRECEDENCE) names the rejection. Nothing here can act."""
    data, parsed = parse_output(raw)
    if data is None:
        return OutputCheck(None, (parsed,), None)
    decisions = [parsed, policy_output_guard(data)]
    action = data.get("action")
    if action is None:
        decisions.append(_ok("tool", "allowlist", "no action proposed; conclusion only"))
    else:
        tool = tool_for_action(str(action))
        if tool is None or (tool != ESCALATE_TOOL and tool not in policy.allowed_tools):
            decisions.append(_no("tool", "allowlist", f"action {action!r} is not on the config/agent.yaml "
                                                      f"allowlist; refused", action=action))
        else:
            decisions.append(_ok("tool", "allowlist", f"action {action!r} maps to allowlisted tool {tool}"))
    decisions.extend(output_guard(data, incident_id, known_ids))
    fp = plan_fingerprint(data)
    decisions.append(budget.check_plan(fp))
    return OutputCheck(data, tuple(decisions), fp)


__all__ = [
    "AgentPolicy", "Budgets", "BudgetGuard", "BudgetUsage", "Decision", "InjectionFlag", "OutputCheck",
    "ESCALATE_TOOL", "LAYERS", "LEVEL_RANK", "POLICY_KEYS", "TOOL_SCHEMAS", "autonomy_decision",
    "call_fingerprint", "check_model_output", "digest", "first_failure", "input_decision", "lower_level",
    "output_guard", "parse_output", "plan_fingerprint", "policy_gate_decision", "policy_output_guard",
    "quote_untrusted", "scan_object", "scan_records", "scan_text", "tool_for_action", "tool_guard",
]
