// Pure read-side helpers for the Remediate tab. Everything is derived from GET /incidents/{id} (history, plans,
// verification), so the view survives tab switches and reloads.
import type { HistoryEvent, IncidentDetail, JsonObject, RecoveryPlan, Role } from "@/types/ops";

/** Safety chain order (core/engines/safety_chain.py GUARD_ORDER). Every guard reports on each evaluation. */
export const GUARDS = [
  "human_recency",
  "emergency_change",
  "self_heal_ownership",
  "sync_window",
  "idempotency",
  "blast_radius",
  "autonomy_level",
  "approval",
] as const;

export type Approvals = Record<string, { decision: string; actor: string; role: string }>;

/** Latest approval decision per action_id, read from the incident's audit history. */
export function approvalsFrom(incident: IncidentDetail): Approvals {
  const out: Approvals = {};
  for (const e of incident.history) {
    if (e.event_type !== "approval_granted" && e.event_type !== "approval_rejected") continue;
    const actionId = e.data.action_id;
    if (typeof actionId !== "string") continue;
    out[actionId] = {
      decision: e.event_type === "approval_granted" ? "approved" : "rejected",
      actor: e.actor,
      role: String(e.data.role ?? ""),
    };
  }
  return out;
}

export function asObject(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as JsonObject) : null;
}

// ------------------------------------------------------------------------------------------- safety chain

export interface GuardState {
  guard: string;
  state: "pass" | "fail" | "skipped" | "unknown";
  reason: string;
}

export interface GuardReport {
  guards: GuardState[];
  source: string;
}

const GATE_EVENTS = new Set(["action_refused", "action_dry_run", "action_executed", "action_failed"]);

/** Guard verdicts for one action, from its latest gate evaluation on record. No event means no green pill. */
export function guardReport(incident: IncidentDetail, actionId: string): GuardReport {
  let last: HistoryEvent | undefined;
  for (const e of incident.history) {
    if (GATE_EVENTS.has(e.event_type) && e.data.action_id === actionId) last = e;
  }
  if (!last) {
    return {
      guards: GUARDS.map((guard) => ({ guard, state: "unknown", reason: "not evaluated yet" })),
      source: "Not evaluated yet. Run a safety check (dry run) or execute.",
    };
  }
  if (last.event_type === "action_refused") {
    const refusals = Array.isArray(last.data.refusals) ? (last.data.refusals as JsonObject[]) : [];
    const failed = new Map(refusals.map((r) => [String(r.guard), String(r.reason)]));
    return {
      guards: GUARDS.map((guard) => {
        const reason = failed.get(guard);
        return reason === undefined ? { guard, state: "pass", reason: "passed" } : { guard, state: "fail", reason };
      }),
      source: `Refused: ${failed.size} of ${GUARDS.length} guards failed. Prior state retained.`,
    };
  }
  const dryRun = last.event_type === "action_dry_run";
  return {
    guards: GUARDS.map((guard) =>
      dryRun && guard === "approval"
        ? { guard, state: "skipped", reason: "a dry run needs no approval" }
        : { guard, state: "pass", reason: "passed" },
    ),
    source: dryRun
      ? "Dry run passed the gate. Approval is checked on real execution."
      : "The gate allowed this execution.",
  };
}

// ------------------------------------------------------------------------------------------- execution + stage

/** Latest real remediation attempt (escalations are not remediations). */
export function latestExecution(history: HistoryEvent[]): HistoryEvent | null {
  for (let i = history.length - 1; i >= 0; i--) {
    const e = history[i];
    if ((e.event_type === "action_executed" || e.event_type === "action_failed") && e.data.rung !== "escalate") {
      return e;
    }
  }
  return null;
}

export const STAGES = ["Pending Plan", "Awaiting Approval", "Rollback Executed", "Verified", "Closed"] as const;

export interface Stage {
  index: number;
  label: string;
  tone: "leaf" | "warn" | "bad";
  note: string;
}

export function rollbackStage(incident: IncidentDetail, plan: RecoveryPlan | null): Stage {
  const exec = latestExecution(incident.history);
  const rung = String(exec?.data.rung ?? "");
  const gitops = asObject(asObject(exec?.data.response)?.outcome)?.channel === "gitops";
  const executedLabel = !exec
    ? "Rollback Executed"
    : rung === "roll_back"
      ? `Rollback Executed${gitops ? " (GitOps PR)" : ""}`
      : `Action Executed (${rung})`;

  if (incident.status === "RESOLVED") return { index: 4, label: "Closed", tone: "leaf", note: "incident resolved" };
  if (exec?.event_type === "action_executed") {
    const v = incident.verification;
    if (v?.cause_removed && v.symptom_resolved && new Date(v.at) >= new Date(exec.timestamp)) {
      return { index: 3, label: "Verified", tone: "leaf", note: "cause removed and symptom resolved; ready to close" };
    }
    if (incident.status === "VERIFYING") {
      return { index: 2, label: executedLabel, tone: "leaf", note: "ready for verification" };
    }
  }
  if (incident.status === "ESCALATED") {
    return {
      index: exec ? 2 : 1,
      label: exec?.event_type === "action_failed" ? "Rollback Failed: Escalated" : "Escalated",
      tone: "bad",
      note: "a human owns this incident",
    };
  }
  if (!plan) return { index: 0, label: "Pending Plan", tone: "warn", note: "generate a recovery plan" };
  const approvals = approvalsFrom(incident);
  const step = plan.steps.find((s) => s.recommended) ?? plan.steps[0];
  const decision = step ? approvals[step.action_id]?.decision : undefined;
  if (decision === "rejected") return { index: 1, label: "Approval Rejected", tone: "bad", note: step.action_id };
  return {
    index: 1,
    label: "Awaiting Approval",
    tone: "warn",
    note: decision === "approved" ? "approved, ready to execute" : step && !step.needs_approval ? "no approval needed" : "",
  };
}

// ------------------------------------------------------------------------------------------- roles

export const READ_ONLY_ROLE: Role = "engineering-manager";
