"""Typed Pydantic request/response schemas for ProductPulse AI V0 API (`/api/v1/`)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.agents.jtbd import JtbdInsightOutput
from app.agents.ost import OpportunitySolutionTreeOutput
from app.agents.product_artifact import ArtifactType
from app.core.auth import WorkspaceRole
from app.db.analytics import (
    AnalyticsKpiSummary as AnalyticsKpiSummary,
)
from app.db.analytics import (
    FeatureAdoptionRow as FeatureAdoptionRow,
)
from app.db.analytics import (
    FunnelStageRow as FunnelStageRow,
)
from app.db.analytics import (
    MetricDefinition as MetricDefinition,
)
from app.db.analytics import (
    MonthlyAnalyticsPoint as MonthlyAnalyticsPoint,
)
from app.db.analytics import (
    SegmentAnalyticsRow as SegmentAnalyticsRow,
)
from app.db.analytics import (
    WorkspaceAnalyticsResponse as WorkspaceAnalyticsResponse,
)
from app.db.artifacts import ArtifactStatus, ProductArtifactRecord
from app.db.competitors import (
    CompetitorAnalysisRecord,
    CompetitorProfileRecord,
    CompetitorSnapshotRecord,
)
from app.db.feedback import (
    FeedbackCountBucket as FeedbackCountBucket,
)
from app.db.feedback import (
    FeedbackListResponse as FeedbackListResponse,
)
from app.db.feedback import (
    FeedbackRecordItem as FeedbackRecordItem,
)
from app.db.feedback import (
    FeedbackThemesResponse as FeedbackThemesResponse,
)
from app.db.governance import ActionApprovalRecord
from app.db.ingestion import DataSourceRecord, IngestionJobRecord
from app.db.opportunities import (
    OpportunityDecisionChoice,
    OpportunityDetailRecord,
    OpportunityRecord,
    OpportunityStatus,
)
from app.db.run_events import InvestigationRunDetail, InvestigationRunSummary
from app.db.workspaces import WorkspaceType
from app.orchestration.investigation_state import (
    ExecutionMode,
    InvestigationOutcome,
    InvestigationProvenance,
    RouteChoice,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.services.feedback_clustering import FeedbackClusteringResult
from app.services.feedback_trends import FeedbackTrendsResult
from app.services.governance import ActionType, ApprovalDecisionChoice
from app.services.prioritization import (
    IceCalculationResult,
    IceInput,
    RoadmapQuarter,
    ScoringFramework,
    WeightedCalculationResult,
    WeightedScoreInput,
)
from app.tools.contracts import ExecutionTraceSummary
from app.tools.governed_analytics import EvidenceItem


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "productpulse-api"
    version: str = "0.1.0-v0"


class WorkspaceSummary(BaseModel):
    id: str
    name: str
    workspace_type: WorkspaceType
    role: WorkspaceRole
    created_at: str


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(
        min_length=2,
        max_length=80,
        description="Display name for the workspace (2–80 characters).",
    )
    workspace_type: WorkspaceType = Field(
        default="real_world",
        description="Workspace data provenance classification ('synthetic' or 'real_world').",
    )

    @field_validator("name")
    @classmethod
    def _strip_and_validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Workspace name must be at least 2 non-whitespace characters.")
        if len(cleaned) > 80:
            raise ValueError("Workspace name must be at most 80 characters.")
        return cleaned


class WorkspaceDetailResponse(WorkspaceSummary):
    pass


class WorkspaceListResponse(BaseModel):
    workspaces: list[WorkspaceSummary] = Field(default_factory=list)


class GitHubSyncRequest(BaseModel):
    repo: str = Field(
        min_length=3,
        max_length=120,
        description="Public GitHub repository in strict 'owner/repo' format.",
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=50,
        description="Maximum number of non-PR issues to fetch (1–50).",
    )


class DataSourceListResponse(BaseModel):
    sources: list[DataSourceRecord] = Field(default_factory=list)


class IngestionJobListResponse(BaseModel):
    jobs: list[IngestionJobRecord] = Field(default_factory=list)


class IngestionRunResponse(BaseModel):
    source: DataSourceRecord
    job: IngestionJobRecord


class EmbeddingBackfillRequest(BaseModel):
    limit: int = Field(default=100, ge=1, le=500)
    force_reembed: bool = False
    cursor: str | None = Field(default=None, max_length=128)


class InvestigationHistoryListResponse(BaseModel):
    workspace_id: str
    items: list[InvestigationRunSummary] = Field(default_factory=list)
    total_count: int
    limit: int
    offset: int
    has_more: bool


class InvestigationRunDetailResponse(InvestigationRunDetail):
    pass


class DiscoverOpportunitiesRequest(BaseModel):
    focus_query: str | None = Field(default=None, max_length=300)
    investigation_id: str | None = Field(default=None, max_length=64)


class OpportunityListResponse(BaseModel):
    workspace_id: str
    items: list[OpportunityRecord] = Field(default_factory=list)
    total_count: int
    approved_count: int
    scored_count: int
    needs_estimate_count: int
    applied_status: OpportunityStatus | None = None


class DiscoverOpportunitiesResponse(BaseModel):
    workspace_id: str
    opportunities: list[OpportunityRecord] = Field(default_factory=list)


class OpportunityDetailResponse(OpportunityDetailRecord):
    pass


class ScoreOpportunityRequest(BaseModel):
    reach: float | None = None
    reach_unit: str = Field(default="accounts", min_length=1, max_length=60)
    reach_period: str = Field(default="quarter", min_length=1, max_length=40)
    impact: float | None = None
    confidence: float | None = None
    effort: float | None = None
    assumptions: str = Field(default="", max_length=1000)


class RecordDecisionRequest(BaseModel):
    decision: OpportunityDecisionChoice
    rationale: str = Field(default="", max_length=1000)


class DemoSeedSummary(BaseModel):
    customers_count: int
    support_tickets_count: int
    embedded_tickets_count: int
    embeddings_populated: bool


class DemoSeedResponse(BaseModel):
    workspace_id: str
    dataset_version: str
    provenance: InvestigationProvenance = "synthetic"
    already_seeded: bool
    summary: DemoSeedSummary


class MonthlyChurnPoint(BaseModel):
    period: str
    enterprise_churn_pct: float
    overall_churn_pct: float


class WorkspaceKpiSummary(BaseModel):
    enterprise_churn_nov_pct: float
    enterprise_churn_oct_pct: float
    enterprise_mrr_nov_usd: float
    overall_mrr_nov_usd: float
    enterprise_performance_tickets: int
    total_support_tickets: int


class WorkspaceMetricsResponse(BaseModel):
    workspace_id: str
    dataset_version: str
    provenance: InvestigationProvenance = "synthetic"
    kpis: WorkspaceKpiSummary
    churn_trend: list[MonthlyChurnPoint]
    segment_metrics: list[EvidenceItem]
    evidence_items: list[EvidenceItem]
    limitations: list[str]


class V0InvestigationRequest(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=500,
        description="Product intelligence question to investigate against TaskFlow evidence.",
    )
    top_k: int = Field(default=6, ge=1, le=20)
    execution_mode: ExecutionMode = Field(
        default="multi_agent",
        description="Execution topology: 'multi_agent' (default) or 'single_agent' baseline.",
    )


class InvestigationSynthesisOutput(BaseModel):
    executive_summary: str
    key_findings: list[str]
    hypotheses: list[str]
    recommended_actions: list[str]
    cited_evidence_ids: list[str]


class V0InvestigationResponse(BaseModel):
    thread_id: str
    status: str
    outcome: InvestigationOutcome = "COMPLETED"
    route: RouteChoice
    agents_executed: list[str]
    query: str
    workspace_id: str
    dataset_version: str
    provenance: InvestigationProvenance = "synthetic"
    synthesis: InvestigationSynthesisOutput
    validation_passed: bool
    validation_warnings: list[str]
    metrics_evidence: list[EvidenceItem]
    feedback_evidence: list[RetrievedEvidence]
    limitations: list[str]
    execution_trace: ExecutionTraceSummary = Field(default_factory=ExecutionTraceSummary)


class CreateCompetitorRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    website_url: str = Field(min_length=8, max_length=500)
    pricing_url: str | None = Field(default=None, max_length=500)
    docs_url: str | None = Field(default=None, max_length=500)
    notes: str = Field(default="", max_length=1000)


class CompetitorListResponse(BaseModel):
    workspace_id: str
    items: list[CompetitorProfileRecord]
    total_count: int


class CompetitorDetailResponse(BaseModel):
    profile: CompetitorProfileRecord
    snapshots: list[CompetitorSnapshotRecord] = Field(default_factory=list)
    latest_analysis: CompetitorAnalysisRecord | None = None


class EvaluationsSummaryResponse(BaseModel):
    """Read-only V1 Baseline, V2 FR-101, and V3 FR-102/103/104 evaluation artifacts."""

    workspace_id: str
    evidence_classification: str = "Deterministic / Observable (never fabricated)"
    v1_baseline_status: Literal["available", "missing"]
    v1_baseline: dict[str, object] | None = None
    v2_comparison_status: Literal["available", "pending_live_run"]
    v2_fr101_comparison: dict[str, object] | None = None
    v2_run_command: str = (
        'cd apps/api; $env:RUN_LIVE_DB_TESTS="1"; '
        ".venv\\Scripts\\pytest.exe tests/test_live_v2_fr101_benchmark.py -m live_db -v -s"
    )
    v3_three_way_status: Literal["available", "pending_live_run"] = "pending_live_run"
    v3_fr102_three_way: dict[str, object] | None = None
    v3_model_comparison_status: Literal["available", "pending_live_run"] = "pending_live_run"
    v3_fr103_model_comparison: dict[str, object] | None = None
    v3_regression_status: Literal["available", "pending_live_run"] = "pending_live_run"
    v3_fr104_regression: dict[str, object] | None = None
    v3_run_command: str = (
        'cd apps/api; $env:RUN_LIVE_DB_TESTS="1"; '
        ".venv\\Scripts\\pytest.exe tests/test_live_v3_comprehensive_eval.py -m live_db -v -s"
    )


class GenerateArtifactRequest(BaseModel):
    artifact_type: ArtifactType
    additional_instructions: str | None = Field(default=None, max_length=1000)


class UpdateArtifactRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    content_markdown: str | None = Field(default=None, min_length=10, max_length=50000)
    status: ArtifactStatus | None = None


class ArtifactListResponse(BaseModel):
    workspace_id: str
    items: list[ProductArtifactRecord]
    total_count: int


class UpdateWorkspaceBudgetRequest(BaseModel):
    monthly_run_limit: int | None = Field(default=None, ge=1, le=100_000)
    monthly_token_limit: int | None = Field(default=None, ge=1000, le=1_000_000_000)
    monthly_cost_limit_usd: float | None = Field(default=None, ge=0.0, le=100_000.0)
    per_run_token_limit: int | None = Field(default=None, ge=1000, le=10_000_000)
    per_run_llm_call_limit: int | None = Field(default=None, ge=1, le=100)


class CreateApprovalRequest(BaseModel):
    action_type: ActionType
    title: str = Field(min_length=3, max_length=200)
    payload_json: dict[str, object]
    investigation_id: str | None = None


class ApprovalDecisionRequest(BaseModel):
    decision: ApprovalDecisionChoice
    payload_hash: str = Field(min_length=16, max_length=128)
    rationale: str = Field(default="", max_length=1000)


class EditApprovalRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    payload_json: dict[str, object]
    rationale: str = Field(default="", max_length=1000)


class EditApprovalResponse(BaseModel):
    superseded_approval: ActionApprovalRecord
    new_approval: ActionApprovalRecord


class ApprovalListResponse(BaseModel):
    workspace_id: str
    items: list[ActionApprovalRecord]
    total_count: int


class FeedbackClustersResponse(FeedbackClusteringResult):
    workspace_id: str


class FeedbackTrendsResponse(FeedbackTrendsResult):
    workspace_id: str


class GenerateJtbdRequest(BaseModel):
    focus_query: str | None = Field(default=None, max_length=300)
    limit: int = Field(default=20, ge=1, le=40)


class JtbdInsightsResponse(JtbdInsightOutput):
    workspace_id: str


class GenerateOstRequest(BaseModel):
    desired_outcome_hint: str | None = Field(default=None, max_length=300)


class OpportunityOstResponse(BaseModel):
    workspace_id: str
    ost: OpportunitySolutionTreeOutput
    opportunity: OpportunityDetailRecord


class UpdateOpportunityScoringRequest(BaseModel):
    active_scoring_framework: ScoringFramework | None = None
    ice_inputs: IceInput | None = None
    weighted_inputs: WeightedScoreInput | None = None
    target_quarter: RoadmapQuarter | None = None
    clear_target_quarter: bool = False
    strategic_theme: str | None = Field(default=None, max_length=120)


class OpportunityScoringUpdateResponse(BaseModel):
    workspace_id: str
    opportunity: OpportunityDetailRecord
    ice_result: IceCalculationResult | None = None
    weighted_result: WeightedCalculationResult | None = None


class QuarterlyRoadmapResponse(BaseModel):
    workspace_id: str
    quarters: dict[RoadmapQuarter, list[OpportunityRecord]]
    unscheduled: list[OpportunityRecord]
    total_count: int
