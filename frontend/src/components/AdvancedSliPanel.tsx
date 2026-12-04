"use client";

// Part II (R8) SLI detail for scenarios I–Q: 72 h counter evaluation from indicator.advanced
// (core/engines/advanced_slo.py AdvancedIndicator). Shows availability windows, latency SLI per route,
// per-merchant SLI (a merchant can fail 100% while the aggregate looks fine), scrape gaps and counter resets.
import { Badge } from "@/components/ui/badge";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { TONE, burn, num, pct } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { AdvancedIndicator, LatencyRoute, LatencyWindow } from "@/types/ops";

function ms(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${num(value, 0)} ms`;
}

/** Worst (highest burn) window of a latency route; the row headline. */
function worstWindow(route: LatencyRoute): LatencyWindow | null {
  return route.windows.reduce<LatencyWindow | null>((w, x) => (!w || x.burn_rate > w.burn_rate ? x : w), null);
}

export default function AdvancedSliPanel({ advanced }: { advanced: AdvancedIndicator }) {
  const flaggedMerchants = advanced.merchants.filter((m) => m.flagged);
  const activeGaps = advanced.no_data_alerts.filter((n) => n.active).length;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Part II SLI · 72 h counters</CardTitle>
        <CardDescription>
          Edge <span className="font-mono">{advanced.edge}</span> · {advanced.budgeting_method} ·{" "}
          {advanced.window_start_display} → {advanced.window_end_display} · {num(advanced.points)} points @{" "}
          {advanced.step_seconds}s
        </CardDescription>
        <CardAction className="flex flex-wrap gap-1">
          <Badge variant="outline" className={advanced.availability_firing ? TONE.bad : TONE.leaf}>
            availability {advanced.availability_firing ? "firing" : "ok"}
          </Badge>
          <Badge variant="outline" className={advanced.latency_firing_routes.length ? TONE.bad : TONE.leaf}>
            latency {advanced.latency_firing_routes.length ? `${advanced.latency_firing_routes.length} firing` : "ok"}
          </Badge>
          {flaggedMerchants.length > 0 && (
            <Badge variant="outline" className={TONE.bad}>
              {flaggedMerchants.length} merchant alert{flaggedMerchants.length === 1 ? "" : "s"}
            </Badge>
          )}
          {advanced.no_data_alerts.length > 0 && (
            <Badge variant="outline" className={activeGaps ? TONE.warn : TONE.neutral}>
              {advanced.no_data_alerts.length} scrape gap{advanced.no_data_alerts.length === 1 ? "" : "s"}
            </Badge>
          )}
        </CardAction>
      </CardHeader>

      <CardContent className="flex flex-col gap-6">
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-medium">
            Availability windows{" "}
            {advanced.firing_tiers.length > 0 && (
              <span className="font-mono text-xs text-faint">firing tiers {advanced.firing_tiers.join(", ")}</span>
            )}
          </h3>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Window</TableHead>
                <TableHead className="text-right">Errors / total</TableHead>
                <TableHead className="text-right">SLI</TableHead>
                <TableHead className="text-right">Burn</TableHead>
                <TableHead className="text-right">Coverage</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {advanced.availability.map((w) => (
                <TableRow key={w.window}>
                  <TableCell className="font-mono text-xs">{w.window}</TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {num(w.errors)} / {num(w.total)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">{pct(w.sli, 3)}</TableCell>
                  <TableCell className="text-right font-mono text-xs">{burn(w.burn_rate)}</TableCell>
                  <TableCell className={cn("text-right font-mono text-xs", w.coverage < 1 && "text-warn")}>
                    {pct(w.coverage, 1)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </section>

        {advanced.latency.length > 0 && (
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Latency SLI</h3>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Route</TableHead>
                  <TableHead className="text-right">Threshold</TableHead>
                  <TableHead className="text-right">Objective</TableHead>
                  <TableHead>Worst window</TableHead>
                  <TableHead className="text-right">p50 / p99</TableHead>
                  <TableHead className="text-right">Slow</TableHead>
                  <TableHead className="text-right">Burn</TableHead>
                  <TableHead>State</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {advanced.latency.map((r) => {
                  const w = worstWindow(r);
                  return (
                    <TableRow key={r.route}>
                      <TableCell className="font-mono text-xs">{r.route}</TableCell>
                      <TableCell className="text-right font-mono text-xs">{ms(r.threshold_ms)}</TableCell>
                      <TableCell className="text-right font-mono text-xs">{pct(r.objective, 2)}</TableCell>
                      <TableCell className="font-mono text-xs">{w?.window ?? "—"}</TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {ms(w?.p50_ms)} / {ms(w?.p99_ms)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">{pct(w?.slow_ratio, 2)}</TableCell>
                      <TableCell className="text-right font-mono text-xs">{burn(w?.burn_rate)}</TableCell>
                      <TableCell>
                        <Badge variant="outline" className={r.firing ? TONE.bad : TONE.leaf}>
                          {r.firing ? "firing" : "ok"}
                        </Badge>
                        {r.onset_display && <div className="mt-1 font-mono text-[11px] text-faint">since {r.onset_display}</div>}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </section>
        )}

        {advanced.merchants.length > 0 && (
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Per-merchant SLI</h3>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Merchant</TableHead>
                  <TableHead>Window</TableHead>
                  <TableHead className="text-right">Errors / total</TableHead>
                  <TableHead className="text-right">Error ratio</TableHead>
                  <TableHead className="text-right">Aggregate burn</TableHead>
                  <TableHead>State</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {advanced.merchants.map((m) => (
                  <TableRow key={`${m.merchant}-${m.window}`} className={cn(m.hidden_in_aggregate && "bg-bad/5")}>
                    <TableCell className="font-mono text-xs">{m.merchant}</TableCell>
                    <TableCell className="font-mono text-xs">{m.window}</TableCell>
                    <TableCell className="text-right font-mono text-xs">
                      {num(m.errors)} / {num(m.total)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs">{pct(m.error_ratio, 2)}</TableCell>
                    <TableCell className="text-right font-mono text-xs">{burn(m.aggregate_burn)}</TableCell>
                    <TableCell className="whitespace-normal">
                      <div className="flex flex-wrap gap-1">
                        <Badge variant="outline" className={m.flagged ? TONE.bad : TONE.leaf}>
                          {m.flagged ? "alert" : "ok"}
                        </Badge>
                        {m.hidden_in_aggregate && (
                          <Badge variant="outline" className={TONE.warn}>
                            hidden in aggregate
                          </Badge>
                        )}
                      </div>
                      {m.failing_since_display && (
                        <div className="mt-1 font-mono text-[11px] text-faint">since {m.failing_since_display}</div>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </section>
        )}

        {advanced.no_data_alerts.length > 0 && (
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Scrape gaps (no-data alerts)</h3>
            <ul className="flex flex-col gap-2">
              {advanced.no_data_alerts.map((n) => (
                <li key={`${n.alert}-${n.start}`} className="flex flex-col gap-1 rounded-md border border-border p-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="outline" className={n.active ? TONE.warn : TONE.neutral}>
                      {n.active ? "active" : "ended"}
                    </Badge>
                    <span className="font-mono text-xs">{n.alert}</span>
                    <span className="font-mono text-xs text-faint">
                      {n.start_display} → {n.end_display}
                    </span>
                    <span className="ml-auto font-mono text-xs text-faint">
                      {num(n.missing_points)} missing · {n.series_count} series
                    </span>
                  </div>
                  {n.note && <p className="text-xs text-muted-foreground">{n.note}</p>}
                </li>
              ))}
            </ul>
          </section>
        )}

        {(advanced.counter_resets.length > 0 || advanced.low_traffic.length > 0 || advanced.notes.length > 0) && (
          <section className="flex flex-col gap-1 text-xs text-muted-foreground">
            {advanced.counter_resets.length > 0 && (
              <p>
                {advanced.counter_resets.length} counter reset(s) handled: {advanced.counter_resets[0].handling}
              </p>
            )}
            {advanced.low_traffic.map((r) => (
              <p key={`${r.route}-${r.window}`}>
                Low traffic <span className="font-mono">{r.route}</span> ({r.window}, {num(r.total)} req,{" "}
                {pct(r.error_ratio, 1)} errors): {r.paging ? "paging" : "not paging"}, {r.reason}
              </p>
            ))}
            {advanced.notes.map((n) => (
              <p key={n}>{n}</p>
            ))}
          </section>
        )}
      </CardContent>
    </Card>
  );
}
