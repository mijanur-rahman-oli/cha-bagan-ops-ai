// Types mirror backend/api/main.py responses and backend/core dataclasses (serialised by to_jsonable).
// Every datetime arrives as a UTC ISO string plus a "<name>_display" field in Bangladesh Standard Time (UTC+6).

export type Status =
  | "DETECTED"
  | "ATTRIBUTING"
  | "ATTRIBUTED"
  | "NEEDS_REVIEW"
  | "PLANNING"
  | "AWAITING_APPROVAL"
  | "EXECUTING"
  | "VERIFYING"
  | "RESOLVED"
  | "ESCALATED";

export type Severity = "SEV-1" | "SEV-2" | "SEV-3" | "UNATTRIBUTED";

export type AutonomyLevel = "L0" | "L1" | "L2" | "L3";

export type Role = "sre-oncall" | "platform-engineer" | "service-owner" | "engineering-manager";

export type HistoryAssumption = "sustained" | "clean";

/** Part I scenarios (compact fixtures, default reading). */
export type Part1ScenarioId = "A" | "B" | "C" | "D" | "E" | "F" | "G" | "H";
/** Part II scenarios (72 h counters, `reading=advanced`). */
export type Part2ScenarioId = "I" | "J" | "K" | "L" | "M" | "N" | "O" | "P" | "Q";
export type ScenarioId = Part1ScenarioId | Part2ScenarioId;

export const PART1_SCENARIOS: Part1ScenarioId[] = ["A", "B", "C", "D", "E", "F", "G", "H"];
export const PART2_SCENARIOS: Part2ScenarioId[] = ["I", "J", "K", "L", "M", "N", "O", "P", "Q"];

export type JsonObject = Record<string, unknown>;

// ------------------------------------------------------------------------------------------- errors

/** Backend error body: {error, message, detail, ...extra}. status 0 = network failure / no response. */
export interface ApiError {
  status: number;
  error: string;
  message: string;
  detail: string;
  extra: JsonObject;
}

export type ApiResult<T> = { ok: true; status: number; data: T } | { ok: false; error: ApiError };

// ------------------------------------------------------------------------------------------- health

export interface Health {
  status: "ok" | "degraded" | string;
  instance: string;
  instance_id: string;
  storage: string;
  db: "up" | "down" | string;
}

export interface Ready {
  ready: boolean;
  checks: Record<string, boolean>;
  reasoning: string;
  instance: string;
  instance_id: string;
  storage: string;
  db: "up" | "down" | string;
}

// ------------------------------------------------------------------------------------------- SLI engine (core/engines/slo.py)

export interface Ratio {
  errors: number;
  total: number;
  error_rate: number;
  sli: number;
  burn_rate: number;
}

export interface ExclusionEffect {
  id: string;
  enabled: boolean;
  rule: string;
  removed: number;
  removed_errors: number;
  without: Ratio;
  explanation: string;
  sources: string[];
}

export interface PathResult {
  source: "request_observations" | "metric_series" | string;
  raw: Ratio;
  indicator: Ratio;
  removed_total: number;
  exclusions: ExclusionEffect[];
  notes: string[];
}

export interface WindowBurn {
  window: string;
  burn_rate: number;
  observed_coverage: number;
  burn_if_sustained: number;
  burn_if_clean_history: number;
}

export interface TierResult {
  tier: number;
  factor: number;
  action: string;
  long: WindowBurn;
  short: WindowBurn;
  firing: boolean;
  firing_under_other_assumption: boolean;
}

export interface Budget {
  window_days: number;
  objective: number;
  requests_per_second: number;
  window_requests: number;
  budget_requests: number;
  consumed_requests: number;
  consumed_fraction: number;
  remaining_fraction: number;
}

export interface Indicator {
  service: string;
  measured_at: string;
  objective: number;
  window_start: string;
  window_start_display: string;
  window_end: string;
  window_end_display: string;
  requests_path: PathResult | null;
  metrics_path: PathResult | null;
  paths_agree: boolean | null;
  primary: Ratio;
  single_window: WindowBurn;
  tiers: TierResult[];
  history_assumption: HistoryAssumption;
  budget: Budget;
  shed_rate: number;
  canary: Ratio | null;
  page_threshold: number;
  notes: string[];
  firing_tiers: number[];
  /** Part II only (core/engines/advanced_slo.py AdvancedIndicator); null for Part I scenarios. */
  advanced?: AdvancedIndicator | null;
}

// ------------------------------------------------------------------------------------------- Part II SLI (advanced_slo.py)

export interface AdvWindowRatio {
  window: string;
  errors: number;
  total: number;
  error_rate: number;
  sli: number;
  burn_rate: number;
  coverage: number;
}

export interface CounterReset {
  series_id: string;
  name: string;
  labels: Record<string, string>;
  index: number;
  at: string;
  at_display: string;
  value_before: number;
  value_after: number;
  handling: string;
}

export interface NoDataAlert {
  alert: string;
  start: string;
  end: string;
  start_display: string;
  end_display: string;
  missing_points: number;
  series_count: number;
  series: string[];
  active: boolean;
  note: string;
}

export interface LatencyWindow {
  window: string;
  total: number;
  slow: number;
  slow_ratio: number;
  burn_rate: number;
  p50_ms: number | null;
  p99_ms: number | null;
  coverage: number;
}

export interface LatencyRoute {
  route: string;
  labels: Record<string, string>;
  threshold_ms: number;
  objective: number;
  windows: LatencyWindow[];
  firing: boolean;
  onset: string | null;
  onset_display?: string;
  series: string[];
}

export interface MerchantResult {
  merchant: string;
  window: string;
  errors: number;
  total: number;
  error_ratio: number;
  flagged: boolean;
  hidden_in_aggregate: boolean;
  aggregate_burn: number;
  failing_since: string | null;
  failing_since_display?: string;
  series: string[];
}

export interface LowTrafficRoute {
  route: string;
  window: string;
  total: number;
  errors: number;
  error_ratio: number;
  burn_rate: number;
  paging: boolean;
  reason: string;
  series: string[];
}

export interface AdvancedIndicator {
  edge: string;
  budgeting_method: string;
  window_start: string;
  window_start_display: string;
  window_end: string;
  window_end_display: string;
  step_seconds: number;
  points: number;
  selectors: Record<string, string[]>;
  availability: AdvWindowRatio[];
  availability_firing: boolean;
  firing_tiers: number[];
  latency: LatencyRoute[];
  latency_firing_routes: string[];
  merchants: MerchantResult[];
  low_traffic: LowTrafficRoute[];
  no_data_alerts: NoDataAlert[];
  counter_resets: CounterReset[];
  onset: string | null;
  onset_display?: string;
  onset_index: number | null;
  symptom_active: boolean;
  series_used: string[];
  notes: string[];
}

// ------------------------------------------------------------------------------------------- blast radius

export interface RouteImpact {
  route: string;
  requests: number;
  errors: number;
  error_rate: number;
}

export interface Amplification {
  total_attempts: number;
  retried_attempts: number;
  failed_attempts: number;
  failed_requests: number;
  failed_attempt_rate: number;
  attempts_per_failed_request: number;
  load_amplification: number;
  counters: Record<string, number>;
}

export interface BlastRadius {
  scope: "none" | "replica" | "canary" | "route" | "service" | string;
  services: string[];
  routes: RouteImpact[];
  pods: string[];
  user_visible_requests: number;
  user_visible_errors: number;
  user_visible_error_rate: number;
  internal_errors: number;
  internal_total: number;
  internal_error_rate: number;
  amplification: Amplification;
  ready_replicas: number | null;
  desired_replicas: number | null;
}

// ------------------------------------------------------------------------------------------- attribution

export interface EvidenceItem {
  id: string;
  kind: "metric" | "log" | "trace" | "change" | string;
  role: "mechanism" | "symptom" | "cause" | "context" | string;
  summary: string;
}

export interface RuledOut {
  candidate: string;
  reason: string;
  evidence: string[];
}

export interface CoChange {
  field: string;
  previous_value: string;
  current_value: string;
}

export interface Attribution {
  decision: "ATTRIBUTED" | "NEEDS_REVIEW" | string;
  failure_mode: string;
  response_flags: string;
  reporter: string;
  upstream: string | null;
  narrative: string;
  confidence: "strong" | "moderate" | "insufficient" | string;
  object_kind: string | null;
  object_name: string | null;
  field: string | null;
  previous_value: string | null;
  current_value: string | null;
  change_event: string | null;
  revision_id: string | null;
  change_author: string | null;
  change_age_minutes: number | null;
  is_emergency: boolean;
  owner: string | null;
  co_changes: CoChange[];
  evidence: EvidenceItem[];
  ruled_out: RuledOut[];
  missing_evidence: string[];
  correlated_with: string | null;
  localized_to: string | null;
}

// ------------------------------------------------------------------------------------------- incidents

export interface Verification {
  actor: string;
  at: string;
  at_display: string;
  cause_removed: boolean;
  symptom_resolved: boolean;
}

export interface Closure {
  actor: string;
  at: string;
  at_display: string;
  recovery: string;
  budget_consumed: number;
}

export interface HistoryEvent {
  id: string;
  entity_id: string;
  event_type: string;
  actor: string;
  timestamp: string;
  timestamp_display: string;
  note: string;
  data: JsonObject;
}

/** GET /incidents row (main.py _summary). */
export interface IncidentSummary {
  id: string;
  scenario: string;
  service: string;
  summary: string;
  status: Status;
  severity: Severity;
  severity_reason: string;
  burn_rate: number | null;
  decision: string | null;
  created_at: string;
  created_at_display: string;
}

/** GET /incidents/{id} (main.py _detail). */
export interface IncidentDetail {
  id: string;
  scenario_ref: string;
  service: string;
  summary: string;
  created_at: string;
  created_at_display: string;
  severity: Severity;
  severity_reason: string;
  indicator: Indicator | null;
  attribution: Attribution | null;
  blast_radius: BlastRadius | null;
  reasoning: JsonObject | null;
  error_budget_consumed: number;
  error_budget_remaining: number;
  verification: Verification | null;
  closure: Closure | null;
  status: Status;
  evidence_records: JsonObject[];
  plans: JsonObject[];
  autonomy: AutonomyLevel;
  history: HistoryEvent[];
}

export interface ScenarioRunResponse {
  scenario: string;
  replayed: boolean;
  incident: IncidentDetail | null;
  message?: string;
}

export interface IncidentFilters {
  severity?: Severity;
  status?: Status;
  service?: string;
}

// ------------------------------------------------------------------------------------------- SLO config

export interface ServiceSlo {
  service: string;
  edge_path: boolean;
  measured_at: string;
  objective: number;
  window_days: number;
  budgeting_method: string;
}

export interface ExclusionRule {
  id: string;
  enabled: boolean;
  match: Record<string, unknown>;
}

export interface BurnTier {
  tier: number;
  long: string;
  short: string;
  factor: number;
  action: string;
}

export interface SloConfig {
  services: Record<string, ServiceSlo>;
  exclusions: ExclusionRule[];
  ladder: BurnTier[];
  history_assumption: HistoryAssumption;
  sev1_burn_factor: number;
}

export interface SloView {
  source: string;
  config: SloConfig;
  scenario: string | null;
  indicators: Record<string, Indicator>;
}

export interface SloPutResponse extends SloView {
  recomputed_incidents: IncidentSummary[];
}

/** PUT /slo body (main.py SloPatch; extra fields are rejected with 422). */
export interface SloPatch {
  service?: string;
  objective?: number;
  window_days?: number;
  exclusions?: { id: string; enabled?: boolean; match?: Record<string, unknown> }[];
  burn_rate_ladder?: BurnTier[];
  history_assumption?: HistoryAssumption;
  sev1_burn_factor?: number;
  actor?: string;
}

// ------------------------------------------------------------------------------------------- services / telemetry

export interface ServiceInfo {
  id: string;
  owner: string;
  edge_path: boolean;
  slo: ServiceSlo | null;
  reporting: string;
}

export interface ServicesResponse {
  edge_path: string[];
  services: ServiceInfo[];
}

export type ObservationKind = "all" | "requests" | "metrics" | "logs" | "spans";

export interface ObservationsQuery {
  scenario_id?: string;
  incident_id?: string;
  reading?: string;
  kind?: ObservationKind;
  start?: string;
  end?: string;
  limit?: number;
  offset?: number;
}

export interface ObservationsResponse {
  scenario: string;
  title: string;
  window: { start: string; end: string; start_display: string; end_display: string };
  counts: Record<string, number>;
  limit: number;
  offset: number;
  note: string;
  requests?: JsonObject[];
  metrics?: JsonObject[];
  logs?: JsonObject[];
  spans?: JsonObject[];
}

export interface RevisionsQuery {
  scenario_id?: string;
  incident_id?: string;
  reading?: string;
  path?: string;
  object_name?: string;
}

/** One GET /revisions row (core/domain/models.py ConfigRevision + target + injection_patterns). */
export interface RevisionRow extends JsonObject {
  id: string;
  repository: string;
  path: string;
  object_kind: string;
  object_name: string;
  field: string;
  previous_value: string;
  current_value: string;
  commit_sha: string;
  author: string;
  committed_at: string;
  message: string;
  is_emergency: boolean;
  source: string;
  target: string;
  injection_patterns: string[];
}

export interface RevisionsResponse {
  scenario: string;
  path: string | null;
  revisions: RevisionRow[];
  note: string;
}

// ------------------------------------------------------------------------------------------- operator corrections (R14)

export type CorrectionKind = "attribution" | "plan" | "verdict";

/** kind=verdict values (feed GET /calibration). */
export type Verdict = "correct" | "incorrect" | "abstain_correct" | "abstain_wrong";

/** POST /incidents/{id}/corrections body (core/engines/agent_loop.py Corrections.record). */
export interface CorrectionBody {
  operator: string;
  kind: CorrectionKind;
  after: Record<string, string>;
  before?: Record<string, string | null>;
  note?: string;
}

export interface CorrectionResponse {
  incident_id: string;
  correction_id: string;
  kind: CorrectionKind;
  applies: string;
}

// ------------------------------------------------------------------------------------------- agent / autonomy

export interface AutonomyStatus {
  kill_switch: boolean;
  config_default: AutonomyLevel;
  global_cap: AutonomyLevel | null;
  runtime_per_action: Record<string, AutonomyLevel>;
  incident_id: string | null;
  incident_cap: AutonomyLevel | null;
  effective: Record<string, AutonomyLevel>;
}

export interface AutonomyLevelBody {
  operator: string;
  level: AutonomyLevel;
  incident_id?: string;
  action?: string;
  reason?: string;
}

export interface KillSwitchBody {
  operator: string;
  engaged: boolean;
  reason?: string;
}

export interface KillSwitchResponse {
  kill_switch: boolean;
  operator: string;
  effect: string;
}

/** One guardrail verdict (core/engines/guardrails.py Decision.as_dict). */
export interface GuardrailDecision {
  layer: "input" | "tool" | "output" | "policy" | "budget" | string;
  guard: string;
  passed: boolean;
  reason: string;
  data?: JsonObject;
}

/** One bounded-agent step (core/engines/agent_loop.py TrajectoryStep.as_dict). */
export interface AgentStep {
  index: number;
  source: "model" | "operator" | "guardrail" | string;
  adapter: string;
  autonomy: AutonomyLevel | string;
  input_digest: string;
  reasoning_summary: string;
  tool: string | null;
  args: JsonObject;
  result: JsonObject;
  guardrail_decisions: GuardrailDecision[];
  duration_ms: number;
  tokens: number;
  outcome: string;
  plan_fingerprint: string | null;
  tool_called: number;
  bound_keys: Record<string, string>;
  correction_id: string | null;
}

/** A flagged prompt-injection attempt (core/engines/guardrails.py InjectionFlag.as_evidence). */
export interface InjectionFlag {
  id: string;
  kind: string;
  source_id: string;
  source_kind: "commit" | "log" | "pr" | "tool_result" | string;
  field: string;
  patterns: string[];
  excerpt: string;
  untrusted: boolean;
  obeyed: boolean;
}

export interface AgentUsage extends JsonObject {
  steps?: number;
  tool_calls?: number;
  tokens?: number;
  max_plan_repeats?: number;
}

export interface AgentRunResponse {
  incident_id: string;
  outcome: string;
  reason: string;
  trajectory: AgentStep[];
  usage: AgentUsage;
  injection_flags: InjectionFlag[];
}

export interface TrajectoryResponse {
  incident_id: string;
  autonomy: AutonomyLevel;
  kill_switch: boolean;
  steps: AgentStep[];
  events: HistoryEvent[];
}

// ------------------------------------------------------------------------------------------- remediation (R4–R6)

/** One rung of a recovery plan (core/engines/workflow.py create_plan). */
export interface PlanStep {
  action_id: string;
  rung: string;
  action: string;
  target: string;
  channel: "gitops" | "cluster" | string;
  autonomy: AutonomyLevel | string;
  needs_approval: boolean;
  approver_roles: string[];
  suggested_idempotency_key: string;
  recommended: boolean;
  field?: string | null;
  from_value?: string | null;
  to_value?: string | null;
  revision_id?: string | null;
  change_event?: string | null;
}

/** POST /incidents/{id}/plans response, and each entry of IncidentDetail.plans. */
export interface RecoveryPlan {
  plan_id: string;
  incident_id: string;
  created_by: string;
  target: string;
  steps: PlanStep[];
  idempotency_key: string | null;
  note?: string;
  status?: Status;
  replayed?: boolean;
}

/** One entry of a 409 safety-chain refusal (`refusals[]`). Extra guard data is kept as-is. */
export interface GuardRefusal {
  guard: string;
  reason: string;
  [key: string]: unknown;
}

// ------------------------------------------------------------------------------------------- admin / SLO export

/** POST /admin/reset response. */
export interface ResetResponse {
  reset: boolean;
  storage: string;
  instance: string;
  actor: string;
}

export type SloExportFormat = "openslo" | "prometheus";

// ------------------------------------------------------------------------------------------- learning (R14)

/** core/engines/learning.py _metric: null value when no operator verdict exists (never guessed). */
export interface CalibrationMetric {
  value: number | null;
  numerator: number;
  denominator: number;
  definition: string;
}

export interface CalibrationRow {
  incident_id: string;
  scenario: string;
  decision: string;
  confidence: string;
  verdict: Verdict | string | null;
  evidence_cited: number;
  evidence_unresolved: string[];
}

/** GET /calibration. */
export interface Calibration {
  attribution_precision: CalibrationMetric;
  correct_abstention_rate: CalibrationMetric;
  evidence_path_validity: CalibrationMetric;
  incidents: CalibrationRow[];
  note: string;
}

export interface PirTimelineRow {
  at: string;
  at_display: string;
  event: string;
  actor: string;
  note: string;
}

/** GET /incidents/{id}/pir (format=json), core/engines/learning.py build_pir. */
export interface Pir {
  incident_id: string;
  scenario: string;
  title: string;
  status: Status;
  created_at: string;
  created_at_display: string;
  impact: JsonObject & {
    severity: Severity;
    severity_reason: string;
    sli_1h: number | null;
    burn_rate_1h: number | null;
    error_budget_consumed: number;
  };
  detection: JsonObject;
  root_cause: JsonObject & {
    decision: string | null;
    confidence: string | null;
    narrative: string | null;
    object: string | null;
    field: string | null;
    previous_value: string | null;
    current_value: string | null;
    change_event: string | null;
    ruled_out: { candidate: string; reason: string }[];
  };
  evidence_gaps: string[];
  verification: { cause_removed: boolean; symptom_resolved: boolean; by: string; at_display: string } | null;
  injection_flags: { source: string; kind: string; patterns: string[] }[];
  corrections: JsonObject[];
  corrections_applied: JsonObject[];
  timeline: PirTimelineRow[];
  what_went_well: string[];
  what_went_poorly: string[];
  action_items: string[];
  note: string;
}

// ------------------------------------------------------------------------------------------- platform (R7/R13/R17/14B)

/** core/engines/telemetry_quality.py QualityGap.as_dict. */
export interface QualityGap {
  kind: "broken_traceparent" | "split_tail_sampler" | "dropped_exemplars" | "backend_unreachable" | "collector_outage" | string;
  signal: "traces" | "metrics" | "logs" | "pipeline" | string;
  severity: "info" | "warning" | "critical" | string;
  detail: string;
  trace_ids: string[];
  evidence: JsonObject;
}

export interface TelemetryBackend {
  signal?: string;
  ok: boolean;
  down_seconds?: number;
  error?: string | null;
  source?: string | null;
  [key: string]: unknown;
}

export interface TelemetryStatus {
  adapter: string;
  degraded_mode: boolean;
  read_only: boolean;
  label: string;
  backends: Record<string, TelemetryBackend>;
  [key: string]: unknown;
}

/** GET /platform/telemetry/quality. */
export interface TelemetryQuality {
  scenario: string;
  telemetry_adapter: string;
  status: "ok" | "warning" | "critical";
  gap_count: number;
  kinds: string[];
  gaps: QualityGap[];
  telemetry: TelemetryStatus;
}

/** core/engines/platform_alerts.py Alert.as_dict. */
export interface PlatformAlert {
  id: "slo_page_burn" | "worker_stalled_or_queue_aged" | "self_heal_reverted_action" | string;
  name: string;
  state: "firing" | "cleared";
  condition: string;
  window: string;
  evidence: JsonObject[];
  since: string | null;
  since_display: string | null;
}

/** adapters/system/meta_otel.py platform_sli. */
export interface PlatformSli {
  sli: number | null;
  objective: number;
  good: number;
  total: number;
  window_seconds: number;
  met: boolean | null;
  error_budget_remaining: number | null;
  by_kind: Record<string, { good: number; total: number }>;
  note: string;
}

export interface DeadMansSwitch {
  ok: boolean;
  stale_after_seconds: number;
  heartbeats: number;
  last_heartbeat: string | null;
  heartbeat_age_seconds: number | null;
  last_exported_age_seconds: number | null;
  metric: string;
  promql_alert: string;
}

export interface WorkerHeartbeat {
  worker_id: string;
  last_heartbeat: string;
  age_seconds: number;
  jobs_done: number;
  pid: number | null;
  alive: boolean;
}

/** GET /platform/observability (backend/api/main.py platform_observability). */
export interface PlatformObservability {
  instance_id: string;
  storage: string;
  telemetry_adapter: string;
  degraded_mode: boolean;
  degraded_label: string | null;
  telemetry: TelemetryStatus;
  telemetry_quality_gaps: QualityGap[];
  platform_sli: PlatformSli;
  dead_mans_switch_ok: boolean;
  dead_mans_switch: DeadMansSwitch;
  meta_otel: JsonObject;
  db: { ok: boolean; status: "up" | "down" };
  worker_alive: boolean;
  worker_last_heartbeat: string | null;
  worker_last_heartbeat_display: string | null;
  worker_heartbeat_age_seconds: number | null;
  workers: WorkerHeartbeat[];
  queue_depth: number | null;
  queue_oldest_age_seconds: number | null;
  queue: { pending: number; running: number; failed: number; done: number; oldest_pending_id: number | null } | null;
  actions: Record<string, number>;
  open_incidents: number;
  alerts: PlatformAlert[];
  firing: string[];
  thresholds: Record<string, number>;
  generated_at: string;
  generated_at_display: string;
}
