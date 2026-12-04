"use client";

import { useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, GitCommitHorizontal, Pencil, XCircle } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { STATUS_CLASS } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ApiError, Attribution, EvidenceItem, IncidentDetail, JsonObject, Role, Status } from "@/types/ops";

interface AttributeTabProps {
  incident: IncidentDetail | null;
  role: Role;
  onChanged: () => void;
  onError: (title: string, text: string) => void;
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

export default function AttributeTab({ incident, role, onChanged, onError }: AttributeTabProps) {
  if (!incident) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>No incident selected</CardTitle>
          <CardDescription>Replay a scenario or pick an incident to review its attributed cause.</CardDescription>
        </CardHeader>
      </Card>
    );
  }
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
      <div className="grid gap-4 xl:grid-cols-5">
        <CauseCard attribution={a} className="xl:col-span-3" />
        <RuledOutCard attribution={a} className="xl:col-span-2" />
      </div>
      <EvidenceGrid evidence={a.evidence} records={incident.evidence_records} />
      <DecisionCard incident={incident} attribution={a} role={role} onChanged={onChanged} onError={onError} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------- NEEDS_REVIEW

function NeedsReview({ attribution: a, status }: { attribution: Attribution; status: Status }) {
  return (
    <Alert className="border-amber-500/50 bg-amber-500/10 text-amber-200">
      <AlertTriangle />
      <AlertTitle className="flex items-center gap-2">
        NEEDS_REVIEW — attribution declined
        <Badge variant="outline" className={STATUS_CLASS[status]}>
          {status}
        </Badge>
      </AlertTitle>
      <AlertDescription className="text-amber-200/90">
        <p>The engine would not name a cause on thin evidence. A human must override with a full attribution, or decline.</p>
        {a.missing_evidence.length > 0 && (
          <p className="mt-1">
            Missing: <span className="font-mono">{a.missing_evidence.join(", ")}</span>
          </p>
        )}
        {a.narrative && <p className="mt-1 text-xs">{a.narrative}</p>}
      </AlertDescription>
    </Alert>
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
                ? "border-indigo-500/40 bg-indigo-500/15 text-indigo-300"
                : "border-amber-500/40 bg-amber-500/15 text-amber-300"
            }
          >
            {a.decision}
          </Badge>
          <Badge variant="outline">confidence: {a.confidence}</Badge>
          {a.is_emergency && (
            <Badge variant="outline" className="border-red-500/40 bg-red-500/15 text-red-300">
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
      <CardContent>
        <dl className="divide-y divide-border/60 text-sm">
          <Row label="object">
            <span className="font-mono">{named ? `${a.object_kind}/${a.object_name}` : "— (not named)"}</span>
          </Row>
          <Row label="field">
            <span className="font-mono">{a.field ?? "—"}</span>
          </Row>
          <Row label="value">
            <span className="inline-flex flex-wrap items-center gap-2 font-mono">
              <span className="rounded bg-emerald-500/10 px-1.5 text-emerald-300">{a.previous_value ?? "—"}</span>
              <ArrowRight className="size-3.5 text-muted-foreground" aria-label="changed to" />
              <span className="rounded bg-red-500/10 px-1.5 text-red-300">{a.current_value ?? "—"}</span>
            </span>
          </Row>
          <Row label="change_event">
            <span className="inline-flex items-center gap-1.5 font-mono">
              <GitCommitHorizontal className="size-3.5 text-muted-foreground" aria-hidden />
              {a.change_event ?? "—"}
              {a.revision_id && <span className="text-muted-foreground">({a.revision_id})</span>}
            </span>
          </Row>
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
        {a.narrative && <p className="mt-3 text-xs text-muted-foreground">{a.narrative}</p>}
      </CardContent>
    </Card>
  );
}

function RuledOutCard({ attribution: a, className }: { attribution: Attribution; className?: string }) {
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle>Ruled out ({a.ruled_out.length})</CardTitle>
        <CardDescription>Candidates considered and rejected, with the evidence that rejected them.</CardDescription>
      </CardHeader>
      <CardContent>
        {a.ruled_out.length === 0 ? (
          <p className="text-xs text-muted-foreground">Nothing ruled out yet.</p>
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
                    {r.reason}
                    {r.evidence.length > 0 && (
                      <div className="mt-1 font-mono text-[11px] text-muted-foreground">{r.evidence.join(", ")}</div>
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
  const byId = useMemo(() => new Map(records.map((r) => [String(r.id ?? ""), r])), [records]);
  return (
    <div className="grid gap-4 md:grid-cols-3">
      {EVIDENCE_KINDS.map((kind) => {
        const items = evidence.filter((e) => e.kind === kind);
        return (
          <Card key={kind} size="sm" className={cn(items.length === 0 && "border border-dashed border-amber-500/40 ring-0")}>
            <CardHeader>
              <CardTitle className="flex items-center justify-between capitalize">
                {kind} evidence
                <Badge variant="outline" className="font-mono">
                  {items.length}
                </Badge>
              </CardTitle>
            </CardHeader>
            <CardContent>
              {items.length === 0 ? (
                <p className="text-xs text-amber-300">No {kind} evidence linked — attribution cannot be confirmed on this.</p>
              ) : (
                <ul className="space-y-2">
                  {items.map((e) => {
                    const extra = recordLine(byId.get(e.id));
                    return (
                      <li key={e.id} className="rounded-md border border-border p-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-xs">{e.id}</span>
                          <Badge variant="secondary">{e.role}</Badge>
                        </div>
                        <p className="mt-1 text-xs">{e.summary}</p>
                        {extra && <p className="mt-1 break-all font-mono text-[11px] text-muted-foreground">{extra}</p>}
                      </li>
                    );
                  })}
                </ul>
              )}
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------------------- operator decision

type Outcome = { ok: true; body: JsonObject } | { ok: false; error: ApiError };

function DecisionCard({ incident, attribution: a, role, onChanged, onError }: {
  incident: IncidentDetail;
  attribution: Attribution;
  role: Role;
  onChanged: () => void;
  onError: (title: string, text: string) => void;
}) {
  const [reason, setReason] = useState("");
  const [ruledOut, setRuledOut] = useState("");
  const [evidence, setEvidence] = useState("");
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
    const evidenceIds = ids(evidence);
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
      if (res.error.status === 0) onError("Attribution request failed", res.error.message);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Operator decision</CardTitle>
        <CardDescription>
          POST /incidents/{incident.id}/attribution as <span className="font-mono">{role}</span>. Confirm needs metric,
          log and trace evidence; decline needs a reason; override needs every field plus what was ruled out.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {!decidable && (
          <p className="text-xs text-muted-foreground">
            Status is <span className="font-mono">{incident.status}</span>; decisions apply only in ATTRIBUTED or
            NEEDS_REVIEW (the API will answer 409 otherwise, or 200 replayed for an identical decision).
          </p>
        )}

        <div className="grid gap-4 md:grid-cols-3">
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            Reason <span className="text-[11px]">(required to decline)</span>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="why this decision" />
          </label>
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            Ruled out — one per line, <span className="font-mono">candidate: reason</span>
            <textarea
              className={TEXTAREA}
              value={ruledOut}
              onChange={(e) => setRuledOut(e.target.value)}
              placeholder={"fx-rates-cache: off-edge, no user-visible errors"}
            />
          </label>
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            Extra evidence ids (comma or space separated)
            <textarea
              className={TEXTAREA}
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
              placeholder="ids from GET /observations"
            />
          </label>
        </div>

        {overrideOpen && (
          <div className="rounded-lg border border-border p-3">
            <p className="mb-2 text-xs text-muted-foreground">
              Override cause — must match a revision from GET /revisions exactly (404/422 otherwise; nothing is substituted).
            </p>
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
            <span className="text-xs text-amber-300">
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
    <Alert className={replayed ? "border-sky-500/40 bg-sky-500/10" : "border-emerald-500/40 bg-emerald-500/10"}>
      <AlertTitle className="flex flex-wrap items-center gap-2">
        <span className="font-mono">{String(body.decision)}</span>
        {typeof body.status === "string" && (
          <Badge variant="outline" className={STATUS_CLASS[body.status as Status]}>
            {body.status}
          </Badge>
        )}
        {replayed && (
          <Badge variant="outline" className="border-sky-500/40 text-sky-300">
            replayed: true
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
          "No attribution on record."
        )}
      </AlertDescription>
    </Alert>
  );
}
