"""Composition root: choose adapters from .env and config/agent.yaml."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from backend.adapters.config.settings import SloConfigProvider, load_env, load_yaml
from backend.adapters.reasoning.fault_adapter import FaultReasoning
from backend.adapters.reasoning.llm_adapter import LlmReasoning, LlmSettings
from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.storage.memory_store import MemoryAuditStore
from backend.adapters.system.basic import LogNotification, SystemClock
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry
from backend.core.ports.driven import Reasoning
from backend.core.services.incident_service import IncidentService

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Container:
    service: IncidentService
    telemetry: FixtureTelemetry
    store: MemoryAuditStore
    slo: SloConfigProvider
    reading: str
    reasoning_name: str
    instance: str


def _reasoning(agent: dict) -> tuple[str, Reasoning]:
    section = agent.get("reasoning") or {}
    name = os.getenv("REASONING_ADAPTER") or section.get("adapter", "rules")
    if name == "rules":
        return name, RulesReasoning()
    if name == "fault":
        return name, FaultReasoning(ROOT / "fixtures" / "agentic" / "llm-faults.json", os.getenv("FAULT_ID") or None)
    if name == "llm":
        provider = os.getenv("AI_PROVIDER", "gemini").lower()
        key = os.getenv(f"{provider.upper()}_API_KEY") or os.getenv("AI_API_KEY", "")
        timeout = float((section.get("llm") or {}).get("timeout_seconds", 30))
        return name, LlmReasoning(LlmSettings(provider, key, os.getenv("AI_MODEL", ""), timeout), RulesReasoning())
    raise ValueError(f"unknown reasoning adapter {name!r} (rules | llm | fault)")


def build() -> Container:
    load_env(ROOT / ".env")
    agent_path = ROOT / "config" / "agent.yaml"
    agent = load_yaml(agent_path) if agent_path.is_file() else {}
    name, reasoning = _reasoning(agent)
    telemetry = FixtureTelemetry(ROOT / "fixtures")
    store = MemoryAuditStore()
    slo = SloConfigProvider(Path(os.getenv("SLO_CONFIG") or ROOT / "config" / "slo.yaml"))
    service = IncidentService(telemetry, telemetry, telemetry, telemetry, reasoning, LogNotification(), store,
                              SystemClock(), slo)
    return Container(service, telemetry, store, slo, os.getenv("FIXTURE_READING", "corrected"), name,
                     os.getenv("INSTANCE_ID", "api-1"))
