"use client";

import { useMemo, useState } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  ChevronRight,
  ClipboardList,
  Lock,
  Play,
  RefreshCw,
  Repeat,
  ShieldAlert,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  X,
} from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import SafetyChain from "@/components/remediate/SafetyChain";
import SagaResult from "@/components/remediate/SagaResult";
import SolutionCard from "@/components/remediate/SolutionCard";
import { READ_ONLY_ROLE, approvalsFrom } from "@/components/remediate/rollbackState";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { api, describeError } from "@/lib/api";
import { AUTONOMY_CLASS, STATUS_CLASS, burn, pct } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ApiResult, IncidentDetail, JsonObject, PlanStep, RecoveryPlan, Role, Status } from "@/types/ops";

interface RemediateTabProps {
  incident: IncidentDetail | null;
  role: Role;
  onRoleChange: (role: Role) => void;
  onChanged: () => void;
  onError: (title: string, text: string) => void;
}

/** Recovery ladder order (core/engines/safety_chain.py LADDER). */
const RUNGS = ["retry_with_backoff", "refresh", "circuit_break", "fall_back", "roll_back", "quarantine", "escalate"];
const AUTO_RUNG = "auto";

const CHANNEL_CLASS: Record<string, string> = {
  gitops: "state",
  cluster: "state",
};

type Entry = { id: number; label: string; res: ApiResult<JsonObject> };

export default function RemediateTab({ incident, ...props }: RemediateTabProps) {
  if (!incident) return null;
  return <Remediation {...props} incident={incident} />;
}

function Remediation({
  incident,
  role,
  onRoleChange,
  onChanged,
  onError,
}: RemediateTabProps & { incident: IncidentDetail }) {
  const stored = incident.plans as unknown as RecoveryPlan[];
  const [created, setCreated] = useState<RecoveryPlan | null>(null);
  const plan: RecoveryPlan | null = created ?? stored[stored.length - 1] ?? null;

  const [startRung, setStartRung] = useState<string>(AUTO_RUNG);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const step: PlanStep | null =
    plan?.steps.find((s) => s.action_id === selectedId) ?? plan?.steps.find((s) => s.recommended) ?? plan?.steps[0] ?? null;

  const [note, setNote] = useState("");
  const [sent, setSent] = useState<Record<string, JsonObject>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [log, setLog] = useState<Entry[]>([]);
  const [failure, setFailure] = useState<{ label: string; text: string } | null>(null);
  const approvals = useMemo(() => approvalsFrom(incident), [incident]);

  async function call(label: string, run: () => Promise<ApiResult<JsonObject>>): Promise<ApiResult<JsonObject>> {
    setBusy(label);
    setFailure(null);
    const res = await run();
    setBusy(null);
    if (!res.ok) setFailure({ label, text: describeError(res.error) });
    setLog((prev) => [{ id: Date.now() + Math.random(), label, res }, ...prev].slice(0, 8));
    if (!res.ok && res.error.status === 0) onError(`${label} failed`, res.error.message);
    if (res.ok) onChanged();
    return res;
  }

  async function generatePlan() {
    const body: JsonObject = { actor: role };
    if (startRung !== AUTO_RUNG) body.start_rung = startRung;
    if (note.trim()) body.note = note.trim();
    const res = await call("Generate plan", () => api.createPlan(incident.id, body));
    if (res.ok) {
      setCreated(res.data as unknown as RecoveryPlan);
      setSelectedId(null);
    }
  }

  function decide(decision: "approve" | "reject" | "escalate") {
    if (!step || !plan) return;
    const body: JsonObject =
      decision === "escalate"
        ? { decision, actor: role, action_id: step.action_id, note: note.trim() || `escalated by ${role}` }
        : { decision, approver: role, role, action_id: step.action_id, plan_id: plan.plan_id, note: note.trim() };
    void call(`${decision} ${step.action_id}`, () => api.approve(incident.id, body));
  }

  function actionBody(s: PlanStep, p: RecoveryPlan, dryRun: boolean): JsonObject {
    const body: JsonObject = {
      plan_id: p.plan_id,
      action_id: s.action_id,
      action: s.action,
      target: s.target,
      channel: s.channel,
      actor: role,
      idempotency_key: s.suggested_idempotency_key,
      dry_run: dryRun,
    };
    if (s.rung === "roll_back" && s.revision_id) body.revert_of = s.revision_id;
    return body;
  }

  function execute(dryRun: boolean) {
    if (!step || !plan) return;
    const body = actionBody(step, plan, dryRun);
    if (!dryRun) setSent((prev) => ({ ...prev, [step.action_id]: body }));
    const label = dryRun ? "Dry run" : "Execute";
    void call(`${label} ${step.action_id}`, () => api.executeAction(incident.id, body));
  }

  function replay() {
    if (!step) return;
    const body = sent[step.action_id];
    if (!body) return;
    void call(`Replay ${String(body.idempotency_key)}`, () => api.executeAction(incident.id, body));
  }

  const approval = step ? approvals[step.action_id] : undefined;

  const approving = busy?.startsWith("approve ") ?? false;
  const executing = busy?.startsWith("Execute ") ?? false;
  const checking = busy?.startsWith("Dry run ") ?? false;

  const readOnly = role === READ_ONLY_ROLE;
  const approved = approval?.decision === "approved";
  const canApprove = Boolean(step?.needs_approval && step.approver_roles.includes(role));
  /** ApprovalGuard refuses an approver who also executes. */
  const ownApproval = Boolean(step?.needs_approval && approved && approval?.actor === role);
  const executeBlock = readOnly
    ? "Engineering manager is read-only."
    : step?.needs_approval && !approved
      ? "Approval is required before execution."
      : ownApproval
        ? "Two-person rule: the approver cannot execute their own approval."
        : null;

  const isRollback = step?.rung === "roll_back";
  const approveLabel = isRollback ? "Approve Rollback" : `Approve ${step?.rung ?? ""}`;
  const executeLabel = isRollback
    ? `Execute Rollback${step?.channel === "gitops" ? " (GitOps PR)" : ""}`
    : `Execute ${step?.rung ?? ""}`;

  return (
    <div className="flex flex-col gap-4">
      {failure && (
        <Alert variant="destructive" role="alert">
          <AlertTitle>{failure.label} failed</AlertTitle>
          <AlertDescription className="flex items-start justify-between gap-4">
            <span className="break-all font-mono text-xs">{failure.text}</span>
            <Button variant="ghost" size="icon-sm" onClick={() => setFailure(null)} aria-label="Dismiss error">
              <X />
            </Button>
          </AlertDescription>
        </Alert>
      )}
      <SolutionCard incident={incident} plan={plan} role={role} onRoleChange={onRoleChange} />
      {/* ------------------------------------------------------------ plan */}
      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2">
            <ClipboardList className="size-4" aria-hidden />
            Recovery plan
            {plan && <span className="font-mono text-sm font-normal text-muted-foreground">{plan.plan_id}</span>}
            {plan && (
              <span className="font-mono text-sm font-normal text-muted-foreground">
                → {plan.target} · by {plan.created_by}
              </span>
            )}
          </CardTitle>
          <CardDescription>
            Ordered recovery ladder from the attributed cause. Gated rungs need an approver; GitOps-owned targets roll
            back through a revert PR.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-2 text-xs text-muted-foreground">
              Start rung
              <Select value={startRung} onValueChange={(v) => v && setStartRung(String(v))}>
                <SelectTrigger className="w-48 font-mono">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={AUTO_RUNG}>auto (from cause)</SelectItem>
                  {RUNGS.map((r) => (
                    <SelectItem key={r} value={r}>
                      {r}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>
            <label className="flex min-w-60 flex-1 flex-col gap-2 text-xs text-muted-foreground">
              Note (plan / approval / escalation)
              <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="optional" />
            </label>
            <Button onClick={() => void generatePlan()} disabled={busy !== null}>
              <ClipboardList />
              {busy === "Generate plan" ? "Generating…" : "Generate Recovery Plan"}
            </Button>
          </div>

          {!plan ? (
            <p className="rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground">
              No plan yet. A plan needs an attributed cause (409 ATTRIBUTION_REQUIRED otherwise).
            </p>
          ) : (
            <ol className="flex flex-col gap-2">
              {plan.steps.map((s, i) => {
                const a = approvals[s.action_id];
                const selected = step?.action_id === s.action_id;
                return (
                  <li key={s.action_id}>
                    <button
                      type="button"
                      onClick={() => setSelectedId(s.action_id)}
                      className={cn(
                        "flex w-full flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-left transition-colors duration-150 ease-out",
                        selected ? "border-leaf/40 bg-muted" : "border-border hover:bg-muted/60",
                      )}
                      aria-pressed={selected}
                    >
                      <span className="w-5 text-right font-mono text-xs text-muted-foreground">{i + 1}.</span>
                      <Badge variant="secondary" className="font-mono uppercase">
                        {s.rung}
                      </Badge>
                      {s.action !== s.rung && <span className="font-mono text-xs text-muted-foreground">({s.action})</span>}
                      <Badge variant="outline" className={CHANNEL_CLASS[s.channel]}>
                        {s.channel}
                      </Badge>
                      <Badge variant="outline" className={cn("font-mono", AUTONOMY_CLASS[s.autonomy])}>
                        {s.autonomy}
                      </Badge>
                      {s.needs_approval ? (
                        <Badge variant="outline" className="state state-warn">
                          <Lock />
                          approval: {s.approver_roles.join(" | ")}
                        </Badge>
                      ) : (
                        <Badge variant="outline" className="text-muted-foreground">
                          no approval
                        </Badge>
                      )}
                      {a && (
                        <Badge
                          variant="outline"
                          className={
                            a.decision === "approved"
                              ? "state state-leaf"
                              : "state state-bad"
                          }
                        >
                          {a.decision} by {a.actor}
                        </Badge>
                      )}
                      {s.recommended && <Badge variant="secondary">recommended</Badge>}
                      <span className="ml-auto font-mono text-xs text-muted-foreground">{s.target}</span>
                      {s.rung === "roll_back" && s.field && (
                        <span className="basis-full pl-7 font-mono text-xs text-muted-foreground">
                          {s.field}: <span className="text-bad">{s.from_value}</span> →{" "}
                          <span className="text-leaf">{s.to_value}</span>
                          {s.revision_id && ` · revert ${s.revision_id}`}
                        </span>
                      )}
                    </button>
                  </li>
                );
              })}
            </ol>
          )}
        </CardContent>
      </Card>

      {/* ------------------------------------------------------------ approve + execute */}
      {plan && step && (
        <Card>
          <CardHeader>
            <CardTitle className="flex flex-wrap items-center gap-2">
              <ShieldAlert className="size-4" aria-hidden />
              Rollback execution
              <Badge variant="secondary" className="font-mono text-sm uppercase">
                {step.rung}
              </Badge>
              <span className="font-mono text-sm font-normal text-muted-foreground">
                {step.target} · {step.channel} · {step.action_id}
              </span>
            </CardTitle>
            <CardDescription>
              Approve, then execute. The safety chain runs outside the LLM and may refuse with 409. Approvals expire
              after 10 minutes.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <SafetyChain incident={incident} step={step} />

            <p className="text-xs text-muted-foreground">
              Approval:{" "}
              {approval ? (
                <span className="font-mono text-foreground">
                  {approval.decision} by {approval.actor} ({approval.role})
                </span>
              ) : (
                <span className="font-mono">{step.needs_approval ? "awaiting approval" : "no approval needed"}</span>
              )}
            </p>

            <div className="flex flex-wrap items-center gap-2">
              {step.needs_approval && (
                <Button size="lg" onClick={() => decide("approve")} disabled={busy !== null || !canApprove || approved}>
                  {approving ? <RefreshCw className="animate-spin" aria-hidden /> : <ThumbsUp />}
                  {approving ? "Approving…" : approved ? "Approved" : approveLabel}
                </Button>
              )}
              {step.needs_approval && <ChevronRight className="size-4 text-faint" aria-hidden />}
              <Button size="lg" onClick={() => execute(false)} disabled={busy !== null || executeBlock !== null}>
                {executing ? <RefreshCw className="animate-spin" aria-hidden /> : <Play />}
                {executing ? "Executing…" : executeLabel}
              </Button>
            </div>

            {executeBlock && (
              <div className="flex flex-wrap items-center gap-3 text-xs text-warn">
                <span>{executeBlock}</span>
                {ownApproval && (
                  <Button size="sm" onClick={() => onRoleChange("platform-engineer")}>
                    Switch to Platform engineer
                  </Button>
                )}
                {readOnly && (
                  <Button size="sm" onClick={() => onRoleChange("sre-oncall")}>
                    Switch to SRE on-call
                  </Button>
                )}
              </div>
            )}

            <div className="flex flex-wrap gap-2 border-t border-border pt-3">
              <Button variant="outline" onClick={() => execute(true)} disabled={busy !== null}>
                {checking ? <RefreshCw className="animate-spin" aria-hidden /> : <ShieldCheck />}
                {checking ? "Checking…" : "Run safety check (dry run)"}
              </Button>
              <Button variant="destructive" onClick={() => decide("reject")} disabled={busy !== null || readOnly}>
                <ThumbsDown />
                Reject
              </Button>
              <Button variant="outline" onClick={() => decide("escalate")} disabled={busy !== null || readOnly}>
                <ArrowUpRight />
                Escalate
              </Button>
              <Button
                variant="secondary"
                onClick={replay}
                disabled={busy !== null || !sent[step.action_id]}
                title={sent[step.action_id] ? "resend the identical body" : "execute once first"}
              >
                <Repeat />
                Test Idempotent Replay
              </Button>
            </div>
            {sent[step.action_id] && (
              <code className="block truncate text-xs text-muted-foreground">
                {JSON.stringify(sent[step.action_id])}
              </code>
            )}
          </CardContent>
        </Card>
      )}

      <SagaResult incident={incident} />

      {/* ------------------------------------------------------------ responses */}
      {log.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Responses</CardTitle>
            <CardDescription>Newest first. Refusals keep the prior state and are written to history.</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {log.map((e) => (
              <div key={e.id} className="flex flex-col gap-1">
                <span className="text-xs text-muted-foreground">{e.label}</span>
                <ResultView res={e.res} />
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* ------------------------------------------------------------ verify + close */}
      <VerifyClose incident={incident} role={role} busy={busy} call={call} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------- response rendering

function ResultView({ res }: { res: ApiResult<JsonObject> }) {
  if (!res.ok) return <ApiErrorAlert error={res.error} />;
  const b = res.data;
  const replayed = b.replayed === true;
  const status = (b.current_status ?? b.status) as Status | undefined;
  const result = typeof b.result === "string" ? b.result : typeof b.decision === "string" ? b.decision : null;
  const failed = result === "failed";

  return (
    <Alert
      className={cn(
        replayed
          ? "border-border bg-muted/40"
          : failed
            ? "border-warn/30 bg-warn/10"
            : "border-leaf/30 bg-leaf/10",
      )}
    >
      {replayed ? <Repeat /> : <CheckCircle2 />}
      <AlertTitle className="flex flex-wrap items-center gap-2">
        <span className="font-mono">{res.status}</span>
        {replayed ? (
          <Badge variant="outline" className="border-border text-muted-foreground">
            replayed: true — side effect not applied again
          </Badge>
        ) : (
          <Badge variant="outline" className="text-muted-foreground">
            replayed: false
          </Badge>
        )}
        {result && <span className="font-mono">{result}</span>}
        {b.dry_run === true && <Badge variant="outline">dry run</Badge>}
        {status && STATUS_CLASS[status] && (
          <Badge variant="outline" className={STATUS_CLASS[status]}>
            {status}
          </Badge>
        )}
      </AlertTitle>
      <AlertDescription className="space-y-1">
        {typeof b.plan_id === "string" && (
          <p className="font-mono text-xs">
            {b.plan_id} · {Array.isArray(b.steps) ? `${b.steps.length} steps` : ""}
          </p>
        )}
        {typeof b.action_id === "string" && <p className="font-mono text-xs">action {b.action_id}</p>}
        {typeof b.next_rung === "string" && (
          <p className="text-xs">
            Next rung: <span className="font-mono text-foreground">{b.next_rung}</span>
          </p>
        )}
        {b.outcome !== undefined && (
          <pre className="max-h-40 overflow-auto rounded-md bg-background/60 p-2 font-mono text-xs">
            {JSON.stringify(b.outcome, null, 2)}
          </pre>
        )}
      </AlertDescription>
    </Alert>
  );
}

// ------------------------------------------------------------------------------------------- verification + closure

function VerifyClose({ incident, role, busy, call }: {
  incident: IncidentDetail;
  role: Role;
  busy: string | null;
  call: (label: string, run: () => Promise<ApiResult<JsonObject>>) => Promise<ApiResult<JsonObject>>;
}) {
  const [causeRemoved, setCauseRemoved] = useState(true);
  const [symptomResolved, setSymptomResolved] = useState(true);
  const [liveValue, setLiveValue] = useState("");
  const [postBurn, setPostBurn] = useState("");
  const [recovery, setRecovery] = useState("");

  const measured = liveValue.trim() !== "" || postBurn.trim() !== "";
  const burnNumber = postBurn.trim() === "" ? undefined : Number(postBurn);
  const burnInvalid = burnNumber !== undefined && (Number.isNaN(burnNumber) || burnNumber < 0);
  const v = incident.verification;
  const c = incident.closure;

  function verify() {
    const body: JsonObject = { actor: role };
    if (measured) {
      if (liveValue.trim()) body.live_value = liveValue.trim();
      if (burnNumber !== undefined) body.post_burn_rate = burnNumber;
    } else {
      body.cause_removed = causeRemoved;
      body.symptom_resolved = symptomResolved;
    }
    void call("Record verification", () => api.verify(incident.id, body));
  }

  function close() {
    void call("Close incident", () => api.close(incident.id, { actor: role, recovery: recovery.trim() }));
  }

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <ShieldCheck className="size-4" aria-hidden />
            Verification
          </CardTitle>
          <CardDescription>
            Both <span className="font-mono">cause_removed</span> and <span className="font-mono">symptom_resolved</span>{" "}
            must hold. Only accepted while <span className="font-mono">VERIFYING</span>.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-6 text-xs">
            <label className="flex items-center gap-2">
              <Switch checked={causeRemoved} onCheckedChange={setCauseRemoved} disabled={measured} aria-label="cause_removed" />
              <span className="font-mono">cause_removed</span>
            </label>
            <label className="flex items-center gap-2">
              <Switch
                checked={symptomResolved}
                onCheckedChange={setSymptomResolved}
                disabled={measured}
                aria-label="symptom_resolved"
              />
              <span className="font-mono">symptom_resolved</span>
            </label>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-xs text-muted-foreground">
              or measured: live_value of the field
              <Input className="font-mono" value={liveValue} onChange={(e) => setLiveValue(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted-foreground">
              post_burn_rate (×)
              <Input
                className="font-mono"
                inputMode="decimal"
                value={postBurn}
                onChange={(e) => setPostBurn(e.target.value)}
                aria-invalid={burnInvalid}
              />
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={verify} disabled={busy !== null || burnInvalid}>
              <ShieldCheck />
              Record Verification
            </Button>
            {measured && <span className="text-xs text-muted-foreground">sending measured values; switches ignored</span>}
          </div>
          <p className="text-xs text-muted-foreground">
            On record:{" "}
            {v ? (
              <span className="font-mono text-foreground">
                cause_removed={String(v.cause_removed)} · symptom_resolved={String(v.symptom_resolved)} · {v.actor} ·{" "}
                {v.at_display}
              </span>
            ) : (
              "none"
            )}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2">
            Close incident
            <Badge variant="outline" className={STATUS_CLASS[incident.status]}>
              {incident.status}
            </Badge>
          </CardTitle>
          <CardDescription>
            RESOLVED only from VERIFYING with a verified recovery; otherwise 409 VERIFICATION_REQUIRED.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            Recovery summary
            <Input value={recovery} onChange={(e) => setRecovery(e.target.value)} placeholder="what restored service" />
          </label>
          <div>
            <Button
              variant="secondary"
              onClick={close}
              disabled={busy !== null || !recovery.trim() || incident.status === "RESOLVED"}
              title={incident.status !== "VERIFYING" ? "API will refuse unless VERIFYING with a verified recovery" : undefined}
            >
              <CheckCircle2 />
              Close Incident
            </Button>
          </div>
          {c ? (
            <p className="text-xs text-muted-foreground">
              Closed by <span className="font-mono text-foreground">{c.actor}</span> at {c.at_display}: {c.recovery} ·
              budget consumed <span className="font-mono text-foreground">{pct(c.budget_consumed, 2)}</span>
            </p>
          ) : (
            <p className="text-xs text-muted-foreground">
              Error budget consumed so far{" "}
              <span className="font-mono text-foreground">{pct(incident.error_budget_consumed, 2)}</span>
              {incident.indicator && <> · burn {burn(incident.indicator.primary.burn_rate)}</>}
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
