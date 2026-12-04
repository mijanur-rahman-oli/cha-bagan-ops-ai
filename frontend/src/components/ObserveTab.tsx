"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, describeError } from "@/lib/api";
import { burn, num, pct, scenarioLetter } from "@/lib/format";
import { cn } from "@/lib/utils";
import type {
  HistoryAssumption,
  IncidentDetail,
  IncidentSummary,
  Indicator,
  PathResult,
  Role,
  SloPatch,
  SloView,
  TierResult,
} from "@/types/ops";

interface ObserveTabProps {
  incident: IncidentDetail | null;
  role: Role;
  onRecomputed: (summaries: IncidentSummary[]) => void;
  onError: (title: string, text: string) => void;
}

const OBJECTIVE_PRESETS = [0.999, 0.995, 0.99];

const SOURCE_LABEL: Record<string, string> = {
  request_observations: "request_observations",
  metric_series: "metric_series",
};

export default function ObserveTab({ incident, role, onRecomputed, onError }: ObserveTabProps) {
  if (!incident) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>No incident selected</CardTitle>
          <CardDescription>Replay a scenario (A–H) or pick an incident from the list to see its SLI at gateway-edge.</CardDescription>
        </CardHeader>
      </Card>
    );
  }
  const indicator = incident.indicator;
  return (
    <div className="flex flex-col gap-4">
      {indicator ? (
        <>
          <KpiRow incident={incident} indicator={indicator} />
          <div className="grid gap-4 xl:grid-cols-5">
            <ExclusionTable indicator={indicator} className="xl:col-span-3" />
            <ErrorRateChart indicator={indicator} className="xl:col-span-2" />
          </div>
          {indicator.notes.length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
              {indicator.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <Alert>
          <AlertTitle>No edge indicator</AlertTitle>
          <AlertDescription>
            {incident.service} has no user-visible SLI at gateway-edge (off-edge or no request series).
          </AlertDescription>
        </Alert>
      )}
      <SloEditor
        key={incident.id}
        incident={incident}
        role={role}
        onRecomputed={onRecomputed}
        onError={onError}
      />
    </div>
  );
}

// ------------------------------------------------------------------------------------------- KPI cards

function rawRatio(indicator: Indicator) {
  return (indicator.requests_path ?? indicator.metrics_path)?.raw ?? null;
}

function worstTier(indicator: Indicator): TierResult | null {
  const firing = indicator.tiers.filter((t) => t.firing).sort((a, b) => a.tier - b.tier);
  if (firing.length) return firing[0];
  return [...indicator.tiers].sort((a, b) => a.tier - b.tier)[0] ?? null;
}

function Kpi({ title, value, sub, tone, children }: {
  title: string;
  value: string;
  sub?: string;
  tone?: "bad" | "warn" | "good";
  children?: ReactNode;
}) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardDescription>{title}</CardDescription>
        <CardTitle
          className={cn(
            "font-mono text-2xl",
            tone === "bad" && "text-red-300",
            tone === "warn" && "text-amber-300",
            tone === "good" && "text-emerald-300",
          )}
        >
          {value}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-1 text-xs text-muted-foreground">
        {sub && <p>{sub}</p>}
        {children}
      </CardContent>
    </Card>
  );
}

function KpiRow({ incident, indicator }: { incident: IncidentDetail; indicator: Indicator }) {
  const raw = rawRatio(indicator);
  const tier = worstTier(indicator);
  const amp = incident.blast_radius?.amplification ?? null;
  const remaining = indicator.budget.remaining_fraction;
  const allowed = 1 - indicator.objective;

  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      <Kpi
        title="User-visible vs raw error rate"
        value={pct(indicator.primary.error_rate, 3)}
        tone={indicator.primary.error_rate > allowed ? "bad" : "good"}
        sub={`raw ${pct(raw?.error_rate, 3)} · SLI ${pct(indicator.primary.sli, 3)} vs objective ${pct(indicator.objective, 2)}`}
      >
        <p>
          {num(indicator.primary.errors)} / {num(indicator.primary.total)} eligible requests at {indicator.measured_at}
          {raw ? ` (raw ${num(raw.errors)} / ${num(raw.total)})` : ""}
        </p>
        {indicator.paths_agree === false && <p className="text-amber-300">request and metric paths disagree</p>}
      </Kpi>

      <Kpi
        title={`${indicator.budget.window_days}-day error budget remaining`}
        value={pct(remaining, 1)}
        tone={remaining < 0 ? "bad" : remaining < 0.5 ? "warn" : "good"}
        sub={`consumed ${pct(indicator.budget.consumed_fraction, 1)}`}
      >
        <p>
          {num(indicator.budget.consumed_requests)} of {num(indicator.budget.budget_requests)} budgeted errors at{" "}
          {num(indicator.budget.requests_per_second, 1)} req/s
        </p>
      </Kpi>

      <Kpi
        title="2-window vs single-window burn"
        value={tier ? `${burn(Math.min(tier.long.burn_rate, tier.short.burn_rate))}` : "—"}
        tone={indicator.firing_tiers.length ? "bad" : "good"}
        sub={`single window (${indicator.single_window.window}): ${burn(indicator.single_window.burn_rate)}`}
      >
        {tier && (
          <p>
            tier {tier.tier} {tier.firing ? "FIRING" : "not firing"} · long {tier.long.window} {burn(tier.long.burn_rate)} / short{" "}
            {tier.short.window} {burn(tier.short.burn_rate)} vs {burn(tier.factor)}
          </p>
        )}
        <p>
          firing tiers: {indicator.firing_tiers.length ? indicator.firing_tiers.join(", ") : "none"} · history{" "}
          <span className="font-mono">{indicator.history_assumption}</span>
        </p>
      </Kpi>

      <Kpi
        title="Retry amplification"
        value={amp ? `${amp.load_amplification.toFixed(2)}×` : "—"}
        tone={amp && amp.load_amplification > 1.5 ? "warn" : undefined}
        sub={amp ? `${amp.attempts_per_failed_request.toFixed(2)} attempts per failed request` : "no blast radius yet"}
      >
        {amp && (
          <p>
            {num(amp.total_attempts)} attempts · {num(amp.retried_attempts)} retried · {num(amp.failed_attempts)} failed (
            {pct(amp.failed_attempt_rate, 2)})
          </p>
        )}
      </Kpi>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- exclusion breakdown

function ExclusionTable({ indicator, className }: { indicator: Indicator; className?: string }) {
  const paths = [indicator.requests_path, indicator.metrics_path].filter((p): p is PathResult => p !== null);
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Exclusion breakdown</CardTitle>
        <CardDescription>What each rule removed, and the SLI if that one rule were dropped.</CardDescription>
      </CardHeader>
      <CardContent>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Source</TableHead>
              <TableHead>Exclusion</TableHead>
              <TableHead>State</TableHead>
              <TableHead className="text-right">Removed</TableHead>
              <TableHead className="text-right">Removed errors</TableHead>
              <TableHead className="text-right">SLI without this</TableHead>
              <TableHead className="text-right">Error rate without</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {paths.map((p) => (
              <PathRows key={p.source} path={p} />
            ))}
          </TableBody>
        </Table>
        {paths.flatMap((p) => p.notes).map((n) => (
          <p key={n} className="mt-2 text-xs text-muted-foreground">
            {n}
          </p>
        ))}
      </CardContent>
    </Card>
  );
}

function PathRows({ path }: { path: PathResult }) {
  return (
    <>
      {path.exclusions.map((e) => (
        <TableRow key={`${path.source}-${e.id}`}>
          <TableCell className="font-mono text-xs text-muted-foreground">{SOURCE_LABEL[path.source] ?? path.source}</TableCell>
          <TableCell title={e.explanation}>
            <div className="font-mono text-xs">{e.id}</div>
            <div className="text-xs text-muted-foreground">{e.rule}</div>
          </TableCell>
          <TableCell>
            <Badge variant={e.enabled ? "secondary" : "outline"}>{e.enabled ? "enabled" : "disabled"}</Badge>
          </TableCell>
          <TableCell className="text-right font-mono">{num(e.removed)}</TableCell>
          <TableCell className="text-right font-mono">{num(e.removed_errors)}</TableCell>
          <TableCell className="text-right font-mono">{pct(e.without.sli, 3)}</TableCell>
          <TableCell className="text-right font-mono">{pct(e.without.error_rate, 3)}</TableCell>
        </TableRow>
      ))}
      <TableRow className="bg-muted/30">
        <TableCell className="font-mono text-xs text-muted-foreground">{SOURCE_LABEL[path.source] ?? path.source}</TableCell>
        <TableCell colSpan={2} className="text-xs">
          all enabled exclusions
        </TableCell>
        <TableCell className="text-right font-mono">{num(path.removed_total)}</TableCell>
        <TableCell />
        <TableCell className="text-right font-mono">{pct(path.indicator.sli, 3)}</TableCell>
        <TableCell className="text-right font-mono">{pct(path.indicator.error_rate, 3)}</TableCell>
      </TableRow>
    </>
  );
}

// ------------------------------------------------------------------------------------------- chart

function ErrorRateChart({ indicator, className }: { indicator: Indicator; className?: string }) {
  const data = [indicator.requests_path, indicator.metrics_path]
    .filter((p): p is PathResult => p !== null)
    .map((p) => ({
      source: p.source === "request_observations" ? "requests" : p.source === "metric_series" ? "metrics" : p.source,
      raw: +(p.raw.error_rate * 100).toFixed(4),
      userVisible: +(p.indicator.error_rate * 100).toFixed(4),
    }));
  const budgetLine = +((1 - indicator.objective) * 100).toFixed(4);

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Raw vs user-visible error rate</CardTitle>
        <CardDescription>Per evidence path, % of requests. Allowed: {budgetLine}%.</CardDescription>
      </CardHeader>
      <CardContent className="h-72">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="rgba(148,163,184,0.15)" vertical={false} />
            <XAxis dataKey="source" stroke="#94a3b8" fontSize={12} tickLine={false} />
            <YAxis stroke="#94a3b8" fontSize={12} tickLine={false} unit="%" width={56} />
            <Tooltip
              cursor={{ fill: "rgba(148,163,184,0.08)" }}
              contentStyle={{ background: "#0f172a", border: "1px solid #334155", borderRadius: 6, fontSize: 12 }}
              formatter={(value) => `${Number(value).toFixed(3)}%`}
            />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            <Bar dataKey="raw" name="Raw" fill="#94a3b8" radius={[3, 3, 0, 0]} />
            <Bar dataKey="userVisible" name="User-visible" fill="#38bdf8" radius={[3, 3, 0, 0]} />
          </BarChart>
        </ResponsiveContainer>
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- live SLO editor

interface Draft {
  objective: number;
  exclusions: Record<string, boolean>;
  history: HistoryAssumption;
}

function draftFrom(view: SloView, service: string): Draft {
  return {
    objective: view.config.services[service]?.objective ?? 0.999,
    exclusions: Object.fromEntries(view.config.exclusions.map((e) => [e.id, e.enabled])),
    history: view.config.history_assumption,
  };
}

function SloEditor({ incident, role, onRecomputed, onError }: {
  incident: IncidentDetail;
  role: Role;
  onRecomputed: (summaries: IncidentSummary[]) => void;
  onError: (title: string, text: string) => void;
}) {
  const scenario = scenarioLetter(incident.scenario_ref);
  const [view, setView] = useState<SloView | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [lastApplied, setLastApplied] = useState<string | null>(null);

  const service = useMemo(() => {
    if (!view) return incident.service;
    if (view.config.services[incident.service]) return incident.service;
    return Object.keys(view.config.services)[0] ?? incident.service;
  }, [view, incident.service]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const res = await api.getSlo(scenario);
      if (cancelled) return;
      if (!res.ok) {
        setLoadError(describeError(res.error));
        return;
      }
      setLoadError(null);
      setView(res.data);
      const svc = res.data.config.services[incident.service] ? incident.service : Object.keys(res.data.config.services)[0];
      setDraft(draftFrom(res.data, svc ?? incident.service));
    })();
    return () => {
      cancelled = true;
    };
  }, [scenario, incident.service]);

  const baseline = useMemo(() => (view ? draftFrom(view, service) : null), [view, service]);

  const patch: SloPatch | null = useMemo(() => {
    if (!draft || !baseline) return null;
    const body: SloPatch = { actor: role };
    let changed = false;
    if (draft.objective !== baseline.objective) {
      body.service = service;
      body.objective = draft.objective;
      changed = true;
    }
    const toggled = Object.entries(draft.exclusions)
      .filter(([id, on]) => baseline.exclusions[id] !== on)
      .map(([id, enabled]) => ({ id, enabled }));
    if (toggled.length) {
      body.exclusions = toggled;
      changed = true;
    }
    if (draft.history !== baseline.history) {
      body.history_assumption = draft.history;
      changed = true;
    }
    return changed ? body : null;
  }, [draft, baseline, role, service]);

  async function apply() {
    if (!patch) return;
    setSaving(true);
    const res = await api.putSlo(patch, scenario);
    setSaving(false);
    if (!res.ok) {
      onError("SLO update rejected", describeError(res.error));
      return;
    }
    setView(res.data);
    setDraft(draftFrom(res.data, service));
    const n = res.data.recomputed_incidents.length;
    setLastApplied(`Applied by ${role}; recomputed ${n} incident${n === 1 ? "" : "s"} from stored data.`);
    onRecomputed(res.data.recomputed_incidents);
  }

  const objectiveOptions = Array.from(new Set([...OBJECTIVE_PRESETS, ...(draft ? [draft.objective] : [])])).sort(
    (a, b) => b - a,
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle>Live SLO config</CardTitle>
        <CardDescription>
          {view ? (
            <>
              Source <span className="font-mono">{view.source}</span> · service{" "}
              <span className="font-mono">{service}</span> · changes recompute every incident without re-ingest.
            </>
          ) : (
            "Loading config/slo.yaml…"
          )}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {loadError && (
          <Alert variant="destructive">
            <AlertTitle>Could not load SLO config</AlertTitle>
            <AlertDescription>{loadError}</AlertDescription>
          </Alert>
        )}

        {draft && view && (
          <>
            <div className="grid gap-4 md:grid-cols-3">
              <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
                Objective ({service})
                <Select
                  value={String(draft.objective)}
                  onValueChange={(v) => v && setDraft({ ...draft, objective: Number(v) })}
                >
                  <SelectTrigger className="w-full font-mono">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {objectiveOptions.map((o) => (
                      <SelectItem key={o} value={String(o)}>
                        {o} ({pct(o, 1)})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </label>

              <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
                History assumption
                <Select
                  value={draft.history}
                  onValueChange={(v) => v && setDraft({ ...draft, history: v as HistoryAssumption })}
                >
                  <SelectTrigger className="w-full font-mono">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="sustained">sustained</SelectItem>
                    <SelectItem value="clean">clean</SelectItem>
                  </SelectContent>
                </Select>
              </label>

              <div className="flex flex-col gap-1.5 text-xs text-muted-foreground">
                Exclusions
                <div className="flex flex-col gap-2">
                  {view.config.exclusions.map((e) => (
                    <label key={e.id} className="flex items-center justify-between gap-3 text-foreground">
                      <span className="font-mono text-xs">{e.id}</span>
                      <Switch
                        checked={draft.exclusions[e.id] ?? e.enabled}
                        onCheckedChange={(checked) =>
                          setDraft({ ...draft, exclusions: { ...draft.exclusions, [e.id]: checked } })
                        }
                        aria-label={`Exclusion ${e.id}`}
                      />
                    </label>
                  ))}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <Button onClick={() => void apply()} disabled={!patch || saving}>
                {saving ? "Recomputing…" : "Apply & recompute"}
              </Button>
              <Button
                variant="outline"
                onClick={() => setDraft(draftFrom(view, service))}
                disabled={!patch || saving}
              >
                Reset
              </Button>
              {patch && (
                <code className="truncate text-xs text-muted-foreground">PUT /slo {JSON.stringify(patch)}</code>
              )}
              {!patch && lastApplied && <span className="text-xs text-emerald-300">{lastApplied}</span>}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
