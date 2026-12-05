"use client";

import { useSyncExternalStore } from "react";

import { getServerToasts, getToasts, subscribeToasts, type ToastKind } from "@/lib/toast";
import { cn } from "@/lib/utils";

const KIND_CLASS: Record<ToastKind, string> = {
  success: "border-leaf/50 text-leaf",
  warn: "border-warn/50 text-warn",
  error: "border-bad/60 text-bad",
  info: "border-border text-foreground",
};

export default function Toaster() {
  const toasts = useSyncExternalStore(subscribeToasts, getToasts, getServerToasts);
  return (
    <div aria-live="polite" className="pointer-events-none fixed right-4 bottom-4 z-[100] flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2">
      {toasts.map((t) => (
        <div
          key={t.id}
          role={t.kind === "error" ? "alert" : "status"}
          className={cn("toast rounded-lg border bg-popover px-3 py-2 text-xs font-medium shadow-lg", KIND_CLASS[t.kind])}
        >
          <p className="line-clamp-3 break-words">{t.text}</p>
        </div>
      ))}
    </div>
  );
}
