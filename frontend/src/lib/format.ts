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

/** "advanced/I" -> "advanced"; the reading the backend used to build the ref (`reading/ID`). */
export function scenarioReading(ref: string | null | undefined): string | undefined {
  if (!ref || !ref.includes("/")) return undefined;
  return ref.split("/")[0] || undefined;
}

/** True for Part II (72 h counter) incidents. */
export function isAdvancedRef(ref: string | null | undefined): boolean {
  return scenarioReading(ref) === "advanced";
}

// Meaning colours only (see globals.css): bad = SEV-1 / refusal, warn = a human is needed, leaf = healthy.
// Everything else stays a neutral dot. Classes use the `state` utility: dot + mono label.
export const TONE = {
  neutral: "state",
  leaf: "state state-leaf",
  warn: "state state-warn",
  bad: "state state-bad",
} as const;

export const AUTONOMY_CLASS: Record<string, string> = {
  L0: TONE.neutral,
  L1: TONE.neutral,
  L2: TONE.neutral,
  L3: TONE.neutral,
};

export const SEVERITY_CLASS: Record<Severity, string> = {
  "SEV-1": TONE.bad,
  "SEV-2": TONE.warn,
  "SEV-3": TONE.neutral,
  UNATTRIBUTED: TONE.neutral,
};

export const STATUS_CLASS: Record<Status, string> = {
  DETECTED: TONE.neutral,
  ATTRIBUTING: TONE.neutral,
  ATTRIBUTED: TONE.neutral,
  NEEDS_REVIEW: TONE.warn,
  PLANNING: TONE.neutral,
  AWAITING_APPROVAL: TONE.warn,
  EXECUTING: TONE.neutral,
  VERIFYING: TONE.neutral,
  RESOLVED: TONE.leaf,
  ESCALATED: TONE.bad,
};

/** Display-only: drop the backend's <untrusted-data> fence (guardrails.py quote_untrusted). React keeps the text inert. */
export function cleanText(text: string): string {
  return text.replace(/<\/?untrusted-data>/g, "").replace(/&lt;/g, "<");
}
