"use client";

// R14 learning + R7 telemetry quality:
//  (a) GET /calibration                                  attribution precision, correct abstention, evidence validity
//  (b) GET /incidents/{id}/pir?format=json|markdown       Post-Incident Review, 1-click Copy Markdown
//  (c) GET /platform/telemetry/quality?scenario_id=...    pipeline faults reported as explicit gaps
//  (d) POST /incidents/{id}/corrections kind=verdict       1-click operator verdict, then GET /calibration again
import { useCallback, useEffect, useState } from "react";
import { Check, ClipboardCopy, FileText, PencilLine, RefreshCw, ThumbsDown, ThumbsUp, X } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import CopyTextSheet, { copyText } from "@/components/CopyTextSheet";
import { GapRows } from "@/components/PlatformHealthSheet";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, describeError } from "@/lib/api";
import { TONE, burn, isAdvancedRef, pct, scenarioLetter } from "@/lib/format";
import { PART2_SCENARIOS } from "@/types/ops";
import type {
  ApiError,
  Calibration,
  CalibrationMetric,
  IncidentDetail,
  Part2ScenarioId,
  Pir,
  Role,
  TelemetryQuality,
  Verdict,
} from "@/types/ops";

interface LearnTabProps {
  incident: IncidentDetail;
  role: Role;
  onError: (title: string, text: string) => void;
}

export default function LearnTab({ incident, role, onError }: LearnTabProps) {
  // Bumped after each recorded verdict so the calibration card refetches immediately.
  const [calibrationKey, setCalibrationKey] = useState(0);
  const reloadCalibration = useCallback(() => setCalibrationKey((k) => k + 1), []);
  return (
    <div className="flex flex-col gap-6">
      <VerdictCard incident={incident} role={role} onRecorded={reloadCalibration} />
      <CalibrationCard reloadKey={calibrationKey} />
      <PirCard incident={incident} onError={onError} />
      <TelemetryQualityCard incident={incident} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------- (d) verdict

type VerdictButton = "confirm" | "correct" | "reject";

const VERDICT_BUSY_LABEL = "Recording…";

/** Map an operator button to the backend's R14 label, given whether the engine named a cause or abstained. */
function verdictFor(button: VerdictButton, attributed: boolean): Verdict {
  if (button === "confirm") return attributed ? "correct" : "abstain_correct";
  return attributed ? "incorrect" : "abstain_wrong";
}

function VerdictCard({ incident, role, onRecorded }: { incident: IncidentDetail; role: Role; onRecorded: () => void }) {
  const decision = incident.attribution?.decision ?? null;
  const attributed = decision === "ATTRIBUTED";
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<VerdictButton | null>(null);
  const [recorded, setRecorded] = useState<Verdict | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  async function record(button: VerdictButton) {
    const verdict = verdictFor(button, attributed);
    const prefix = button === "correct" ? "operator corrected the attribution" : "";
    const text = [prefix, note.trim()].filter(Boolean).join(": ");
    setBusy(button);
    setError(null);
    const res = await api.corrections(incident.id, {
      operator: role,
      kind: "verdict",
      after: { verdict },
      ...(text ? { note: text } : {}),
    });
    setBusy(null);
    if (!res.ok) {
      setError(res.error);
      return;
    }
    setRecorded(verdict);
    setNote("");
    onRecorded();
  }

  const buttons: { id: VerdictButton; label: string; icon: typeof ThumbsUp; variant: "default" | "outline" | "destructive"; title: string }[] = [
    {
      id: "confirm",
      label: "Confirm AI",
      icon: ThumbsUp,
      variant: "default",
      title: attributed ? "verdict=correct: the named cause is right" : "verdict=abstain_correct: declining was right",
    },
    {
      id: "correct",
      label: "Correct",
      icon: PencilLine,
      variant: "outline",
      title: attributed
        ? "verdict=incorrect: the cause was wrong; put the right one in the note"
        : "only for a named cause (the engine abstained)",
    },
    {
      id: "reject",
      label: "Reject",
      icon: ThumbsDown,
      variant: "destructive",
      title: attributed ? "verdict=incorrect: the named cause is wrong" : "verdict=abstain_wrong: it should have named a cause",
    },
  ];

  return (
    <Card>
      <CardHeader>
        <CardTitle>Record verdict</CardTitle>
        <CardDescription>
          POST /incidents/{incident.id}/corrections kind=verdict · engine decision{" "}
          <span className="font-mono">{decision ?? "none"}</span> · feeds calibration below
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {buttons.map((b) => {
            const Icon = b.icon;
            const isBusy = busy === b.id;
            return (
              <Button
                key={b.id}
                size="sm"
                variant={b.variant}
                title={b.title}
                disabled={busy !== null || !decision || (b.id === "correct" && !attributed)}
                onClick={() => void record(b.id)}
              >
                {isBusy ? <RefreshCw className="size-4 animate-spin" aria-hidden /> : <Icon className="size-4" aria-hidden />}
                {isBusy ? VERDICT_BUSY_LABEL : b.label}
              </Button>
            );
          })}
          <Input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={attributed ? "optional note (e.g. the right cause)" : "optional note"}
            aria-label="Verdict note"
            maxLength={200}
            className="h-8 min-w-48 flex-1"
          />
        </div>
        {recorded && !error && (
          <p className="flex items-center gap-1.5 text-xs text-leaf">
            <Check className="size-3.5" aria-hidden />
            Recorded <span className="font-mono">{recorded}</span> as {role}; calibration refreshed.
          </p>
        )}
        {error && (
          <div className="flex items-start gap-2">
            <div className="min-w-0 flex-1">
              <ApiErrorAlert error={error} />
            </div>
            <Button variant="ghost" size="icon-sm" onClick={() => setError(null)} aria-label="Dismiss error">
              <X />
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- (a) calibration

const METRICS: { key: keyof Pick<Calibration, "attribution_precision" | "correct_abstention_rate" | "evidence_path_validity">; label: string }[] = [
  { key: "attribution_precision", label: "Attribution precision" },
  { key: "correct_abstention_rate", label: "Correct abstention rate" },
  { key: "evidence_path_validity", label: "Evidence path validity" },
];

function MetricTile({ label, metric }: { label: string; metric: CalibrationMetric }) {
  return (
    <div className="flex flex-col gap-1 rounded-md border border-border p-3" title={metric.definition}>
      <span className="text-xs text-faint">{label}</span>
      <span className="font-mono text-2xl leading-8">{metric.value === null ? "—" : pct(metric.value, 1)}</span>
      <span className="font-mono text-xs text-faint">
        {metric.numerator} / {metric.denominator}
        {metric.value === null ? " · no verdicts yet" : ""}
      </span>
      <span className="text-[11px] text-muted-foreground">{metric.definition}</span>
    </div>
  );
}

function CalibrationCard({ reloadKey }: { reloadKey: number }) {
  const [data, setData] = useState<Calibration | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    const res = await api.calibration();
    setLoading(false);
    if (res.ok) {
      setData(res.data);
      setError(null);
    } else {
      setError(res.error);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>Calibration</CardTitle>
        <CardDescription>GET /calibration · computed only from operator verdicts; never a guessed number</CardDescription>
        <CardAction>
          <Button size="sm" variant="ghost" disabled={loading} onClick={() => void load()}>
            <RefreshCw className={loading ? "size-4 animate-spin" : "size-4"} aria-hidden />
            Refresh
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {error && <ApiErrorAlert error={error} />}
        {!data && !error && <Skeleton className="h-24 w-full" />}
        {data && (
          <>
            <div className="grid gap-3 md:grid-cols-3">
              {METRICS.map((m) => (
                <MetricTile key={m.key} label={m.label} metric={data[m.key]} />
              ))}
            </div>
            {data.incidents.length > 0 && (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Incident</TableHead>
                    <TableHead>Scenario</TableHead>
                    <TableHead>Decision</TableHead>
                    <TableHead>Confidence</TableHead>
                    <TableHead>Verdict</TableHead>
                    <TableHead className="text-right">Evidence cited</TableHead>
                    <TableHead>Unresolved</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.incidents.map((r) => (
                    <TableRow key={r.incident_id}>
                      <TableCell className="font-mono text-xs">{r.incident_id}</TableCell>
                      <TableCell className="font-mono text-xs">{r.scenario}</TableCell>
                      <TableCell className="font-mono text-xs">{r.decision}</TableCell>
                      <TableCell className="font-mono text-xs">{r.confidence}</TableCell>
                      <TableCell>
                        {r.verdict ? (
                          <Badge
                            variant="outline"
                            className={r.verdict === "correct" || r.verdict === "abstain_correct" ? TONE.leaf : TONE.bad}
                          >
                            {r.verdict}
                          </Badge>
                        ) : (
                          <span className="text-xs text-faint">none</span>
                        )}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">{r.evidence_cited}</TableCell>
                      <TableCell className="font-mono text-xs whitespace-normal">
                        {r.evidence_unresolved.length ? (
                          <span className="text-bad">{r.evidence_unresolved.join(", ")}</span>
                        ) : (
                          <span className="text-faint">none</span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
            <p className="text-xs text-muted-foreground">{data.note}</p>
          </>
        )}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- (b) PIR

function Bullets({ title, items, empty = "none" }: { title: string; items: string[]; empty?: string }) {
  return (
    <div className="flex flex-col gap-1">
      <h4 className="text-xs text-faint">{title}</h4>
      {items.length === 0 ? (
        <p className="text-xs text-muted-foreground">{empty}</p>
      ) : (
        <ul className="list-disc pl-4 text-xs">
          {items.map((x) => (
            <li key={x}>{x}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function PirCard({ incident, onError }: { incident: IncidentDetail; onError: LearnTabProps["onError"] }) {
  const [pir, setPir] = useState<Pir | null>(null);
  const [loading, setLoading] = useState(false);
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  async function generate() {
    setLoading(true);
    setMarkdown(null); // the PIR changes as the incident moves on: never copy a stale one
    const res = await api.pir(incident.id);
    setLoading(false);
    if (!res.ok) {
      onError(`PIR for ${incident.id} failed`, describeError(res.error));
      return;
    }
    setPir(res.data);
  }

  async function fetchMarkdown(): Promise<string | null> {
    const res = await api.pirMarkdown(incident.id);
    if (!res.ok) {
      onError(`PIR markdown for ${incident.id} failed`, describeError(res.error));
      return null;
    }
    setMarkdown(res.data);
    return res.data;
  }

  async function copyMarkdown() {
    const text = markdown ?? (await fetchMarkdown());
    if (text === null) return;
    if (await copyText(text)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } else {
      setPreviewOpen(true); // clipboard blocked: show the text so it can be copied by hand
    }
  }

  async function preview() {
    setPreviewOpen(true);
    if (markdown === null) await fetchMarkdown();
  }

  const root = pir?.root_cause;
  return (
    <Card>
      <CopyTextSheet
        open={previewOpen}
        onOpenChange={setPreviewOpen}
        title={`Post-Incident Review · ${incident.id}`}
        description={`GET /incidents/${incident.id}/pir?format=markdown · times in BST (UTC+6)`}
        text={markdown}
        copyLabel="Copy Markdown"
      />
      <CardHeader>
        <CardTitle>Post-Incident Review</CardTitle>
        <CardDescription>Structured PIR for {incident.id}: impact, root cause, evidence gaps, timeline, action items</CardDescription>
        <CardAction className="flex flex-wrap gap-2">
          <Button size="sm" disabled={loading} onClick={() => void generate()}>
            <FileText className="size-4" aria-hidden />
            {pir ? "Regenerate PIR" : "Generate PIR"}
          </Button>
          <Button size="sm" variant="outline" onClick={() => void copyMarkdown()}>
            {copied ? <Check className="size-4" aria-hidden /> : <ClipboardCopy className="size-4" aria-hidden />}
            {copied ? "Copied" : "Copy Markdown"}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => void preview()}>
            Preview
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {loading && <Skeleton className="h-32 w-full" />}
        {!pir && !loading && <p className="text-xs text-muted-foreground">Generate the PIR to see it here.</p>}
        {pir && root && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge variant="outline">{pir.impact.severity}</Badge>
              <Badge variant="outline">{pir.status}</Badge>
              <span className="font-mono text-faint">
                {pir.scenario} · opened {pir.created_at_display} · SLI {pct(pir.impact.sli_1h, 3)} · burn{" "}
                {burn(pir.impact.burn_rate_1h)} · budget {pct(pir.impact.error_budget_consumed, 1)}
              </span>
            </div>
            <div className="flex flex-col gap-1">
              <h4 className="text-xs text-faint">
                Root cause · {root.decision ?? "—"} ({root.confidence ?? "—"})
              </h4>
              <p className="text-sm">{root.narrative ?? "not determined"}</p>
              {root.object && (
                <p className="font-mono text-xs text-muted-foreground">
                  {root.object} {root.field}: {root.previous_value} → {root.current_value} ({root.change_event})
                </p>
              )}
            </div>
            {pir.verification && (
              <p className="font-mono text-xs text-muted-foreground">
                verified by {pir.verification.by} at {pir.verification.at_display}: cause_removed=
                {String(pir.verification.cause_removed)} symptom_resolved={String(pir.verification.symptom_resolved)}
              </p>
            )}
            <div className="grid gap-4 md:grid-cols-2">
              <Bullets title="Evidence gaps" items={pir.evidence_gaps} />
              <Bullets title="Action items" items={pir.action_items} />
              <Bullets title="What went well" items={pir.what_went_well} empty="—" />
              <Bullets title="What went poorly" items={pir.what_went_poorly} empty="—" />
            </div>
            <p className="font-mono text-xs text-faint">
              timeline {pir.timeline.length} event(s) · {pir.corrections.length} correction(s) ·{" "}
              {pir.injection_flags.length} injection flag(s) · {pir.note}
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- (c) telemetry quality

const STATUS_TONE: Record<string, string> = { ok: TONE.leaf, warning: TONE.warn, critical: TONE.bad };

function TelemetryQualityCard({ incident }: { incident: IncidentDetail }) {
  const own = isAdvancedRef(incident.scenario_ref) ? scenarioLetter(incident.scenario_ref) : undefined;
  const [scenario, setScenario] = useState<Part2ScenarioId>(
    own && (PART2_SCENARIOS as string[]).includes(own) ? (own as Part2ScenarioId) : "I",
  );
  const [data, setData] = useState<TelemetryQuality | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async (id: Part2ScenarioId) => {
    setLoading(true);
    const res = await api.telemetryQuality(id);
    setLoading(false);
    if (res.ok) {
      setData(res.data);
      setError(null);
    } else {
      setData(null);
      setError(res.error);
    }
  }, []);

  useEffect(() => {
    void load(scenario);
  }, [load, scenario]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>Telemetry quality gaps</CardTitle>
        <CardDescription>
          GET /platform/telemetry/quality · broken traceparent, split tail sampler, dropped exemplars, backend outages
        </CardDescription>
        <CardAction className="flex items-center gap-2">
          <Select value={scenario} onValueChange={(v) => v && setScenario(v as Part2ScenarioId)}>
            <SelectTrigger size="sm" className="w-36" aria-label="Part II scenario">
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
          <Button size="sm" variant="ghost" disabled={loading} onClick={() => void load(scenario)} aria-label="Refresh telemetry quality">
            <RefreshCw className={loading ? "size-4 animate-spin" : "size-4"} aria-hidden />
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {error && <ApiErrorAlert error={error} />}
        {loading && !data && <Skeleton className="h-20 w-full" />}
        {data && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge variant="outline" className={STATUS_TONE[data.status] ?? TONE.neutral}>
                {data.status}
              </Badge>
              <span className="font-mono text-faint">
                {data.scenario} · {data.gap_count} gap(s) · adapter {data.telemetry_adapter}
              </span>
              {data.telemetry.degraded_mode && (
                <Badge variant="outline" className={TONE.warn}>
                  degraded
                </Badge>
              )}
            </div>
            <GapRows gaps={data.gaps} />
            <p className="text-xs text-muted-foreground">{data.telemetry.label}</p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
