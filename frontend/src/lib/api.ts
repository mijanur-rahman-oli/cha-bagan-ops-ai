// Browser-side client for backend/api/main.py. No Next.js route handlers or server actions: every call goes
// straight to the FastAPI service. Non-2xx answers become structured ApiError objects; nothing throws.
import type {
  AgentRunResponse,
  ApiError,
  ApiResult,
  AutonomyLevelBody,
  AutonomyStatus,
  Calibration,
  CorrectionBody,
  CorrectionResponse,
  Health,
  HistoryEvent,
  IncidentDetail,
  IncidentFilters,
  IncidentSummary,
  JsonObject,
  KillSwitchBody,
  KillSwitchResponse,
  ObservationsQuery,
  ObservationsResponse,
  Pir,
  PlatformObservability,
  Ready,
  ResetResponse,
  RevisionsQuery,
  RevisionsResponse,
  ScenarioId,
  ScenarioRunResponse,
  ServicesResponse,
  SloExportFormat,
  SloPatch,
  SloPutResponse,
  SloView,
  TelemetryQuality,
  TrajectoryResponse,
} from "@/types/ops";
import { toast } from "@/lib/toast";

// Defaults to API instance 1 on :8001. Point at the nginx load balancer (:8080) with one line in
// frontend/.env.local: NEXT_PUBLIC_API_URL=http://127.0.0.1:8080 (template: frontend/.env.example).
// Next.js inlines NEXT_PUBLIC_* at build/dev start, so this must stay a literal process.env.NEXT_PUBLIC_API_URL read.
export const DEFAULT_API_URL = "http://127.0.0.1:8001";
const RAW_API_URL = process.env.NEXT_PUBLIC_API_URL?.trim() || DEFAULT_API_URL;
export const API_BASE = RAW_API_URL.replace(/\/+$/, "");

type Query = Record<string, string | number | boolean | null | undefined>;
type Method = "GET" | "POST" | "PUT" | "PATCH";

const KNOWN_ERRORS: Record<number, string> = {
  400: "INVALID_BODY",
  403: "FORBIDDEN",
  404: "NOT_FOUND",
  409: "CONFLICT",
  422: "INVALID_INPUT",
};

function buildUrl(path: string, query?: Query): string {
  const url = new URL(API_BASE + path);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, String(value));
    }
  }
  return url.toString();
}

function toError(status: number, body: unknown, fallback: string): ApiError {
  if (body && typeof body === "object" && !Array.isArray(body)) {
    const { error, message, detail, ...extra } = body as JsonObject;
    // FastAPI's default HTTPException shape is {detail: "..."}; the app's own shape is {error, message, detail}.
    return {
      status,
      error: typeof error === "string" ? error : KNOWN_ERRORS[status] ?? `HTTP_${status}`,
      message: typeof message === "string" ? message : typeof detail === "string" ? detail : fallback,
      detail: typeof detail === "string" ? detail : detail === undefined ? "" : JSON.stringify(detail),
      extra,
    };
  }
  return {
    status,
    error: KNOWN_ERRORS[status] ?? `HTTP_${status}`,
    message: typeof body === "string" && body ? body : fallback,
    detail: "",
    extra: {},
  };
}

/** Every failed action (non-GET) gets a red toast here. GETs include background polls, so callers decide. */
function fail(method: Method, error: ApiError): { ok: false; error: ApiError } {
  if (method !== "GET") toast.error(error.message);
  return { ok: false, error };
}

/** `text: true` returns the raw response body (YAML / Markdown routes) instead of parsing JSON. */
async function request<T>(
  method: Method,
  path: string,
  opts: { query?: Query; body?: unknown; text?: boolean } = {},
): Promise<ApiResult<T>> {
  let response: Response;
  try {
    response = await fetch(buildUrl(path, opts.query), {
      method,
      headers: {
        Accept: opts.text ? "text/plain, text/markdown, application/yaml, */*" : "application/json",
        ...(opts.body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
    });
  } catch (err) {
    return fail(method, {
      status: 0,
      error: "NETWORK_ERROR",
      message: `cannot reach ${API_BASE}`,
      detail: err instanceof Error ? err.message : String(err),
      extra: {},
    });
  }

  const text = await response.text();
  let parsed: unknown = undefined;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }

  if (!response.ok) {
    return fail(method, toError(response.status, parsed, response.statusText || "request failed"));
  }
  return { ok: true, status: response.status, data: (opts.text ? text : parsed) as T };
}

export function describeError(e: ApiError): string {
  const head = e.status ? `${e.status} ${e.error}` : e.error;
  return e.detail ? `${head}: ${e.message} — ${e.detail}` : `${head}: ${e.message}`;
}

const enc = encodeURIComponent;

export const api = {
  // ---------------------------------------------------------------- health / config
  health: () => request<Health>("GET", "/health"),
  ready: () => request<Ready>("GET", "/ready"),
  services: () => request<ServicesResponse>("GET", "/services"),
  /** Judge/demo reset across every instance sharing the store. The backend requires confirm=RESET. */
  resetDemo: (actor: string) => request<ResetResponse>("POST", "/admin/reset", { body: { confirm: "RESET", actor } }),
  getSlo: (scenarioId?: string, reading?: string) =>
    request<SloView>("GET", "/slo", { query: { scenario_id: scenarioId, reading } }),
  putSlo: (patch: SloPatch, scenarioId?: string, reading?: string) =>
    request<SloPutResponse>("PUT", "/slo", { query: { scenario_id: scenarioId, reading }, body: patch }),
  /** R8: live config/slo.yaml as OpenSLO documents or Prometheus recording/alerting rules (YAML text). */
  sloExport: (format: SloExportFormat) => request<string>("GET", "/slo/export", { query: { format }, text: true }),

  // ---------------------------------------------------------------- telemetry reads
  observations: (q: ObservationsQuery) => request<ObservationsResponse>("GET", "/observations", { query: { ...q } }),
  revisions: (q: RevisionsQuery) => request<RevisionsResponse>("GET", "/revisions", { query: { ...q } }),

  // ---------------------------------------------------------------- incidents
  runScenario: (id: ScenarioId | string, actor?: string, reading?: string) =>
    request<ScenarioRunResponse>("POST", `/scenarios/${enc(id)}/run`, { query: { actor, reading } }),
  incidents: (filters: IncidentFilters = {}) =>
    request<IncidentSummary[]>("GET", "/incidents", { query: { ...filters } }),
  incident: (id: string) => request<IncidentDetail>("GET", `/incidents/${enc(id)}`),
  patchIncident: (id: string, body: JsonObject) => request<JsonObject>("PATCH", `/incidents/${enc(id)}`, { body }),
  attribution: (id: string, body: JsonObject) =>
    request<JsonObject>("POST", `/incidents/${enc(id)}/attribution`, { body }),
  createPlan: (id: string, body: JsonObject) => request<JsonObject>("POST", `/incidents/${enc(id)}/plans`, { body }),
  approve: (id: string, body: JsonObject) => request<JsonObject>("POST", `/incidents/${enc(id)}/approvals`, { body }),
  executeAction: (id: string, body: JsonObject) =>
    request<JsonObject>("POST", `/incidents/${enc(id)}/actions`, { body }),
  verify: (id: string, body: JsonObject) =>
    request<JsonObject>("POST", `/incidents/${enc(id)}/verification`, { body }),
  close: (id: string, body: JsonObject) => request<JsonObject>("POST", `/incidents/${enc(id)}/closure`, { body }),

  // ---------------------------------------------------------------- agent (R15/R16)
  agentRun: (id: string) => request<AgentRunResponse>("POST", `/incidents/${enc(id)}/agent/run`),
  corrections: (id: string, body: CorrectionBody) =>
    request<CorrectionResponse>("POST", `/incidents/${enc(id)}/corrections`, { body }),
  trajectory: (id: string) => request<TrajectoryResponse>("GET", `/incidents/${enc(id)}/trajectory`),
  autonomy: (incidentId?: string) =>
    request<AutonomyStatus>("GET", "/autonomy", { query: { incident_id: incidentId } }),
  setAutonomyLevel: (body: AutonomyLevelBody) => request<JsonObject>("PUT", "/autonomy/level", { body }),
  setKillSwitch: (body: KillSwitchBody) => request<KillSwitchResponse>("POST", "/autonomy/kill-switch", { body }),

  // ---------------------------------------------------------------- learning (R14)
  pir: (id: string) => request<Pir>("GET", `/incidents/${enc(id)}/pir`, { query: { format: "json" } }),
  pirMarkdown: (id: string) =>
    request<string>("GET", `/incidents/${enc(id)}/pir`, { query: { format: "markdown" }, text: true }),
  calibration: () => request<Calibration>("GET", "/calibration"),

  // ---------------------------------------------------------------- platform (R7/R13/R17/14B)
  platformObservability: () => request<PlatformObservability>("GET", "/platform/observability"),
  telemetryQuality: (scenarioId: string, reading = "advanced") =>
    request<TelemetryQuality>("GET", "/platform/telemetry/quality", { query: { scenario_id: scenarioId, reading } }),

  // ---------------------------------------------------------------- audit
  history: (entityId: string) => request<HistoryEvent[]>("GET", `/history/${enc(entityId)}`),
};

export type Api = typeof api;
