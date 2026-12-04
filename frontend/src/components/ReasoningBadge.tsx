"use client";

// Which reasoning adapter explained this incident (backend ReasoningRecord: adapter, accepted, degraded, summary,
// evidence, guardrail_layer, rejection). Green = live LLM accepted, amber = LLM failed and rules took over,
// slate = rules adapter by configuration.
import { memo } from "react";

import { Badge } from "@/components/ui/badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { TONE } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { JsonObject } from "@/types/ops";

type Mode = "llm" | "fallback" | "rules";

interface ReasoningView {
  mode: Mode;
  label: string;
  adapter: string;
  reason: string;
}

function str(v: unknown): string {
  return typeof v === "string" ? v : "";
}

export function readReasoning(reasoning: JsonObject | null | undefined): ReasoningView | null {
  if (!reasoning || typeof reasoning !== "object") return null;
  const adapter = str(reasoning.adapter);
  const degraded = reasoning.degraded === true;
  const reason = str(reasoning.rejection) || (degraded ? str(reasoning.summary) : "");
  if (degraded) return { mode: "fallback", label: "Fallback · Rules", adapter, reason };
  if (adapter.toLowerCase().startsWith("llm")) return { mode: "llm", label: `AI · ${adapter}`, adapter, reason };
  return { mode: "rules", label: "Rules", adapter, reason };
}

const MODE_CLASS: Record<Mode, string> = {
  llm: cn(TONE.leaf, "border-emerald-500/50 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"),
  fallback: cn(TONE.warn, "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300"),
  rules: cn(TONE.neutral, "border-slate-400/50 bg-slate-500/10 text-slate-700 dark:text-slate-300"),
};

const DOT_CLASS: Record<Mode, string> = {
  llm: "bg-emerald-500",
  fallback: "bg-amber-500",
  rules: "bg-slate-400",
};

function ReasoningBadge({
  reasoning,
  showNote = false,
  className,
}: {
  reasoning: JsonObject | null | undefined;
  /** Also print the fallback diagnostic inline (one truncated line), not only in the tooltip. */
  showNote?: boolean;
  className?: string;
}) {
  const view = readReasoning(reasoning);
  if (!view) return null;
  const tip =
    view.mode === "fallback"
      ? `LLM reasoning unavailable; rules adapter answered.${view.reason ? ` Reason: ${view.reason}` : ""}`
      : view.mode === "llm"
        ? `Explanation generated live by ${view.adapter} and accepted by the output guard.`
        : `Deterministic rules adapter${view.adapter ? ` (${view.adapter})` : ""}.`;

  return (
    <span className={cn("inline-flex min-w-0 items-center gap-2", className)}>
      <Tooltip>
        <TooltipTrigger render={<span className="inline-flex cursor-default" />}>
          <Badge variant="outline" className={cn("gap-1.5 rounded-full font-mono", MODE_CLASS[view.mode])}>
            <span className={cn("size-1.5 rounded-full", DOT_CLASS[view.mode])} aria-hidden />
            {view.label}
          </Badge>
        </TooltipTrigger>
        <TooltipContent className="max-w-sm break-words">{tip}</TooltipContent>
      </Tooltip>
      {showNote && view.mode === "fallback" && view.reason && (
        <span className="min-w-0 truncate font-mono text-xs text-amber-700 dark:text-amber-300" title={view.reason}>
          {view.reason}
        </span>
      )}
    </span>
  );
}

export default memo(ReasoningBadge);
