"use client";

import { Check, GitPullRequest, X } from "lucide-react";

import { asObject, latestExecution } from "@/components/remediate/rollbackState";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { STATUS_CLASS, TONE, toBst } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { IncidentDetail, JsonObject, RecoveryPlan } from "@/types/ops";

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-0.5 rounded-md border border-border px-3 py-2">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="break-all font-mono text-sm">{value}</dd>
    </div>
  );
}

/** Latest remediation attempt, rebuilt from the audit history (response.outcome of POST /actions). */
export default function SagaResult({ incident }: { incident: IncidentDetail }) {
  const exec = latestExecution(incident.history);
  if (!exec) return null;
  const response = asObject(exec.data.response) ?? {};
  const outcome = asObject(response.outcome) ?? {};
  const ok = exec.event_type === "action_executed";
  const steps = Array.isArray(outcome.steps) ? (outcome.steps as unknown[]).map(asObject).filter(Boolean) : [];
  const compensations = Array.isArray(outcome.compensations) ? (outcome.compensations as unknown[]).map(String) : [];
  const planStep = (incident.plans as unknown as RecoveryPlan[])
    .flatMap((p) => p.steps)
    .find((s) => s.action_id === exec.data.action_id);
  const reverted = incident.history.find(
    (e) => e.event_type === "action_reverted" && e.data.action_id === exec.data.action_id,
  );
  const liveValue = outcome.live_value;

  return (
    <Card className={ok ? "border-leaf/40" : "border-bad/40"}>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <GitPullRequest className="size-4" aria-hidden />
          Rollback &amp; GitOps Saga Result
          <Badge variant="outline" className={ok ? TONE.leaf : TONE.bad}>
            {ok ? "applied" : "failed"}
          </Badge>
          <Badge variant="outline" className={STATUS_CLASS[incident.status]}>
            {incident.status}
          </Badge>
        </CardTitle>
        <CardDescription>
          <span className="font-mono">{String(exec.data.rung)}</span> on{" "}
          <span className="font-mono">{String(exec.data.target)}</span> by {exec.actor} at{" "}
          {toBst(exec.timestamp_display || exec.timestamp)} · key{" "}
          <span className="font-mono">{String(exec.data.idempotency_key)}</span>
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <Fact label="Channel" value={String(outcome.channel ?? planStep?.channel ?? "—")} />
          <Fact label="Pull request" value={outcome.pr ? String(outcome.pr) : "none"} />
          <Fact label="Merge commit" value={outcome.merge_sha ? String(outcome.merge_sha) : "none"} />
          <Fact
            label="Cluster state change"
            value={
              !ok
                ? "not applied"
                : planStep?.field
                  ? `${planStep.field}: ${planStep.from_value} → ${String(liveValue ?? planStep.to_value)}`
                  : liveValue !== undefined
                    ? `live value ${String(liveValue)}`
                    : "applied (see raw outcome)"
            }
          />
        </dl>

        {steps.length > 0 && (
          <ol className="flex flex-col gap-1">
            {(steps as JsonObject[]).map((s, i) => (
              <li key={`${String(s.step)}-${i}`} className="flex flex-wrap items-center gap-2 text-xs">
                <span className={cn("flex items-center gap-1 font-mono", s.ok ? "text-leaf" : "text-bad")}>
                  {s.ok ? <Check className="size-3.5" aria-label="ok" /> : <X className="size-3.5" aria-label="failed" />}
                  {i + 1}. {String(s.step)}
                </span>
                <span className="text-muted-foreground">{String(s.note ?? "")}</span>
              </li>
            ))}
          </ol>
        )}

        {!ok && (
          <Alert variant="destructive">
            <AlertTitle>{String(outcome.error ?? exec.note)}</AlertTitle>
            <AlertDescription>
              {compensations.length > 0 ? (
                <ul className="font-mono text-xs">
                  {compensations.map((c) => (
                    <li key={c}>compensated · {c}</li>
                  ))}
                </ul>
              ) : (
                <span className="text-xs">No compensation steps reported.</span>
              )}
              {typeof response.next_rung === "string" && (
                <p className="mt-1 text-xs">
                  Next rung: <span className="font-mono">{response.next_rung}</span>
                </p>
              )}
            </AlertDescription>
          </Alert>
        )}

        {reverted && (
          <Alert variant="destructive">
            <AlertTitle>{reverted.note}</AlertTitle>
            <AlertDescription className="text-xs">A self-healing controller undid the applied change.</AlertDescription>
          </Alert>
        )}

        <p className="text-xs text-muted-foreground">
          Verification:{" "}
          <span className="font-medium text-foreground">
            {incident.status === "RESOLVED"
              ? "closed"
              : incident.status === "VERIFYING"
                ? "ready, record cause_removed and symptom_resolved below"
                : `not open (status ${incident.status})`}
          </span>
        </p>

        <details className="text-xs">
          <summary className="cursor-pointer select-none text-muted-foreground hover:text-foreground">raw outcome</summary>
          <pre className="mt-1 max-h-64 overflow-auto rounded-md bg-muted/50 p-2 font-mono whitespace-pre-wrap break-all">
            {JSON.stringify(response, null, 2)}
          </pre>
        </details>
      </CardContent>
    </Card>
  );
}
