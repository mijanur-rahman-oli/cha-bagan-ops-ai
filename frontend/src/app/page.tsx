"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, OctagonX, Play, Power, RefreshCw } from "lucide-react";

import AgentHistoryTab from "@/components/AgentHistoryTab";
import AttributeTab from "@/components/AttributeTab";
import ObserveTab from "@/components/ObserveTab";
import RemediateTab from "@/components/RemediateTab";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { API_BASE, api, describeError } from "@/lib/api";
import { AUTONOMY_CLASS, SEVERITY_CLASS, STATUS_CLASS, burn } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { AutonomyLevel, AutonomyStatus, IncidentDetail, IncidentSummary, Role, ScenarioId } from "@/types/ops";

const ROLES: Role[] = ["sre-oncall", "platform-engineer", "service-owner", "engineering-manager"];
const SCENARIOS: ScenarioId[] = ["A", "B", "C", "D", "E", "F", "G", "H"];
const LEVELS: AutonomyLevel[] = ["L0", "L1", "L2", "L3"];
const POLL_MS = 10_000;

type HealthState = { state: "unknown" | "ok" | "down"; instance?: string };
type Notice = { kind: "error" | "info"; title: string; text: string } | null;
type LevelScope = "incident" | "global";

export default function ConsolePage() {
  const [role, setRole] = useState<Role>("sre-oncall");
  const [health, setHealth] = useState<HealthState>({ state: "unknown" });
  const [autonomy, setAutonomy] = useState<AutonomyStatus | null>(null);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [active, setActive] = useState<IncidentDetail | null>(null);
  const [running, setRunning] = useState<ScenarioId | null>(null);
  const [killBusy, setKillBusy] = useState(false);
  const [levelBusy, setLevelBusy] = useState(false);
  const [levelScope, setLevelScope] = useState<LevelScope>("incident");
  const [notice, setNotice] = useState<Notice>(null);
  const activeIdRef = useRef<string | null>(null);

  const showError = useCallback((title: string, text: string) => setNotice({ kind: "error", title, text }), []);

  const loadHealth = useCallback(async () => {
    const res = await api.health();
    setHealth(res.ok ? { state: res.data.status === "ok" ? "ok" : "down", instance: res.data.instance } : { state: "down" });
  }, []);

  const loadAutonomy = useCallback(async (incidentId?: string | null) => {
    const res = await api.autonomy(incidentId ?? undefined);
    if (res.ok) setAutonomy(res.data);
  }, []);

  const loadIncidents = useCallback(async () => {
    const res = await api.incidents();
    if (res.ok) setIncidents(res.data);
  }, []);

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
      void loadIncidents();
      void loadAutonomy(activeIdRef.current);
    };
    tick();
    const timer = setInterval(tick, POLL_MS);
    return () => clearInterval(timer);
  }, [loadHealth, loadIncidents, loadAutonomy]);

  async function runScenario(id: ScenarioId) {
    setRunning(id);
    setNotice(null);
    const res = await api.runScenario(id, role);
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

  const killOn = Boolean(autonomy?.kill_switch);
  const effectiveLevel: string = killOn
    ? "L0"
    : active?.autonomy ?? autonomy?.global_cap ?? autonomy?.config_default ?? "—";
  const scopeIsIncident = levelScope === "incident" && activeId !== null;
  const currentCap = scopeIsIncident ? autonomy?.incident_cap ?? null : autonomy?.global_cap ?? null;

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      {/* ------------------------------------------------------------ command bar */}
      {killOn && (
        <div role="alert" className="bg-red-600 px-5 py-1.5 text-center text-xs font-semibold tracking-wide text-white">
          KILL SWITCH ENGAGED — every incident is at L0 (observe only). Agent actions are refused.
        </div>
      )}
      <header
        className={cn(
          "sticky top-0 z-20 flex flex-wrap items-center gap-4 border-b bg-background/95 px-5 py-3 backdrop-blur",
          killOn ? "border-red-500/70" : "border-border",
        )}
      >
        <div className="flex items-center gap-2">
          <Activity className="size-5 text-emerald-400" aria-hidden />
          <h1 className="text-base font-semibold tracking-tight">
            CHA-BAGAN OPS AI <span className="text-muted-foreground">— Kolapata Pay</span>
          </h1>
        </div>

        <Badge
          variant="outline"
          className={cn(
            health.state === "ok" && "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
            health.state === "down" && "border-red-500/40 bg-red-500/15 text-red-300",
          )}
          title={API_BASE}
        >
          <span
            className={cn(
              "size-1.5 rounded-full",
              health.state === "ok" ? "bg-emerald-400" : health.state === "down" ? "bg-red-400" : "bg-slate-400",
            )}
          />
          {health.state === "ok" ? `API ok · ${health.instance ?? ""}` : health.state === "down" ? "API down" : "API …"}
        </Badge>

        <div className="ml-auto flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-1" role="group" aria-label="Role">
            {ROLES.map((r) => (
              <Button key={r} size="sm" variant={r === role ? "default" : "outline"} onClick={() => setRole(r)}>
                {r}
              </Button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2 rounded-md border border-border px-3 py-1.5">
            <span className="text-xs text-muted-foreground">Autonomy</span>
            <Badge variant="outline" className={cn("font-mono", AUTONOMY_CLASS[effectiveLevel])} title="Effective default level">
              {effectiveLevel}
            </Badge>
            <Select value={levelScope} onValueChange={(v) => v && setLevelScope(v as LevelScope)}>
              <SelectTrigger size="sm" className="w-32 text-xs" aria-label="Autonomy scope">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="incident" disabled={activeId === null}>
                  This incident
                </SelectItem>
                <SelectItem value="global">Global</SelectItem>
              </SelectContent>
            </Select>
            <div
              className="flex items-center gap-1"
              role="group"
              aria-label="Set autonomy level"
              title={
                scopeIsIncident
                  ? `Cap for ${activeId}: only lowers config levels, never raises them`
                  : "Global cap: lowers every level platform-wide"
              }
            >
              {LEVELS.map((lv) => (
                <Button
                  key={lv}
                  size="xs"
                  variant="outline"
                  disabled={levelBusy || killOn || autonomy === null}
                  onClick={() => void setLevel(lv)}
                  className={cn("font-mono", currentCap === lv && AUTONOMY_CLASS[lv], currentCap === lv && "ring-1 ring-current")}
                  aria-pressed={currentCap === lv}
                >
                  {lv}
                </Button>
              ))}
            </div>
            <span className="text-[11px] text-muted-foreground">cap: {currentCap ?? "none"}</span>
          </div>

          {killOn ? (
            <Button
              size="sm"
              variant="outline"
              disabled={killBusy || autonomy === null}
              onClick={() => void toggleKillSwitch(false)}
              className="border-red-500/60 text-red-300"
            >
              <Power className="size-4" aria-hidden />
              Release kill switch
            </Button>
          ) : (
            <Button
              size="sm"
              disabled={killBusy || autonomy === null}
              onClick={() => void toggleKillSwitch(true)}
              className="bg-red-600 font-semibold text-white hover:bg-red-700"
              aria-label="Engage kill switch"
            >
              <OctagonX className="size-4" aria-hidden />
              KILL SWITCH
            </Button>
          )}
        </div>
      </header>

      <div className="flex flex-1">
        {/* ------------------------------------------------------------ sidebar */}
        <aside className="flex w-72 shrink-0 flex-col gap-4 border-r border-border p-4">
          <section>
            <h2 className="mb-2 text-xs font-medium text-muted-foreground">Scenario replay</h2>
            <div className="grid grid-cols-4 gap-2">
              {SCENARIOS.map((s) => (
                <Button
                  key={s}
                  variant="secondary"
                  size="sm"
                  disabled={running !== null}
                  onClick={() => void runScenario(s)}
                  aria-label={`Run scenario ${s}`}
                >
                  {running === s ? <RefreshCw className="size-3.5 animate-spin" /> : <Play className="size-3.5" />}
                  {s}
                </Button>
              ))}
            </div>
            <p className="mt-2 text-xs text-muted-foreground">Runs as <span className="font-mono">{role}</span></p>
          </section>

          <section className="flex min-h-0 flex-1 flex-col">
            <div className="mb-2 flex items-center justify-between">
              <h2 className="text-xs font-medium text-muted-foreground">Incidents ({incidents.length})</h2>
              <Button variant="ghost" size="sm" onClick={() => void loadIncidents()} aria-label="Refresh incidents">
                <RefreshCw className="size-3.5" />
              </Button>
            </div>
            <ul className="flex flex-col gap-2 overflow-y-auto">
              {incidents.length === 0 && (
                <li className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground">
                  No incidents yet. Replay a scenario.
                </li>
              )}
              {incidents.map((i) => (
                <li key={i.id}>
                  <button
                    type="button"
                    onClick={() => selectIncident(i.id)}
                    className={cn(
                      "w-full rounded-md border border-border p-3 text-left transition-colors hover:bg-muted/60",
                      i.id === activeId && "border-sky-500/50 bg-muted",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs">{i.id}</span>
                      <span className="text-xs text-muted-foreground">{i.scenario}</span>
                    </div>
                    <p className="mt-1 line-clamp-2 text-xs">{i.summary}</p>
                    <div className="mt-2 flex flex-wrap items-center gap-1">
                      <Badge variant="outline" className={SEVERITY_CLASS[i.severity]}>
                        {i.severity}
                      </Badge>
                      <Badge variant="outline" className={STATUS_CLASS[i.status]}>
                        {i.status}
                      </Badge>
                      {i.burn_rate !== null && (
                        <span className="ml-auto font-mono text-[11px] text-muted-foreground">{burn(i.burn_rate)}</span>
                      )}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        </aside>

        {/* ------------------------------------------------------------ main */}
        <main className="flex min-w-0 flex-1 flex-col gap-4 p-5">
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

          {active && (
            <Card size="sm">
              <CardHeader>
                <CardTitle className="flex flex-wrap items-center gap-2">
                  <span className="font-mono">{active.id}</span>
                  <Badge variant="outline" className={SEVERITY_CLASS[active.severity]}>
                    {active.severity}
                  </Badge>
                  <Badge variant="outline" className={STATUS_CLASS[active.status]}>
                    {active.status}
                  </Badge>
                  <span className="text-sm font-normal text-muted-foreground">
                    {active.service} · {active.scenario_ref} · {active.created_at_display}
                  </span>
                </CardTitle>
              </CardHeader>
              <CardContent className="text-sm">
                <p>{active.summary}</p>
                {active.severity_reason && <p className="mt-1 text-xs text-muted-foreground">{active.severity_reason}</p>}
              </CardContent>
            </Card>
          )}

          <Tabs defaultValue="observe" className="flex-1">
            <TabsList>
              <TabsTrigger value="observe">Observe</TabsTrigger>
              <TabsTrigger value="attribute">Attribute</TabsTrigger>
              <TabsTrigger value="remediate">Remediate</TabsTrigger>
              <TabsTrigger value="agent">Agent &amp; History</TabsTrigger>
            </TabsList>
            <TabsContent value="observe" className="pt-4">
              <ObserveTab incident={active} role={role} onRecomputed={handleRecomputed} onError={showError} />
            </TabsContent>
            <TabsContent value="attribute" className="pt-4">
              <AttributeTab
                key={active?.id ?? "none"}
                incident={active}
                role={role}
                onChanged={refreshActive}
                onError={showError}
              />
            </TabsContent>
            <TabsContent value="remediate" className="pt-4">
              <RemediateTab
                key={active?.id ?? "none"}
                incident={active}
                role={role}
                onChanged={refreshActive}
                onError={showError}
              />
            </TabsContent>
            <TabsContent value="agent" className="pt-4">
              <AgentHistoryTab
                key={active?.id ?? "none"}
                incident={active}
                role={role}
                killSwitch={killOn}
                onChanged={refreshActive}
                onError={showError}
              />
            </TabsContent>
          </Tabs>
        </main>
      </div>
    </div>
  );
}

