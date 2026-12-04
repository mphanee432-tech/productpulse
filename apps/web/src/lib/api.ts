export const DEMO_WORKSPACE_ID = "00000000-0000-4000-8000-000000000001";

export type WorkspaceType = "synthetic" | "real_world";
export type WorkspaceRole = "admin" | "pm" | "analyst" | "viewer";

export interface WorkspaceSummary {
  id: string;
  name: string;
  workspace_type: WorkspaceType;
  role: WorkspaceRole;
  created_at: string;
}

export interface WorkspaceListResponse {
  workspaces: WorkspaceSummary[];
}

export interface CreateWorkspaceRequest {
  name: string;
  workspace_type: WorkspaceType;
}

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  return (configured && configured.length > 0 ? configured : DEFAULT_API_BASE_URL).replace(
    /\/+$/,
    "",
  );
}

export interface DemoSeedSummary {
  customers_count: number;
  support_tickets_count: number;
  embedded_tickets_count: number;
  embeddings_populated: boolean;
}

export interface DemoSeedResponse {
  workspace_id: string;
  dataset_version: string;
  provenance: "synthetic";
  already_seeded: boolean;
  summary: DemoSeedSummary;
}

export interface MonthlyChurnPoint {
  period: string;
  enterprise_churn_pct: number;
  overall_churn_pct: number;
}

export interface WorkspaceKpiSummary {
  enterprise_churn_nov_pct: number;
  enterprise_churn_oct_pct: number;
  enterprise_mrr_nov_usd: number;
  overall_mrr_nov_usd: number;
  enterprise_performance_tickets: number;
  total_support_tickets: number;
}

export interface EvidenceItem {
  evidence_id: string;
  source_type: "governed_sql";
  source_ref: string;
  dataset_version: string;
  provenance: "synthetic";
  metric: string;
  value: number;
  unit: string;
  period: string | null;
  segment: string | null;
  sample_size: number | null;
  limitations: string[];
}

export interface WorkspaceMetricsResponse {
  workspace_id: string;
  dataset_version: string;
  provenance: "synthetic";
  kpis: WorkspaceKpiSummary;
  churn_trend: MonthlyChurnPoint[];
  segment_metrics: EvidenceItem[];
  evidence_items: EvidenceItem[];
  limitations: string[];
}

export interface RetrievedEvidence {
  ticket_id: string;
  subject: string;
  excerpt: string;
  category: string;
  severity: string;
  segment: string;
  rrf_score: number;
  vector_rank: number | null;
  fts_rank: number | null;
  source_ref: string;
  dataset_version: string;
  provenance: "synthetic" | "real_world" | "customer_uploaded";
  source_url?: string | null;
  external_id?: string | null;
  limitations: string[];
}

export type InvestigationRoute = "analytics_only" | "feedback_only" | "both";

export interface InvestigationSynthesis {
  executive_summary: string;
  key_findings: string[];
  hypotheses: string[];
  recommended_actions: string[];
  cited_evidence_ids: string[];
}

export interface ToolCallTrace {
  tool_name: string;
  status: "ok" | "empty" | "error";
  latency_ms: number;
  error_code: string | null;
  retryable: boolean;
  cost_of_undo_tier: "tier_1_read_only" | "tier_2_cleanup" | "tier_3_irreversible";
}

export interface LlmCallsTrace {
  count: number;
  provider: string | null;
  actual_model: string | null;
  retries: number;
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number | null;
}

export type ExecutionMode = "single_agent" | "multi_agent";
export type InvestigationOutcome = "COMPLETED" | "PARTIAL" | "FAILED";
export type LoopExitReason =
  | "passed"
  | "same_failure_twice"
  | "retry_cap_reached"
  | "llm_call_cap_reached"
  | "deadline_exceeded";

export interface ExecutionTraceSummary {
  tools_called: ToolCallTrace[];
  llm_calls: LlmCallsTrace;
  total_latency_ms: number;
  outcome?: InvestigationOutcome;
  loop_exit_reason?: LoopExitReason;
  synthesis_retries?: number;
  execution_mode?: ExecutionMode;
  frozen_nodes_reused?: string[];
}

export interface V0InvestigationResponse {
  thread_id: string;
  status: string;
  outcome?: InvestigationOutcome;
  route: InvestigationRoute;
  agents_executed: string[];
  query: string;
  workspace_id: string;
  dataset_version: string;
  provenance: "synthetic";
  synthesis: InvestigationSynthesis;
  validation_passed: boolean;
  validation_warnings: string[];
  metrics_evidence: EvidenceItem[];
  feedback_evidence: RetrievedEvidence[];
  limitations: string[];
  execution_trace?: ExecutionTraceSummary;
}

interface ApiErrorBody {
  detail?: string | { code?: string; message?: string };
}

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let detail = `Request failed with HTTP ${response.status}`;
    try {
      const errBody = (await response.json()) as ApiErrorBody;
      if (typeof errBody.detail === "string" && errBody.detail.trim().length > 0) {
        detail = errBody.detail;
      } else if (errBody.detail && typeof errBody.detail === "object") {
        const code = errBody.detail.code ? `[${errBody.detail.code}] ` : "";
        const msg = errBody.detail.message ?? detail;
        detail = `${code}${msg}`;
      }
    } catch {
      // Fall back to HTTP status text when body is not JSON
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

function buildAuthHeaders(accessToken: string, includeJson = false): Record<string, string> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${accessToken}`,
  };
  if (includeJson) {
    headers["Content-Type"] = "application/json";
  }
  return headers;
}

export async function fetchWorkspaces(
  accessToken: string,
  signal?: AbortSignal,
): Promise<WorkspaceListResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces`, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
    signal,
  });
  return parseJsonOrThrow<WorkspaceListResponse>(response);
}

export async function createWorkspace(
  payload: CreateWorkspaceRequest,
  accessToken: string,
): Promise<WorkspaceSummary> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces`, {
    method: "POST",
    headers: buildAuthHeaders(accessToken, true),
    body: JSON.stringify(payload),
  });
  return parseJsonOrThrow<WorkspaceSummary>(response);
}

export async function fetchWorkspaceDetail(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<WorkspaceSummary> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}`, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
    signal,
  });
  return parseJsonOrThrow<WorkspaceSummary>(response);
}

export async function seedDemoWorkspace(accessToken: string): Promise<DemoSeedResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/demo/seed`, {
    method: "POST",
    headers: buildAuthHeaders(accessToken, true),
  });
  return parseJsonOrThrow<DemoSeedResponse>(response);
}

export async function fetchWorkspaceMetrics(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<WorkspaceMetricsResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/metrics`, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
    signal,
  });
  return parseJsonOrThrow<WorkspaceMetricsResponse>(response);
}

export interface StreamEventFrame {
  sequence: number;
  eventType: string;
  payload: Record<string, unknown>;
}

export interface RunEventRecord {
  sequence: number;
  event_type: string;
  event_payload: Record<string, unknown>;
  created_at: string;
}

export interface RunEventsSnapshot {
  investigation_id: string;
  workspace_id: string;
  status: string;
  events: RunEventRecord[];
  result_payload: V0InvestigationResponse | null;
}

export async function fetchInvestigationEvents(
  workspaceId: string,
  investigationId: string,
  afterSequence: number,
  accessToken: string,
): Promise<RunEventsSnapshot> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/investigations/${investigationId}/events?after_sequence=${afterSequence}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
    },
  );
  return parseJsonOrThrow<RunEventsSnapshot>(response);
}

export async function streamV0Investigation(
  workspaceId: string,
  accessToken: string,
  query: string,
  onEvent: (frame: StreamEventFrame) => void,
  topK = 6,
  executionMode: ExecutionMode = "multi_agent",
): Promise<V0InvestigationResponse | null> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/investigations/v0/stream`,
    {
      method: "POST",
      headers: {
        ...buildAuthHeaders(accessToken, true),
        Accept: "text/event-stream",
      },
      body: JSON.stringify({ query, top_k: topK, execution_mode: executionMode }),
    },
  );

  if (!response.ok) {
    await parseJsonOrThrow<unknown>(response);
  }
  if (!response.body) {
    throw new Error("Streaming response body is unavailable.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalResult: V0InvestigationResponse | null = null;

  const processBlock = (block: string) => {
    const trimmed = block.trim();
    if (!trimmed) {
      return;
    }
    let sequence = 0;
    let eventType = "message";
    let dataRaw = "";
    for (const line of trimmed.split(/\r?\n/)) {
      if (line.startsWith("id:")) {
        sequence = Number.parseInt(line.slice(3).trim(), 10) || 0;
      } else if (line.startsWith("event:")) {
        eventType = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataRaw += line.slice(5).trim();
      }
    }
    if (!dataRaw) {
      return;
    }
    const payload = JSON.parse(dataRaw) as Record<string, unknown>;
    onEvent({ sequence, eventType, payload });
    if (eventType === "investigation_completed" && payload.result) {
      finalResult = payload.result as V0InvestigationResponse;
    } else if (eventType === "investigation_error") {
      const msg =
        typeof payload.message === "string" ? payload.message : "Investigation stream failed.";
      throw new Error(msg);
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() ?? "";
    for (const part of parts) {
      processBlock(part);
    }
  }
  if (buffer.trim().length > 0) {
    processBlock(buffer);
  }
  return finalResult;
}

export type DataSourceType = "csv_upload" | "github_issues" | "synthetic_seed";
export type DataProvenance = "synthetic" | "real_world" | "customer_uploaded";
export type IngestionJobStatus = "RUNNING" | "COMPLETED" | "PARTIAL" | "FAILED";

export interface IngestionErrorItem {
  row_number: number | null;
  field: string;
  message: string;
}

export interface IngestionJobRecord {
  id: string;
  workspace_id: string;
  source_id: string;
  triggered_by: string;
  status: IngestionJobStatus;
  total_records: number;
  imported_count: number;
  duplicate_count: number;
  rejected_count: number;
  errors: IngestionErrorItem[];
  started_at: string;
  completed_at: string | null;
}

export interface DataSourceRecord {
  id: string;
  workspace_id: string;
  source_type: DataSourceType;
  name: string;
  config: Record<string, unknown>;
  provenance: DataProvenance;
  status: string;
  created_by: string;
  created_at: string;
  last_synced_at: string | null;
  latest_job: IngestionJobRecord | null;
}

export interface DataSourceListResponse {
  sources: DataSourceRecord[];
}

export interface IngestionJobListResponse {
  jobs: IngestionJobRecord[];
}

export interface IngestionRunResponse {
  source: DataSourceRecord;
  job: IngestionJobRecord;
}

export async function fetchDataSources(
  workspaceId: string,
  accessToken: string,
): Promise<DataSourceListResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/sources`, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
  });
  return parseJsonOrThrow<DataSourceListResponse>(response);
}

export async function fetchIngestionJobs(
  workspaceId: string,
  accessToken: string,
): Promise<IngestionJobListResponse> {
  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/ingestions`, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
  });
  return parseJsonOrThrow<IngestionJobListResponse>(response);
}

export type CsvUploadFormat = "standard" | "github_issues";

export interface UploadCsvSourceOptions {
  csvFormat?: CsvUploadFormat;
  repository?: string;
}

export async function uploadCsvSource(
  workspaceId: string,
  accessToken: string,
  sourceName: string,
  file: File,
  options?: UploadCsvSourceOptions,
): Promise<IngestionRunResponse> {
  const formData = new FormData();
  formData.append("source_name", sourceName);
  formData.append("file", file);
  if (options?.csvFormat) {
    formData.append("csv_format", options.csvFormat);
  }
  const trimmedRepo = options?.repository?.trim();
  if (trimmedRepo) {
    formData.append("repository", trimmedRepo);
  }

  const response = await fetch(`${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/sources/csv`, {
    method: "POST",
    headers: buildAuthHeaders(accessToken),
    body: formData,
  });
  return parseJsonOrThrow<IngestionRunResponse>(response);
}

export async function syncGitHubSource(
  workspaceId: string,
  accessToken: string,
  repo: string,
  limit: number,
): Promise<IngestionRunResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/sources/github`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify({ repo, limit }),
    },
  );
  return parseJsonOrThrow<IngestionRunResponse>(response);
}

export interface FeedbackRecordItem {
  id: string;
  subject: string;
  body: string;
  excerpt: string;
  category: string;
  severity: string;
  sentiment: string;
  segment: string;
  provenance: DataProvenance;
  customer_id: string | null;
  customer_name: string | null;
  external_id: string | null;
  source_url: string | null;
  source_ref: string;
  created_at: string;
}

export interface FeedbackCountBucket {
  label: string;
  record_count: number;
  distinct_customer_count: number;
}

export interface FeedbackListResponse {
  workspace_id: string;
  items: FeedbackRecordItem[];
  total_count: number;
  limit: number;
  offset: number;
  has_more: boolean;
  applied_filters: Record<string, string | null>;
}

export interface FeedbackThemesResponse {
  workspace_id: string;
  total_records: number;
  distinct_customers: number;
  records_without_customer_id: number;
  by_category: FeedbackCountBucket[];
  by_sentiment: FeedbackCountBucket[];
  by_segment: FeedbackCountBucket[];
  by_provenance: FeedbackCountBucket[];
  top_feature_requests: FeedbackRecordItem[];
  counting_rules: string[];
  limitations: string[];
}

export interface FeedbackFilters {
  q?: string;
  category?: string;
  sentiment?: string;
  segment?: string;
  provenance?: string;
  limit?: number;
  offset?: number;
}

export async function fetchWorkspaceFeedback(
  workspaceId: string,
  filters: FeedbackFilters,
  accessToken: string,
  signal?: AbortSignal,
): Promise<FeedbackListResponse> {
  const params = new URLSearchParams();
  if (filters.q?.trim()) params.set("q", filters.q.trim());
  if (filters.category) params.set("category", filters.category);
  if (filters.sentiment) params.set("sentiment", filters.sentiment);
  if (filters.segment) params.set("segment", filters.segment);
  if (filters.provenance) params.set("provenance", filters.provenance);
  params.set("limit", String(filters.limit ?? 20));
  params.set("offset", String(filters.offset ?? 0));

  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/feedback?${params.toString()}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<FeedbackListResponse>(response);
}

export async function fetchWorkspaceFeedbackThemes(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<FeedbackThemesResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/feedback/themes`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<FeedbackThemesResponse>(response);
}

export interface MetricDefinition {
  metric_id: string;
  display_name: string;
  business_purpose: string;
  formula: string;
  numerator: string;
  denominator: string;
  grain: string;
  version: string;
  missing_data_behaviour: string;
}

export interface AnalyticsKpiSummary {
  active_accounts: number | null;
  churned_accounts: number | null;
  eligible_accounts: number | null;
  mrr: number | null;
  arr: number | null;
  logo_churn_pct: number | null;
  customer_retention_pct: number | null;
  mrr_delta_pct: number | null;
}

export interface MonthlyAnalyticsPoint {
  period_month: string;
  mrr: number;
  arr: number;
  active_accounts: number;
  churned_accounts: number;
  overall_churn_pct: number | null;
  overall_retention_pct: number | null;
  enterprise_churn_pct: number | null;
}

export interface SegmentAnalyticsRow {
  segment: string;
  active_accounts: number;
  churned_accounts: number;
  eligible_accounts: number;
  mrr: number;
  arr: number;
  logo_churn_pct: number | null;
  customer_retention_pct: number | null;
}

export interface FeatureAdoptionRow {
  event_name: string;
  display_name: string;
  is_error_event: boolean;
  event_count: number;
  distinct_customers: number;
  eligible_customers: number;
  adoption_pct: number | null;
}

export interface FunnelStageRow {
  stage_id: string;
  stage_name: string;
  description: string;
  customer_count: number;
  conversion_from_start_pct: number | null;
  step_conversion_pct: number | null;
}

export interface WorkspaceAnalyticsResponse {
  workspace_id: string;
  has_business_metrics: boolean;
  provenance: "synthetic" | "real_world" | "unavailable";
  selected_period: string | null;
  selected_segment: string | null;
  available_periods: string[];
  available_segments: string[];
  kpis: AnalyticsKpiSummary;
  monthly_trends: MonthlyAnalyticsPoint[];
  segment_comparison: SegmentAnalyticsRow[];
  feature_adoption: FeatureAdoptionRow[];
  funnel_stages: FunnelStageRow[];
  metric_definitions: MetricDefinition[];
  limitations: string[];
}

export interface AnalyticsParams {
  periodMonth?: string;
  segment?: string;
}

export async function fetchWorkspaceAnalytics(
  workspaceId: string,
  params: AnalyticsParams,
  accessToken: string,
  signal?: AbortSignal,
): Promise<WorkspaceAnalyticsResponse> {
  const qs = new URLSearchParams();
  if (params.periodMonth) qs.set("period_month", params.periodMonth);
  if (params.segment) qs.set("segment", params.segment);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";

  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/analytics${suffix}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<WorkspaceAnalyticsResponse>(response);
}

export interface InvestigationRunSummary {
  id: string;
  workspace_id: string;
  query: string;
  execution_mode: string;
  status: string;
  created_at: string;
  completed_at: string | null;
  evidence_count: number;
  total_latency_ms: number | null;
  loop_exit_reason: string | null;
  summary_preview: string | null;
}

export interface InvestigationHistoryListResponse {
  workspace_id: string;
  items: InvestigationRunSummary[];
  total_count: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface InvestigationRunDetailResponse {
  id: string;
  workspace_id: string;
  query: string;
  execution_mode: string;
  status: string;
  created_at: string;
  completed_at: string | null;
  result_payload: V0InvestigationResponse | null;
  events: RunEventRecord[];
}

export interface InvestigationHistoryParams {
  status?: string;
  limit?: number;
  offset?: number;
}

export async function fetchInvestigationHistory(
  workspaceId: string,
  params: InvestigationHistoryParams,
  accessToken: string,
  signal?: AbortSignal,
): Promise<InvestigationHistoryListResponse> {
  const qs = new URLSearchParams();
  if (params.status) qs.set("status", params.status);
  qs.set("limit", String(params.limit ?? 20));
  qs.set("offset", String(params.offset ?? 0));

  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/investigations?${qs.toString()}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<InvestigationHistoryListResponse>(response);
}

export async function fetchInvestigationDetail(
  workspaceId: string,
  investigationId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<InvestigationRunDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/investigations/${investigationId}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<InvestigationRunDetailResponse>(response);
}

export type OpportunityStatus = "proposed" | "approved" | "rejected" | "deferred";
export type OpportunityDecisionChoice = "approved" | "rejected" | "deferred";
export type EstimationStatus = "scored" | "needs_estimate";

export interface OpportunityRiceScoreRecord {
  id: string;
  workspace_id: string;
  opportunity_id: string;
  reach: number | null;
  reach_unit: string;
  reach_period: string;
  impact: number | null;
  confidence: number | null;
  effort: number | null;
  rice_score: number | null;
  estimation_status: EstimationStatus;
  assumptions: string;
  scored_by: string | null;
  source: "agent_suggested" | "pm_manual";
  created_at: string;
}

export interface OpportunityDecisionRecord {
  id: string;
  workspace_id: string;
  opportunity_id: string;
  decision: OpportunityDecisionChoice;
  rationale: string;
  actor_user_id: string;
  decided_at: string;
}

export type ScoringFramework = "rice" | "ice" | "weighted";
export type RoadmapQuarter = "Q1" | "Q2" | "Q3" | "Q4";

export interface SolutionHypothesis {
  id: string;
  title: string;
  description: string;
  expected_benefits: string[];
  risks: string[];
  assumptions: string[];
}

export interface ExperimentProposal {
  id: string;
  solution_id: string;
  hypothesis: string;
  method: string;
  success_metric: string;
}

export interface OpportunitySolutionTree {
  desired_outcome: string;
  opportunity_summary: string;
  solution_hypotheses: SolutionHypothesis[];
  proposed_experiments: ExperimentProposal[];
  limitations: string[];
}

export interface OpportunityRecord {
  id: string;
  workspace_id: string;
  investigation_id: string | null;
  title: string;
  problem_statement: string;
  affected_segments: string[];
  supporting_evidence: string[];
  contradictory_evidence: string[];
  observed_facts: string[];
  assumptions_and_hypotheses: string[];
  confidence_rationale: string;
  limitations: string[];
  provenance: string;
  status: OpportunityStatus;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  latest_score: OpportunityRiceScoreRecord | null;
  latest_decision: OpportunityDecisionRecord | null;
  active_scoring_framework?: ScoringFramework;
  ice_inputs?: Record<string, unknown> | null;
  ice_score?: number | null;
  weighted_inputs?: Record<string, unknown> | null;
  weighted_score?: number | null;
  target_quarter?: RoadmapQuarter | null;
  strategic_theme?: string | null;
  solution_hypotheses?: SolutionHypothesis[];
  ost_tree?: OpportunitySolutionTree | null;
}

export interface OpportunityDetailResponse extends OpportunityRecord {
  score_history: OpportunityRiceScoreRecord[];
  decision_history: OpportunityDecisionRecord[];
}

export interface OpportunityListResponse {
  workspace_id: string;
  items: OpportunityRecord[];
  total_count: number;
  approved_count: number;
  scored_count: number;
  needs_estimate_count: number;
  applied_status: OpportunityStatus | null;
}

export interface DiscoverOpportunitiesResponse {
  workspace_id: string;
  opportunities: OpportunityRecord[];
}

export interface ScoreOpportunityPayload {
  reach: number | null;
  reach_unit: string;
  reach_period: string;
  impact: number | null;
  confidence: number | null;
  effort: number | null;
  assumptions: string;
}

export async function fetchWorkspaceOpportunities(
  workspaceId: string,
  status: OpportunityStatus | "",
  accessToken: string,
  signal?: AbortSignal,
): Promise<OpportunityListResponse> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities${qs}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<OpportunityListResponse>(response);
}

export async function fetchOpportunityDetail(
  workspaceId: string,
  opportunityId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<OpportunityDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<OpportunityDetailResponse>(response);
}

export async function discoverWorkspaceOpportunitiesApi(
  workspaceId: string,
  accessToken: string,
  focusQuery?: string,
): Promise<DiscoverOpportunitiesResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/discover`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify({ focus_query: focusQuery?.trim() || null }),
    },
  );
  return parseJsonOrThrow<DiscoverOpportunitiesResponse>(response);
}

export async function scoreOpportunityApi(
  workspaceId: string,
  opportunityId: string,
  payload: ScoreOpportunityPayload,
  accessToken: string,
): Promise<OpportunityDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}/scores`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<OpportunityDetailResponse>(response);
}

export async function decideOpportunityApi(
  workspaceId: string,
  opportunityId: string,
  decision: OpportunityDecisionChoice,
  rationale: string,
  accessToken: string,
): Promise<OpportunityDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}/decisions`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify({ decision, rationale }),
    },
  );
  return parseJsonOrThrow<OpportunityDetailResponse>(response);
}

// ---------------------------------------------------------------------------
// V2-S2: Module M05 — Competitive Intelligence & Market Research Types & API
// ---------------------------------------------------------------------------
export type FeatureComparisonStatus = "confirmed" | "unavailable" | "uncertain" | "unsupported";

export interface FeatureComparisonCell {
  feature_name: string;
  status: FeatureComparisonStatus;
  notes: string;
  source_url: string;
  fetched_at: string;
}

export interface CompetitiveGapItem {
  gap_title: string;
  description: string;
  evidence_ref: string;
  confidence_note: string;
}

export interface CompetitorSourceRef {
  source_url: string;
  fetched_at: string;
  provider: string;
}

export interface CompetitorProfileRecord {
  id: string;
  workspace_id: string;
  name: string;
  website_url: string;
  pricing_url: string | null;
  docs_url: string | null;
  notes: string;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  last_fetched_at: string | null;
  snapshot_count: number;
  has_analysis: boolean;
}

export interface CompetitorSnapshotRecord {
  id: string;
  workspace_id: string;
  competitor_id: string;
  source_url: string;
  provider: string;
  title: string;
  extracted_text: string;
  http_status: number | null;
  fetched_at: string;
}

export interface CompetitorAnalysisRecord {
  id: string;
  workspace_id: string;
  competitor_id: string;
  pricing_summary: string;
  feature_matrix: FeatureComparisonCell[];
  competitive_gaps: CompetitiveGapItem[];
  source_refs: CompetitorSourceRef[];
  limitations: string[];
  analyzed_at: string;
}

export interface CompetitorListResponse {
  workspace_id: string;
  items: CompetitorProfileRecord[];
  total_count: number;
}

export interface CompetitorDetailResponse {
  profile: CompetitorProfileRecord;
  snapshots: CompetitorSnapshotRecord[];
  latest_analysis: CompetitorAnalysisRecord | null;
}

export interface CreateCompetitorPayload {
  name: string;
  website_url: string;
  pricing_url?: string | null;
  docs_url?: string | null;
  notes?: string;
}

export async function fetchWorkspaceCompetitors(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<CompetitorListResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/competitors`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<CompetitorListResponse>(response);
}

export async function createWorkspaceCompetitorApi(
  workspaceId: string,
  payload: CreateCompetitorPayload,
  accessToken: string,
): Promise<CompetitorProfileRecord> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/competitors`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<CompetitorProfileRecord>(response);
}

export async function fetchCompetitorDetail(
  workspaceId: string,
  competitorId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<CompetitorDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/competitors/${competitorId}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<CompetitorDetailResponse>(response);
}

export async function runCompetitorResearchApi(
  workspaceId: string,
  competitorId: string,
  accessToken: string,
): Promise<CompetitorDetailResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/competitors/${competitorId}/research`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken),
    },
  );
  return parseJsonOrThrow<CompetitorDetailResponse>(response);
}

export async function deleteCompetitorApi(
  workspaceId: string,
  competitorId: string,
  accessToken: string,
): Promise<void> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/competitors/${competitorId}`,
    {
      method: "DELETE",
      headers: buildAuthHeaders(accessToken),
    },
  );
  if (!response.ok) {
    await parseJsonOrThrow<unknown>(response);
  }
}

// ---------------------------------------------------------------------------
// V2-S3: Module M11 — Agent Control Center & AI Evaluations Types & API
// ---------------------------------------------------------------------------
export interface ControlCenterModeBreakdown {
  single_agent: number;
  fixed_workflow?: number;
  multi_agent: number;
  other: number;
}

export interface ControlCenterRunSummary {
  id: string;
  workspace_id: string;
  query: string;
  execution_mode: string;
  status: string;
  created_at: string;
  completed_at: string | null;
  total_latency_ms: number | null;
  total_tokens: number | null;
  llm_calls: number;
  retries: number;
  loop_exit_reason: string | null;
  frozen_nodes_reused: string[];
  provider: string | null;
  actual_model: string | null;
}

export interface ControlCenterOverview {
  workspace_id: string;
  total_runs: number;
  completed_runs: number;
  partial_runs: number;
  failed_runs: number;
  running_runs: number;
  mode_breakdown: ControlCenterModeBreakdown;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  total_tokens: number;
  total_llm_calls: number;
  total_retries: number;
  repeated_failure_escalations: number;
  cost_usd_total: number | null;
  cost_status: "measured" | "unavailable_free_tier" | "mixed";
  failure_categories: Record<string, number>;
  recent_runs: ControlCenterRunSummary[];
}

export interface SanitizedTimelineStep {
  sequence: number;
  stage: string;
  event_type: string;
  status: string;
  created_at: string;
  elapsed_ms: number | null;
  summary: string;
}

export interface GovernanceChecklist {
  workspace_access_verified: boolean;
  citations_validated: boolean;
  budget_respected: boolean;
  guardrails_passed: boolean;
  loop_exit_reason: string | null;
  frozen_nodes_reused: string[];
  warnings: string[];
}

export interface ControlCenterToolCall {
  tool_name: string;
  status: string;
  latency_ms: number;
  error_code: string | null;
}

export interface ControlCenterRunDetail {
  id: string;
  workspace_id: string;
  query: string;
  execution_mode: string;
  status: string;
  created_at: string;
  completed_at: string | null;
  total_latency_ms: number | null;
  total_tokens: number | null;
  llm_calls: number;
  retries: number;
  provider: string | null;
  actual_model: string | null;
  cost_status: "measured" | "unavailable_free_tier" | "mixed";
  loop_exit_reason: string | null;
  frozen_nodes_reused: string[];
  governance: GovernanceChecklist;
  timeline: SanitizedTimelineStep[];
  tools_called: ControlCenterToolCall[];
}

export interface V1AcceptanceGate {
  gate_name: string;
  target: string;
  actual: string;
  passed: boolean;
}

export interface V1CategoryBreakdown {
  category: string;
  total: number;
  passed: number;
  pass_rate_pct: number;
}

export interface V1BaselineMetrics {
  sql_accuracy_pct: number;
  retrieval_recall_at_k_pct: number;
  security_unauthorized_successes: number;
  structured_output_compliance_pct: number;
  evidence_groundedness_pct: number;
  causal_guardrail_pass_pct: number;
  task_success_rate_pct: number;
  simple_query_p50_ms: number | null;
  simple_query_p95_ms: number | null;
  complex_query_p95_ms: number | null;
  total_llm_calls: number;
  total_retries: number;
  repeated_failure_escalations: number;
  cost_per_successful_task_usd: number | null;
  cost_status: string;
}

export interface V1BaselineReport {
  generated_at_utc: string;
  run_mode: string;
  dataset_version: string;
  workflow_mode: string;
  provider: string | null;
  actual_model: string | null;
  total_cases: number;
  passed_cases: number;
  metrics: V1BaselineMetrics;
  acceptance_gates: V1AcceptanceGate[];
  category_breakdown: V1CategoryBreakdown[];
}

export interface ArchitectureComplexityMetrics {
  complexity: "simple" | "complex";
  total_cases: number;
  passed_cases: number;
  task_success_rate_pct: number;
  groundedness_pct: number;
  causal_guardrail_pct: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  total_llm_calls: number;
  avg_llm_calls_per_run: number;
  total_retries: number;
  frozen_nodes_reused_total: number;
}

export interface ArchitectureModeMetrics {
  mode: "single_agent" | "fixed_workflow" | "multi_agent";
  total_cases: number;
  passed_cases: number;
  task_success_rate_pct: number;
  groundedness_pct: number;
  causal_guardrail_pct: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  total_llm_calls: number;
  avg_llm_calls_per_run: number;
  total_retries: number;
  repeated_failure_escalations: number;
  frozen_nodes_reused_total: number;
  total_tokens: number | null;
  cost_usd_total: number | null;
  cost_per_successful_task: number | null;
  cost_status: "measured_usd" | "unavailable_free_tier";
  by_complexity: ArchitectureComplexityMetrics[];
}

export interface ArchitectureComparisonDelta {
  task_success_rate_pp: number;
  groundedness_pp: number;
  causal_guardrail_pp: number;
  p50_latency_ms_delta: number | null;
  p95_latency_ms_delta: number | null;
  llm_call_ratio: number | null;
  retries_delta: number;
  repeated_failure_escalations_delta: number;
  frozen_nodes_reused_delta: number;
}

export interface CaseModeOutcome {
  passed: boolean;
  latency_ms: number;
  outcome: string;
  loop_exit_reason: string;
  llm_calls: number;
  retries: number;
  grounded: boolean;
  causal_guardrail_passed: boolean;
  frozen_nodes_reused: string[];
}

export interface CaseArchitectureComparison {
  case_id: string;
  query_complexity: "simple" | "complex";
  query: string;
  single_agent: CaseModeOutcome;
  multi_agent: CaseModeOutcome;
}

export interface V2ArchitectureComparisonReport {
  generated_at_utc: string;
  run_mode: string;
  dataset_version: string;
  provider: string | null;
  actual_model: string | null;
  total_cases: number;
  simple_cases: number;
  complex_cases: number;
  single_agent: ArchitectureModeMetrics;
  multi_agent: ArchitectureModeMetrics;
  delta: ArchitectureComparisonDelta;
  routing_recommendation: string;
  case_comparisons: CaseArchitectureComparison[];
  limitations: string[];
}

export interface V3ThreeWayComparisonReport {
  generated_at_utc: string;
  run_mode: string;
  dataset_version: string;
  provider: string | null;
  actual_model: string | null;
  total_cases: number;
  simple_cases: number;
  complex_cases: number;
  single_agent: ArchitectureModeMetrics;
  fixed_workflow: ArchitectureModeMetrics;
  multi_agent: ArchitectureModeMetrics;
  routing_recommendation: string;
  limitations: string[];
}

export interface ModelEvalConfig {
  config_id: string;
  provider: string;
  model_id: string;
  temperature: number;
  max_tokens: number | null;
  prompt_version: string;
}

export interface ModelComparisonEntry {
  config: ModelEvalConfig;
  metrics: ArchitectureModeMetrics;
}

export interface V3ModelComparisonReport {
  generated_at_utc: string;
  run_mode: string;
  dataset_version: string;
  execution_mode: string;
  total_cases: number;
  results: ModelComparisonEntry[];
  limitations: string[];
}

export interface DeterministicGateResult {
  gate_name: string;
  target: string;
  actual: string;
  passed: boolean;
  evidence_type: "deterministic" | "observable" | "independent_review";
}

export interface JudgeSummary {
  evidence_type: "independent_review";
  cases_judged: number;
  mean_faithfulness: number;
  mean_answer_relevancy: number;
  mean_evidence_coverage: number;
  mean_uncertainty_communication: number;
  mean_composite_score: number;
  can_override_deterministic_gates: false;
}

export interface V3RegressionReport {
  generated_at_utc: string;
  run_mode: string;
  dataset_version: string;
  execution_mode: string;
  overall_status: "PASS" | "REGRESSION_DETECTED";
  deterministic_gates: DeterministicGateResult[];
  judge_summary: JudgeSummary | null;
  limitations: string[];
}

export interface EvaluationsSummaryResponse {
  workspace_id: string;
  evidence_classification: string;
  v1_baseline_status: "available" | "missing";
  v1_baseline: V1BaselineReport | null;
  v2_comparison_status: "available" | "pending_live_run";
  v2_fr101_comparison: V2ArchitectureComparisonReport | null;
  v2_run_command: string;
  v3_three_way_status: "available" | "pending_live_run";
  v3_fr102_three_way: V3ThreeWayComparisonReport | null;
  v3_model_comparison_status: "available" | "pending_live_run";
  v3_fr103_model_comparison: V3ModelComparisonReport | null;
  v3_regression_status: "available" | "pending_live_run";
  v3_fr104_regression: V3RegressionReport | null;
  v3_run_command: string;
}

export async function fetchControlCenterOverview(
  workspaceId: string,
  accessToken: string,
  filters?: { status?: string; execution_mode?: string },
  signal?: AbortSignal,
): Promise<ControlCenterOverview> {
  const params = new URLSearchParams();
  if (filters?.status && filters.status !== "all") {
    params.set("status", filters.status);
  }
  if (filters?.execution_mode && filters.execution_mode !== "all") {
    params.set("execution_mode", filters.execution_mode);
  }
  const qs = params.toString();
  const url = `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/agents/overview${qs ? `?${qs}` : ""}`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
    signal,
  });
  return parseJsonOrThrow<ControlCenterOverview>(response);
}

export async function fetchControlCenterRunDetail(
  workspaceId: string,
  investigationId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<ControlCenterRunDetail> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/agents/runs/${investigationId}`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<ControlCenterRunDetail>(response);
}

export async function fetchWorkspaceEvaluations(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<EvaluationsSummaryResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/evaluations`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<EvaluationsSummaryResponse>(response);
}

// ---------------------------------------------------------------------------
// V3-S1: Module M09 — Product Artifacts & Independent Critic Review Types/API
// ---------------------------------------------------------------------------
export type ArtifactType = "prd" | "user_stories" | "experiment_plan" | "backlog_items";
export type ArtifactStatus = "draft" | "approved" | "archived";

export interface CriticReviewOutput {
  verdict: "pass" | "needs_revision";
  evidence_coverage: string;
  unsupported_claims: string[];
  contradictions_found: string[];
  missing_evidence: string[];
  revision_instructions: string;
}

export interface ProductArtifactRecord {
  id: string;
  workspace_id: string;
  opportunity_id: string;
  opportunity_title: string | null;
  artifact_type: ArtifactType;
  version: number;
  title: string;
  content_json: Record<string, unknown>;
  content_markdown: string;
  evidence_refs: string[];
  assumptions: string[];
  critic_review: CriticReviewOutput | null;
  status: ArtifactStatus;
  created_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ArtifactListResponse {
  workspace_id: string;
  items: ProductArtifactRecord[];
  total_count: number;
}

export interface GenerateArtifactPayload {
  artifact_type: ArtifactType;
  additional_instructions?: string | null;
}

export interface UpdateArtifactPayload {
  title?: string;
  content_markdown?: string;
  status?: ArtifactStatus;
}

export async function fetchWorkspaceArtifacts(
  workspaceId: string,
  accessToken: string,
  filters?: { artifact_type?: string; status?: string },
  signal?: AbortSignal,
): Promise<ArtifactListResponse> {
  const params = new URLSearchParams();
  if (filters?.artifact_type && filters.artifact_type !== "all") {
    params.set("artifact_type", filters.artifact_type);
  }
  if (filters?.status && filters.status !== "all") {
    params.set("status", filters.status);
  }
  const qs = params.toString();
  const url = `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/artifacts${qs ? `?${qs}` : ""}`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildAuthHeaders(accessToken),
    signal,
  });
  return parseJsonOrThrow<ArtifactListResponse>(response);
}

export async function generateWorkspaceArtifactApi(
  workspaceId: string,
  opportunityId: string,
  payload: GenerateArtifactPayload,
  accessToken: string,
): Promise<ProductArtifactRecord> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}/artifacts`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<ProductArtifactRecord>(response);
}

export async function updateWorkspaceArtifactApi(
  workspaceId: string,
  artifactId: string,
  payload: UpdateArtifactPayload,
  accessToken: string,
): Promise<ProductArtifactRecord> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/artifacts/${artifactId}`,
    {
      method: "PATCH",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<ProductArtifactRecord>(response);
}

// ---------------------------------------------------------------------------
// V3-S2: FR-007 Workspace AI Budgets, POC-12 HITL Approvals & FR-058 Resume
// ---------------------------------------------------------------------------
export interface WorkspaceBudgetRecord {
  workspace_id: string;
  monthly_run_limit: number;
  monthly_token_limit: number;
  monthly_cost_limit_usd: number;
  per_run_token_limit: number;
  per_run_llm_call_limit: number;
  updated_by: string | null;
  updated_at: string | null;
}

export interface WorkspaceUsageSummary {
  period_month: string;
  runs_used: number;
  runs_reserved: number;
  runs_remaining: number;
  tokens_used: number;
  tokens_reserved: number;
  tokens_remaining: number;
  cost_usd_used: number;
  cost_usd_remaining: number;
}

export interface WorkspaceBudgetStatus {
  workspace_id: string;
  budget: WorkspaceBudgetRecord;
  usage: WorkspaceUsageSummary;
}

export interface UpdateWorkspaceBudgetPayload {
  monthly_run_limit?: number;
  monthly_token_limit?: number;
  monthly_cost_limit_usd?: number;
  per_run_token_limit?: number;
  per_run_llm_call_limit?: number;
}

export type GovernanceActionType =
  | "create_github_issue_draft"
  | "create_jira_ticket_draft"
  | "approve_roadmap_change"
  | "create_github_issue";

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "executing"
  | "executed"
  | "execution_failed"
  | "needs_reconciliation"
  | "expired"
  | "superseded";

export interface ActionApprovalRecord {
  id: string;
  workspace_id: string;
  investigation_id: string | null;
  thread_id: string;
  action_type: GovernanceActionType;
  action_version: number;
  title: string;
  payload_json: Record<string, unknown>;
  payload_hash: string;
  status: ApprovalStatus;
  idempotency_key: string;
  requested_by: string | null;
  decided_by: string | null;
  decision_rationale: string | null;
  execution_result_json: Record<string, unknown> | null;
  external_resource_id: string | null;
  external_resource_url: string | null;
  execution_error: string | null;
  decided_at: string | null;
  executed_at: string | null;
  created_at: string;
}

export interface ApprovalListResponse {
  workspace_id: string;
  items: ActionApprovalRecord[];
  total_count: number;
}

export async function fetchWorkspaceBudgetStatus(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<WorkspaceBudgetStatus> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/budgets`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<WorkspaceBudgetStatus>(response);
}

export async function updateWorkspaceBudgetApi(
  workspaceId: string,
  payload: UpdateWorkspaceBudgetPayload,
  accessToken: string,
): Promise<WorkspaceBudgetStatus> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/budgets`,
    {
      method: "PUT",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<WorkspaceBudgetStatus>(response);
}

export async function fetchWorkspaceApprovals(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<ApprovalListResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/approvals`,
    {
      method: "GET",
      headers: buildAuthHeaders(accessToken),
      signal,
    },
  );
  return parseJsonOrThrow<ApprovalListResponse>(response);
}

export async function createWorkspaceApprovalApi(
  workspaceId: string,
  payload: {
    action_type: GovernanceActionType;
    title: string;
    payload_json: Record<string, unknown>;
  },
  accessToken: string,
): Promise<ActionApprovalRecord> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/approvals`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<ActionApprovalRecord>(response);
}

export async function decideWorkspaceApprovalApi(
  workspaceId: string,
  approvalId: string,
  payload: { decision: "approve" | "reject"; payload_hash: string; rationale: string },
  accessToken: string,
): Promise<ActionApprovalRecord> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/approvals/${approvalId}/decision`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<ActionApprovalRecord>(response);
}

export interface EditApprovalResponse {
  superseded_approval: ActionApprovalRecord;
  new_approval: ActionApprovalRecord;
}

export async function editWorkspaceApprovalApi(
  workspaceId: string,
  approvalId: string,
  payload: { title?: string; payload_json: Record<string, unknown>; rationale: string },
  accessToken: string,
): Promise<EditApprovalResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/approvals/${approvalId}/edit`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<EditApprovalResponse>(response);
}

export async function resumeInvestigationApi(
  workspaceId: string,
  investigationId: string,
  accessToken: string,
): Promise<V0InvestigationResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/investigations/${investigationId}/resume`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken),
    },
  );
  return parseJsonOrThrow<V0InvestigationResponse>(response);
}

// ---------------------------------------------------------------------------
// V3-S4: Semantic Clustering (FR-019), Trends (FR-024), JTBD (FR-025),
//        OST (FR-066/FR-067), Multi-Framework Scoring (FR-073), Quarterly Roadmap (FR-074)
// ---------------------------------------------------------------------------

export interface ClusterMemberSummary {
  id: string;
  subject: string;
  category: string;
  sentiment: string;
  segment: string;
}

export interface FeedbackClusterGroup {
  cluster_id: string;
  label: string;
  top_terms: string[];
  dominant_category: string;
  member_count: number;
  avg_cosine_similarity: number;
  member_ids: string[];
  members: ClusterMemberSummary[];
}

export interface FeedbackClustersResponse {
  workspace_id: string;
  method: "embedding_cosine" | "tfidf_cosine" | "empty";
  distance_threshold: number;
  total_records: number;
  clustered_count: number;
  unclustered_count: number;
  clusters: FeedbackClusterGroup[];
  unclustered_items: ClusterMemberSummary[];
  limitations: string[];
}

export interface CategoryTrendDelta {
  category: string;
  current_count: number;
  previous_count: number;
  delta: number;
  pct_change: number | null;
  direction: "up" | "down" | "flat";
}

export interface FeedbackTrendsResponse {
  workspace_id: string;
  window_days: number;
  current_window_start: string;
  current_window_end: string;
  previous_window_start: string;
  previous_window_end: string;
  current_window_count: number;
  previous_window_count: number;
  volume_delta: number;
  volume_pct_change: number | null;
  volume_direction: "up" | "down" | "flat";
  negative_count_current: number;
  negative_count_previous: number;
  negative_share_current: number | null;
  negative_share_previous: number | null;
  negative_share_delta: number | null;
  category_trends: CategoryTrendDelta[];
  limitations: string[];
}

export interface JtbdInsightItem {
  job_statement: string;
  problem_statement: string;
  affected_segment: string;
  observed_evidence_refs: string[];
  ai_interpretations: string[];
  assumptions_and_hypotheses: string[];
}

export interface JtbdInsightsResponse {
  workspace_id: string;
  insights: JtbdInsightItem[];
  limitations: string[];
}

export interface OpportunityOstResponse {
  workspace_id: string;
  ost: OpportunitySolutionTree;
  opportunity: OpportunityDetailResponse;
}

export interface UpdateOpportunityScoringPayload {
  active_scoring_framework?: ScoringFramework;
  ice_inputs?: {
    impact: number | null;
    confidence: number | null;
    ease: number | null;
    assumptions?: string;
  };
  weighted_inputs?: {
    criteria: Array<{ name: string; weight: number; score: number | null }>;
    assumptions?: string;
  };
  target_quarter?: RoadmapQuarter | null;
  clear_target_quarter?: boolean;
  strategic_theme?: string | null;
}

export interface OpportunityScoringUpdateResponse {
  workspace_id: string;
  opportunity: OpportunityDetailResponse;
}

export interface QuarterlyRoadmapResponse {
  workspace_id: string;
  quarters: Record<RoadmapQuarter, OpportunityRecord[]>;
  unscheduled: OpportunityRecord[];
  total_count: number;
}

export async function fetchFeedbackClusters(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<FeedbackClustersResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/feedback/clusters`,
    { method: "GET", headers: buildAuthHeaders(accessToken), signal },
  );
  return parseJsonOrThrow<FeedbackClustersResponse>(response);
}

export async function fetchFeedbackTrends(
  workspaceId: string,
  windowDays: number,
  accessToken: string,
  signal?: AbortSignal,
): Promise<FeedbackTrendsResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/feedback/trends?window_days=${windowDays}`,
    { method: "GET", headers: buildAuthHeaders(accessToken), signal },
  );
  return parseJsonOrThrow<FeedbackTrendsResponse>(response);
}

export async function generateWorkspaceJtbdApi(
  workspaceId: string,
  focusQuery: string | undefined,
  accessToken: string,
): Promise<JtbdInsightsResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/feedback/jtbd`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify({ focus_query: focusQuery || null }),
    },
  );
  return parseJsonOrThrow<JtbdInsightsResponse>(response);
}

export async function generateOpportunityOstApi(
  workspaceId: string,
  opportunityId: string,
  desiredOutcomeHint: string | undefined,
  accessToken: string,
): Promise<OpportunityOstResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}/ost`,
    {
      method: "POST",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify({ desired_outcome_hint: desiredOutcomeHint || null }),
    },
  );
  return parseJsonOrThrow<OpportunityOstResponse>(response);
}

export async function patchOpportunityScoringApi(
  workspaceId: string,
  opportunityId: string,
  payload: UpdateOpportunityScoringPayload,
  accessToken: string,
): Promise<OpportunityScoringUpdateResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/opportunities/${opportunityId}/scoring`,
    {
      method: "PATCH",
      headers: buildAuthHeaders(accessToken, true),
      body: JSON.stringify(payload),
    },
  );
  return parseJsonOrThrow<OpportunityScoringUpdateResponse>(response);
}

export async function fetchQuarterlyRoadmap(
  workspaceId: string,
  accessToken: string,
  signal?: AbortSignal,
): Promise<QuarterlyRoadmapResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/api/v1/workspaces/${workspaceId}/roadmap/quarterly`,
    { method: "GET", headers: buildAuthHeaders(accessToken), signal },
  );
  return parseJsonOrThrow<QuarterlyRoadmapResponse>(response);
}
