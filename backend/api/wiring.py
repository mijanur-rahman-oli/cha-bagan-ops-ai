"""Composition root: choose adapters from .env and config/agent.yaml, and wire the Wave 1-3 engines.
Shared by the API instances (backend/api/main.py) and the outbox worker (backend/worker/main.py)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Union

from backend.adapters.config.settings import SloConfigProvider, load_yaml
from backend.adapters.reasoning.fault_adapter import FaultReasoning
from backend.adapters.reasoning.llm_adapter import DEFAULT_MODELS, LlmReasoning, LlmSettings
from backend.adapters.reasoning.rules_adapter import RulesReasoning
from backend.adapters.remediation.git_pr_saga import GitPrSaga
from backend.adapters.remediation.router import ChannelRouter
from backend.adapters.remediation.simulated_cluster import SimulatedCluster
from backend.adapters.storage.memory_store import MemoryAuditStore
from backend.adapters.system.basic import LogNotification, SystemClock
from backend.adapters.system.meta_otel import MetaOtel
from backend.adapters.telemetry.fixture_adapter import FixtureTelemetry
from backend.adapters.telemetry.live_stack_adapter import LiveSettings, LiveStackTelemetry
from backend.core.domain.models import to_utc
from backend.core.domain.state_machine import Incident
from backend.core.engines.agent_loop import AgentLoop, AutonomyControl, CoreTools, Corrections
from backend.core.engines.guardrails import AgentPolicy
from backend.core.engines.platform_alerts import PlatformThresholds
from backend.core.engines.remediation import RemediationEngine
from backend.core.engines.safety_chain import SafetyPolicy
from backend.core.engines.verification import VerificationEngine
from backend.core.engines.workflow import IncidentWorkflow
from backend.core.ports.driven import Clock, Reasoning
from backend.core.services.incident_service import IncidentService

ROOT = Path(__file__).resolve().parents[2]
AGENT_YAML = ROOT / "config" / "agent.yaml"

if TYPE_CHECKING:
    from backend.adapters.storage.postgres_store import PostgresAuditStore

    Store = Union[MemoryAuditStore, PostgresAuditStore]
else:
    Store = Any

Telemetry = Union[FixtureTelemetry, LiveStackTelemetry]
# Port reads that become R13 "tool" spans (scenario()/available() are metadata lookups, not tool calls).
TELEMETRY_SPANS = frozenset({"counters", "logs", "spans", "series", "observations", "revisions", "change_events"})


@dataclass
class Container:
    service: IncidentService
    telemetry: Any                                # instrumented proxy over `telemetry_raw` (same port methods)
    store: Store
    storage_name: str
    slo: SloConfigProvider
    reading: str
    reasoning_name: str
    instance: str
    cluster: SimulatedCluster
    saga: GitPrSaga
    remediation: RemediationEngine
    verification: VerificationEngine
    workflow: IncidentWorkflow
    control: AutonomyControl
    corrections: Corrections
    agent: AgentLoop
    wall: Clock                                   # real time for platform health (14B); `clock` may be a replay
    platform: Callable[[], PlatformThresholds]    # re-reads config/agent.yaml `platform:` on every call
    telemetry_raw: Telemetry                      # the adapter itself (status / quality / probe)
    telemetry_name: str                           # fixture | live   (TELEMETRY_ADAPTER)
    meta: MetaOtel                                # R13 self-telemetry
    platform_raw: Callable[[], dict[str, Any]]    # config/agent.yaml `platform:` as written (own-SLO, dead-man's switch)


def _load_dotenv(path: Path) -> None:
    """Stdlib .env loader. Real environment variables (and pytest monkeypatch) win via setdefault.
    Tolerates a UTF-8 BOM, CRLF line endings, `export KEY=...`, quotes and ` # inline` comments."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.split(" #", 1)[0].strip().strip("\r").strip().strip("\"'").strip()
        if key:
            os.environ.setdefault(key, value)


def _backup_reasoning(primary: str, timeout: float) -> Reasoning:
    """Secondary LLM when another provider has its own key (AI_FALLBACK_PROVIDER pins which), else the rules.
    The backup always uses its provider's default model, and never the generic AI_API_KEY."""
    pinned = (os.getenv("AI_FALLBACK_PROVIDER") or "").strip().lower()
    for provider in ([pinned] if pinned else DEFAULT_MODELS):
        if provider == primary or provider not in DEFAULT_MODELS:
            continue
        key = (os.getenv(f"{provider.upper()}_API_KEY") or "").strip()
        if key:
            return LlmReasoning(LlmSettings(provider, key, "", timeout), RulesReasoning())
    return RulesReasoning()


def _reasoning(agent: dict) -> tuple[str, Reasoning]:
    section = agent.get("reasoning") or {}
    name = (os.getenv("REASONING_ADAPTER") or section.get("adapter") or "rules").strip().lower()
    if name == "rules":
        return name, RulesReasoning()
    if name == "fault":
        return name, FaultReasoning(ROOT / "fixtures" / "agentic" / "llm-faults.json", os.getenv("FAULT_ID") or None)
    if name == "llm":
        provider = (os.getenv("AI_PROVIDER") or "gemini").strip().lower()
        key = (os.getenv(f"{provider.upper()}_API_KEY") or os.getenv("AI_API_KEY") or "").strip()
        model = (os.getenv("AI_MODEL") or "").strip()
        timeout = float((section.get("llm") or {}).get("timeout_seconds", 30))
        return name, LlmReasoning(LlmSettings(provider, key, model, timeout), _backup_reasoning(provider, timeout))
    raise ValueError(f"unknown reasoning adapter {name!r} (rules | llm | fault)")


def _telemetry(agent: dict) -> tuple[str, Telemetry]:
    """TELEMETRY_ADAPTER=fixture|live (overrides config/agent.yaml `telemetry.adapter`). Section 19 port swap:
    nothing but this setting changes between replaying fixtures and querying Prometheus/Loki/Tempo."""
    section = agent.get("telemetry") or {}
    name = (os.getenv("TELEMETRY_ADAPTER") or section.get("adapter") or "fixture").strip().lower()
    fixtures = FixtureTelemetry(ROOT / "fixtures")
    if name == "fixture":
        return name, fixtures
    if name == "live":
        return name, LiveStackTelemetry(fixtures, LiveSettings.from_env())
    raise ValueError(f"unknown telemetry adapter {name!r} (fixture | live)")


def _storage(instance: str) -> tuple[str, Store]:
    """STORAGE_ADAPTER=postgres|memory. Unset: postgres when DATABASE_URL is a PostgreSQL URL, else memory."""
    url = os.getenv("DATABASE_URL", "").strip()
    is_pg = url.startswith(("postgres://", "postgresql://"))
    name = (os.getenv("STORAGE_ADAPTER") or ("postgres" if is_pg else "memory")).strip().lower()
    if name == "memory":
        return name, MemoryAuditStore()
    if name == "postgres":
        if not is_pg:
            raise ValueError("STORAGE_ADAPTER=postgres needs DATABASE_URL=postgresql://user:pass@host:5432/db")
        # Imported here so unit tests on the memory store do not need psycopg installed.
        from backend.adapters.storage.postgres_store import PostgresAuditStore
        return name, PostgresAuditStore(url, instance_id=instance,
                                        lock_timeout_seconds=float(os.getenv("STORE_LOCK_TIMEOUT_SECONDS", "30")))
    raise ValueError(f"unknown storage adapter {name!r} (postgres | memory)")


def _agent_raw() -> dict[str, Any]:
    """Re-read on every call so edits to config/agent.yaml apply without a restart."""
    return load_yaml(AGENT_YAML) if AGENT_YAML.is_file() else {}


def _reference_time(telemetry: Telemetry, clock: Clock) -> Callable[[Incident], datetime]:
    """Human-recency is judged at the scenario's `context.decision_time` when the fixture declares one (Scenario F:
    "a human just changed it"), otherwise at the wall clock. SAFETY_REFERENCE_TIME=wall forces the wall clock."""
    mode = os.getenv("SAFETY_REFERENCE_TIME", "decision_time").lower()

    def reference(incident: Incident) -> datetime:
        if mode != "wall":
            at = (telemetry.scenario(incident.scenario_ref).context or {}).get("decision_time")
            if at:
                return to_utc(str(at))
        return clock.now()

    return reference


def _self_heal(cluster: SimulatedCluster) -> None:
    """SIMULATED_SELF_HEAL="DestinationRule/ledger-service=argocd,..." makes the simulated cluster revert direct
    edits of those targets (rehearses 14B alert c). Unset in normal runs."""
    for item in (os.getenv("SIMULATED_SELF_HEAL") or "").split(","):
        target, _, controller = item.strip().partition("=")
        if target:
            cluster.enable_self_heal(target.strip(), controller.strip() or "argocd")


def build(*, reasoning: Reasoning | None = None, agent_reasoning: Reasoning | None = None,
          telemetry: Telemetry | None = None, clock: Clock | None = None,
          store: Store | None = None, platform_clock: Clock | None = None,
          meta: MetaOtel | None = None) -> Container:
    """Keyword overrides exist for tests and demos; production wiring comes from .env and config files.
    `agent_reasoning` lets the bounded agent use a different adapter from the incident narrator (default: same).
    `store` injects a storage adapter (tests share one PostgreSQL database between two containers this way).
    `platform_clock` is the time platform alerts are judged at (default: wall clock, even when `clock` is fixed).
    `meta` injects the R13 self-telemetry emitter (default: OTEL_EXPORTER_OTLP_ENDPOINT, no-op when offline)."""
    _load_dotenv(ROOT / ".env")
    if reasoning is not None:
        name, chosen = type(reasoning).__name__, reasoning
    else:
        name, chosen = _reasoning(_agent_raw())
    if telemetry is not None:
        telemetry_name = "live" if isinstance(telemetry, LiveStackTelemetry) else "fixture"
    else:
        telemetry_name, telemetry = _telemetry(_agent_raw())
    raw_telemetry = telemetry
    clock = clock or SystemClock()
    instance = os.getenv("INSTANCE_ID", "api-1")
    meta = meta or MetaOtel.from_env(instance)
    # R13: every port read is a tool span and every reasoning call an LLM span. Core code sees the same ports.
    telemetry = meta.wrap(raw_telemetry, "tool", "telemetry", TELEMETRY_SPANS)
    chosen = meta.wrap(chosen, "llm", "reasoning", frozenset({"explain"}))
    if agent_reasoning is not None:
        agent_reasoning = meta.wrap(agent_reasoning, "llm", "reasoning", frozenset({"explain"}))
    if store is not None:
        storage_name = "memory" if isinstance(store, MemoryAuditStore) else "postgres"
    else:
        storage_name, store = _storage(instance)
    notifier = LogNotification()
    slo = SloConfigProvider(Path(os.getenv("SLO_CONFIG") or ROOT / "config" / "slo.yaml"))
    service = IncidentService(telemetry, telemetry, telemetry, telemetry, chosen, notifier, store, clock, slo)

    def base_policy() -> SafetyPolicy:
        return SafetyPolicy.from_mappings(slo.raw(), _agent_raw())

    control = AutonomyControl(store, clock, base_policy)
    cluster = SimulatedCluster()
    _self_heal(cluster)
    saga = GitPrSaga(cluster)
    remediation = RemediationEngine(store, clock, ChannelRouter(cluster, saga), telemetry, telemetry, notifier,
                                    control.effective_policy, reference_time=_reference_time(raw_telemetry, clock))
    saga.bind_safety_check(remediation.safety_check)
    verification = VerificationEngine(store, clock, notifier, control.effective_policy)
    workflow = IncidentWorkflow(store, clock, telemetry, telemetry, telemetry, telemetry, notifier,
                                control.effective_policy)
    corrections = Corrections(store, clock)
    tools = CoreTools(store, clock, telemetry, telemetry, telemetry, telemetry, notifier, remediation)
    agent = AgentLoop(store, clock, agent_reasoning or chosen, tools, control, corrections, lambda: AgentPolicy.from_mapping(_agent_raw()))
    return Container(service, telemetry, store, storage_name, slo, os.getenv("FIXTURE_READING", "corrected"), name,
                     instance, cluster, saga, remediation, verification, workflow, control,
                     corrections, agent, platform_clock or SystemClock(),
                     lambda: PlatformThresholds.from_mapping(_agent_raw().get("platform")),
                     raw_telemetry, telemetry_name, meta, lambda: dict(_agent_raw().get("platform") or {}))
