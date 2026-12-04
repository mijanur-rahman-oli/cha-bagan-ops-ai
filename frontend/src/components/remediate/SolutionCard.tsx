"use client";

import { ChevronRight, Lock, Wrench } from "lucide-react";

import { READ_ONLY_ROLE, STAGES, approvalsFrom, rollbackStage } from "@/components/remediate/rollbackState";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { TONE } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { Attribution, IncidentDetail, RecoveryPlan, Role } from "@/types/ops";

function Code({ children }: { children: string }) {
  return <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[0.9em]">{children}</code>;
}

/** The agent's fix in one sentence. The channel is only claimed once a plan step states it. */
function Headline({ attribution: a, plan }: { attribution: Attribution | null; plan: RecoveryPlan | null }) {
  const step = plan?.steps.find((s) => s.recommended) ?? plan?.steps[0];
  if (step) {
    const via = step.channel === "gitops" ? "via GitOps PR" : "on the cluster channel";
    return (
      <p className="text-lg font-medium text-balance">
        {step.rung === "roll_back" ? (
          <>
            Revert <Code>{step.target}</Code> {via}
          </>
        ) : step.rung === "escalate" ? (
          <>
            Escalate <Code>{step.target}</Code> to a human
          </>
        ) : (
          <>
            Apply <Code>{step.rung}</Code> to <Code>{step.target}</Code> {via}
          </>
        )}
      </p>
    );
  }
  if (!a || a.decision !== "ATTRIBUTED" || !a.object_kind || !a.object_name) {
    return (
      <p className="text-lg font-medium text-balance text-warn">
        No rollback recommended: the cause is not attributed. A human must confirm or override it in Attribute.
      </p>
    );
  }
  const target = `${a.object_kind}/${a.object_name}`;
  return (
    <p className="text-lg font-medium text-balance">
      {a.previous_value === null ? (
        <>
          No previous value to revert for <Code>{target}</Code>. Generate a plan to walk the recovery ladder.
        </>
      ) : (
        <>
          Revert <Code>{target}</Code> field <Code>{a.field ?? "?"}</Code>. Generate a plan to confirm the channel.
        </>
      )}
    </p>
  );
}

function DiffRows({ field, current, previous }: { field: string; current: string | null; previous: string | null }) {
  return (
    <div className="flex flex-col font-mono text-sm">
      <div className="break-all bg-bad/10 px-3 py-1 text-bad">
        - {field}: {current ?? "—"}
      </div>
      <div className="break-all bg-leaf/10 px-3 py-1 text-leaf">
        + {field}: {previous ?? "—"}
      </div>
    </div>
  );
}

function ConfigDiff({ attribution: a }: { attribution: Attribution }) {
  if (!a.object_kind || !a.object_name || !a.field) return null;
  const meta = [a.change_event, a.revision_id, a.change_author].filter(Boolean).join(" · ");
  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/50 px-3 py-1.5 text-xs">
        <span className="font-medium">
          Config Rollback Diff · <span className="font-mono">{a.object_kind}/{a.object_name}</span>
        </span>
        <span className="text-muted-foreground">- live now · + restored value</span>
      </div>
      <DiffRows field={a.field} current={a.current_value} previous={a.previous_value} />
      {a.co_changes.map((c) => (
        <div key={c.field} className="border-t border-border">
          <div className="px-3 pt-1 text-xs text-muted-foreground">co-change</div>
          <DiffRows field={c.field} current={c.current_value} previous={c.previous_value} />
        </div>
      ))}
      {meta && <div className="border-t border-border px-3 py-1.5 font-mono text-xs text-muted-foreground">{meta}</div>}
    </div>
  );
}

export default function SolutionCard({ incident, plan, role, onRoleChange }: {
  incident: IncidentDetail;
  plan: RecoveryPlan | null;
  role: Role;
  onRoleChange: (role: Role) => void;
}) {
  const stage = rollbackStage(incident, plan);
  const step = plan?.steps.find((s) => s.recommended) ?? plan?.steps[0];
  const approved = step ? approvalsFrom(incident)[step.action_id]?.decision === "approved" : false;
  const readOnly = role === READ_ONLY_ROLE;
  const cannotApprove = Boolean(step?.needs_approval && !approved && !step.approver_roles.includes(role));

  return (
    <Card className="border-leaf/40">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          <Wrench className="size-4 text-leaf" aria-hidden />
          Agent Solution &amp; Recommended Rollback
          <Badge variant="outline" className={TONE[stage.tone]}>
            {stage.label}
          </Badge>
        </CardTitle>
        {stage.note && <CardDescription>{stage.note}</CardDescription>}
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <Headline attribution={incident.attribution} plan={plan} />
        {incident.attribution && <ConfigDiff attribution={incident.attribution} />}

        <ol className="flex flex-wrap items-center gap-1" aria-label="Rollback status">
          {STAGES.map((name, i) => {
            const current = i === stage.index;
            return (
              <li key={name} className="flex items-center gap-1">
                {i > 0 && <ChevronRight className="size-3 text-faint" aria-hidden />}
                <span
                  aria-current={current ? "step" : undefined}
                  className={cn(
                    "rounded-full border px-2.5 py-1 text-xs",
                    current && stage.tone === "leaf" && "border-leaf/50 bg-leaf/10 font-medium text-leaf",
                    current && stage.tone === "warn" && "border-warn/50 bg-warn/10 font-medium text-warn",
                    current && stage.tone === "bad" && "border-bad/50 bg-bad/10 font-medium text-bad",
                    !current && i < stage.index && "border-border text-foreground",
                    !current && i > stage.index && "border-dashed border-border text-faint",
                  )}
                >
                  {current ? stage.label : name}
                </span>
              </li>
            );
          })}
        </ol>

        {(readOnly || cannotApprove) && (
          <div className="flex flex-wrap items-center gap-3 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-xs">
            <Lock className="size-3.5 text-warn" aria-hidden />
            <span>
              {readOnly
                ? "Engineering manager is read-only here."
                : `Role ${role} cannot approve this action (allowed: ${step?.approver_roles.join(", ")}).`}
            </span>
            <Button size="sm" onClick={() => onRoleChange("sre-oncall")}>
              Switch to SRE on-call
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
