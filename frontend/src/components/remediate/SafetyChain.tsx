"use client";

import { Check, CircleDashed, Minus, ShieldCheck, X } from "lucide-react";

import { guardReport, type GuardState } from "@/components/remediate/rollbackState";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { IncidentDetail, PlanStep } from "@/types/ops";

const PILL: Record<GuardState["state"], string> = {
  pass: "border-leaf/30 bg-leaf/10 text-leaf",
  fail: "border-bad/40 bg-bad/10 text-bad",
  skipped: "border-border text-muted-foreground",
  unknown: "border-dashed border-border text-faint",
};

const ICON = { pass: Check, fail: X, skipped: Minus, unknown: CircleDashed } as const;

export default function SafetyChain({ incident, step }: { incident: IncidentDetail; step: PlanStep }) {
  const header = (
    <span className="flex items-center gap-2 text-xs font-medium">
      <ShieldCheck className="size-3.5" aria-hidden />
      Safety Chain guards (code, outside the LLM)
    </span>
  );
  if (step.rung === "escalate") {
    return (
      <div className="flex flex-col gap-1">
        {header}
        <p className="text-xs text-muted-foreground">Gate not applied: escalation only hands the incident to a human.</p>
      </div>
    );
  }
  const report = guardReport(incident, step.action_id);
  const failed = report.guards.filter((g) => g.state === "fail");
  return (
    <div className="flex flex-col gap-2">
      {header}
      <div className="flex flex-wrap gap-1">
        {report.guards.map((g) => {
          const Icon = ICON[g.state];
          return (
            <Badge key={g.guard} variant="outline" title={g.reason} className={cn("font-mono text-xs", PILL[g.state])}>
              <Icon className="size-3" />
              {g.guard}
              {g.state === "skipped" && " (dry run)"}
            </Badge>
          );
        })}
      </div>
      <p className="text-xs text-muted-foreground">{report.source}</p>
      {failed.length > 0 && (
        <ul className="flex flex-col gap-1 text-xs text-bad">
          {failed.map((g) => (
            <li key={g.guard}>
              <span className="font-mono">{g.guard}</span>: {g.reason}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
