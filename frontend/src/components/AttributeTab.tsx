"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, GitCommitHorizontal, Pencil, XCircle } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { STATUS_CLASS, cleanText } from "@/lib/format";
import type {
  ApiError,
  Attribution,
  EvidenceItem,
  IncidentDetail,
  JsonObject,
  ObservationsResponse,
  RevisionRow,
  Role,
  Status,
} from "@/types/ops";

interface AttributeTabProps {
  incident: IncidentDetail | null;
  role: Role;
  onChanged: () => void;
  onGoRemediate: () => void;
}

type Decision = "confirm" | "decline" | "override";

const EVIDENCE_KINDS = ["metric", "log", "trace"] as const;

const OVERRIDE_FIELDS = ["object_kind", "object_name", "field", "previous_value", "current_value", "change_event"] as const;
type OverrideField = (typeof OVERRIDE_FIELDS)[number];

const TEXTAREA =
  "min-h-20 w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 font-mono text-xs outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30";

const RECORD_KEYS = ["service", "name", "metric", "level", "message", "status_code", "route", "pod", "operation", "value"];

function lines(text: string): string[] {
  return text.split("\n").map((l) => l.trim()).filter(Boolean);
}

function ids(text: string): string[] {
  return text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
}

export default function AttributeTab({ incident, role, onChanged, onGoRemediate }: AttributeTabProps) {
  if (!incident) return null;
  const a = incident.attribution;
  if (!a) {
    return (
      <Alert>
        <AlertTitle>No analysis yet</AlertTitle>
        <AlertDescription>{incident.id} has no attribution. Re-run its scenario.</AlertDescription>
      </Alert>
    );
  }
  const declined = a.decision !== "ATTRIBUTED" || incident.status === "NEEDS_REVIEW";

  return (
    <div className="flex flex-col gap-4">
      {declined && <NeedsReview attribution={a} status={incident.status} />}
      {!declined && a.object_kind && a.object_name && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-leaf/40 bg-leaf/10 px-3 py-2">
          <span className="min-w-0 flex-1 truncate text-sm">
            <span className="font-medium">Agent solution:</span>{" "}
            {a.previous_value === null ? "recover " : "revert "}
            <span className="font-mono">
              {a.object_kind}/{a.object_name} {a.field}
              {a.previous_value !== null && ` → ${a.previous_value}`}
            </span>
          </span>
          <Button size="sm" onClick={onGoRemediate}>
            Go to Remediate
            <ArrowRight />
          </Button>
        </div>
      )}
      <BlastRadiusMap incident={incident} attribution={a} />
      <div className="grid gap-4 xl:grid-cols-5">
        <CauseCard attribution={a} className="xl:col-span-3" />
        <RuledOutCard attribution={a} className="xl:col-span-2" />
      </div>
      <EvidenceGrid evidence={a.evidence} records={incident.evidence_records} />
      <DecisionCard incident={incident} attribution={a} role={role} onChanged={onChanged} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------- NEEDS_REVIEW

function NeedsReview({ attribution: a, status }: { attribution: Attribution; status: Status }) {
  return (
    <Alert className="border-warn/30 bg-warn/10 text-warn">
      <AlertTriangle />
      <AlertTitle className="flex items-center gap-2">
        NEEDS_REVIEW — attribution declined
        <Badge variant="outline" className={STATUS_CLASS[status]}>
          {status}
        </Badge>
      </AlertTitle>
      <AlertDescription className="text-warn">
        <p>The engine would not name a cause on thin evidence. A human must override with a full attribution, or decline.</p>
        {a.missing_evidence.length > 0 && (
          <p className="mt-1">
            Missing: <span className="font-mono">{a.missing_evidence.join(", ")}</span>
          </p>
        )}
        {a.narrative && <p className="mt-1 text-xs">{cleanText(a.narrative)}</p>}
      </AlertDescription>
    </Alert>
  );
}

// ------------------------------------------------------------------------------------------- blast-radius map

const NODE_W = 132;
const NODE_H = 30;

/** Kolapata Pay mesh; x/y are the top-left corner of each box in the SVG viewBox. */
const MESH_NODES = [
  { id: "gateway-edge", x: 8, y: 50, edge: true },
  { id: "payments-api", x: 204, y: 50, edge: true },
  { id: "ledger-service", x: 400, y: 6, edge: true },
  { id: "kyc-service", x: 400, y: 50, edge: true },
  { id: "fx-rates-service", x: 400, y: 94, edge: true },
  { id: "fx-rates-cache", x: 596, y: 6, edge: false },
  { id: "settlement-service", x: 596, y: 50, edge: false },
  { id: "notification-service", x: 596, y: 94, edge: false },
];

const MESH_EDGES: [string, string][] = [
  ["gateway-edge", "payments-api"],
  ["payments-api", "ledger-service"],
  ["payments-api", "kyc-service"],
  ["payments-api", "fx-rates-service"],
];

/** Exact node ids only (never prefix matching), so fx-rates-service and fx-rates-cache cannot cross. */
function meshNode(name: string): string | null {
  const bare = (name.split("|").pop() ?? "").split(".")[0];
  const candidates = [bare, `${bare}-service`];
  return MESH_NODES.find((n) => candidates.includes(n.id))?.id ?? null;
}

/** The attributed upstream, else the service the changed object configures. Null when declined. */
function culpritNode(a: Attribution, status: Status): string | null {
  if (a.decision !== "ATTRIBUTED" || status === "NEEDS_REVIEW") return null;
  const upstream = a.upstream ? meshNode(a.upstream) : null;
  if (upstream) return upstream;
  const name = a.object_name;
  if (!name) return null;
  const limited = name.match(/^(.+)-local-ratelimit$/)?.[1];
  if (limited) return limited === "gateway" ? "gateway-edge" : meshNode(limited);
  const route = name.match(/-to-(.+)$/)?.[1];
  if (route) return meshNode(route);
  return meshNode(name.replace(/-canary$/, ""));
}

/** Edge nodes between gateway-edge and the culprit, plus edge nodes the measured blast radius names. */
function affectedNodes(culprit: string | null, services: string[]): Set<string> {
  const out = new Set(services.map(meshNode).filter((id): id is string => id !== null));
  let at = culprit;
  while (at) {
    at = MESH_EDGES.find(([, to]) => to === at)?.[0] ?? null;
    if (at) out.add(at);
  }
  return out;
}

function BlastRadiusMap({ incident, attribution: a }: { incident: IncidentDetail; attribution: Attribution }) {
  const culprit = culpritNode(a, incident.status);
  const affected = affectedNodes(culprit, incident.blast_radius?.services ?? []);
  const nodes = MESH_NODES.map((n) => {
    const state = n.id === culprit ? "culprit" : n.edge && affected.has(n.id) ? "affected" : n.edge ? "unaffected" : "off-edge";
    const color = state === "culprit" ? "var(--bad)" : state === "affected" ? "var(--warn)" : "var(--faint)";
    return { ...n, state, color };
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  return (
    <Card>
      <CardHeader>
        <CardTitle>Service mesh blast radius</CardTitle>
        <CardDescription>
          {culprit ? (
            <>
              Culprit <span className="font-mono text-bad">{culprit}</span>
            </>
          ) : (
            "Culprit not named"
          )}
        </CardDescription>
        <CardAction className="flex items-center gap-1.5 text-xs text-faint">
          <span className="size-2 rounded-full bg-warn" aria-hidden />
          Edge path ·
          <span className="size-2 rounded-full bg-bad" aria-hidden />
          Culprit ·
          <span className="size-2 rounded-full border border-dashed border-faint" aria-hidden />
          Off-edge excluded
        </CardAction>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <svg
          viewBox="0 0 736 130"
          className="mx-auto h-auto w-full max-w-3xl min-w-[36rem]"
          role="img"
          aria-label={`Service mesh topology, ${culprit ? `culprit ${culprit}` : "culprit not named"}`}
        >
          {MESH_EDGES.map(([from, to]) => {
            const s = byId.get(from)!;
            const t = byId.get(to)!;
            const hot = affected.has(from) && (affected.has(to) || to === culprit);
            return (
              <line
                key={to}
                x1={s.x + NODE_W}
                y1={s.y + NODE_H / 2}
                x2={t.x}
                y2={t.y + NODE_H / 2}
                stroke={hot ? "var(--warn)" : "var(--faint)"}
                strokeWidth={hot ? 2 : 1}
              />
            );
          })}
          <line x1={564} y1={0} x2={564} y2={130} stroke="var(--border)" strokeDasharray="2 4" />
          {nodes.map((n) => {
            const lit = n.state === "culprit" || n.state === "affected";
            return (
              <g key={n.id} opacity={n.state === "off-edge" ? 0.65 : 1}>
                <title>{`${n.id}: ${n.state}`}</title>
                <rect
                  x={n.x}
                  y={n.y}
                  width={NODE_W}
                  height={NODE_H}
                  rx={6}
                  fill={lit ? n.color : "transparent"}
                  fillOpacity={0.12}
                  stroke={n.color}
                  strokeWidth={n.state === "culprit" ? 2 : 1}
                  strokeDasharray={n.edge ? undefined : "4 3"}
                />
                <text
                  x={n.x + NODE_W / 2}
                  y={n.y + NODE_H / 2}
                  textAnchor="middle"
                  dominantBaseline="central"
                  className="font-mono"
                  fontSize={11}
                  fill={lit ? "var(--foreground)" : "var(--muted-foreground)"}
                >
                  {n.id}
                </text>
                {n.state === "culprit" && (
                  <>
                    <circle
                      cx={n.x + NODE_W}
                      cy={n.y}
                      r={5}
                      fill="var(--bad)"
                      className="animate-ping [transform-box:fill-box] [transform-origin:center] motion-reduce:hidden"
                    />
                    <circle cx={n.x + NODE_W} cy={n.y} r={5} fill="var(--bad)" />
                  </>
                )}
              </g>
            );
          })}
        </svg>
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- cause

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] items-baseline gap-3 py-1">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-all">{children}</dd>
    </div>
  );
}

function CauseCard({ attribution: a, className }: { attribution: Attribution; className?: string }) {
  const named = Boolean(a.object_kind && a.object_name);
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Attributed cause
          <Badge
            variant="outline"
            className={
              a.decision === "ATTRIBUTED"
                ? "state"
                : "state state-warn"
            }
          >
            {a.decision}
          </Badge>
          <Badge variant="outline" className="state">confidence {a.confidence}</Badge>
          {a.is_emergency && (
            <Badge variant="outline" className="state state-bad">
              emergency change
            </Badge>
          )}
        </CardTitle>
        <CardDescription>
          {a.failure_mode} · reporter <span className="font-mono">{a.reporter}</span>
          {a.upstream ? (
            <>
              {" "}
              → upstream <span className="font-mono">{a.upstream}</span>
            </>
          ) : null}
          {a.response_flags ? <> · flags <span className="font-mono">{a.response_flags}</span></> : null}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {named && (
          // The change ledger: the one config change this incident is pinned on
          <div className="rounded-lg border border-border bg-muted/40 p-4 font-mono">
            <div className="text-xs text-faint">
              {a.object_kind}/{a.object_name} · {a.field ?? "—"}
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-3 text-lg">
              <span className="text-leaf">{a.previous_value ?? "—"}</span>
              <ArrowRight className="size-4 text-faint" aria-label="changed to" />
              <span className="text-bad">{a.current_value ?? "—"}</span>
            </div>
            <div className="mt-2 flex items-center gap-2 text-xs text-faint">
              <GitCommitHorizontal className="size-4" aria-hidden />
              {a.change_event ?? "—"}
              {a.revision_id && <span>({a.revision_id})</span>}
            </div>
          </div>
        )}
        <dl className="divide-y divide-border/60 text-sm">
          {!named && (
            <>
              <Row label="object">
                <span className="font-mono">— (not named)</span>
              </Row>
              <Row label="field">
                <span className="font-mono">{a.field ?? "—"}</span>
              </Row>
              <Row label="change_event">
                <span className="font-mono">{a.change_event ?? "—"}</span>
              </Row>
            </>
          )}
          <Row label="author / age">
            <span className="font-mono text-xs">
              {a.change_author ?? "—"}
              {a.change_age_minutes !== null && ` · ${a.change_age_minutes.toFixed(0)} min before detection`}
            </span>
          </Row>
          {a.owner && (
            <Row label="owner">
              <span className="font-mono text-xs">{a.owner}</span>
            </Row>
          )}
          {(a.localized_to || a.correlated_with) && (
            <Row label="localized / correlated">
              <span className="font-mono text-xs">
                {a.localized_to ?? "—"} / {a.correlated_with ?? "—"}
              </span>
            </Row>
          )}
          {a.co_changes.length > 0 && (
            <Row label="co-changes">
              <ul className="space-y-0.5 font-mono text-xs">
                {a.co_changes.map((c) => (
                  <li key={c.field}>
                    {c.field}: {c.previous_value} → {c.current_value}
                  </li>
                ))}
              </ul>
            </Row>
          )}
        </dl>
        {a.narrative && <p className="text-xs text-muted-foreground">{cleanText(a.narrative)}</p>}
      </CardContent>
    </Card>
  );
}

function RuledOutCard({ attribution: a, className }: { attribution: Attribution; className?: string }) {
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Ruled out ({a.ruled_out.length})</CardTitle>
        <CardDescription>Candidates considered and rejected, with the evidence that rejected them</CardDescription>
      </CardHeader>
      <CardContent>
        {a.ruled_out.length === 0 ? (
          <p className="text-xs text-muted-foreground">Nothing ruled out yet</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Candidate</TableHead>
                <TableHead>Reason</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {a.ruled_out.map((r) => (
                <TableRow key={r.candidate}>
                  <TableCell className="align-top font-mono text-xs">{r.candidate}</TableCell>
                  <TableCell className="whitespace-normal text-xs">
                    {cleanText(r.reason)}
                    {r.evidence.length > 0 && (
                      <div className="mt-1 font-mono text-xs text-muted-foreground">{r.evidence.join(", ")}</div>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- evidence

function recordLine(record: JsonObject | undefined): string | null {
  if (!record) return null;
  const parts = RECORD_KEYS.filter((k) => record[k] !== undefined && record[k] !== null).map((k) => `${k}=${String(record[k])}`);
  return parts.length ? parts.join(" · ") : null;
}

function EvidenceGrid({ evidence, records }: { evidence: EvidenceItem[]; records: JsonObject[] }) {
  const byId = useMemo(() => new Map((Array.isArray(records) ? records : []).map((r) => [String(r?.id ?? ""), r])), [records]);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Linked evidence</CardTitle>
        <CardAction className="font-mono text-xs text-faint">
          {EVIDENCE_KINDS.map((k) => `${k} ${evidence.filter((e) => e.kind === k).length}`).join(" · ")}
        </CardAction>
      </CardHeader>
      <CardContent className="grid gap-6 md:grid-cols-3 md:gap-0 md:divide-x md:divide-border">
      {EVIDENCE_KINDS.map((kind) => {
        const items = evidence.filter((e) => e.kind === kind);
        return (
          <div key={kind} className="flex min-w-0 flex-col gap-3 md:px-4 md:first:pl-0 md:last:pr-0">
            <div className="flex items-center justify-between text-sm font-medium capitalize">
              {kind}
              <span className="font-mono text-xs font-normal text-faint">{items.length}</span>
            </div>
            <div>
              {items.length === 0 ? (
                <p className="text-xs text-warn">No {kind} evidence linked — attribution cannot be confirmed on this.</p>
              ) : (
                <ul className="space-y-2">
                  {items.map((e) => {
                    const extra = recordLine(byId.get(e.id));
                    return (
                      <li key={e.id} className="rounded-md border border-border p-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-xs">{e.id}</span>
                          <Badge variant="outline" className="state">{e.role}</Badge>
                        </div>
                        <p className="mt-1 text-xs">{cleanText(e.summary)}</p>
                        {extra && <p className="mt-1 break-all font-mono text-xs text-muted-foreground">{extra}</p>}
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        );
      })}
      </CardContent>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- operator decision

type Outcome = { ok: true; body: JsonObject } | { ok: false; error: ApiError };

// Evidence and revision pickers: fed by GET /observations and GET /revisions for this incident's scenario.

const OBSERVATION_LIMIT = 200;
const OBSERVATION_GROUPS = ["metrics", "logs", "spans", "requests"] as const;
type ObservationGroup = (typeof OBSERVATION_GROUPS)[number];

interface Telemetry {
  loading: boolean;
  error: ApiError | null;
  observations: ObservationsResponse | null;
  revisions: RevisionRow[];
}

function useTelemetry(incidentId: string): Telemetry {
  const [state, setState] = useState<Telemetry>({ loading: true, error: null, observations: null, revisions: [] });
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const [obs, rev] = await Promise.all([
        api.observations({ incident_id: incidentId, kind: "all", limit: OBSERVATION_LIMIT }),
        api.revisions({ incident_id: incidentId }),
      ]);
      if (cancelled) return;
      setState({
        loading: false,
        error: !obs.ok ? obs.error : !rev.ok ? rev.error : null,
        observations: obs.ok ? obs.data : null,
        revisions: rev.ok ? rev.data.revisions : [],
      });
    })();
    return () => {
      cancelled = true;
    };
  }, [incidentId]);
  return state;
}

/** Short label from whichever known keys the record carries (metric name, log level/message, span status…). */
function rowLabel(row: JsonObject): string {
  const parts = RECORD_KEYS.filter((k) => row[k] !== undefined && row[k] !== null && row[k] !== "").map((k) =>
    String(row[k]),
  );
  const text = cleanText(parts.slice(0, 3).join(" · "));
  return text.length > 90 ? `${text.slice(0, 89)}…` : text;
}

function hasInjection(row: JsonObject): boolean {
  return Array.isArray(row.injection_patterns) && row.injection_patterns.length > 0;
}

function EvidencePicker({ telemetry, picked, onChange }: {
  telemetry: Telemetry;
  picked: Set<string>;
  onChange: (next: Set<string>) => void;
}) {
  if (telemetry.loading) return <Skeleton className="h-20 w-full" />;
  if (!telemetry.observations) {
    return telemetry.error ? <ApiErrorAlert error={telemetry.error} /> : null;
  }
  const obs = telemetry.observations;

  function toggle(id: string) {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onChange(next);
  }

  return (
    <div className="flex flex-col gap-1 rounded-lg border border-input p-2">
      {OBSERVATION_GROUPS.map((group: ObservationGroup) => {
        const rows = (obs[group] ?? []) as JsonObject[];
        const total = obs.counts[group] ?? rows.length;
        if (rows.length === 0) return null;
        const chosen = rows.filter((r) => picked.has(String(r.id))).length;
        return (
          <details key={group}>
            <summary className="cursor-pointer select-none font-mono hover:text-foreground">
              {group} {chosen > 0 && <span className="text-leaf">{chosen} picked </span>}
              <span className="text-faint">
                ({rows.length}
                {total > rows.length ? ` of ${total}` : ""})
              </span>
            </summary>
            <ScrollArea className="[&_[data-slot=scroll-area-viewport]]:max-h-48">
              <ul className="flex flex-col gap-0.5 py-1">
                {rows.map((r) => {
                  const id = String(r.id);
                  return (
                    <li key={id}>
                      <label className="flex cursor-pointer items-start gap-2 rounded px-1 py-0.5 hover:bg-muted/50">
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={picked.has(id)}
                          onChange={() => toggle(id)}
                        />
                        <span className="font-mono text-foreground">{id}</span>
                        <span className="min-w-0 flex-1 truncate">{rowLabel(r)}</span>
                        {hasInjection(r) && (
                          <Badge variant="outline" className="state state-warn">
                            untrusted
                          </Badge>
                        )}
                      </label>
                    </li>
                  );
                })}
              </ul>
            </ScrollArea>
          </details>
        );
      })}
    </div>
  );
}

function revisionLabel(r: RevisionRow): string {
  return `${r.target} · ${r.field}: ${r.previous_value} → ${r.current_value} · ${r.author}`;
}

function RevisionPicker({ telemetry, onPick }: { telemetry: Telemetry; onPick: (r: RevisionRow) => void }) {
  const [value, setValue] = useState("");
  if (telemetry.loading) return <Skeleton className="h-8 w-full" />;
  if (telemetry.revisions.length === 0) {
    return telemetry.error ? (
      <ApiErrorAlert error={telemetry.error} />
    ) : (
      <p className="text-xs text-muted-foreground">No revisions recorded for this scenario. Fill the fields by hand.</p>
    );
  }
  const byId = new Map(telemetry.revisions.map((r) => [r.id, r]));
  return (
    <Select
      value={value}
      onValueChange={(v) => {
        const r = typeof v === "string" ? byId.get(v) : undefined;
        if (!r) return;
        setValue(r.id);
        onPick(r);
      }}
    >
      <SelectTrigger size="sm" className="w-full font-mono" aria-label="Fill from revision">
        <SelectValue>
          {(v: string) => {
            const r = byId.get(v);
            return r ? revisionLabel(r) : "Fill from a revision…";
          }}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        {telemetry.revisions.map((r) => (
          <SelectItem key={r.id} value={r.id} className="font-mono text-xs">
            {revisionLabel(r)}
            {r.injection_patterns.length > 0 ? " · untrusted message" : ""}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function DecisionCard({ incident, attribution: a, role, onChanged }: {
  incident: IncidentDetail;
  attribution: Attribution;
  role: Role;
  onChanged: () => void;
}) {
  const [reason, setReason] = useState("");
  const [ruledOut, setRuledOut] = useState("");
  const [evidence, setEvidence] = useState("");
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const telemetry = useTelemetry(incident.id);
  const [overrideOpen, setOverrideOpen] = useState(a.decision !== "ATTRIBUTED");
  const [fields, setFields] = useState<Record<OverrideField, string>>(() => ({
    object_kind: a.object_kind ?? "",
    object_name: a.object_name ?? "",
    field: a.field ?? "",
    previous_value: a.previous_value ?? "",
    current_value: a.current_value ?? "",
    change_event: a.change_event ?? "",
  }));
  const [busy, setBusy] = useState<Decision | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  const decidable = incident.status === "ATTRIBUTED" || incident.status === "NEEDS_REVIEW";
  const missingField = OVERRIDE_FIELDS.find((f) => !fields[f].trim());
  const ruledOutList = lines(ruledOut);

  async function send(decision: Decision) {
    const body: JsonObject = { actor: role, decision, ruled_out: ruledOutList };
    if (reason.trim()) body.reason = reason.trim();
    const evidenceIds = [...new Set([...picked, ...ids(evidence)])];
    if (decision !== "decline" && evidenceIds.length) body.evidence = evidenceIds;
    if (decision === "override") {
      for (const f of OVERRIDE_FIELDS) body[f] = fields[f].trim();
    }
    setBusy(decision);
    const res = await api.attribution(incident.id, body);
    setBusy(null);
    if (res.ok) {
      setOutcome({ ok: true, body: res.data });
      onChanged();
    } else {
      setOutcome({ ok: false, error: res.error });
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Operator decision</CardTitle>
        <CardDescription>Confirm, decline or override the AI diagnosis.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {!decidable && (
          <p className="text-xs text-muted-foreground">
            Decisions are closed while the incident is <span className="font-mono">{incident.status}</span>.
          </p>
        )}

        <div className="grid gap-4 md:grid-cols-3">
          <label className="flex flex-col gap-2 text-xs text-muted-foreground">
            Reason <span className="text-xs">(required to decline)</span>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="why this decision" />
          </label>
          <label className="flex flex-col gap-2 text-xs text-muted-foreground">
            Ruled out — one per line, <span className="font-mono">candidate: reason</span>
            <textarea
              className={TEXTAREA}
              value={ruledOut}
              onChange={(e) => setRuledOut(e.target.value)}
              placeholder={"fx-rates-cache: off-edge, no user-visible errors"}
            />
          </label>
          <div className="flex flex-col gap-2 text-xs text-muted-foreground">
            <span>
              Extra evidence <span className="font-mono">({picked.size} picked)</span>
            </span>
            <EvidencePicker telemetry={telemetry} picked={picked} onChange={setPicked} />
            <details>
              <summary className="cursor-pointer select-none hover:text-foreground">Type ids by hand</summary>
              <textarea
                className={`${TEXTAREA} mt-1`}
                value={evidence}
                onChange={(e) => setEvidence(e.target.value)}
                placeholder="comma or space separated ids"
              />
            </details>
          </div>
        </div>

        {overrideOpen && (
          <div className="flex flex-col gap-3 rounded-lg border border-border p-3">
            <p className="text-xs text-muted-foreground">Override must match a recorded change exactly.</p>
            <RevisionPicker
              telemetry={telemetry}
              onPick={(r) =>
                setFields({
                  object_kind: r.object_kind,
                  object_name: r.object_name,
                  field: r.field,
                  previous_value: r.previous_value,
                  current_value: r.current_value,
                  change_event: r.commit_sha,
                })
              }
            />
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {OVERRIDE_FIELDS.map((f) => (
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
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => void send("confirm")} disabled={busy !== null || a.decision !== "ATTRIBUTED"}>
            <CheckCircle2 />
            {busy === "confirm" ? "Confirming…" : "Confirm"}
          </Button>
          <Button variant="destructive" onClick={() => void send("decline")} disabled={busy !== null || !reason.trim()}>
            <XCircle />
            {busy === "decline" ? "Declining…" : "Decline"}
          </Button>
          {overrideOpen ? (
            <Button
              variant="secondary"
              onClick={() => void send("override")}
              disabled={busy !== null || Boolean(missingField) || ruledOutList.length === 0}
              title={
                missingField ? `${missingField} is required` : ruledOutList.length === 0 ? "list what was ruled out" : undefined
              }
            >
              <Pencil />
              {busy === "override" ? "Overriding…" : "Submit override"}
            </Button>
          ) : (
            <Button variant="outline" onClick={() => setOverrideOpen(true)} disabled={busy !== null}>
              <Pencil />
              Override…
            </Button>
          )}
          {overrideOpen && (missingField || ruledOutList.length === 0) && (
            <span className="text-xs text-warn">
              {missingField ? `${missingField} is required` : "override must list at least one ruled-out candidate"}
            </span>
          )}
        </div>

        {outcome && (outcome.ok ? <DecisionResult body={outcome.body} /> : <ApiErrorAlert error={outcome.error} />)}
      </CardContent>
    </Card>
  );
}

function DecisionResult({ body }: { body: JsonObject }) {
  const attribution = body.attribution as JsonObject | null | undefined;
  const replayed = body.replayed === true;
  return (
    <Alert className={replayed ? "border-border bg-muted/40" : "border-leaf/30 bg-leaf/10"}>
      <AlertTitle className="flex flex-wrap items-center gap-2">
        <span className="font-mono">{String(body.decision)}</span>
        {typeof body.status === "string" && (
          <Badge variant="outline" className={STATUS_CLASS[body.status as Status]}>
            {body.status}
          </Badge>
        )}
        {replayed && (
          <Badge variant="outline" className="border-border text-muted-foreground">
            replayed
          </Badge>
        )}
      </AlertTitle>
      <AlertDescription>
        {attribution ? (
          <span className="font-mono text-xs">
            {String(attribution.object_kind)}/{String(attribution.object_name)} {String(attribution.field)}{" "}
            {String(attribution.previous_value)} → {String(attribution.current_value)} @ {String(attribution.change_event)}
          </span>
        ) : (
          "No attribution on record"
        )}
      </AlertDescription>
    </Alert>
  );
}
