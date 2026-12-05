"use client";

// Platform watching itself (14B / R13 / R17) from GET /platform/observability. The console page owns the poll and
// passes the latest answer in; this sheet only renders it. Alert thresholds come from config/agent.yaml `platform:`.
import type { ReactNode } from "react";
import { HeartPulse, RefreshCw } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { TONE, num, pct } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ApiError, PlatformObservability, QualityGap } from "@/types/ops";

interface PlatformHealthSheetProps {
  data: PlatformObservability | null;
  error: ApiError | null;
  instance?: string;
  dbStatus?: string;
  apiBase: string;
  onRefresh: () => void;
}

const GAP_TONE: Record<string, string> = { critical: TONE.bad, warning: TONE.warn, info: TONE.neutral };

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 py-1">
      <span className="text-xs text-faint">{label}</span>
      <span className="text-right font-mono text-xs">{children}</span>
    </div>
  );
}

function okBadge(ok: boolean | null | undefined, yes: string, no: string) {
  if (ok === null || ok === undefined) return <Badge variant="outline" className={TONE.neutral}>unknown</Badge>;
  return (
    <Badge variant="outline" className={ok ? TONE.leaf : TONE.bad}>
      {ok ? yes : no}
    </Badge>
  );
}

function seconds(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${num(value, 1)} s`;
}

export function GapRows({ gaps }: { gaps: QualityGap[] }) {
  if (gaps.length === 0) return <p className="text-xs text-muted-foreground">No telemetry quality gaps.</p>;
  return (
    <ul className="flex flex-col gap-2">
      {gaps.map((g, i) => (
        <li key={`${g.kind}-${i}`} className="flex flex-col gap-1 rounded-md border border-border p-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className={GAP_TONE[g.severity] ?? TONE.neutral}>
              {g.severity}
            </Badge>
            <span className="font-mono text-xs">{g.kind}</span>
            <span className="font-mono text-xs text-faint">{g.signal}</span>
            {g.trace_ids.length > 0 && (
              <span className="ml-auto font-mono text-xs text-faint">{g.trace_ids.length} trace(s)</span>
            )}
          </div>
          <p className="text-xs text-muted-foreground">{g.detail}</p>
        </li>
      ))}
    </ul>
  );
}

export default function PlatformHealthSheet({ data, error, instance, dbStatus, apiBase, onRefresh }: PlatformHealthSheetProps) {
  const firing = data?.firing.length ?? 0;
  const sli = data?.platform_sli;
  const dot =
    firing > 0 || (dbStatus && dbStatus !== "up")
      ? "bg-bad"
      : data?.degraded_mode
        ? "bg-warn"
        : data && !error
          ? "bg-leaf"
          : "bg-faint";

  return (
    <Sheet>
      <SheetTrigger
        render={<Button size="sm" variant="outline" className={cn(firing > 0 && "border-bad/60")} />}
        aria-label={firing > 0 ? `Platform health: ${firing} alert(s) firing` : "Platform health"}
        title={instance ? `Served by ${instance} via ${apiBase}` : "Platform health"}
      >
        <span className={cn("size-1.5 rounded-full", dot)} aria-hidden />
        <HeartPulse className={cn("size-4", firing > 0 ? "text-bad" : data?.degraded_mode ? "text-warn" : "")} aria-hidden />
        Platform
        {firing > 0 && <span className="rounded-full bg-bad-fill px-1.5 font-mono text-[10px] leading-4 text-white">{firing}</span>}
      </SheetTrigger>
      <SheetContent side="right" className="w-full overflow-y-auto data-[side=right]:sm:max-w-2xl">
        <SheetHeader>
          <SheetTitle>Platform health</SheetTitle>
          <SheetDescription>
            Live platform status{data ? ` · ${data.instance_id} · ${data.generated_at_display}` : ""}
          </SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-5 px-4 pb-4">
          <div>
            <Button size="sm" variant="ghost" onClick={onRefresh}>
              <RefreshCw className="size-4" aria-hidden />
              Refresh
            </Button>
          </div>
          {error && <ApiErrorAlert error={error} />}
          {!data && !error && <Skeleton className="h-48 w-full" />}

          {data && (
            <>
              {data.degraded_mode && (
                <div role="alert" className="rounded-md border border-warn/60 px-3 py-2 text-xs text-warn">
                  {data.degraded_label ?? "DEGRADED (read-only)"}
                </div>
              )}

              <section className="flex flex-col">
                <h3 className="mb-1 text-sm font-medium">Runtime</h3>
                <Row label="instance_id">{data.instance_id}</Row>
                <Row label="storage">{data.storage}</Row>
                <Row label="db">{okBadge(data.db.ok, "up", "down")}</Row>
                <Row label="worker_alive">
                  {okBadge(data.worker_alive, "alive", "stalled")}{" "}
                  <span className="text-faint">heartbeat {seconds(data.worker_heartbeat_age_seconds)} ago</span>
                </Row>
                <Row label="queue_depth">
                  {data.queue_depth ?? "—"}{" "}
                  <span className="text-faint">oldest {seconds(data.queue_oldest_age_seconds)}</span>
                </Row>
                {data.queue && (
                  <Row label="queue">
                    pending {data.queue.pending} · running {data.queue.running} · failed {data.queue.failed} · done{" "}
                    {data.queue.done}
                  </Row>
                )}
                <Row label="open incidents">{data.open_incidents}</Row>
              </section>

              <Separator />

              <section className="flex flex-col">
                <h3 className="mb-1 text-sm font-medium">Self-telemetry (R13)</h3>
                <Row label="platform_sli">
                  {sli?.sli === null || sli?.sli === undefined ? "no events yet" : pct(sli.sli, 3)}{" "}
                  <span className="text-faint">
                    objective {sli ? pct(sli.objective, 2) : "—"} · {sli?.good ?? 0}/{sli?.total ?? 0}
                  </span>
                </Row>
                <Row label="SLO met">{okBadge(sli?.met, "met", "breached")}</Row>
                <Row label="error budget remaining">{sli ? pct(sli.error_budget_remaining, 1) : "—"}</Row>
                <Row label="dead_mans_switch_ok">
                  {okBadge(data.dead_mans_switch_ok, "beating", "stale")}{" "}
                  <span className="text-faint">{seconds(data.dead_mans_switch.heartbeat_age_seconds)} ago</span>
                </Row>
                <Row label="telemetry_adapter">{data.telemetry_adapter}</Row>
                <Row label="telemetry">{data.telemetry.label}</Row>
              </section>

              <Separator />

              <section className="flex flex-col gap-2">
                <h3 className="text-sm font-medium">
                  Platform alerts (14B){" "}
                  <span className="font-mono text-xs text-faint">
                    {firing} firing / {data.alerts.length}
                  </span>
                </h3>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Alert</TableHead>
                      <TableHead>State</TableHead>
                      <TableHead>Since (BST)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.alerts.map((a) => (
                      <TableRow key={a.id}>
                        <TableCell className="whitespace-normal">
                          <div className="flex flex-col gap-0.5">
                            <span className="text-xs">{a.name}</span>
                            <span className="font-mono text-[11px] text-faint">{a.id} · {a.window}</span>
                            <span className="text-[11px] text-muted-foreground">{a.condition}</span>
                          </div>
                        </TableCell>
                        <TableCell>
                          <Badge variant="outline" className={a.state === "firing" ? TONE.bad : TONE.leaf}>
                            {a.state}
                          </Badge>
                          {a.evidence.length > 0 && (
                            <span className="ml-1 font-mono text-[11px] text-faint">{a.evidence.length} ev</span>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">{a.since_display ?? "—"}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </section>

              {data.telemetry_quality_gaps.length > 0 && (
                <>
                  <Separator />
                  <section className="flex flex-col gap-2">
                    <h3 className="text-sm font-medium">Pipeline gaps</h3>
                    <GapRows gaps={data.telemetry_quality_gaps} />
                  </section>
                </>
              )}
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
