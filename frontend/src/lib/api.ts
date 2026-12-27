export const CONTROL_PLANE_URL =
  process.env.NEXT_PUBLIC_CONTROL_PLANE_URL ?? "http://localhost:8001";

export const GATEWAY_URL =
  process.env.NEXT_PUBLIC_GATEWAY_URL ?? "http://localhost:8000";

export interface ProviderStatusItem {
  configured: boolean;
  default_model: string;
}

export interface CircuitBreakerStatus {
  provider: string;
  state: "closed" | "open" | "half_open";
  failure_count: number;
  retry_after_seconds: number;
  latency_ema_ms: number | null;
  redis_available: boolean;
}

export interface RoutingStatusResponse {
  status: string;
  fallback_enabled: boolean;
  max_retries: number;
  circuit_breaker_enabled: boolean;
  supported_policies: string[];
  providers: Record<
    string,
    {
      configured: boolean;
      default_model: string;
      circuit_breaker: CircuitBreakerStatus;
    }
  >;
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment?: string;
  providers?: Record<string, ProviderStatusItem>;
}

export interface ReadinessResponse {
  status: string;
  service: string;
  version: string;
  checks: {
    database: { status: string; detail: string };
    redis: { status: string; detail: string };
  };
}

export interface TeamPolicy {
  id: string;
  team_id: string;
  routing_policy: string;
  default_provider: "openai" | "gemini";
  rpm_limit: number;
  budget_inr: string;
  blocked_topics: string[];
  created_at: string;
  updated_at: string;
}

export interface Team {
  id: string;
  name: string;
  slug: string;
  status: "active" | "inactive" | "suspended";
  created_at: string;
  updated_at: string;
  policy: TeamPolicy | null;
  active_key_count: number;
}

export interface TeamCreatePayload {
  name: string;
  slug?: string;
  default_provider: "openai" | "gemini";
  rpm_limit: number;
  budget_inr: number;
  initial_key_name: string;
}

export interface TeamCreateResponse extends Team {
  initial_api_key: {
    id: string;
    name: string;
    key_prefix: string;
    api_key: string;
    created_at: string;
  };
}

export interface ApiKeyMetadata {
  id: string;
  team_id: string;
  name: string;
  key_prefix: string;
  is_active: boolean;
  rpm_limit: number | null;
  created_at: string;
  last_used_at: string | null;
}

export interface TeamBudgetSummary {
  team_id: string;
  team_name: string;
  team_slug: string;
  period_month: string;
  period_day: string;
  monthly_token_budget: number | null;
  monthly_budget_inr: string;
  daily_spend_limit_inr: string | null;
  default_rpm_limit: number;
  active_key_count: number;
  tokens_consumed_month: number;
  tokens_reserved_month: number;
  remaining_tokens_month: number | null;
  token_usage_percent: number | null;
  spend_inr_month: string;
  spend_reserved_inr_month: string;
  remaining_inr_month: string | null;
  spend_usage_percent: number | null;
  spend_inr_today: string;
  remaining_inr_today: string | null;
  provider_usage_requests: number;
  estimated_usage_requests: number;
  unpriced_requests: number;
}

export interface TeamBudgetUpdatePayload {
  monthly_token_budget?: number | null;
  budget_inr?: number;
  daily_spend_limit_inr?: number | null;
}

export interface TeamCacheSummary {
  team_id: string;
  team_name: string;
  team_slug: string;
  cache_enabled: boolean;
  cache_similarity_threshold: number;
  cache_ttl_seconds: number | null;
  active_entries: number;
  total_lookups: number;
  total_hits: number;
  total_misses: number;
  total_errors: number;
  hit_rate_percent: number;
  avg_embedding_latency_ms: number | null;
  avg_search_latency_ms: number | null;
  avg_store_latency_ms: number | null;
  estimated_calls_avoided: number;
  estimated_savings_inr: string;
}

export interface CacheEntryMetadata {
  id: string;
  team_id: string;
  model: string;
  embedding_model: string;
  embedding_dim: number;
  prompt_version: string | null;
  hit_count: number;
  cache_metadata: Record<string, unknown>;
  created_at: string;
  expires_at: string;
}

export interface GuardrailEventItem {
  id: string;
  team_id: string;
  request_id: string;
  stage: string;
  rule_type: string;
  action: string;
  detail: string;
  created_at: string;
}

export interface TeamGuardrailSummary {
  team_id: string;
  team_name: string;
  team_slug: string;
  pii_redaction_enabled: boolean;
  pii_restore_placeholders: boolean;
  blocked_topics: string[];
  prompt_injection_protection_enabled: boolean;
  prompt_injection_action: "block" | "flag";
  json_schema_validation_enabled: boolean;
  json_schema_repair_enabled: boolean;
  total_events: number;
  blocked_count: number;
  redacted_count: number;
  flagged_count: number;
  repaired_count: number;
  recent_events: GuardrailEventItem[];
}

export interface ApiKeyCreatedResponse extends ApiKeyMetadata {
  api_key: string;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    ...init,
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
    cache: "no-store",
  });

  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body?.detail === "string") {
        message = body.detail;
      } else if (typeof body?.error?.message === "string") {
        message = body.error.message;
      }
    } catch {
      // Keep default error message when response body is not JSON.
    }
    throw new ApiError(message, response.status);
  }
  return response.json() as Promise<T>;
}

export function getGatewayHealth() {
  return fetchJson<HealthResponse>(`${GATEWAY_URL}/health`);
}

export function getGatewayReadiness() {
  return fetchJson<ReadinessResponse>(`${GATEWAY_URL}/health/ready`);
}

export function getGatewayRoutingStatus() {
  return fetchJson<RoutingStatusResponse>(`${GATEWAY_URL}/health/routing`);
}

export function listTeams() {
  return fetchJson<Team[]>(`${CONTROL_PLANE_URL}/api/teams`);
}

export function createTeam(payload: TeamCreatePayload) {
  return fetchJson<TeamCreateResponse>(`${CONTROL_PLANE_URL}/api/teams`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listTeamKeys(teamId: string) {
  return fetchJson<ApiKeyMetadata[]>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/keys`);
}

export function createTeamKey(teamId: string, name: string) {
  return fetchJson<ApiKeyCreatedResponse>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/keys`, {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export function revokeTeamKey(teamId: string, keyId: string) {
  return fetchJson<ApiKeyMetadata>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/keys/${keyId}/revoke`,
    { method: "POST" }
  );
}

export function listTeamBudgets() {
  return fetchJson<TeamBudgetSummary[]>(`${CONTROL_PLANE_URL}/api/teams/budgets/summary`);
}

export function updateTeamBudget(teamId: string, payload: TeamBudgetUpdatePayload) {
  return fetchJson<TeamBudgetSummary>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/budget`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function listCacheSummaries() {
  return fetchJson<TeamCacheSummary[]>(`${CONTROL_PLANE_URL}/api/teams/cache/summary`);
}

export function updateTeamCacheConfig(
  teamId: string,
  payload: {
    cache_enabled?: boolean;
    cache_similarity_threshold?: number;
    cache_ttl_seconds?: number | null;
  }
) {
  return fetchJson<TeamCacheSummary>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/cache/config`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function listTeamCacheEntries(teamId: string) {
  return fetchJson<CacheEntryMetadata[]>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/cache/entries`);
}

export function invalidateTeamCache(teamId: string) {
  return fetchJson<{ deleted_count: number }>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/cache`, {
    method: "DELETE",
  });
}

export function invalidateCacheEntry(teamId: string, entryId: string) {
  return fetchJson<{ deleted_count: number }>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/cache/${entryId}`,
    { method: "DELETE" }
  );
}

export function listGuardrailSummaries() {
  return fetchJson<TeamGuardrailSummary[]>(`${CONTROL_PLANE_URL}/api/teams/guardrails/summary`);
}

export function getTeamGuardrails(teamId: string) {
  return fetchJson<TeamGuardrailSummary>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/guardrails`);
}

export function updateTeamGuardrails(
  teamId: string,
  payload: Partial<{
    pii_redaction_enabled: boolean;
    pii_restore_placeholders: boolean;
    blocked_topics: string[];
    prompt_injection_protection_enabled: boolean;
    prompt_injection_action: "block" | "flag";
    json_schema_validation_enabled: boolean;
    json_schema_repair_enabled: boolean;
  }>
) {
  return fetchJson<TeamGuardrailSummary>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/guardrails`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

// =============================================================================
// M6: Prompt Registry, Datasets & Evaluations
// =============================================================================

export interface PromptVersion {
  id: string;
  prompt_id: string;
  team_id: string;
  version_number: number;
  template: string;
  required_variables: string[];
  optional_variables: string[];
  default_values: Record<string, unknown>;
  status: "draft" | "promoted" | "archived" | string;
  commit_message: string;
  promoted_at: string | null;
  promoted_by: string | null;
  created_at: string;
}

export interface PromptSummary {
  id: string;
  team_id: string;
  name: string;
  description: string;
  tags: string[];
  promoted_version_id: string | null;
  promoted_version_number: number | null;
  latest_version_number: number;
  version_count: number;
  created_at: string;
  updated_at: string;
}

export interface PromptDetail extends PromptSummary {
  versions: PromptVersion[];
}

export interface PromptCreatePayload {
  name: string;
  description?: string;
  tags?: string[];
  template: string;
  required_variables?: string[];
  optional_variables?: string[];
  default_values?: Record<string, unknown>;
  commit_message?: string;
}

export interface PromptVersionCreatePayload {
  template: string;
  required_variables?: string[];
  optional_variables?: string[];
  default_values?: Record<string, unknown>;
  commit_message?: string;
}

export interface DatasetCaseInput {
  input_messages: Array<{ role: string; content: string }>;
  variables?: Record<string, unknown>;
  expected_answer?: string | null;
  expected_properties?: Record<string, unknown> | null;
  rubric?: string | null;
  category?: string | null;
  tags?: string[];
}

export interface DatasetCase extends DatasetCaseInput {
  id: string;
  case_index: number;
}

export interface DatasetSummary {
  id: string;
  team_id: string;
  name: string;
  description: string;
  category: string;
  tags: string[];
  version: number;
  case_count: number;
  created_at: string;
  updated_at: string;
}

export interface DatasetDetail extends DatasetSummary {
  cases: DatasetCase[];
}

export interface EvalCombinationResult {
  id: string;
  prompt_version_id: string | null;
  prompt_label: string;
  model: string;
  provider: string | null;
  scoring_method: string;
  judge_model: string | null;
  accuracy_score: number | null;
  passed_cases: number;
  failed_cases: number;
  error_cases: number;
  avg_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  usage_source: string;
  estimated_cost_inr: string | null;
  pricing_status: string;
}

export interface EvalCaseResult {
  id: string;
  combination_id: string;
  case_index: number;
  status: "passed" | "failed" | "error" | string;
  score: number | null;
  scoring_method: string;
  rubric: string | null;
  judge_model: string | null;
  latency_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  usage_source: string;
  cost_inr: string | null;
  pricing_status: string;
  response_preview: string | null;
  details: Record<string, unknown>;
  error_message: string | null;
  request_id: string | null;
}

export interface EvalRunSummary {
  id: string;
  team_id: string;
  dataset_id: string | null;
  dataset_name: string;
  dataset_version: number;
  prompt_version_ids: string[];
  models: string[];
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | string;
  cancel_requested: boolean;
  total_tasks: number;
  completed_tasks: number;
  failed_tasks: number;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface EvalRunDetail extends EvalRunSummary {
  combinations: EvalCombinationResult[];
}

export interface EvalCompareResponse {
  run_id: string;
  dataset_name: string;
  dataset_version: number;
  combinations: EvalCombinationResult[];
  tradeoff_summary: string[];
}

export function listPrompts(teamId: string, params?: { search?: string; tag?: string }) {
  const qs = new URLSearchParams();
  if (params?.search) qs.set("search", params.search);
  if (params?.tag) qs.set("tag", params.tag);
  const query = qs.toString() ? `?${qs.toString()}` : "";
  return fetchJson<PromptSummary[]>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/prompts${query}`);
}

export function createPrompt(teamId: string, payload: PromptCreatePayload) {
  return fetchJson<PromptDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/prompts`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getPrompt(teamId: string, promptId: string) {
  return fetchJson<PromptDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/prompts/${promptId}`);
}

export function createPromptVersion(
  teamId: string,
  promptId: string,
  payload: PromptVersionCreatePayload
) {
  return fetchJson<PromptVersion>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/prompts/${promptId}/versions`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function promotePromptVersion(
  teamId: string,
  promptId: string,
  versionNumber: number,
  actor?: string
) {
  const headers: Record<string, string> = {};
  if (actor && actor.trim()) {
    headers["X-Tomato-Actor"] = actor.trim();
  }
  return fetchJson<PromptDetail>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/prompts/${promptId}/versions/${versionNumber}/promote`,
    {
      method: "POST",
      headers,
      body: JSON.stringify(actor?.trim() ? { promoted_by: actor.trim() } : {}),
    }
  );
}

export function listDatasets(teamId: string) {
  return fetchJson<DatasetSummary[]>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/datasets`);
}

export function createDataset(
  teamId: string,
  payload: {
    name: string;
    description?: string;
    category?: string;
    tags?: string[];
    cases: DatasetCaseInput[];
  }
) {
  return fetchJson<DatasetDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/datasets`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getDataset(teamId: string, datasetId: string) {
  return fetchJson<DatasetDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/datasets/${datasetId}`);
}

export function updateDataset(
  teamId: string,
  datasetId: string,
  payload: Partial<{
    name: string;
    description: string;
    category: string;
    tags: string[];
    cases: DatasetCaseInput[];
  }>
) {
  return fetchJson<DatasetDetail>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/datasets/${datasetId}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    }
  );
}

export function deleteDataset(teamId: string, datasetId: string) {
  return fetch(`${CONTROL_PLANE_URL}/api/teams/${teamId}/datasets/${datasetId}`, {
    method: "DELETE",
    cache: "no-store",
  }).then((res) => {
    if (!res.ok) {
      throw new Error(`Failed to delete dataset (${res.status})`);
    }
  });
}

export function listEvalRuns(teamId: string) {
  return fetchJson<EvalRunSummary[]>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations`);
}

export function createEvalRun(
  teamId: string,
  payload: {
    dataset_id: string;
    prompt_version_ids: string[];
    models: string[];
    idempotency_key?: string;
  },
  evalApiKey: string
) {
  return fetchJson<EvalRunDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations`, {
    method: "POST",
    headers: {
      "X-Tomato-Eval-Api-Key": evalApiKey.trim(),
    },
    body: JSON.stringify(payload),
  });
}

export function getEvalRun(teamId: string, runId: string) {
  return fetchJson<EvalRunDetail>(`${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations/${runId}`);
}

export function listEvalCases(teamId: string, runId: string) {
  return fetchJson<EvalCaseResult[]>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations/${runId}/cases`
  );
}

export function cancelEvalRun(teamId: string, runId: string) {
  return fetchJson<EvalRunDetail>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations/${runId}/cancel`,
    { method: "POST" }
  );
}

export function compareEvalRun(teamId: string, runId: string) {
  return fetchJson<EvalCompareResponse>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/evaluations/${runId}/compare`
  );
}

// =============================================================================
// M7: Observability, Distributed Tracing & Analytics
// =============================================================================

export interface ObservabilitySummary {
  team_id: string;
  range_start: string;
  range_end: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  http_4xx_count: number;
  http_5xx_count: number;
  success_rate_percent: number | null;
  error_rate_percent: number | null;
  requests_per_minute: number;
  avg_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  p99_latency_ms: number | null;
  avg_provider_latency_ms: number | null;
  avg_gateway_overhead_ms: number | null;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
  provider_usage_requests: number;
  estimated_usage_requests: number;
  unavailable_usage_requests: number;
  total_spend_inr: string | null;
  unconfigured_pricing_requests: number;
  cache_hits: number;
  cache_misses: number;
  cache_bypasses: number;
  cache_hit_rate_percent: number | null;
  cache_savings_estimate_inr: string;
  fallback_count: number;
  retry_count: number;
  guardrail_blocked_count: number;
  pii_redacted_count: number;
  prompt_injection_count: number;
  json_schema_repair_count: number;
}

export interface TimeBucketPoint {
  bucket: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  error_rate_percent: number | null;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  spend_inr: string | null;
  cache_hits: number;
  cache_misses: number;
}

export interface ProviderAnalyticsItem {
  provider: string;
  model: string;
  total_requests: number;
  successful_requests: number;
  failed_requests: number;
  failure_rate_percent: number | null;
  avg_latency_ms: number | null;
  fallback_count: number;
  retry_count: number;
  total_tokens: number;
  spend_inr: string | null;
  unconfigured_pricing_requests: number;
}

export interface TraceListItem {
  id: string;
  request_id: string;
  team_id: string | null;
  api_key_prefix: string | null;
  timestamp: string;
  request_type: string;
  is_streaming: boolean;
  http_status: number;
  status: string;
  requested_model: string;
  selected_provider: string | null;
  selected_model: string | null;
  routing_policy: string | null;
  fallback_used: boolean;
  retry_count: number;
  duration_ms: number;
  total_tokens: number;
  usage_source: string;
  cost_inr: string | null;
  pricing_status: string;
  cache_outcome: string;
  pii_detected: boolean;
  prompt_version: number | null;
  eval_run_id: string | null;
}

export interface TraceDetail extends TraceListItem {
  api_key_id: string | null;
  endpoint: string;
  error_code: string | null;
  stream_error_stage: string | null;
  fallback_provider: string | null;
  fallback_model: string | null;
  attempt_count: number;
  provider_failure_reason: string | null;
  circuit_breaker_outcome: string | null;
  input_tokens: number;
  output_tokens: number;
  cache_lookup_ms: number | null;
  cache_similarity: number | null;
  cache_savings_estimate_inr: string | null;
  pii_categories: string[];
  blocked_topic_outcome: string | null;
  prompt_injection_outcome: string | null;
  output_redaction_outcome: string | null;
  json_schema_outcome: string | null;
  repair_retry_outcome: string | null;
  prompt_id: string | null;
  eval_combination_id: string | null;
  gateway_overhead_ms: number | null;
  provider_duration_ms: number | null;
  queue_enqueue_ms: number | null;
  worker_processing_ms: number | null;
}

export interface TraceListResponse {
  items: TraceListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface QueueHealthResponse {
  stream_key: string;
  dlq_key: string;
  consumer_group: string;
  stream_length: number | null;
  dlq_length: number | null;
  pending_count: number | null;
  redis_available: boolean;
  worker_stats: Record<string, string>;
}

function buildQuery(params?: Record<string, string | number | undefined>) {
  if (!params) return "";
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") qs.set(k, String(v));
  }
  const str = qs.toString();
  return str ? `?${str}` : "";
}

export function getObservabilitySummary(
  teamId: string,
  params?: { start?: string; end?: string; provider?: string; model?: string }
) {
  return fetchJson<ObservabilitySummary>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/observability/summary${buildQuery(params)}`
  );
}

export function getObservabilityTraffic(
  teamId: string,
  params?: { start?: string; end?: string; provider?: string; model?: string }
) {
  return fetchJson<TimeBucketPoint[]>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/observability/traffic${buildQuery(params)}`
  );
}

export function getObservabilityProviders(
  teamId: string,
  params?: { start?: string; end?: string }
) {
  return fetchJson<ProviderAnalyticsItem[]>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/observability/providers${buildQuery(params)}`
  );
}

export function listTraces(
  teamId: string,
  params?: {
    start?: string;
    end?: string;
    provider?: string;
    model?: string;
    status?: string;
    request_id?: string;
    limit?: number;
    offset?: number;
  }
) {
  return fetchJson<TraceListResponse>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/traces${buildQuery(params)}`
  );
}

export function getTraceDetail(teamId: string, requestId: string) {
  return fetchJson<TraceDetail>(
    `${CONTROL_PLANE_URL}/api/teams/${teamId}/traces/${encodeURIComponent(requestId)}`
  );
}

export function getQueueHealth() {
  return fetchJson<QueueHealthResponse>(`${CONTROL_PLANE_URL}/api/observability/queue`);
}

// =============================================================================
// M8: Refund Resolution Reference Agent (simulated demo — no real payments)
// =============================================================================

// All browser requests go through the same-origin Next.js server-side proxy so
// server-only upstream URL and authentication token are never exposed to clients.
const REFUND_AGENT_PROXY_BASE = "/api/refund-agent";

export interface DemoCustomer {
  customer_id: string;
  name: string;
  email: string;
  phone: string;
}

export interface DemoOrderItem {
  item_id: string;
  product_name: string;
  quantity: number;
  unit_price: string;
  item_status: string;
}

export interface DemoRefund {
  refund_id: string;
  order_id: string;
  customer_id: string;
  refund_amount: string;
  refund_reason: string;
  refund_status: "pending" | "processed" | "failed" | string;
  is_simulated: boolean;
  note: string;
  created_at: string | null;
  processed_at: string | null;
  audit_history?: Array<{
    previous_status: string | null;
    new_status: string;
    note: string;
    actor: string;
    created_at: string | null;
  }>;
}

export interface DemoOrder {
  order_id: string;
  customer_id: string;
  order_date: string;
  order_status: string;
  total_amount: string;
  currency: string;
  payment_status: string;
  delivery_status: string;
  delivered_at: string | null;
  items: DemoOrderItem[];
  refunds: DemoRefund[];
}

export interface EligibilityDecision {
  eligible: boolean;
  code: string;
  reason: string;
  max_refundable_amount: string;
  already_refunded_amount: string;
  remaining_refundable_amount: string;
  applicable_policy: string;
  required_next_action: string;
  is_simulated: boolean;
}

export interface RefundChatResponse {
  reply: string;
  tool_executions: Array<{
    tool_call_id: string;
    tool_name: string;
    status: string;
    result: Record<string, unknown>;
  }>;
  pending_confirmation: {
    order_id: string;
    customer_id: string;
    amount: string;
    reason: string;
  } | null;
  gateway_request_ids: string[];
  prompt_version: string | null;
  error: string | null;
  is_simulated: boolean;
}

export function getDemoAuthSession() {
  return fetchJson<{ authenticated: boolean; configured: boolean }>("/api/demo-auth/session");
}

export function loginDemoAccess(passcode: string) {
  return fetchJson<{ authenticated: boolean }>("/api/demo-auth/login", {
    method: "POST",
    body: JSON.stringify({ passcode }),
  });
}

export function logoutDemoAccess() {
  return fetchJson<{ authenticated: boolean }>("/api/demo-auth/logout", {
    method: "POST",
  });
}

export function listDemoCustomers() {
  return fetchJson<DemoCustomer[]>(`${REFUND_AGENT_PROXY_BASE}/customers`);
}

export function listCustomerOrders(customerId: string) {
  return fetchJson<DemoOrder[]>(
    `${REFUND_AGENT_PROXY_BASE}/customers/${encodeURIComponent(customerId)}/orders`
  );
}

export function checkRefundEligibility(
  orderId: string,
  customerId: string,
  requestedAmount?: number
) {
  return fetchJson<EligibilityDecision>(
    `${REFUND_AGENT_PROXY_BASE}/orders/${encodeURIComponent(orderId)}/check-eligibility`,
    {
      method: "POST",
      body: JSON.stringify({
        customer_id: customerId,
        ...(requestedAmount !== undefined ? { requested_amount: requestedAmount } : {}),
      }),
    }
  );
}

export function createSimulatedRefund(
  orderId: string,
  payload: {
    customer_id: string;
    amount: number;
    reason: string;
    confirmed: boolean;
    idempotency_key?: string;
  }
) {
  return fetchJson<DemoRefund>(
    `${REFUND_AGENT_PROXY_BASE}/orders/${encodeURIComponent(orderId)}/refunds`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
}

export function simulateRefundProcessing(
  refundId: string,
  targetStatus: "processed" | "failed",
  note?: string
) {
  return fetchJson<DemoRefund>(
    `${REFUND_AGENT_PROXY_BASE}/refunds/${encodeURIComponent(refundId)}/simulate-processing`,
    {
      method: "POST",
      body: JSON.stringify({ target_status: targetStatus, note: note ?? "" }),
    }
  );
}

export function sendRefundAgentChat(payload: {
  customer_id: string;
  messages: Array<{ role: "user" | "assistant"; content: string }>;
  confirm_refund?: boolean;
  session_id?: string;
}) {
  return fetchJson<RefundChatResponse>(`${REFUND_AGENT_PROXY_BASE}/chat`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
