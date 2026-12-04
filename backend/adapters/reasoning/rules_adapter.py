"""Deterministic Reasoning adapter: restates the engine's finding. No model involved."""
from __future__ import annotations

import json

from backend.core.ports.driven import ReasoningBrief, ReasoningOutput


class RulesReasoning:
    def explain(self, brief: ReasoningBrief) -> ReasoningOutput:
        facts = brief.facts
        summary = f"{facts['severity']} at {facts['burn_rate']}x burn. {facts['narrative']}."
        if facts["decision"] != "ATTRIBUTED":
            summary += " Needs review; missing: " + ("; ".join(facts["missing_evidence"]) or "operator judgement") + "."
        return ReasoningOutput("rules", json.dumps({"summary": summary, "evidence": [e["id"] for e in brief.evidence]}))
