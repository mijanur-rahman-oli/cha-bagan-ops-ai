"use client";

import { memo, useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import Link from "next/link";
import { Activity, House, OctagonX, Play, Power, RefreshCw, RotateCcw } from "lucide-react";

import AgentHistoryTab from "@/components/AgentHistoryTab";
import AttributeTab from "@/components/AttributeTab";
import LearnTab from "@/components/LearnTab";
import ObserveTab from "@/components/ObserveTab";
import PlatformHealthSheet from "@/components/PlatformHealthSheet";
import ReasoningBadge from "@/components/ReasoningBadge";
import RemediateTab from "@/components/RemediateTab";
import ServicesSheet from "@/components/ServicesSheet";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupAction,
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
import { SEVERITY_CLASS, STATUS_CLASS, TONE, burn } from "@/lib/format";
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
type Notice = { kind: "error" | "info"; title: string; text: string } | null;
type LevelScope = "incident" | "global";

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
  const [resetBusy, setResetBusy] = useState(false);
  const [platform, setPlatform] = useState<PlatformObservability | null>(null);
  const [platformError, setPlatformError] = useState<ApiError | null>(null);
  const [killBusy, setKillBusy] = useState(false);
  const [levelBusy, setLevelBusy] = useState(false);
  const [levelScope, setLevelScope] = useState<LevelScope>("incident");
  const [notice, setNotice] = useState<Notice>(null);
  const [tab, setTab] = useState("observe");
  const activeIdRef = useRef<string | null>(null);

  const goRemediate = useCallback(() => setTab("remediate"), []);
  const showError = useCallback((title: string, text: string) => setNotice({ kind: "error", title, text }), []);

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
    setNotice(null);
    const res = await api.runScenario(id, role, reading);
    setRunning(null);
    if (!res.ok) {
      showError(`Scenario ${id} failed`, describeError(res.error));
      return;
    }
    await loadIncidents();
    if (res.data.incident) {
      activeIdRef.current = res.data.incident.id;
      setActiveId(res.data.incident.id);
      setActive(res.data.incident);
      void loadAutonomy(res.data.incident.id);
      if (res.data.replayed) {
        setNotice({ kind: "info", title: `Scenario ${id} replayed`, text: `Existing incident ${res.data.incident.id} reused (idempotent replay).` });
      }
    } else {
      setNotice({ kind: "info", title: `Scenario ${id}: ${res.data.scenario}`, text: res.data.message ?? "no anomaly detected" });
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
    setResetBusy(true);
    const res = await api.resetDemo(role);
    setResetBusy(false);
    if (!res.ok) {
      showError("Reset refused", describeError(res.error));
      return;
    }
    activeIdRef.current = null;
    setActiveId(null);
    setActive(null);
    setIncidents([]);
    setNotice({ kind: "info", title: "Demo reset", text: `Store ${res.data.storage} emptied by ${res.data.actor} via ${res.data.instance}.` });
    void loadIncidents();
    void loadAutonomy(null);
    void loadPlatform();
  }

  async function toggleKillSwitch(engaged: boolean) {
    if (engaged && !window.confirm("Engage the kill switch? Every incident drops to L0 (observe only) from the next agent step.")) {
      return;
    }
    setKillBusy(true);
    const res = await api.setKillSwitch({ operator: role, engaged, reason: `console ${engaged ? "engage" : "release"} by ${role}` });
    setKillBusy(false);
    if (!res.ok) showError("Kill switch refused", describeError(res.error));
    else setNotice({ kind: "info", title: engaged ? "Kill switch engaged" : "Kill switch released", text: res.data.effect });
    await loadAutonomy(activeIdRef.current);
    if (activeIdRef.current) void loadIncident(activeIdRef.current);
  }

  async function setLevel(level: AutonomyLevel) {
    // "This incident" falls back to the global cap when no incident is selected.
    const incidentId = levelScope === "incident" ? activeIdRef.current : null;
    setLevelBusy(true);
    const res = await api.setAutonomyLevel({
      operator: role,
      level,
      ...(incidentId ? { incident_id: incidentId } : {}),
      reason: `console change by ${role}`,
    });
    setLevelBusy(false);
    if (!res.ok) {
      showError("Autonomy change refused", describeError(res.error));
    } else {
      const note = typeof res.data.note === "string" ? ` (${res.data.note})` : "";
      setNotice({
        kind: "info",
        title: incidentId ? `Autonomy cap for ${incidentId} set to ${level}` : `Global autonomy cap set to ${level}`,
        text: `Effective default now ${String(res.data.effective_default ?? "—")}${note}`,
      });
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
      <SidebarProvider style={{ "--sidebar-width": "17rem" } as CSSProperties}>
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

          <SidebarContent className="flex min-h-0 flex-1 flex-col overflow-hidden">
            {/* Only the incident list scrolls; replay groups and the footer stay pinned below it. */}
            <SidebarGroup className="min-h-0 flex-1 overflow-hidden">
              <SidebarGroupLabel>
                Incidents{" "}
                <span className="ml-1 font-mono text-faint">
                  {incidents.length}
                  {filtered ? " filtered" : ""}
                </span>
              </SidebarGroupLabel>
              <SidebarGroupAction title="Refresh incidents" onClick={() => void loadIncidents()}>
                <RefreshCw />
                <span className="sr-only">Refresh incidents</span>
              </SidebarGroupAction>
              <SidebarGroupContent className="flex min-h-0 flex-1 flex-col gap-2">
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
                <div className="min-h-0 flex-1 overflow-y-auto pr-1">
                {incidents.length === 0 ? (
                  <Empty className="border border-dashed border-sidebar-border p-4 md:p-4">
                    <EmptyHeader>
                      <EmptyTitle className="text-sm">{filtered ? "No matching incidents" : "No incidents yet"}</EmptyTitle>
                      <EmptyDescription className="text-xs">
                        {filtered ? "Clear a filter to see more" : "Replay a scenario below"}
                      </EmptyDescription>
                    </EmptyHeader>
                  </Empty>
                ) : (
                  <SidebarMenu className="gap-1">
                    {incidents.map((i) => (
                      <SidebarMenuItem key={i.id}>
                        <SidebarMenuButton
                          isActive={i.id === activeId}
                          onClick={() => selectIncident(i.id)}
                          className="h-auto flex-col items-stretch gap-1 border border-transparent px-3 py-2 data-active:border-leaf/40"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono text-xs">
                              {i.id} <span className="text-faint">· {i.scenario}</span>
                            </span>
                            {i.burn_rate !== null && <span className="font-mono text-xs text-faint">{burn(i.burn_rate)}</span>}
                          </div>
                          <span className="truncate text-xs font-normal text-muted-foreground">{i.summary}</span>
                          <div className="flex flex-wrap items-center gap-1">
                            <Badge variant="outline" className={SEVERITY_CLASS[i.severity]}>
                              {i.severity}
                            </Badge>
                            <Badge variant="outline" className={STATUS_CLASS[i.status]}>
                              {i.status}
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

            <SidebarGroup className="shrink-0 border-t border-sidebar-border">
              <SidebarGroupLabel>Replay scenario · Part I</SidebarGroupLabel>
              <SidebarGroupContent className="flex items-center gap-2">
                <Select value={pick} onValueChange={(v) => v && setPick(v as Part1ScenarioId)}>
                  <SelectTrigger size="sm" className="flex-1" aria-label="Part I scenario">
                    <SelectValue>{(v: Part1ScenarioId) => `Scenario ${v}`}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {PART1_SCENARIOS.map((s) => (
                      <SelectItem key={s} value={s}>
                        Scenario {s}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button size="sm" disabled={running !== null} onClick={() => void runScenario(pick)}>
                  {running === pick ? <RefreshCw className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
                  {running === pick ? "Running…" : "Run"}
                </Button>
              </SidebarGroupContent>
            </SidebarGroup>

            <SidebarGroup className="shrink-0">
              <SidebarGroupLabel>Part II · 72 h counters</SidebarGroupLabel>
              <SidebarGroupContent className="flex items-center gap-2">
                <Select value={pick2} onValueChange={(v) => v && setPick2(v as Part2ScenarioId)}>
                  <SelectTrigger size="sm" className="flex-1" aria-label="Part II scenario">
                    <SelectValue>{(v: Part2ScenarioId) => `Scenario ${v}`}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {PART2_SCENARIOS.map((s) => (
                      <SelectItem key={s} value={s}>
                        Scenario {s}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button
                  size="sm"
                  disabled={running !== null}
                  onClick={() => void runScenario(pick2, "advanced")}
                  title="POST /scenarios/{id}/run?reading=advanced"
                >
                  {running === pick2 ? <RefreshCw className="size-4 animate-spin" aria-hidden /> : <Play className="size-4" aria-hidden />}
                  {running === pick2 ? "Running…" : "Run"}
                </Button>
              </SidebarGroupContent>
            </SidebarGroup>
          </SidebarContent>

          <SidebarFooter className="shrink-0 gap-2 border-t border-sidebar-border p-3">
            <div className="flex flex-col gap-1.5">
              <span className="text-xs text-faint">Acting as</span>
              <Select value={role} onValueChange={(v) => v && setRole(v as Role)}>
                <SelectTrigger size="sm" className="w-full" aria-label="Role">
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
              <p className="truncate text-[11px] leading-4 text-faint" title={ROLE_HINT[role]}>
                {ROLE_HINT[role]}
              </p>
            </div>

            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between">
                <span className="text-xs text-faint">Autonomy cap</span>
                <span className="font-mono text-xs text-faint" title="Effective default level">
                  effective {effectiveLevel}
                </span>
              </div>
              <Select value={levelScope} onValueChange={(v) => v && setLevelScope(v as LevelScope)}>
                <SelectTrigger size="sm" className="w-full" aria-label="Autonomy scope">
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
                className="w-full"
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
                  <ToggleGroupItem key={lv} value={lv} className="flex-1 font-mono">
                    {lv}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
              <span className="font-mono text-xs text-faint">cap {currentCap ?? "none"}</span>
            </div>

            <Button
              size="sm"
              variant="ghost"
              className="justify-start text-muted-foreground"
              disabled={resetBusy || apiDown}
              onClick={() => void resetDemo()}
              title="POST /admin/reset"
            >
              {resetBusy ? <RefreshCw className="size-4 animate-spin" aria-hidden /> : <RotateCcw className="size-4" aria-hidden />}
              {resetBusy ? "Resetting…" : "Reset demo"}
            </Button>
          </SidebarFooter>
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
              {health.state === "ok" && (
                <span
                  className="hidden items-center gap-1 sm:flex"
                  title={`Served by ${platform?.instance_id ?? health.instance ?? "?"} via ${API_BASE}`}
                >
                  <Badge variant="outline" className="font-mono">
                    {platform?.instance_id ?? health.instance ?? "—"}
                  </Badge>
                  <Badge variant="outline" className={(platform?.db.status ?? health.db) === "up" ? TONE.leaf : TONE.bad}>
                    db {platform?.db.status ?? health.db ?? "?"}
                  </Badge>
                </span>
              )}
              <PlatformHealthSheet data={platform} error={platformError} onRefresh={() => void loadPlatform()} />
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
                      GET /ready failed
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

            {notice && (
              <Alert variant={notice.kind === "error" ? "destructive" : "default"}>
                <AlertTitle>{notice.title}</AlertTitle>
                <AlertDescription className="flex items-start justify-between gap-4">
                  <span className="break-all">{notice.text}</span>
                  <Button variant="ghost" size="sm" onClick={() => setNotice(null)}>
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
                      onError={showError}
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
                      onError={showError}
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
      </SidebarProvider>
    </TooltipProvider>
  );
}
