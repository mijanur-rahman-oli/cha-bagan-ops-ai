from __future__ import annotations

from typing import Protocol, Sequence

from backend.core.domain.state_machine import Incident


class IncidentCommand(Protocol):
    """Driving port used by the API and UI."""

    def run_scenario(self, ref: str, actor: str) -> tuple[Incident | None, bool]: ...
    def recompute(self, actor: str) -> Sequence[Incident]: ...
    def incidents(self) -> Sequence[Incident]: ...
    def incident(self, incident_id: str) -> Incident: ...
