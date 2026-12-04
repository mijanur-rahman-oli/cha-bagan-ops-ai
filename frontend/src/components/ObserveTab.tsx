"use client";

import { useEffect, useMemo, useState } from "react";
import { FileDown } from "lucide-react";
import { Bar, BarChart, CartesianGrid, ReferenceLine, XAxis, YAxis } from "recharts";

import AdvancedSliPanel from "@/components/AdvancedSliPanel";
import CopyTextSheet from "@/components/CopyTextSheet";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Separator } from "@/components/ui/separator";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, describeError } from "@/lib/api";
import { TONE, burn, num, pct, scenarioLetter, scenarioReading } from "@/lib/format";
import { cn } from "@/lib/utils";
import type {
  HistoryAssumption,
  IncidentDetail,
  IncidentSummary,
  Indicator,
  PathResult,
  Role,
  SloExportFormat,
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
  if (!incident) return null;
  const indicator = incident.indicator;
  return (
    <div className="flex flex-col gap-6">
      {indicator ? (
        <>
          <StatStrip incident={incident} indicator={indicator} />
          <div className="grid gap-6 xl:grid-cols-3">
            <BurnLadder indicator={indicator} className="xl:col-span-2" />
            <ErrorRateChart indicator={indicator} />
          </div>
          <ExclusionTable indicator={indicator} />
          {indicator.advanced && <AdvancedSliPanel advanced={indicator.advanced} />}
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

// ------------------------------------------------------------------------------------------- stat strip

function rawRatio(indicator: Indicator) {
  return (indicator.requests_path ?? indicator.metrics_path)?.raw ?? null;
}

function worstTier(indicator: Indicator): TierResult | null {
  const firing = indicator.tiers.filter((t) => t.firing).sort((a, b) => a.tier - b.tier);
  if (firing.length) return firing[0];
  return [...indicator.tiers].sort((a, b) => a.tier - b.tier)[0] ?? null;
}

type Tone = "bad" | "warn" | "good" | undefined;

function Stat({ label, value, compare, tone, detail }: {
  label: string;
  value: string;
  compare: string;
  tone?: Tone;
  detail: string[];
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={<div className="flex min-w-0 flex-1 cursor-default flex-col gap-2 px-6 py-4 first:pl-0 last:pr-0" />}
      >
        <span className="text-xs text-faint">{label}</span>
        <span
          className={cn(
            "font-display text-3xl leading-none font-medium",
            tone === "bad" && "text-bad",
            tone === "warn" && "text-warn",
            tone === "good" && "text-leaf",
          )}
        >
          {value}
        </span>
        <span className="truncate text-xs text-muted-foreground">{compare}</span>
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">
        {detail.map((d) => (
          <p key={d}>{d}</p>
        ))}
      </TooltipContent>
    </Tooltip>
  );
}

function StatStrip({ incident, indicator }: { incident: IncidentDetail; indicator: Indicator }) {
  const raw = rawRatio(indicator);
  const tier = worstTier(indicator);
  const amp = incident.blast_radius?.amplification ?? null;
  const remaining = indicator.budget.remaining_fraction;
  const allowed = 1 - indicator.objective;
  const tierBurn = tier ? Math.min(tier.long.burn_rate, tier.short.burn_rate) : null;

  return (
    <Card>
      <CardContent className="flex flex-col gap-0 sm:flex-row">
        <Stat
          label="User-visible error rate"
          value={pct(indicator.primary.error_rate, 3)}
          tone={indicator.primary.error_rate > allowed ? "bad" : "good"}
          compare={`vs ${pct(allowed, 2)} allowed · raw ${pct(raw?.error_rate, 3)}`}
          detail={[
            `SLI ${pct(indicator.primary.sli, 3)} vs objective ${pct(indicator.objective, 2)}`,
            `${num(indicator.primary.errors)} / ${num(indicator.primary.total)} eligible requests at ${indicator.measured_at}`,
            ...(raw ? [`raw ${num(raw.errors)} / ${num(raw.total)}`] : []),
            ...(indicator.paths_agree === false ? ["request and metric paths disagree"] : []),
          ]}
        />
        <Separator orientation="vertical" className="hidden sm:block" />
        <Stat
          label="Error budget left"
          value={pct(remaining, 1)}
          tone={remaining < 0 ? "bad" : remaining < 0.5 ? "warn" : "good"}
          compare={`${indicator.budget.window_days}-day window · ${pct(indicator.budget.consumed_fraction, 1)} used`}
          detail={[
            `${num(indicator.budget.consumed_requests)} of ${num(indicator.budget.budget_requests)} budgeted errors`,
            `${num(indicator.budget.requests_per_second, 1)} req/s`,
          ]}
        />
        <Separator orientation="vertical" className="hidden sm:block" />
        <Stat
          label="Burn rate"
          value={tierBurn !== null ? burn(tierBurn) : "—"}
          tone={indicator.firing_tiers.length ? "bad" : "good"}
          compare={tier ? `tier ${tier.tier} · ${burn(tier.factor)} threshold` : "no tiers"}
          detail={[
            `single window ${indicator.single_window.window}: ${burn(indicator.single_window.burn_rate)}`,
            `firing tiers: ${indicator.firing_tiers.length ? indicator.firing_tiers.join(", ") : "none"}`,
          ]}
        />
        <Separator orientation="vertical" className="hidden sm:block" />
        <Stat
          label="Retry amplification"
          value={amp ? `${amp.load_amplification.toFixed(2)}×` : "—"}
          tone={amp && amp.load_amplification > 1.5 ? "warn" : undefined}
          compare={amp ? `${amp.attempts_per_failed_request.toFixed(2)} attempts per failure` : "no blast radius yet"}
          detail={
            amp
              ? [
                  `${num(amp.total_attempts)} attempts · ${num(amp.retried_attempts)} retried`,
                  `${num(amp.failed_attempts)} failed (${pct(amp.failed_attempt_rate, 2)})`,
                ]
              : ["blast radius not measured yet"]
          }
        />
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- burn-rate ladder

/** Meter scale: the threshold sits at 2/3 of the track, so "over" is visible without one tier dwarfing the rest. */
function meter(burnRate: number, factor: number): number {
  return Math.min(100, (burnRate / (factor * 1.5)) * 100);
}

function WindowMeter({ label, burnRate, factor, firing }: { label: string; burnRate: number; factor: number; firing: boolean }) {
  return (
    <div className="flex min-w-36 flex-col gap-1">
      <div className="flex items-baseline justify-between gap-2 font-mono text-xs">
        <span className="text-faint">{label}</span>
        <span className={cn(burnRate >= factor ? "text-foreground" : "text-muted-foreground")}>{burn(burnRate)}</span>
      </div>
      <div className="relative">
        <Progress
          value={meter(burnRate, factor)}
          aria-label={`${label} burn ${burn(burnRate)} of ${burn(factor)} threshold`}
          className={cn(
            "[&_[data-slot=progress-track]]:h-1.5",
            firing ? "[&_[data-slot=progress-indicator]]:bg-bad" : "[&_[data-slot=progress-indicator]]:bg-faint",
          )}
        />
        {/* threshold tick */}
        <span className="absolute top-[-2px] left-2/3 h-2.5 w-px bg-foreground/60" aria-hidden />
      </div>
    </div>
  );
}

function BurnLadder({ indicator, className }: { indicator: Indicator; className?: string }) {
  const tiers = [...indicator.tiers].sort((a, b) => a.tier - b.tier);
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Burn rate by window</CardTitle>
        <CardAction className="font-mono text-xs text-faint">
          history {indicator.history_assumption} · single {indicator.single_window.window}{" "}
          {burn(indicator.single_window.burn_rate)}
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Tier</TableHead>
              <TableHead className="text-right">Threshold</TableHead>
              <TableHead>Long window</TableHead>
              <TableHead>Short window</TableHead>
              <TableHead className="text-right">State</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {tiers.map((t) => (
              <TableRow key={t.tier}>
                <TableCell className="font-mono">tier {t.tier}</TableCell>
                <TableCell className="text-right font-mono">{burn(t.factor)}</TableCell>
                <TableCell>
                  <WindowMeter label={t.long.window} burnRate={t.long.burn_rate} factor={t.factor} firing={t.firing} />
                </TableCell>
                <TableCell>
                  <WindowMeter label={t.short.window} burnRate={t.short.burn_rate} factor={t.factor} firing={t.firing} />
                </TableCell>
                <TableCell className="text-right">
                  <Badge variant="outline" className={t.firing ? TONE.bad : TONE.neutral}>
                    {t.firing ? `firing · ${t.action}` : "quiet"}
                  </Badge>
                  {t.firing_under_other_assumption && (
                    <p className="mt-1 text-xs text-faint">flips under the other history assumption</p>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <p className="text-xs text-faint">Both windows must exceed the threshold for a tier to fire. The tick marks the threshold.</p>
        {indicator.notes.length > 0 && (
          <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
            {indicator.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- exclusion breakdown

function ExclusionTable({ indicator, className }: { indicator: Indicator; className?: string }) {
  const paths = [indicator.requests_path, indicator.metrics_path].filter((p): p is PathResult => p !== null);
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Exclusion breakdown</CardTitle>
        <CardDescription>What each rule removed, and the SLI if that one rule were dropped</CardDescription>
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
            <Badge variant="outline" className={e.enabled ? TONE.neutral : "state opacity-60"}>{e.enabled ? "enabled" : "disabled"}</Badge>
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


const ERROR_CHART_CONFIG = {
  raw: { label: "Raw", color: "var(--chart-2)" },
  userVisible: { label: "User-visible", color: "var(--leaf)" },
} satisfies ChartConfig;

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
        <CardTitle>Raw vs user-visible</CardTitle>
        <CardAction className="font-mono text-xs text-faint">% of requests</CardAction>
      </CardHeader>
      <CardContent>
        <ChartContainer config={ERROR_CHART_CONFIG} className="aspect-auto h-64 w-full">
          <BarChart data={data} layout="vertical" margin={{ top: 16, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid horizontal={false} />
            <XAxis type="number" tickLine={false} axisLine={false} unit="%" />
            <YAxis type="category" dataKey="source" tickLine={false} axisLine={false} width={64} />
            <ChartTooltip cursor={false} content={<ChartTooltipContent indicator="dot" />} />
            <ChartLegend content={<ChartLegendContent />} />
            <ReferenceLine
              x={budgetLine}
              stroke="var(--bad)"
              strokeDasharray="4 4"
              label={{ value: `budget ${budgetLine}%`, position: "top", fill: "var(--bad)", fontSize: 11 }}
            />
            <Bar dataKey="raw" fill="var(--color-raw)" radius={4} barSize={12} />
            <Bar dataKey="userVisible" fill="var(--color-userVisible)" radius={4} barSize={12} />
          </BarChart>
        </ChartContainer>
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

/** Service whose SLO the editor shows: the incident's own, else the first configured one (the gateway-edge SLI). */
function editorService(view: SloView, incidentService: string): string | null {
  if (view.config.services[incidentService]) return incidentService;
  return Object.keys(view.config.services)[0] ?? null;
}

/** null when config/slo.yaml has no SLO for the service: no objective is invented. */
function draftFrom(view: SloView, service: string | null): Draft | null {
  const slo = service ? view.config.services[service] : undefined;
  if (!slo) return null;
  return {
    objective: slo.objective,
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
  // Part II incidents carry "advanced/I": the reading must travel with the letter or /slo resolves Part I data.
  const reading = scenarioReading(incident.scenario_ref);
  const [exportFormat, setExportFormat] = useState<SloExportFormat | null>(null);
  const [exportText, setExportText] = useState<string | null>(null);
  const [view, setView] = useState<SloView | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [lastApplied, setLastApplied] = useState<string | null>(null);

  const service = useMemo(() => (view ? editorService(view, incident.service) : null), [view, incident.service]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const res = await api.getSlo(scenario, reading);
      if (cancelled) return;
      if (!res.ok) {
        setLoadError(describeError(res.error));
        return;
      }
      setLoadError(null);
      setView(res.data);
      setDraft(draftFrom(res.data, editorService(res.data, incident.service)));
    })();
    return () => {
      cancelled = true;
    };
  }, [scenario, reading, incident.service]);

  const baseline = useMemo(() => (view ? draftFrom(view, service) : null), [view, service]);

  const patch: SloPatch | null = useMemo(() => {
    if (!draft || !baseline || !service) return null;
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
    const res = await api.putSlo(patch, scenario, reading);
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

  async function openExport(format: SloExportFormat) {
    setExportFormat(format);
    setExportText(null);
    const res = await api.sloExport(format);
    if (!res.ok) {
      setExportFormat(null);
      onError(`SLO export (${format}) failed`, describeError(res.error));
      return;
    }
    setExportText(res.data);
  }

  const objectiveOptions = Array.from(new Set([...OBJECTIVE_PRESETS, ...(draft ? [draft.objective] : [])])).sort(
    (a, b) => b - a,
  );

  return (
    <Card>
      <CopyTextSheet
        open={exportFormat !== null}
        onOpenChange={(open) => {
          if (!open) setExportFormat(null);
        }}
        title={exportFormat === "prometheus" ? "Prometheus rules" : "OpenSLO"}
        description={`GET /slo/export?format=${exportFormat ?? "openslo"} · generated from the live config/slo.yaml`}
        text={exportText}
        copyLabel="Copy YAML"
      />
      <CardHeader>
        <CardTitle>Live SLO config</CardTitle>
        <CardAction className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => void openExport("openslo")}>
            <FileDown className="size-4" aria-hidden />
            Export OpenSLO
          </Button>
          <Button size="sm" variant="outline" onClick={() => void openExport("prometheus")}>
            <FileDown className="size-4" aria-hidden />
            Export Prometheus
          </Button>
        </CardAction>
        <CardDescription>
          {view ? (
            <>
              Source <span className="font-mono">{view.source}</span> · service{" "}
              <span className="font-mono">{service ?? "none configured"}</span> · changes recompute every incident without re-ingest.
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

        {view && !draft && (
          <Alert>
            <AlertTitle>No SLO configured</AlertTitle>
            <AlertDescription>
              config/slo.yaml has no SLO for <span className="font-mono">{incident.service}</span> or any other
              service. Add one there; the editor shows no default objective.
            </AlertDescription>
          </Alert>
        )}

        {draft && view && (
          <>
            <div className="grid gap-4 md:grid-cols-3">
              <label className="flex flex-col gap-2 text-xs text-muted-foreground">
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

              <label className="flex flex-col gap-2 text-xs text-muted-foreground">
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

              <div className="flex flex-col gap-2 text-xs text-muted-foreground">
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
              {!patch && lastApplied && <span className="text-xs text-leaf">{lastApplied}</span>}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
