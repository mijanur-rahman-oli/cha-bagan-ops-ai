"use client";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { ApiError, GuardRefusal } from "@/types/ops";

const GUARD_CLASS: Record<string, string> = {
  human_recency: "border-orange-500/40 bg-orange-500/15 text-orange-300",
  self_heal_ownership: "border-violet-500/40 bg-violet-500/15 text-violet-300",
  approval: "border-fuchsia-500/40 bg-fuchsia-500/15 text-fuchsia-300",
};

/** Keys rendered explicitly; anything else in `extra` is listed generically. */
const SHOWN = new Set(["refusals", "refused_by", "current_status", "autonomy", "next_rung", "required_roles", "missing_kinds"]);

function show(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

export function guardClass(guard: string): string {
  return GUARD_CLASS[guard] ?? "border-red-500/40 bg-red-500/15 text-red-300";
}

/** Structured rendering of a backend {error, message, detail, ...extra} body. */
export default function ApiErrorAlert({ error, className }: { error: ApiError; className?: string }) {
  const x = error.extra;
  const refusals = Array.isArray(x.refusals) ? (x.refusals as GuardRefusal[]) : [];
  const rest = Object.entries(x).filter(([k]) => !SHOWN.has(k));

  return (
    <Alert variant="destructive" className={cn("border-red-500/40", className)}>
      <AlertTitle className="flex flex-wrap items-center gap-2">
        <span className="font-mono">
          {error.status ? `${error.status} ` : ""}
          {error.error}
        </span>
        {typeof x.refused_by === "string" && (
          <Badge variant="outline" className={guardClass(x.refused_by)}>
            refused_by {x.refused_by}
          </Badge>
        )}
        {typeof x.current_status === "string" && (
          <Badge variant="outline" className="font-mono">
            status kept: {x.current_status}
          </Badge>
        )}
        {typeof x.autonomy === "string" && (
          <Badge variant="outline" className="font-mono">
            {x.autonomy}
          </Badge>
        )}
      </AlertTitle>
      <AlertDescription className="space-y-2">
        <p className="text-foreground">{error.message}</p>
        {error.detail && <p className="text-xs">{error.detail}</p>}

        {refusals.length > 0 && (
          <ul className="space-y-2">
            {refusals.map((r, i) => {
              const data = Object.entries(r).filter(([k]) => k !== "guard" && k !== "reason");
              return (
                <li key={`${r.guard}-${i}`} className="rounded-md border border-border bg-background/40 p-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="outline" className={cn("font-mono", guardClass(r.guard))}>
                      {r.guard}
                    </Badge>
                    <span className="text-xs text-foreground">{r.reason}</span>
                  </div>
                  {data.length > 0 && (
                    <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 font-mono text-[11px]">
                      {data.map(([k, v]) => (
                        <div key={k} className="contents">
                          <dt className="text-muted-foreground">{k}</dt>
                          <dd className="break-all">{show(v)}</dd>
                        </div>
                      ))}
                    </dl>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        {Array.isArray(x.required_roles) && (
          <p className="text-xs">
            Requires one of: <span className="font-mono text-foreground">{(x.required_roles as string[]).join(", ")}</span>
          </p>
        )}
        {Array.isArray(x.missing_kinds) && (
          <p className="text-xs">
            Missing evidence: <span className="font-mono text-amber-300">{(x.missing_kinds as string[]).join(", ")}</span>
          </p>
        )}
        {typeof x.next_rung === "string" && (
          <p className="text-xs">
            Next rung: <span className="font-mono text-foreground">{x.next_rung}</span>
          </p>
        )}
        {rest.length > 0 && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 font-mono text-[11px]">
            {rest.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-muted-foreground">{k}</dt>
                <dd className="break-all">{show(v)}</dd>
              </div>
            ))}
          </dl>
        )}
      </AlertDescription>
    </Alert>
  );
}
