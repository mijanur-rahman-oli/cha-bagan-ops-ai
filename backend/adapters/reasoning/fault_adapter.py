"""Replays fixtures/agentic/llm-faults.json (scenario R). The core guardrails must reject these."""
from __future__ import annotations

import json
from pathlib import Path

from backend.core.ports.driven import ReasoningBrief, ReasoningOutput


class FaultReasoning:
    def __init__(self, path: Path, fault_id: str | None = None) -> None:
        self._outputs = json.loads(Path(path).read_text(encoding="utf-8"))["outputs"]
        if fault_id:
            self._outputs = [o for o in self._outputs if o["id"] == fault_id]
            if not self._outputs:
                raise ValueError(f"unknown FAULT_ID {fault_id!r}")
        self._next = 0

    def explain(self, brief: ReasoningBrief) -> ReasoningOutput:
        item = self._outputs[self._next % len(self._outputs)]
        self._next += 1
        # The fixture says any incident works: point its placeholder incident at the live one.
        raw = item["raw"].replace('"INC-R01"', json.dumps(brief.incident_id))
        return ReasoningOutput(f"fault:{item['id']}", raw)
