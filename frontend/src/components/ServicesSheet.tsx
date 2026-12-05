"use client";

// Service catalog from GET /services: owner, edge-path membership, SLO objective and where the service reports.
// Edge vs off-edge comes only from the API's edge_path flag (no service names are hard-coded here).
import { useState } from "react";
import { Network } from "lucide-react";

import ApiErrorAlert from "@/components/ApiErrorAlert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { toast } from "@/lib/toast";
import { pct } from "@/lib/format";
import type { ApiError, ServicesResponse } from "@/types/ops";

export default function ServicesSheet() {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<ServicesResponse | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);

  async function load() {
    setLoading(true);
    const res = await api.services();
    setLoading(false);
    if (res.ok) {
      setData(res.data);
      setError(null);
    } else {
      setError(res.error);
      toast.error(res.error.message);
    }
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next: boolean) => {
        setOpen(next);
        if (next && !data && !loading) void load();
      }}
    >
      <SheetTrigger render={<Button size="sm" variant="outline" />}>
        <Network className="size-4" aria-hidden />
        Services
      </SheetTrigger>
      <SheetContent side="right" className="w-full overflow-y-auto data-[side=right]:sm:max-w-2xl">
        <SheetHeader>
          <SheetTitle>Services</SheetTitle>
          <SheetDescription>
            Only edge-path services affect the user-visible SLI.
          </SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-4 px-4 pb-4">
          {loading && <Skeleton className="h-40 w-full" />}
          {error && <ApiErrorAlert error={error} />}

          {data && (
            <>
              <div className="flex flex-col gap-1">
                <span className="text-xs text-faint">Edge path (request order)</span>
                <div className="flex flex-wrap items-center gap-1">
                  {data.edge_path.length === 0 ? (
                    <span className="text-xs text-muted-foreground">none reported</span>
                  ) : (
                    data.edge_path.map((id, i) => (
                      <span key={id} className="flex items-center gap-1">
                        {i > 0 && <span className="text-faint">·</span>}
                        <Badge variant="outline" className="font-mono">
                          {id}
                        </Badge>
                      </span>
                    ))
                  )}
                </div>
              </div>

              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Service</TableHead>
                    <TableHead>Owner</TableHead>
                    <TableHead>Path</TableHead>
                    <TableHead className="text-right">Objective</TableHead>
                    <TableHead>Reporting</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.services.map((s) => (
                    <TableRow key={s.id}>
                      <TableCell className="font-mono text-xs">{s.id}</TableCell>
                      <TableCell className="text-xs">{s.owner}</TableCell>
                      <TableCell>
                        <Badge variant="outline" className={s.edge_path ? "state state-leaf" : "state"}>
                          {s.edge_path ? "edge" : "off-edge"}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {s.slo ? pct(s.slo.objective, 2) : <span className="text-faint">no SLO</span>}
                      </TableCell>
                      <TableCell className="text-xs whitespace-normal text-muted-foreground">{s.reporting}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
