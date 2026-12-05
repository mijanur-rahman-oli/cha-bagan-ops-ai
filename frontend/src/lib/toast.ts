// Zero-dependency toast store. components/Toaster.tsx renders it; anything in the browser may call toast.*().
export type ToastKind = "success" | "warn" | "error" | "info";

export interface ToastItem {
  id: number;
  kind: ToastKind;
  text: string;
}

/** Must match the toast-life animation duration in app/globals.css. */
export const TOAST_MS = 3500;
const MAX_TOASTS = 2;
const EMPTY: ToastItem[] = [];

let items: ToastItem[] = EMPTY;
let nextId = 1;
const listeners = new Set<() => void>();

function publish(next: ToastItem[]) {
  items = next;
  for (const listener of listeners) listener();
}

function push(kind: ToastKind, text: string) {
  const id = nextId++;
  // An identical toast is replaced (timer restarts) instead of stacked twice.
  const others = items.filter((t) => t.kind !== kind || t.text !== text);
  publish([...others, { id, kind, text }].slice(-MAX_TOASTS));
  setTimeout(() => publish(items.filter((t) => t.id !== id)), TOAST_MS);
}

export const toast = {
  success: (text: string) => push("success", text),
  warn: (text: string) => push("warn", text),
  error: (text: string) => push("error", text),
  info: (text: string) => push("info", text),
};

export function subscribeToasts(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export const getToasts = () => items;
export const getServerToasts = () => EMPTY;
