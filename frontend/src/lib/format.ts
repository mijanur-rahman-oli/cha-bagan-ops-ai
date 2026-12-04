// Display helpers. Storage is UTC; everything shown to operators is Bangladesh Standard Time (UTC+6).
import type { Severity, Status } from "@/types/ops";

export function pct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function burn(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(2)}×`;
}

export function num(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits });
}

/** Format a UTC ISO string (or a backend "_display" string that already carries +06:00) as BST. */
export function toBst(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const shifted = new Date(date.getTime() + 6 * 3600 * 1000);
  const y = shifted.getUTCFullYear();
  const mo = String(shifted.getUTCMonth() + 1).padStart(2, "0");
  const d = String(shifted.getUTCDate()).padStart(2, "0");
  const h = String(shifted.getUTCHours()).padStart(2, "0");
  const mi = String(shifted.getUTCMinutes()).padStart(2, "0");
  const s = String(shifted.getUTCSeconds()).padStart(2, "0");
  return `${y}-${mo}-${d} ${h}:${mi}:${s} BST`;
}

/** "fixtures-v1/A" -> "A". */
export function scenarioLetter(ref: string | null | undefined): string | undefined {
  if (!ref) return undefined;
  const last = ref.split("/").pop();
  return last ? last.toUpperCase() : undefined;
}

export const AUTONOMY_CLASS: Record<string, string> = {
  L0: "border-slate-500/40 bg-slate-500/15 text-slate-300",
  L1: "border-amber-500/40 bg-amber-500/15 text-amber-300",
  L2: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  L3: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
};

export const SEVERITY_CLASS: Record<Severity, string> = {
  "SEV-1": "bg-red-500/15 text-red-300 border-red-500/40",
  "SEV-2": "bg-amber-500/15 text-amber-300 border-amber-500/40",
  "SEV-3": "bg-sky-500/15 text-sky-300 border-sky-500/40",
  UNATTRIBUTED: "bg-slate-500/15 text-slate-300 border-slate-500/40",
};

export const STATUS_CLASS: Record<Status, string> = {
  DETECTED: "bg-orange-500/15 text-orange-300 border-orange-500/40",
  ATTRIBUTING: "bg-violet-500/15 text-violet-300 border-violet-500/40",
  ATTRIBUTED: "bg-indigo-500/15 text-indigo-300 border-indigo-500/40",
  NEEDS_REVIEW: "bg-yellow-500/15 text-yellow-300 border-yellow-500/40",
  PLANNING: "bg-cyan-500/15 text-cyan-300 border-cyan-500/40",
  AWAITING_APPROVAL: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/40",
  EXECUTING: "bg-blue-500/15 text-blue-300 border-blue-500/40",
  VERIFYING: "bg-teal-500/15 text-teal-300 border-teal-500/40",
  RESOLVED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  ESCALATED: "bg-red-500/15 text-red-300 border-red-500/40",
};
