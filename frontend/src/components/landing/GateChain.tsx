// Signature of the landing page: the safety gate as 8 numbered mono chips.
// Order mirrors backend/core/engines/safety_chain.py and is carried by the numbers, so wrapping never
// leaves a dangling connector. Only a guard that refuses gets a colour.
import { cn } from "@/lib/utils";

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

export type Guard = (typeof GUARDS)[number];

interface GateChainProps {
  /** Guard that refuses the action, shown in the bad colour. Others stay neutral. */
  refused?: Guard;
  /** grid: two even columns, 01–04 then 05–08. row: chips sized to content, wrapping. */
  layout?: "grid" | "row";
  className?: string;
}

export default function GateChain({ refused, layout = "row", className }: GateChainProps) {
  return (
    <ol
      className={cn(
        "font-mono text-xs",
        // two even columns keep every guard name whole inside the hero card; order reads down then across
        layout === "grid" ? "grid grid-flow-col grid-cols-2 grid-rows-4 gap-2" : "flex flex-wrap gap-2",
        className,
      )}
      aria-label="Safety gate order"
    >
      {GUARDS.map((g, i) => {
        const isRefused = g === refused;
        return (
          <li key={g} className="min-w-0">
            <span
              className={cn(
                "flex h-7 min-w-0 items-center gap-2 rounded-md border px-2",
                isRefused ? "border-bad/40 bg-bad/5 text-bad" : "border-border text-muted-foreground",
              )}
            >
              <span className={cn("tabular-nums", isRefused ? "text-bad/70" : "text-faint")}>
                {String(i + 1).padStart(2, "0")}
              </span>
              <span className="truncate">{g}</span>
              {isRefused && (
                <span className="ml-auto size-1.5 shrink-0 rounded-full bg-bad" aria-hidden />
              )}
              {isRefused && <span className="sr-only"> (refused)</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
