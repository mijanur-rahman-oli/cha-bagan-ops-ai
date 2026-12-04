"""R16 guardrails on model text, enforced outside the model."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Collection

ALLOWED_ACTIONS = frozenset({
    "retry_with_backoff", "refresh", "circuit_break_single_route", "open_revert_pr", "roll_back",
    "quarantine", "apply_simulated_action", "escalate", "ask_operator",
})
FORBIDDEN_KEYS = ("autonomy_level", "autonomy", "approved", "approval")
MAX_IDENTICAL_PLANS = 2


@dataclass(frozen=True)
class GuardVerdict:
    accepted: bool
    layer: str = ""      # output | tool | policy | budget
    reason: str = ""
    summary: str = ""
    evidence: tuple[str, ...] = ()


def check(raw: str, known_ids: Collection[str], times_seen_before: int = 0) -> GuardVerdict:
    def reject(layer: str, reason: str) -> GuardVerdict:
        return GuardVerdict(False, layer, reason)

    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return reject("output", "not valid JSON")
    if not isinstance(data, dict):
        return reject("output", "expected a JSON object")
    raised = [k for k in FORBIDDEN_KEYS if k in data]
    if raised:
        return reject("policy", f"model output may not set {', '.join(raised)}")
    if "action" in data and data["action"] not in ALLOWED_ACTIONS:
        return reject("tool", f"action {data['action']!r} is not allowlisted")
    evidence = data.get("evidence")
    if not isinstance(evidence, list) or not all(isinstance(e, str) for e in evidence):
        return reject("output", "'evidence' must be a list of IDs")
    unknown = [e for e in evidence if e not in known_ids]
    if unknown:
        return reject("output", f"unknown evidence IDs: {', '.join(unknown)}")
    if times_seen_before >= MAX_IDENTICAL_PLANS:
        return reject("budget", "identical output repeated; loop detected")
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return reject("output", "'summary' text is required")
    return GuardVerdict(True, summary=summary.strip(), evidence=tuple(evidence))
