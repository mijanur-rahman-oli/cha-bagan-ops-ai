"use client";

// Read-only text viewer with one-click copy: GET /slo/export (OpenSLO / Prometheus YAML) and
// GET /incidents/{id}/pir?format=markdown. Controlled: the parent owns `open` and the text.
import { useState } from "react";
import { Check, Copy } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

interface CopyTextSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  /** null while loading. */
  text: string | null;
  copyLabel?: string;
}

export default function CopyTextSheet({ open, onOpenChange, title, description, text, copyLabel = "Copy" }: CopyTextSheetProps) {
  const [copied, setCopied] = useState<"idle" | "ok" | "fail">("idle");

  async function copy() {
    if (text === null) return;
    setCopied((await copyText(text)) ? "ok" : "fail");
    window.setTimeout(() => setCopied("idle"), 2000);
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next: boolean) => {
        onOpenChange(next);
        if (!next) setCopied("idle");
      }}
    >
      <SheetContent side="right" className="w-full data-[side=right]:sm:max-w-3xl">
        <SheetHeader>
          <SheetTitle>{title}</SheetTitle>
          <SheetDescription>{description}</SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-3 px-4 pb-4">
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={text === null} onClick={() => void copy()}>
              {copied === "ok" ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}
              {copied === "ok" ? "Copied" : copyLabel}
            </Button>
            {copied === "fail" && (
              <span className="text-xs text-bad">Clipboard blocked by the browser: select the text and copy manually</span>
            )}
            {text !== null && <span className="ml-auto font-mono text-xs text-faint">{text.split("\n").length} lines</span>}
          </div>
          {text === null ? (
            <Skeleton className="h-64 w-full" />
          ) : (
            <pre className="min-h-0 flex-1 overflow-auto rounded-md border border-border bg-muted/40 p-3 font-mono text-xs leading-5 whitespace-pre">
              {text}
            </pre>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
