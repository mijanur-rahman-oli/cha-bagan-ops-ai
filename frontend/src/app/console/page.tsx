"use client";

import { memo, useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import Link from "next/link";
import { Activity, House, OctagonX, Play, Power, RefreshCw, RotateCcw } from "lucide-react";

import AgentHistoryTab from "@/components/AgentHistoryTab";
import AttributeTab from "@/components/AttributeTab";
import LearnTab from "@/components/LearnTab";
import ObserveTab from "@/components/ObserveTab";
import PlatformHealthSheet from "@/components/PlatformHealthSheet";
import ReasoningBadge, { readReasoning } from "@/components/ReasoningBadge";
import RemediateTab from "@/components/RemediateTab";
import ServicesSheet from "@/components/ServicesSheet";
import { ThemeToggle } from "@/components/ThemeToggle";
import Toaster from "@/components/Toaster";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
} from "@/components/ui/sidebar";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { TooltipProvider } from "@/components/ui/tooltip";
import { API_BASE, api, describeError } from "@/lib/api";
import { SEVERITY_CLASS, STATUS_CLASS, burn } from "@/lib/format";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { PART1_SCENARIOS, PART2_SCENARIOS } from "@/types/ops";
import type {
  ApiError,
  AutonomyLevel,
  AutonomyStatus,
  IncidentDetail,
  IncidentFilters,
  IncidentSummary,
  Part1ScenarioId,
  Part2ScenarioId,
  PlatformObservability,
  Ready,
  Role,
  ScenarioId,
  Severity,
  Status,
} from "@/types/ops";

const ROLES: Role[] = ["sre-oncall", "platform-engineer", "service-owner", "engineering-manager"];
const ROLE_LABEL: Record<Role, string> = {
  "sre-oncall": "SRE on-call",
  "platform-engineer": "Platform engineer",
  "service-owner": "Service owner",
  "engineering-manager": "Engineering manager",
};
/** One line under the role switcher: what this role is here to do (descriptive; the API does not gate by role). */
const ROLE_HINT: Record<Role, string> = {
  "sre-oncall": "Triage, approve and execute L1–L2 remediations.",
  "platform-engineer": "Owns autonomy caps, kill switch and platform health.",
  "service-owner": "Confirms or corrects attribution for owned services.",
  "engineering-manager": "Read-mostly: PIR, calibration and audit review.",
};
const LEVELS: AutonomyLevel[] = ["L0", "L1", "L2", "L3"];
const POLL_MS = 10_000;

const SEVERITIES: Severity[] = ["SEV-1", "SEV-2", "SEV-3", "UNATTRIBUTED"];
const STATUSES: Status[] = [
  "DETECTED",
  "ATTRIBUTING",
  "ATTRIBUTED",
  "NEEDS_REVIEW",
  "PLANNING",
  "AWAITING_APPROVAL",
  "EXECUTING",
  "VERIFYING",
  "RESOLVED",
  "ESCALATED",
];
const ALL = "all";

const SECTION_LABEL = "text-[11px] font-semibold uppercase tracking-wider text-muted-foreground";
const SEGMENT_ON = "aria-pressed:bg-leaf/15 aria-pressed:font-semibold aria-pressed:text-leaf";
/** Left accent bar on incident cards. ACTIVE_ACCENT keeps it over the active card's leaf border. */
const ACTIVE_ACCENT: Record<Severity, string> = {
  "SEV-1": "data-active:border-l-bad",
  "SEV-2": "data-active:border-l-warn",
  "SEV-3": "data-active:border-l-muted-foreground/50",
  UNATTRIBUTED: "data-active:border-l-muted-foreground/25",
};
const SEVERITY_ACCENT: Record<Severity, string> = {
  "SEV-1": "border-l-bad",
  "SEV-2": "border-l-warn",
  "SEV-3": "border-l-muted-foreground/50",
  UNATTRIBUTED: "border-l-muted-foreground/25",
};

// Memoized so sidebar collapse/expand (state inside SidebarProvider) never re-renders tabs or Recharts.
const ObserveTabMemo = memo(ObserveTab);
const AttributeTabMemo = memo(AttributeTab);
const RemediateTabMemo = memo(RemediateTab);
const AgentHistoryTabMemo = memo(AgentHistoryTab);
const LearnTabMemo = memo(LearnTab);

type HealthState = { state: "unknown" | "ok" | "down"; instance?: string; db?: string };
type ReadyState = { state: "unknown" | "ready" | "not-ready"; checks: Record<string, boolean>; reasoning?: string };

/** /ready answers 503 with the same body when a check fails, so read it from the error's extra fields too. */
function readyFrom(res: Awaited<ReturnType<typeof api.ready>>): ReadyState {
  const body: Partial<Ready> = res.ok ? res.data : (res.error.extra as Partial<Ready>);
  if (!body || typeof body.ready !== "boolean") return { state: "not-ready", checks: {} };
  return { state: body.ready ? "ready" : "not-ready", checks: body.checks ?? {}, reasoning: body.reasoning };
}
/** A refused page action (run, reset, kill switch, autonomy) stays on screen after its toast fades. */
type Refusal = { title: string; text: string } | null;
type LevelScope = "incident" | "global";
type ScenarioPart = "1" | "2";

export default function ConsolePage() {
  const [role, setRole] = useState<Role>("sre-oncall");
  const [health, setHealth] = useState<HealthState>({ state: "unknown" });
  const [readiness, setReadiness] = useState<ReadyState>({ state: "unknown", checks: {} });
  const [filters, setFilters] = useState<IncidentFilters>({});
  const [autonomy, setAutonomy] = useState<AutonomyStatus | null>(null);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [active, setActive] = useState<IncidentDetail | null>(null);
  const [running, setRunning] = useState<ScenarioId | null>(null);
  const [pick, setPick] = useState<Part1ScenarioId>("A");
  const [pick2, setPick2] = useState<Part2ScenarioId>("I");
  const [part, setPart] = useState<ScenarioPart>("1");
  const [resetBusy, setResetBusy] = useState(false);
  const [platform, setPlatform] = useState<PlatformObservability | null>(null);
  const [platformError, setPlatformError] = useState<ApiError | null>(null);
  const [killBusy, setKillBusy] = useState(false);
  const [levelBusy, setLevelBusy] = useState(false);
  const [levelScope, setLevelScope] = useState<LevelScope>("incident");
  const [refusal, setRefusal] = useState<Refusal>(null);
  const [tab, setTab] = useState("observe");
  const activeIdRef = useRef<string | null>(null);

  const goRemediate = useCallback(() => setTab("remediate"), []);
  const showError = useCallback((title: string, text: string) => toast.error(`${title}: ${text}`), []);

  const loadHealth = useCallback(async () => {
    const res = await api.health();
    // status "degraded" means the API answers but its DB is down: still reachable, so not "API down".
    setHealth(
      res.ok
        ? { state: "ok", instance: res.data.instance_id ?? res.data.instance, db: res.data.db }
        : { state: "down" },
    );
  }, []);

  const loadPlatform = useCallback(async () => {
    const res = await api.platformObservability();
    if (res.ok) {
      setPlatform(res.data);
      setPlatformError(null);
    } else {
      setPlatformError(res.error);
    }
  }, []);

  const loadReady = useCallback(async () => {
    setReadiness(readyFrom(await api.ready()));
  }, []);

  const loadAutonomy = useCallback(async (incidentId?: string | null) => {
    const res = await api.autonomy(incidentId ?? undefined);
    if (res.ok) setAutonomy(res.data);
  }, []);

  const loadIncidents = useCallback(async () => {
    const res = await api.incidents(filters);
    if (res.ok) setIncidents(res.data);
  }, [filters]);

  const loadIncident = useCallback(
    async (id: string) => {
      const res = await api.incident(id);
      if (!res.ok) {
        showError(`Could not load ${id}`, describeError(res.error));
        return;
      }
      if (activeIdRef.current === id) setActive(res.data);
    },
    [showError],
  );

  const selectIncident = useCallback(
    (id: string) => {
      activeIdRef.current = id;
      setActiveId(id);
      void loadIncident(id);
      void loadAutonomy(id);
    },
    [loadIncident, loadAutonomy],
  );

  // Initial load + polling (health, incident list, autonomy).
  useEffect(() => {
    const tick = () => {
      void loadHealth();
      void loadReady();
      void loadPlatform();
      void loadIncidents();
      void loadAutonomy(activeIdRef.current);
    };
    tick();
    const timer = setInterval(tick, POLL_MS);
    return () => clearInterval(timer);
  }, [loadHealth, loadReady, loadPlatform, loadIncidents, loadAutonomy]);

  /** Part I runs on the default reading; Part II (I–Q) needs reading=advanced. */
  async function runScenario(id: ScenarioId, reading?: "advanced") {
    setRunning(id);
    setRefusal(null);
    const res = await api.runScenario(id, role, reading);
    setRunning(null);
    if (!res.ok) {
      setRefusal({ title: `Scenario ${id} failed`, text: describeError(res.error) });
      return;
    }
    await loadIncidents();
    if (res.data.incident) {
      activeIdRef.current = res.data.incident.id;
      setActiveId(res.data.incident.id);
      setActive(res.data.incident);
      void loadAutonomy(res.data.incident.id);
      const reasoning = readReasoning(res.data.incident.reasoning);
      if (reasoning?.mode === "fallback") {
        const why = reasoning.reason.split("\n")[0] || "LLM unavailable";
        toast.warn(`AI fallback to Rules — ${why.length > 60 ? `${why.slice(0, 59)}…` : why}`);
      } else {
        toast.success(reasoning?.adapter ? `Scenario analyzed · AI (${reasoning.adapter})` : "Scenario analyzed");
      }
    } else {
      toast.info(`Scenario ${id}: ${res.data.message ?? "no anomaly detected"}`);
    }
  }

  async function resetDemo() {
    if (
      !window.confirm(
        "Reset the demo? This empties incidents, history, idempotency keys, autonomy state, corrections and the outbox for every API instance sharing the store.",
      )
    ) {
      return;
    }
    setRefusal(null);
    setResetBusy(true);
    const res = await api.resetDemo(role);
    setResetBusy(false);
    if (!res.ok) {
      setRefusal({ title: "Reset refused", text: describeError(res.error) });
      return;
    }
    activeIdRef.current = null;
    setActiveId(null);
    setActive(null);
    setIncidents([]);
    toast.success("Demo reset · store emptied");
    void loadIncidents();
    void loadAutonomy(null);
    void loadPlatform();
  }

  async function toggleKillSwitch(engaged: boolean) {
    if (engaged && !window.confirm("Engage the kill switch? Every incident drops to L0 (observe only) from the next agent step.")) {
      return;
    }
    setRefusal(null);
    setKillBusy(true);
    const res = await api.setKillSwitch({ operator: role, engaged, reason: `console ${engaged ? "engage" : "release"} by ${role}` });
    setKillBusy(false);
    if (!res.ok) setRefusal({ title: "Kill switch refused", text: describeError(res.error) });
    else toast.success(engaged ? "Kill switch engaged · L0 enforced" : "Kill switch released · cap restored");
    await loadAutonomy(activeIdRef.current);
    if (activeIdRef.current) void loadIncident(activeIdRef.current);
  }

  async function setLevel(level: AutonomyLevel) {
    // "This incident" falls back to the global cap when no incident is selected.
    const incidentId = levelScope === "incident" ? activeIdRef.current : null;
    setRefusal(null);
    setLevelBusy(true);
    const res = await api.setAutonomyLevel({
      operator: role,
      level,
      ...(incidentId ? { incident_id: incidentId } : {}),
      reason: `console change by ${role}`,
    });
    setLevelBusy(false);
    if (!res.ok) {
      setRefusal({ title: "Autonomy change refused", text: describeError(res.error) });
    } else {
      const note = typeof res.data.note === "string" ? ` (${res.data.note})` : "";
      toast.success(`${incidentId ? "Incident" : "Global"} autonomy cap set to ${level}${note}`);
    }
    await loadAutonomy(activeIdRef.current);
    if (activeIdRef.current) void loadIncident(activeIdRef.current);
  }

  const handleRecomputed = useCallback(
    (summaries: IncidentSummary[]) => {
      if (summaries.length) {
        setIncidents((prev) => {
          const byId = new Map(summaries.map((s) => [s.id, s]));
          return prev.map((p) => byId.get(p.id) ?? p);
        });
      }
      void loadIncidents();
      if (activeIdRef.current) void loadIncident(activeIdRef.current);
    },
    [loadIncidents, loadIncident],
  );

  // After an operator action (attribution, plan, approval, action, verification, closure): reload everything
  // that action can change, from the API (status, history, plans, autonomy).
  const refreshActive = useCallback(() => {
    void loadIncidents();
    if (activeIdRef.current) void loadIncident(activeIdRef.current);
    void loadAutonomy(activeIdRef.current);
  }, [loadIncidents, loadIncident, loadAutonomy]);

  // API status goes to the browser console, once per change (not on every poll).
  const lastStatusLog = useRef("");
  useEffect(() => {
    if (health.state === "unknown" || (health.state === "ok" && readiness.state === "unknown")) return;
    const detail = {
      api: API_BASE,
      instance: health.instance,
      ready: readiness.state === "ready",
      checks: readiness.checks,
      reasoning: readiness.reasoning,
    };
    const signature = JSON.stringify([health.state, detail]);
    if (signature === lastStatusLog.current) return;
    lastStatusLog.current = signature;
    if (health.state === "ok" && readiness.state === "ready") console.info("[ops] API ok", detail);
    else console.warn(health.state === "down" ? "[ops] API down" : "[ops] API not ready", detail);
  }, [health, readiness]);

  const filtered = Boolean(filters.severity || filters.status);
  const simPick: ScenarioId = part === "1" ? pick : pick2;
  const apiDown = health.state === "down";
  const apiNotReady = !apiDown && health.state === "ok" && readiness.state === "not-ready";
  const failingChecks = Object.entries(readiness.checks)
    .filter(([, ok]) => !ok)
    .map(([k]) => k);
  const killOn = Boolean(autonomy?.kill_switch);
  const effectiveLevel: string = killOn
    ? "L0"
    : active?.autonomy ?? autonomy?.global_cap ?? autonomy?.config_default ?? "—";
  const scopeIsIncident = levelScope === "incident" && activeId !== null;
  const currentCap = scopeIsIncident ? autonomy?.incident_cap ?? null : autonomy?.global_cap ?? null;

  return (
    <TooltipProvider>
      <SidebarProvider style={{ "--sidebar-width": "18rem" } as CSSProperties}>
        <Sidebar className="h-svh overflow-hidden">
          <SidebarHeader className="h-12 flex-row items-center gap-2 border-b border-sidebar-border px-4">
            <Link
              href="/"
              className="flex items-center gap-2 rounded-md focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
              title="Home"
            >
              <Activity className="size-4 text-leaf" aria-hidden />
              <span className="font-display text-base leading-none font-medium">CHA-BAGAN OPS AI</span>
            </Link>
          </SidebarHeader>

          <SidebarContent className="flex min-h-0 flex-1 flex-col gap-0 overflow-hidden">
            <SidebarGroup className="shrink-0 gap-2 px-3.5 py-3">
              <div className="flex items-center justify-between gap-2">
                <h2 className={SECTION_LABEL}>Scenario simulator</h2>
                <Button
                  size="xs"
                  variant="ghost"
                  className="text-muted-foreground"
                  disabled={resetBusy || apiDown}
                  onClick={() => void resetDemo()}
                >
                  {resetBusy ? <RefreshCw className="size-3 animate-spin" aria-hidden /> : <RotateCcw className="size-3" aria-hidden />}
                  {resetBusy ? "Resetting…" : "Reset demo"}
                </Button>
              </div>
              <ToggleGroup
                variant="outline"
                size="sm"
                spacing={0}
                className="w-full"
                value={[part]}
                onValueChange={(v: unknown[]) => {
                  const next = v[0] as ScenarioPart | undefined;
                  if (next) setPart(next);
                }}
                aria-label="Scenario set"
              >
                <ToggleGroupItem value="1" className={cn("flex-1 text-xs", SEGMENT_ON)} title="Scenarios A–H">
                  Part I
                </ToggleGroupItem>
                <ToggleGroupItem value="2" className={cn("flex-1 text-xs", SEGMENT_ON)} title="Scenarios I–Q · 72 h counters">
                  Part II
                </ToggleGroupItem>
              </ToggleGroup>
              <div className="flex items-center gap-2">
                <Select
                  value={simPick}
                  onValueChange={(v) => {
                    if (!v) return;
                    if (part === "1") setPick(v as Part1ScenarioId);
                    else setPick2(v as Part2ScenarioId);
                  }}
                >
                  <SelectTrigger size="sm" className="flex-1" aria-label="Scenario">
                    <SelectValue>{(v: ScenarioId) => `Scenario ${v}`}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {(part === "1" ? PART1_SCENARIOS : PART2_SCENARIOS).map((s) => (
                      <SelectItem key={s} value={s}>
                        Scenario {s}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button
                  size="sm"
                  disabled={running !== null}
                  onClick={() => void (part === "1" ? runScenario(pick) : runScenario(pick2, "advanced"))}
                >
                  {running === simPick ? <RefreshCw className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
                  {running === simPick ? "Running…" : "Run"}
                </Button>
              </div>
            </SidebarGroup>

            <SidebarGroup className="shrink-0 gap-2 border-t border-border/60 px-3.5 py-3">
              <h2 className={SECTION_LABEL}>Operator &amp; autonomy</h2>
              <div className="flex flex-col gap-1">
                <div className="flex items-center gap-2">
                  <span className="w-16 shrink-0 text-xs text-faint">Role</span>
                  <Select value={role} onValueChange={(v) => v && setRole(v as Role)}>
                    <SelectTrigger size="sm" className="min-w-0 flex-1" aria-label="Role">
                      <SelectValue>{(v: Role) => ROLE_LABEL[v]}</SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      {ROLES.map((r) => (
                        <SelectItem key={r} value={r}>
                          {ROLE_LABEL[r]}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <p className="truncate text-[11px] leading-4 text-faint" title={ROLE_HINT[role]}>
                  {ROLE_HINT[role]}
                </p>
              </div>

              <div className="flex items-center gap-2" role="group" aria-label="Autonomy cap">
                <Select value={levelScope} onValueChange={(v) => v && setLevelScope(v as LevelScope)}>
                  <SelectTrigger size="sm" className="w-30 shrink-0" aria-label="Autonomy scope">
                    <SelectValue>{(v: LevelScope) => (v === "incident" ? "This incident" : "Global")}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="incident" disabled={activeId === null}>
                      This incident
                    </SelectItem>
                    <SelectItem value="global">Global</SelectItem>
                  </SelectContent>
                </Select>
                <ToggleGroup
                  variant="outline"
                  size="sm"
                  spacing={0}
                  className="min-w-0 flex-1"
                  value={currentCap ? [currentCap] : []}
                  onValueChange={(v: unknown[]) => {
                    const lv = v[0] as AutonomyLevel | undefined;
                    if (lv) void setLevel(lv);
                  }}
                  disabled={levelBusy || killOn || autonomy === null}
                  aria-label="Set autonomy level"
                  title={
                    scopeIsIncident
                      ? `Cap for ${activeId}: only lowers config levels, never raises them`
                      : "Global cap: lowers every level platform-wide"
                  }
                >
                  {LEVELS.map((lv) => (
                    <ToggleGroupItem
                      key={lv}
                      value={lv}
                      title={lv === effectiveLevel ? "Effective level" : undefined}
                      className={cn(
                        "flex-1 font-mono text-xs",
                        SEGMENT_ON,
                        !currentCap && lv === effectiveLevel && "bg-leaf/15 font-semibold text-leaf",
                      )}
                    >
                      {lv}
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              </div>
            </SidebarGroup>

            {/* Only the incident list scrolls; the simulator and operator sections stay pinned above it. */}
            <SidebarGroup className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden border-t border-border/60 px-3.5 pt-3 pb-0">
              <div className="flex shrink-0 items-center gap-2">
                <h2 className={SECTION_LABEL}>Incidents</h2>
                <span className="rounded-full bg-sidebar-accent px-1.5 font-mono text-[11px] leading-4 text-muted-foreground">
                  {incidents.length}
                  {filtered ? " filtered" : ""}
                </span>
                <Button
                  size="icon-xs"
                  variant="ghost"
                  className="ml-auto text-muted-foreground"
                  title="Refresh incidents"
                  aria-label="Refresh incidents"
                  onClick={() => void loadIncidents()}
                >
                  <RefreshCw className="size-3" aria-hidden />
                </Button>
              </div>
              <SidebarGroupContent className="flex min-h-0 flex-1 flex-col gap-2.5">
                <div className="grid shrink-0 grid-cols-2 gap-2">
                  <Select
                    value={filters.severity ?? ALL}
                    onValueChange={(v) =>
                      setFilters((f) => ({ ...f, severity: v && v !== ALL ? (v as Severity) : undefined }))
                    }
                  >
                    <SelectTrigger size="sm" className="w-full" aria-label="Filter by severity">
                      <SelectValue>{(v: string) => (v === ALL ? "Any severity" : v)}</SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>Any severity</SelectItem>
                      {SEVERITIES.map((s) => (
                        <SelectItem key={s} value={s}>
                          {s}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select
                    value={filters.status ?? ALL}
                    onValueChange={(v) =>
                      setFilters((f) => ({ ...f, status: v && v !== ALL ? (v as Status) : undefined }))
                    }
                  >
                    <SelectTrigger size="sm" className="w-full" aria-label="Filter by status">
                      <SelectValue>{(v: string) => (v === ALL ? "Any status" : v)}</SelectValue>
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={ALL}>Any status</SelectItem>
                      {STATUSES.map((s) => (
                        <SelectItem key={s} value={s}>
                          {s}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="min-h-0 flex-1 overflow-y-auto pb-8">
                {incidents.length === 0 ? (
                  <Empty className="border border-dashed border-sidebar-border p-4 md:p-4">
                    <EmptyHeader>
                      <EmptyTitle className="text-sm">{filtered ? "No matching incidents" : "No incidents yet"}</EmptyTitle>
                      <EmptyDescription className="text-xs">
                        {filtered ? "Clear a filter to see more" : "Run a scenario above"}
                      </EmptyDescription>
                    </EmptyHeader>
                  </Empty>
                ) : (
                  <SidebarMenu className="gap-1.5">
                    {incidents.map((i) => (
                      <SidebarMenuItem key={i.id}>
                        <SidebarMenuButton
                          isActive={i.id === activeId}
                          onClick={() => selectIncident(i.id)}
                          className={cn(
                            "h-auto flex-col items-stretch gap-1 border border-l-2 border-sidebar-border/60 px-3 py-2 data-active:border-leaf/50",
                            SEVERITY_ACCENT[i.severity],
                            ACTIVE_ACCENT[i.severity],
                          )}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-mono text-[11px] text-muted-foreground">
                              {i.id} · {i.scenario}
                            </span>
                            {i.burn_rate !== null && (
                              <Badge variant="outline" className="shrink-0 font-mono text-[11px]" title="Burn rate">
                                {burn(i.burn_rate)}
                              </Badge>
                            )}
                          </div>
                          <span className="truncate text-xs font-medium" title={i.summary}>
                            {i.summary}
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant="outline" className={STATUS_CLASS[i.status]}>
                              {i.status}
                            </Badge>
                            <Badge variant="outline" className={SEVERITY_CLASS[i.severity]}>
                              {i.severity}
                            </Badge>
                          </div>
                        </SidebarMenuButton>
                      </SidebarMenuItem>
                    ))}
                  </SidebarMenu>
                )}
                </div>
              </SidebarGroupContent>
            </SidebarGroup>
          </SidebarContent>
        </Sidebar>

        <SidebarInset className="min-w-0">
          {killOn && (
            <div role="alert" className="bg-bad-fill px-6 py-2 text-center text-xs font-medium text-white">
              Kill switch engaged: every incident is at L0 (observe only) and agent actions are refused
            </div>
          )}
          {platform?.degraded_mode && (
            <div role="alert" className="border-b border-warn/60 px-6 py-2 text-center text-xs font-medium text-warn">
              {platform.degraded_label ?? "DEGRADED (read-only): a telemetry backend is unreachable"}
            </div>
          )}
          <header
            className={cn(
              "sticky top-0 z-20 flex h-12 items-center gap-3 border-b bg-background px-4",
              killOn ? "border-bad/60" : "border-border",
            )}
          >
            <SidebarTrigger />
            <Link
              href="/"
              className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
              aria-label="Home"
              title="Home"
            >
              <House className="size-4" aria-hidden />
            </Link>
            <Separator orientation="vertical" className="h-4" />
            <span className="text-sm text-faint">Kolapata Pay · payments</span>
            <div className="ml-auto flex items-center gap-2">
              <PlatformHealthSheet
                data={platform}
                error={platformError}
                instance={platform?.instance_id ?? health.instance}
                dbStatus={platform?.db.status ?? health.db}
                apiBase={API_BASE}
                onRefresh={() => void loadPlatform()}
              />
              <ServicesSheet />
              <ThemeToggle />
              {killOn ? (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={killBusy || autonomy === null}
                  onClick={() => void toggleKillSwitch(false)}
                  className="border-bad/60 text-bad"
                >
                  <Power className="size-4" aria-hidden />
                  Release kill switch
                </Button>
              ) : (
                <Button
                  size="sm"
                  disabled={killBusy || autonomy === null}
                  onClick={() => void toggleKillSwitch(true)}
                  className="bg-bad-fill text-white hover:bg-bad-fill/90"
                  aria-label="Engage kill switch"
                >
                  <OctagonX className="size-4" aria-hidden />
                  Kill switch
                </Button>
              )}
            </div>
          </header>

          <main className="mx-auto flex w-full max-w-[1600px] flex-1 flex-col gap-6 p-6">
            {(apiDown || apiNotReady) && (
              <Alert variant="destructive">
                <AlertTitle>{apiDown ? "API down" : "API not ready"}</AlertTitle>
                <AlertDescription>
                  {apiDown ? (
                    <>
                      Cannot reach <span className="font-mono">{API_BASE}</span>. Retrying every {POLL_MS / 1000} s.
                    </>
                  ) : (
                    <>
                      Readiness check failed
                      {failingChecks.length > 0 && (
                        <>
                          : <span className="font-mono">{failingChecks.map((k) => `${k}: FAIL`).join(", ")}</span>
                        </>
                      )}
                      .
                    </>
                  )}
                </AlertDescription>
              </Alert>
            )}

            {refusal && (
              <Alert variant="destructive">
                <AlertTitle>{refusal.title}</AlertTitle>
                <AlertDescription className="flex items-start justify-between gap-4">
                  <span className="break-all">{refusal.text}</span>
                  <Button variant="ghost" size="sm" onClick={() => setRefusal(null)}>
                    Dismiss
                  </Button>
                </AlertDescription>
              </Alert>
            )}

            {!active ? (
              <Empty className="flex-1 border border-dashed">
                <EmptyHeader>
                  <EmptyTitle>No incident open</EmptyTitle>
                  <EmptyDescription>Replay a scenario or pick an incident from the sidebar</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <>
                <section className="flex flex-col gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm text-muted-foreground">{active.id}</span>
                    <Badge variant="outline" className={SEVERITY_CLASS[active.severity]}>
                      {active.severity}
                    </Badge>
                    <Badge variant="outline" className={STATUS_CLASS[active.status]}>
                      {active.status}
                    </Badge>
                    <ReasoningBadge reasoning={active.reasoning} />
                  </div>
                  <h1 className="text-xl leading-7 font-medium text-balance">{active.summary}</h1>
                  <p className="font-mono text-xs text-faint">
                    {active.service} · {active.scenario_ref} · {active.created_at_display}
                  </p>
                  {active.severity_reason && <p className="text-sm text-muted-foreground">{active.severity_reason}</p>}
                </section>

                <Tabs value={tab} onValueChange={(v) => setTab(String(v))} className="flex-1 gap-6">
                  <TabsList variant="line" className="w-full justify-start border-b border-border">
                    <TabsTrigger value="observe" className="flex-none px-3">Observe</TabsTrigger>
                    <TabsTrigger value="attribute" className="flex-none px-3">Attribute</TabsTrigger>
                    <TabsTrigger value="remediate" className="flex-none px-3">Remediate</TabsTrigger>
                    <TabsTrigger value="agent" className="flex-none px-3">Agent &amp; history</TabsTrigger>
                    <TabsTrigger value="learn" className="flex-none px-3">Learn &amp; PIR</TabsTrigger>
                  </TabsList>
                  <TabsContent value="observe">
                    <ObserveTabMemo incident={active} role={role} onRecomputed={handleRecomputed} onError={showError} />
                  </TabsContent>
                  <TabsContent value="attribute">
                    <AttributeTabMemo
                      key={active.id}
                      incident={active}
                      role={role}
                      onChanged={refreshActive}
                      onGoRemediate={goRemediate}
                    />
                  </TabsContent>
                  <TabsContent value="remediate">
                    <RemediateTabMemo
                      key={active.id}
                      incident={active}
                      role={role}
                      onRoleChange={setRole}
                      onChanged={refreshActive}
                    />
                  </TabsContent>
                  <TabsContent value="agent">
                    <AgentHistoryTabMemo
                      key={active.id}
                      incident={active}
                      role={role}
                      killSwitch={killOn}
                      onChanged={refreshActive}
                      onError={showError}
                    />
                  </TabsContent>
                  <TabsContent value="learn">
                    <LearnTabMemo key={active.id} incident={active} role={role} onError={showError} />
                  </TabsContent>
                </Tabs>
              </>
            )}
          </main>
        </SidebarInset>
        <Toaster />
      </SidebarProvider>
    </TooltipProvider>
  );
}
