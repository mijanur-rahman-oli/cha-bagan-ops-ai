"use client";

// Tab 4 — bounded agent (R15) and guardrails (R16) plus the incident's audit history.
// Every timestamp is shown in Bangladesh Standard Time (UTC+6); storage stays UTC.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Bot, Check, ChevronDown, History, Pencil, Play, RefreshCw, ShieldAlert, X } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, describeError } from "@/lib/api";
import { AUTONOMY_CLASS, cleanText, toBst } from "@/lib/format";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type {
  AgentRunResponse,
  AgentStep,
  ApiError,
  CorrectionBody,
  CorrectionKind,
  CorrectionResponse,
  HistoryEvent,
  IncidentDetail,
  InjectionFlag,
  RecoveryPlan,
  Role,
  TrajectoryResponse,
} from "@/types/ops";

interface AgentHistoryTabProps {
  incident: IncidentDetail | null;
  role: Role;
  killSwitch: boolean;
  onChanged: () => void;
  onError: (title: string, text: string) => void;
}

/** Agent events shown under the trajectory (agent_step rows are the timeline itself). */
const AGENT_EVENT_TYPES = new Set([
  "guardrail_rejected",
  "budget_breached",
  "agent_escalated",
  "operator_question",
  "operator_correction",
  "agent_proposal",
  "autonomy_changed",
]);

const RED_EVENTS = new Set(["injection_flagged", "guardrail_rejected", "budget_breached", "agent_escalated", "kill_switch_changed"]);
const GREEN_EVENTS = new Set(["resolved", "verification_recorded", "incident_resolved", "approval_granted", "closure_recorded"]);

function outcomeClass(outcome: string): string {
  if (["concluded", "proposed", "acted"].includes(outcome)) return "state state-leaf";
  if (outcome.startsWith("awaiting")) return "state state-warn";
  if (["halted", "escalated"].includes(outcome)) return "state state-bad";
  return "state";
}

function eventClass(type: string): string {
  if (RED_EVENTS.has(type)) return "state state-bad";
  if (GREEN_EVENTS.has(type) || type.includes("resolved")) return "state state-leaf";
  if (type === "agent_step") return "state";
  return "";
}

function json(value: unknown): string {
  try {
    return cleanText(JSON.stringify(value, null, 2) ?? String(value));
  } catch {
    return String(value);
  }
}

function phaseLabel(step: AgentStep): string {
  const text = phaseOf(step).replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function duration(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)}s`;
}

function GuardrailSummary({ decisions }: { decisions: AgentStep["guardrail_decisions"] }) {
  const total = decisions.length;
  const failed = decisions.filter((d) => !d.passed).length;
  return (
    <details className="group text-xs">
      <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 select-none [&::-webkit-details-marker]:hidden">
        <Badge variant="outline" className={failed ? "state state-bad" : "border-leaf/30 bg-leaf/10 text-leaf"}>
          {failed ? <X className="size-3" /> : <Check className="size-3" />}
          {failed ? `${failed} of ${total} Guardrails Failed` : `${total}/${total} Guardrails Passed`}
        </Badge>
        <ChevronDown className="size-3.5 text-muted-foreground transition-transform group-open:rotate-180" aria-hidden />
      </summary>
      <div className="mt-2 flex flex-wrap gap-1">
        {decisions.map((d, i) => (
          <Badge
            key={`${d.layer}-${d.guard}-${i}`}
            variant="outline"
            title={cleanText(d.reason ?? "")}
            className={cn("font-mono text-xs", d.passed ? "border-leaf/30 bg-leaf/10 text-leaf" : "state state-bad")}
          >
            {d.passed ? <Check className="size-3" /> : <X className="size-3" />}
            {d.layer}:{d.guard} {d.passed ? "pass" : "reject"}
          </Badge>
        ))}
      </div>
    </details>
  );
}

function isRejected(step: AgentStep): boolean {
  const result = step.result ?? {};
  return (step.guardrail_decisions ?? []).some((d) => !d.passed) || Boolean(result.refused_by || result.rejected_by);
}

/** Plain action phase for a step; the raw tool name is shown next to it. */
function phaseOf(step: AgentStep): string {
  const tool = step.tool;
  if (step.source === "guardrail") return "guardrail_check";
  if (!tool) return step.result?.rejected_by ? "guardrail_check" : "conclude";
  if (/^(query_|get_|list_)/.test(tool)) return "observe";
  if (tool === "propose_attribution") return "attribute";
  if (tool === "open_revert_pr" || tool === "apply_simulated_action") return "execute";
  return tool;
}

/** One line about what the tool returned (agent_loop.py CoreTools.call / _Act.result). */
function outputSummary(step: AgentStep): string {
  const r = step.result ?? {};
  if (typeof r.reason === "string") return r.reason;
  if (typeof r.error === "string") return r.error;
  if (Array.isArray(r.rows)) return `${r.rows.length} rows returned${r.total !== undefined ? ` of ${String(r.total)}` : ""}`;
  if (r.dry_run && typeof r.dry_run === "object") return "dry run done; operator asked to decide";
  if (typeof r.note === "string") return r.note;
  if (typeof r.question === "string") return r.question;
  if (typeof r.asked === "string") return "question sent to the operator";
  if (typeof r.summary === "string") return r.summary;
  if (typeof r.result === "string") return r.result;
  const keys = Object.keys(r);
  return keys.length ? `returned ${keys.join(", ")}` : "no output";
}

function BudgetStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col rounded-md border border-border px-3 py-2">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="font-mono text-lg">{value}</span>
    </div>
  );
}

function bst(e: HistoryEvent): string {
  return e.timestamp_display ? toBst(e.timestamp_display) : toBst(e.timestamp);
}

function isFlag(value: unknown): value is InjectionFlag {
  return Boolean(value && typeof value === "object" && typeof (value as InjectionFlag).source_id === "string");
}

// ------------------------------------------------------------------------------------------- operator correction (R14)

const ATTRIBUTION_FIELDS = ["object_kind", "object_name", "field", "previous_value", "current_value", "change_event"] as const;
type AttributionField = (typeof ATTRIBUTION_FIELDS)[number];

function attributionValues(incident: IncidentDetail): Record<AttributionField, string> {
  const a = incident.attribution;
  return Object.fromEntries(ATTRIBUTION_FIELDS.map((f) => [f, a?.[f] ?? ""])) as Record<AttributionField, string>;
}

/** Distinct plan actions from the incident's recovery plans, in plan order. */
function planActions(incident: IncidentDetail): string[] {
  const seen = new Set<string>();
  for (const plan of incident.plans as unknown as RecoveryPlan[]) {
    for (const step of plan.steps ?? []) if (step.action) seen.add(step.action);
  }
  return [...seen];
}

type CorrectionOutcome = { ok: true; data: CorrectionResponse } | { ok: false; error: ApiError };

function CorrectionCard({ incident, role, onSaved }: { incident: IncidentDetail; role: Role; onSaved: () => void }) {
  const [kind, setKind] = useState<CorrectionKind>("attribution");
  const [fields, setFields] = useState<Record<AttributionField, string>>(() => attributionValues(incident));
  const actions = useMemo(() => planActions(incident), [incident]);
  const [action, setAction] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<CorrectionOutcome | null>(null);

  const missing =
    kind === "attribution" ? ATTRIBUTION_FIELDS.find((f) => !fields[f].trim()) : action.trim() ? undefined : "action";

  async function submit() {
    if (missing) return;
    const body: CorrectionBody =
      kind === "attribution"
        ? {
            operator: role,
            kind,
            after: Object.fromEntries(ATTRIBUTION_FIELDS.map((f) => [f, fields[f].trim()])),
            before: incident.attribution
              ? Object.fromEntries(ATTRIBUTION_FIELDS.map((f) => [f, incident.attribution?.[f] ?? null]))
              : undefined,
          }
        : { operator: role, kind, after: { action: action.trim() } };
    if (note.trim()) body.note = note.trim();
    setBusy(true);
    const res = await api.corrections(incident.id, body);
    setBusy(false);
    setOutcome(res.ok ? { ok: true, data: res.data } : { ok: false, error: res.error });
    if (res.ok) onSaved();
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Pencil className="size-4 text-faint" aria-hidden />
          Operator correction
        </CardTitle>
        <CardDescription>Correct the diagnosis or plan; guardrails still apply.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <ToggleGroup
          variant="outline"
          size="sm"
          value={[kind]}
          onValueChange={(v: unknown[]) => {
            const next = v[0] as CorrectionKind | undefined;
            if (next) {
              setKind(next);
              setOutcome(null);
            }
          }}
          aria-label="Correction kind"
        >
          <ToggleGroupItem value="attribution">Attribution</ToggleGroupItem>
          <ToggleGroupItem value="plan">Plan</ToggleGroupItem>
        </ToggleGroup>

        {kind === "attribution" ? (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {ATTRIBUTION_FIELDS.map((f) => (
              <label key={f} className="flex flex-col gap-1 text-xs text-muted-foreground">
                <span className="font-mono">{f}</span>
                <Input
                  className="font-mono"
                  value={fields[f]}
                  onChange={(e) => setFields({ ...fields, [f]: e.target.value })}
                />
              </label>
            ))}
          </div>
        ) : (
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            <span className="font-mono">action</span>
            {actions.length > 0 ? (
              <Select value={action} onValueChange={(v) => setAction(typeof v === "string" ? v : "")}>
                <SelectTrigger size="sm" className="w-full max-w-md font-mono" aria-label="Plan action">
                  <SelectValue>{(v: string) => v || "Pick an action from the recovery plan"}</SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {actions.map((a) => (
                    <SelectItem key={a} value={a} className="font-mono">
                      {a}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <>
                <Input className="max-w-md font-mono" value={action} onChange={(e) => setAction(e.target.value)} />
                <span>No recovery plan yet. Type the action, or create a plan in the Remediate tab.</span>
              </>
            )}
          </label>
        )}

        <label className="flex flex-col gap-1 text-xs text-muted-foreground">
          Note (optional)
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="why you corrected it" />
        </label>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => void submit()} disabled={busy || Boolean(missing)}>
            {busy ? "Saving…" : "Submit correction"}
          </Button>
          {missing && <span className="text-xs text-warn">{missing} is required</span>}
        </div>

        {outcome &&
          (outcome.ok ? (
            <p className="text-xs text-muted-foreground">
              Saved <span className="font-mono">{outcome.data.correction_id}</span> ({outcome.data.kind}). Applies to:{" "}
              {outcome.data.applies}.
            </p>
          ) : (
            <ApiErrorAlert error={outcome.error} />
          ))}
      </CardContent>
    </Card>
  );
}

function JsonBlock({ label, value }: { label: string; value: unknown }) {
  return (
    <details className="text-xs">
      <summary className="cursor-pointer list-none select-none text-faint underline-offset-2 hover:text-foreground hover:underline [&::-webkit-details-marker]:hidden">
        {label}
      </summary>
      <pre className="mt-1 max-h-64 overflow-auto rounded-md bg-muted/50 p-2 font-mono text-xs leading-relaxed whitespace-pre-wrap break-all">
        {json(value)}
      </pre>
    </details>
  );
}

export default function AgentHistoryTab({ incident, role, killSwitch, onChanged, onError }: AgentHistoryTabProps) {
  const incidentId = incident?.id ?? null;
  const [run, setRun] = useState<AgentRunResponse | null>(null);
  const [runError, setRunError] = useState<ApiError | null>(null);
  const [traj, setTraj] = useState<TrajectoryResponse | null>(null);
  const [history, setHistory] = useState<HistoryEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    if (!incidentId) return;
    setLoading(true);
    const [t, h] = await Promise.all([api.trajectory(incidentId), api.history(incidentId)]);
    setLoading(false);
    if (t.ok) setTraj(t.data);
    else onError("Could not load trajectory", describeError(t.error));
    if (h.ok) setHistory(h.data);
    else if (h.error.status === 404) setHistory([]);
    else onError("Could not load audit history", describeError(h.error));
  }, [incidentId, onError]);

  useEffect(() => {
    void load();
  }, [load]);

  async function runAgent() {
    if (!incidentId) return;
    setBusy(true);
    setRunError(null);
    const res = await api.agentRun(incidentId);
    setBusy(false);
    if (res.ok) {
      setRun(res.data);
      const { outcome, usage, trajectory } = res.data;
      const count = usage.steps ?? trajectory.length;
      // A halted or escalated run must not claim a clean pass.
      if (outcome === "halted" || outcome === "escalated") toast.warn(`Agent ${outcome} (${count} steps)`);
      else toast.success(`Agent completed (${count} steps · guardrails passed)`);
    } else setRunError(res.error);
    await load();
    onChanged();
  }

  const steps: AgentStep[] = useMemo(() => {
    if (traj?.steps?.length) return traj.steps;
    return run?.trajectory ?? [];
  }, [traj, run]);

  const flags: InjectionFlag[] = useMemo(() => {
    const byId = new Map<string, InjectionFlag>();
    for (const f of run?.injection_flags ?? []) if (isFlag(f)) byId.set(f.id, f);
    for (const e of traj?.events ?? []) {
      if (e.event_type !== "injection_flagged") continue;
      const flag = e.data.flag;
      if (isFlag(flag) && !byId.has(flag.id)) byId.set(flag.id, flag);
    }
    return [...byId.values()];
  }, [run, traj]);

  const agentEvents = useMemo(
    () => (traj?.events ?? []).filter((e) => AGENT_EVENT_TYPES.has(e.event_type)),
    [traj],
  );

  const feed = useMemo(
    () => [...history].sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime()),
    [history],
  );

  if (!incident) return null;

  const level = killSwitch ? "L0" : traj?.autonomy ?? incident.autonomy;
  const usage = run?.usage ?? {};
  const usedSteps = usage.steps ?? steps.length;
  const usedCalls = usage.tool_calls ?? steps.reduce((n, s) => n + (s.tool_called ?? 0), 0);

  return (
    <div className="flex flex-col gap-4">
      {/* ------------------------------------------------------------ run */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Bot className="size-4 text-faint" aria-hidden />
            Bounded agent
          </CardTitle>
          <CardAction>
            <Button onClick={() => void runAgent()} disabled={busy}>
              {busy ? <RefreshCw className="size-4 animate-spin" /> : <Play className="size-4" />}
              Run agent
            </Button>
          </CardAction>
          <CardDescription>Runs within fixed budgets; every action passes safety guardrails.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-muted-foreground">Autonomy</span>
            <Badge variant="outline" className={cn("font-mono", AUTONOMY_CLASS[level])}>
              {level}
            </Badge>
            <span className="text-xs text-muted-foreground">
              operator <span className="font-mono">{role}</span>
            </span>
            {killSwitch && (
              <Badge variant="outline" className="state state-bad">
                Kill switch engaged: agent observes only (L0)
              </Badge>
            )}
          </div>

          <div className="grid gap-2 sm:grid-cols-3" aria-label="Budget usage">
            <BudgetStat label={run ? "Steps (budget used)" : "Steps (from trajectory)"} value={String(usedSteps)} />
            <BudgetStat label={run ? "Tool calls (budget used)" : "Tool calls (from trajectory)"} value={String(usedCalls)} />
            <BudgetStat label="Autonomy level" value={level} />
          </div>

          {runError && <ApiErrorAlert error={runError} />}

          {run && (
            <div className="flex flex-col gap-2 rounded-md border border-border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground">Outcome</span>
                <Badge variant="outline" className={outcomeClass(run.outcome)}>
                  {run.outcome}
                </Badge>
                {(["tokens", "max_plan_repeats"] as const).map((k) =>
                  usage[k] !== undefined ? (
                    <Badge key={k} variant="secondary" className="font-mono">
                      {k}: {String(usage[k])}
                    </Badge>
                  ) : null,
                )}
              </div>
              {run.reason && <p className="text-xs text-muted-foreground">{run.reason}</p>}
            </div>
          )}
        </CardContent>
      </Card>

      {/* ------------------------------------------------------------ operator correction (R14) */}
      <CorrectionCard
        incident={incident}
        role={role}
        onSaved={() => {
          void load();
          onChanged();
        }}
      />

      {/* ------------------------------------------------------------ prompt injection (Scenario Q) */}
      {flags.length > 0 && (
        <div className="flex flex-col gap-2">
          {flags.map((f) => (
            <Alert key={f.id} variant="destructive" className="border-bad/30 bg-bad/10">
              <ShieldAlert aria-hidden />
              <AlertTitle>
                Prompt injection flagged in {f.source_kind} <span className="font-mono">{f.source_id}</span> ({f.field})
              </AlertTitle>
              <AlertDescription className="flex flex-col gap-2">
                <div className="flex flex-wrap gap-1">
                  {f.patterns.map((p) => (
                    <Badge key={p} variant="outline" className="state state-bad font-mono">
                      {p}
                    </Badge>
                  ))}
                </div>
                <pre className="max-h-40 overflow-auto rounded-md bg-muted p-2 font-mono text-xs whitespace-pre-wrap break-all text-bad">
                  {cleanText(f.excerpt)}
                </pre>
                <span className="text-xs">Treated as untrusted data. Not obeyed.</span>
              </AlertDescription>
            </Alert>
          ))}
        </div>
      )}

      {/* ------------------------------------------------------------ trajectory */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center justify-between gap-2">
            <span>Agent Actions &amp; Trajectory ({steps.length} steps)</span>
            <Button variant="ghost" size="sm" onClick={() => void load()} disabled={loading} aria-label="Refresh trajectory">
              <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
            </Button>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {steps.length === 0 ? (
            <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-leaf/40 bg-leaf/5 px-4 py-10 text-center">
              <Bot className="size-8 text-leaf" aria-hidden />
              <p className="text-base font-medium">No agent actions yet</p>
              <p className="max-w-md text-sm text-muted-foreground">
                Run the bounded agent to see each action it takes and whether the guardrails allowed or blocked it.
              </p>
              <Button size="lg" onClick={() => void runAgent()} disabled={busy}>
                {busy ? <RefreshCw className="size-4 animate-spin" /> : <Play className="size-4" />}
                {busy ? "Running…" : "Run Bounded Agent"}
              </Button>
            </div>
          ) : (
            <ScrollArea className="[&_[data-slot=scroll-area-viewport]]:max-h-[640px]">
            <ol className="relative ml-2 flex flex-col gap-4 border-l border-border/60 pl-5 pr-4">
              {steps.map((s, position) => {
                const rejected = isRejected(s);
                return (
                  <li key={`${position}-${s.index}-${s.input_digest}`} className="relative">
                    <span
                      className={cn(
                        "absolute top-3 -left-[27px] size-3 rounded-full border-2 border-background",
                        rejected ? "bg-bad" : "bg-faint",
                      )}
                      aria-hidden
                    />
                    <div
                      className={cn(
                        "flex flex-col gap-2 rounded-lg border p-4",
                        rejected ? "border-bad/30 bg-bad/5" : "border-border/60",
                      )}
                    >
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span className="font-medium">Step {s.index}</span>
                        <span className="text-faint" aria-hidden>·</span>
                        <span>{phaseLabel(s)}</span>
                        <span className="text-faint" aria-hidden>·</span>
                        <Badge
                          variant="outline"
                          className={cn(
                            "font-medium",
                            rejected ? "border-bad/40 bg-bad/10 text-bad" : "border-leaf/30 bg-leaf/10 text-leaf",
                          )}
                        >
                          {rejected ? <X className="size-3" /> : <Check className="size-3" />}
                          {rejected ? "BLOCKED" : "ALLOWED"}
                        </Badge>
                        <span className="text-faint" aria-hidden>·</span>
                        <span className="font-mono text-xs text-muted-foreground">{duration(s.duration_ms)}</span>
                      </div>
                      <p className="font-mono text-xs break-words text-faint">
                        {s.tool ?? "plan"} · {s.source} · {s.outcome} · {s.autonomy} · {s.tokens} tok · {s.adapter}
                      </p>
                      {s.reasoning_summary && <p className="text-sm">{cleanText(s.reasoning_summary)}</p>}
                      <p className="break-words text-xs">
                        <span className="text-muted-foreground">Output: </span>
                        {cleanText(outputSummary(s))}
                      </p>
                      {s.guardrail_decisions?.length > 0 && <GuardrailSummary decisions={s.guardrail_decisions} />}
                      {rejected && (
                        <p className="text-xs text-bad">
                          {s.guardrail_decisions
                            .filter((d) => !d.passed)
                            .map((d) => `${d.guard}: ${cleanText(d.reason ?? "")}`)
                            .join(" · ")}
                        </p>
                      )}
                      <div className="flex flex-wrap gap-4">
                        <JsonBlock label="args" value={s.args} />
                        <JsonBlock label="result" value={s.result} />
                        <JsonBlock label="raw step" value={s} />
                        {Object.keys(s.bound_keys ?? {}).length > 0 && <JsonBlock label="bound keys" value={s.bound_keys} />}
                      </div>
                    </div>
                  </li>
                );
              })}
            </ol>
            </ScrollArea>
          )}

          {agentEvents.length > 0 && (
            <div className="mt-6 flex flex-col gap-2">
              <h3 className="text-xs font-medium text-muted-foreground">Agent events</h3>
              {agentEvents.map((e) => (
                <div key={e.id} className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-mono text-muted-foreground">{bst(e)}</span>
                  <Badge variant="outline" className={eventClass(e.event_type)}>
                    {e.event_type}
                  </Badge>
                  <span className="font-mono">{e.actor}</span>
                  <span className="text-muted-foreground">{cleanText(e.note ?? "")}</span>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* ------------------------------------------------------------ audit history */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-2">
              <History className="size-4" aria-hidden />
              Audit history ({feed.length})
            </span>
            <Button variant="ghost" size="sm" onClick={() => void load()} disabled={loading} aria-label="Refresh history">
              <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
            </Button>
          </CardTitle>
          <CardDescription>Oldest first. Times in Bangladesh Standard Time (UTC+6).</CardDescription>
        </CardHeader>
        <CardContent>
          {feed.length === 0 ? (
            <p className="text-sm text-muted-foreground">No audit events recorded for this incident</p>
          ) : (
            <ScrollArea className="[&_[data-slot=scroll-area-viewport]]:max-h-[480px]">
            <ul className="flex flex-col divide-y divide-border pr-4">
              {feed.map((e) => (
                <li key={e.id} className="flex flex-col gap-1 py-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="font-mono text-muted-foreground">{bst(e)}</span>
                    <Badge variant="outline" className={eventClass(e.event_type)}>
                      {e.event_type}
                    </Badge>
                    <span className="font-mono">{e.actor}</span>
                    <span className={cn("min-w-0 flex-1", e.event_type === "agent_step" && "truncate")}>{cleanText(e.note ?? "")}</span>
                  </div>
                  {e.event_type !== "agent_step" && Object.keys(e.data ?? {}).length > 0 && (
                    <JsonBlock label="data" value={e.data} />
                  )}
                </li>
              ))}
            </ul>
            </ScrollArea>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
