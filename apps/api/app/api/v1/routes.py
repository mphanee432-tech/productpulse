"""Versioned V0 FastAPI routes (`/api/v1/`) backed by POC-05, POC-06, and POC-07."""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from langchain_core.runnables import RunnableConfig
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.agents.jtbd import generate_jtbd_insights
from app.agents.market_intelligence import analyze_competitor_snapshots
from app.agents.opportunity_discovery import discover_workspace_opportunities
from app.agents.ost import generate_opportunity_solution_tree
from app.agents.product_artifact import ArtifactType, generate_product_artifact
from app.api.v1.schemas import (
    ApprovalDecisionRequest,
    ApprovalListResponse,
    ArtifactListResponse,
    CompetitorDetailResponse,
    CompetitorListResponse,
    CreateApprovalRequest,
    CreateCompetitorRequest,
    CreateWorkspaceRequest,
    DataSourceListResponse,
    DemoSeedResponse,
    DemoSeedSummary,
    DiscoverOpportunitiesRequest,
    DiscoverOpportunitiesResponse,
    EditApprovalRequest,
    EditApprovalResponse,
    EmbeddingBackfillRequest,
    EvaluationsSummaryResponse,
    FeedbackClustersResponse,
    FeedbackListResponse,
    FeedbackThemesResponse,
    FeedbackTrendsResponse,
    GenerateArtifactRequest,
    GenerateJtbdRequest,
    GenerateOstRequest,
    GitHubSyncRequest,
    HealthResponse,
    IngestionJobListResponse,
    IngestionRunResponse,
    InvestigationHistoryListResponse,
    InvestigationRunDetailResponse,
    InvestigationSynthesisOutput,
    JtbdInsightsResponse,
    MonthlyChurnPoint,
    OpportunityDetailResponse,
    OpportunityListResponse,
    OpportunityOstResponse,
    OpportunityScoringUpdateResponse,
    QuarterlyRoadmapResponse,
    RecordDecisionRequest,
    ScoreOpportunityRequest,
    UpdateArtifactRequest,
    UpdateOpportunityScoringRequest,
    UpdateWorkspaceBudgetRequest,
    V0InvestigationRequest,
    V0InvestigationResponse,
    WorkspaceAnalyticsResponse,
    WorkspaceDetailResponse,
    WorkspaceKpiSummary,
    WorkspaceListResponse,
    WorkspaceMetricsResponse,
    WorkspaceSummary,
)
from app.core.auth import (
    APPROVAL_DECISION_ALLOWED_ROLES,
    ARTIFACT_MUTATION_ALLOWED_ROLES,
    BUDGET_ADMIN_ALLOWED_ROLES,
    COMPETITOR_MUTATION_ALLOWED_ROLES,
    CSV_UPLOAD_ALLOWED_ROLES,
    INTEGRATION_CONFIG_ALLOWED_ROLES,
    INVESTIGATION_ALLOWED_ROLES,
    OPPORTUNITY_MUTATION_ALLOWED_ROLES,
    WORKSPACE_ACCESS_DENIED_CODE,
    AuthenticatedUser,
    WorkspaceAuthContext,
    apply_auth_migration,
    build_workspace_auth_dependency,
    ensure_demo_workspace_membership,
    get_current_user,
)
from app.core.db_config import DatabaseConfigError, load_database_settings
from app.core.exceptions import AllProvidersFailedError, ModelAdapterError
from app.db.analytics import AnalyticsStore, PostgresAnalyticsStore
from app.db.artifacts import (
    ArtifactStatus,
    ArtifactStore,
    PostgresArtifactStore,
    ProductArtifactRecord,
    apply_v3_artifacts_migration,
)
from app.db.competitors import (
    CompetitorProfileRecord,
    CompetitorStore,
    PostgresCompetitorStore,
    apply_v2_competitors_migration,
)
from app.db.feedback import FeedbackStore, PostgresFeedbackStore
from app.db.governance import (
    ActionApprovalRecord,
    GovernanceStore,
    PostgresGovernanceStore,
    WorkspaceBudgetStatus,
    apply_v3_governance_migration,
    apply_v4_github_execution_migration,
)
from app.db.ingestion import (
    BackfillCursorError,
    BackfillInProgressError,
    IngestionJobRecord,
    IngestionStore,
    PostgresIngestionStore,
    apply_data_ingestion_migration,
)
from app.db.opportunities import (
    OpportunityRecord,
    OpportunityStatus,
    OpportunityStore,
    PostgresOpportunityStore,
    apply_v2_opportunities_migration,
    apply_v3_discovery_roadmap_migration,
)
from app.db.rls_poc import apply_rls_poc_migration, tenant_scoped_cursor
from app.db.run_events import (
    ControlCenterOverview,
    ControlCenterRunDetail,
    PostgresRunEventStore,
    RunEventsSnapshot,
    RunEventStore,
    apply_investigation_events_migration,
    format_sse_frame,
)
from app.db.workspaces import (
    PostgresWorkspaceStore,
    WorkspaceStore,
    WorkspaceType,
    apply_workspace_listing_rls_migration,
)
from app.integrations.embeddings.gemini_embedding import (
    EmbeddingAdapter,
    EmbeddingAdapterError,
    EmbeddingConfigError,
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.integrations.market_research import (
    InvalidResearchUrlError,
    MarketResearchProvider,
    MarketResearchProviderError,
    MarketResearchSnapshot,
    select_market_research_provider,
    validate_public_https_url,
)
from app.observability.langfuse_tracer import LangfuseTracer
from app.orchestration.approval_graph import resume_approval_graph, start_approval_graph
from app.orchestration.checkpoint_poc import open_postgres_checkpointer
from app.orchestration.investigation_graph import (
    StructuredModelAdapter,
    build_investigation_graph,
    run_v0_investigation_graph,
)
from app.orchestration.investigation_state import (
    LIST_RESET_SENTINEL,
    ExecutionMode,
    InvestigationState,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    PERIOD_MONTHS,
    apply_taskflow_migration,
    seed_taskflow_workspace,
)
from app.services.feedback_clustering import FeedbackClusterInput, cluster_feedback_records
from app.services.feedback_trends import FeedbackTrendInput, compute_feedback_trends
from app.services.governance import (
    ApprovalPayloadMismatchError,
    ApprovalStateConflictError,
    ApprovalStatus,
    BudgetExceededError,
    compute_payload_hash,
    verify_payload_hash,
)
from app.services.ingestion_service import (
    CsvFormatType,
    CsvPayloadError,
    EmbeddingBackfillResult,
    GitHubFetchError,
    GitHubIssuesClient,
    GitHubRepoValidationError,
    HttpxGitHubIssuesClient,
    backfill_workspace_embeddings,
    ingest_csv_feedback,
    ingest_github_issues,
)
from app.services.prioritization import (
    IceCalculationResult,
    PrioritizationValidationError,
    RoadmapQuarter,
    WeightedCalculationResult,
    calculate_ice,
    calculate_weighted_score,
)
from app.services.rice import RiceInput, RiceValidationError, calculate_rice
from app.tools.contracts import ExecutionTraceSummary, LlmCallsTrace, ToolCallTrace
from app.tools.github_execution import CreateGitHubIssuePayload, GitHubIssueExecutor
from app.tools.governed_analytics import (
    DEFAULT_SYNTHETIC_LIMITATIONS,
    EvidenceItem,
    get_feedback_counts,
    get_monthly_churn,
    get_mrr,
    get_segment_metrics,
)

DEMO_WORKSPACE_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
EXPECTED_DEMO_CUSTOMERS = 150
EXPECTED_DEMO_TICKETS = 85

router = APIRouter(prefix="/api/v1", tags=["v0"])


def get_database_url() -> str:
    """Load validated PostgreSQL URL from environment settings."""
    try:
        settings = load_database_settings()
    except DatabaseConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database configuration is unavailable.",
        ) from exc
    return settings.database_url.get_secret_value()


require_workspace_member = build_workspace_auth_dependency(
    db_url_dependency=get_database_url,
)
require_investigation_role = build_workspace_auth_dependency(
    db_url_dependency=get_database_url,
    allowed_roles=INVESTIGATION_ALLOWED_ROLES,
)
require_csv_upload_role = build_workspace_auth_dependency(
    db_url_dependency=get_database_url,
    allowed_roles=CSV_UPLOAD_ALLOWED_ROLES,
)
require_integration_config_role = build_workspace_auth_dependency(
    db_url_dependency=get_database_url,
    allowed_roles=INTEGRATION_CONFIG_ALLOWED_ROLES,
)
require_opportunity_mutation_role = build_workspace_auth_dependency(
    db_url_dependency=get_database_url,
    allowed_roles=OPPORTUNITY_MUTATION_ALLOWED_ROLES,
)


def require_competitor_mutation_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin/pm RBAC for M05 competitor profile and research mutations."""
    if auth_ctx.role not in COMPETITOR_MUTATION_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": WORKSPACE_ACCESS_DENIED_CODE,
                "message": "Only workspace admin or pm roles can manage competitor profiles and research.",
            },
        )
    return auth_ctx


def require_artifact_mutation_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin/pm RBAC for M09 product artifact generation, edits, and approval."""
    if auth_ctx.role not in ARTIFACT_MUTATION_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admin or pm roles can generate, edit, or approve product artifacts.",
            },
        )
    return auth_ctx


def require_budget_admin_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin-only RBAC for FR-007 workspace AI budget configuration."""
    if auth_ctx.role not in BUDGET_ADMIN_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admin roles can modify AI usage budgets.",
            },
        )
    return auth_ctx


def require_approval_decision_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin/pm RBAC for POC-12 governed action proposals and approval decisions."""
    if auth_ctx.role not in APPROVAL_DECISION_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admin or pm roles can propose or decide governed actions.",
            },
        )
    return auth_ctx


def require_investigation_resume_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin/pm/analyst RBAC for FR-058 investigation resumption."""
    if auth_ctx.role not in INVESTIGATION_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admin, pm, or analyst roles can resume investigations.",
            },
        )
    return auth_ctx


def require_discovery_mutation_role(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
) -> WorkspaceAuthContext:
    """Enforce admin/pm RBAC for V3-S4 JTBD, OST, and scoring/roadmap mutations."""
    if auth_ctx.role not in OPPORTUNITY_MUTATION_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admin or pm roles can run JTBD/OST synthesis or update prioritization and roadmap schedules.",
            },
        )
    return auth_ctx


def get_jtbd_model_adapter() -> StructuredModelAdapter:
    """Dependency hook for FR-025 JTBD synthesis model adapter."""
    return get_model_adapter()


def get_ost_model_adapter() -> StructuredModelAdapter:
    """Dependency hook for FR-066/FR-067 OST synthesis model adapter."""
    return get_model_adapter()


def get_checkpoint_database_url() -> str:
    """Load validated PostgreSQL checkpointer URL from environment settings."""
    try:
        settings = load_database_settings()
    except DatabaseConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Checkpoint database configuration is unavailable.",
        ) from exc
    return settings.checkpoint_database_url.get_secret_value()


def get_model_adapter() -> StructuredModelAdapter:
    """Instantiate the approved Internal Model Adapter (FallbackModelAdapter)."""
    try:
        settings = load_fallback_settings()
        return FallbackModelAdapter(settings=settings)
    except ModelAdapterError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM provider configuration is unavailable.",
        ) from exc


def get_embedding_adapter() -> EmbeddingAdapter:
    """Instantiate the approved 1536-dim Gemini embedding adapter."""
    try:
        settings = load_embedding_settings()
        return GeminiEmbeddingAdapter(settings=settings)
    except EmbeddingConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Embedding provider configuration is unavailable.",
        ) from exc


def get_run_event_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> RunEventStore:
    """Provide the RLS-scoped PostgreSQL run-event store (overridable in unit tests)."""
    return PostgresRunEventStore(db_url)


def get_workspace_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> WorkspaceStore:
    """Provide the RLS-scoped PostgreSQL workspace store (overridable in unit tests)."""
    return PostgresWorkspaceStore(db_url)


def get_ingestion_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> IngestionStore:
    """Provide the RLS-scoped PostgreSQL ingestion store (overridable in unit tests)."""
    return PostgresIngestionStore(db_url)


def get_feedback_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> FeedbackStore:
    """Provide the RLS-scoped read-only PostgreSQL feedback store (overridable in unit tests)."""
    return PostgresFeedbackStore(db_url)


def get_analytics_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> AnalyticsStore:
    """Provide the RLS-scoped read-only PostgreSQL analytics store (overridable in unit tests)."""
    return PostgresAnalyticsStore(db_url)


def get_opportunity_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> OpportunityStore:
    """Provide the RLS-scoped PostgreSQL opportunity & RICE store (overridable in unit tests)."""
    return PostgresOpportunityStore(db_url)


def get_competitor_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> CompetitorStore:
    """Provide the RLS-scoped PostgreSQL competitor intelligence store (overridable in unit tests)."""
    return PostgresCompetitorStore(db_url)


def get_artifact_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> ArtifactStore:
    """Provide the RLS-scoped PostgreSQL product artifact store (overridable in unit tests)."""
    return PostgresArtifactStore(db_url)


def get_governance_store(
    db_url: Annotated[str, Depends(get_database_url)],
) -> GovernanceStore:
    """Provide the RLS-scoped PostgreSQL governance store (overridable in unit tests)."""
    return PostgresGovernanceStore(db_url)


def get_approval_checkpointer_factory(
    checkpoint_db_url: Annotated[str, Depends(get_checkpoint_database_url)],
) -> Callable[[], contextlib.AbstractContextManager[Any]]:
    """Return a context-manager factory opening the LangGraph checkpointer for HITL approvals."""
    return lambda: open_postgres_checkpointer(checkpoint_db_url, run_setup=True)


def get_market_research_provider() -> MarketResearchProvider:
    """Provide Firecrawl (when FIRECRAWL_API_KEY is set) or Public HTTP fallback."""
    return select_market_research_provider()


def get_eval_artifacts_dir() -> Path:
    """Return the canonical `docs/evals` directory (overridable in offline unit tests)."""
    return Path(__file__).resolve().parents[5] / "docs" / "evals"


def get_optional_embedding_adapter() -> EmbeddingAdapter | None:
    """Return GeminiEmbeddingAdapter if configured, else None so FTS ingestion still works."""
    try:
        settings = load_embedding_settings()
        return GeminiEmbeddingAdapter(settings=settings)
    except EmbeddingConfigError:
        return None


def get_github_issues_client() -> GitHubIssuesClient:
    """Provide the bounded public GitHub REST API client (overridable in unit tests)."""
    return HttpxGitHubIssuesClient()


def get_langfuse_tracer() -> LangfuseTracer:
    """Provide the fail-open Langfuse tracer (no-op when keys are unset)."""
    return LangfuseTracer()


def _inspect_seeded_workspace(
    db_url: str,
    workspace_id: uuid.UUID,
    dataset_version: str,
) -> DemoSeedSummary:
    """Check existing synthetic counts under RLS without burning embedding quota."""
    ws_str = str(workspace_id)
    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(
            """
            SELECT COUNT(*) AS customers_count
            FROM public.taskflow_customers
            WHERE workspace_id = %s::uuid AND dataset_version = %s
            """,
            (ws_str, dataset_version),
        )
        cust_row = cur.fetchone() or {"customers_count": 0}

        cur.execute(
            """
            SELECT
                COUNT(*) AS tickets_count,
                COUNT(*) FILTER (WHERE embedding IS NOT NULL) AS embedded_count
            FROM public.taskflow_support_tickets
            WHERE workspace_id = %s::uuid AND dataset_version = %s
            """,
            (ws_str, dataset_version),
        )
        ticket_row = cur.fetchone() or {"tickets_count": 0, "embedded_count": 0}

    customers_count = int(cust_row["customers_count"] or 0)
    tickets_count = int(ticket_row["tickets_count"] or 0)
    embedded_count = int(ticket_row["embedded_count"] or 0)
    return DemoSeedSummary(
        customers_count=customers_count,
        support_tickets_count=tickets_count,
        embedded_tickets_count=embedded_count,
        embeddings_populated=tickets_count > 0 and embedded_count == tickets_count,
    )


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return service health metadata."""
    return HealthResponse()


@router.get("/workspaces", response_model=WorkspaceListResponse)
def list_workspaces(
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    workspace_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> WorkspaceListResponse:
    """Return all workspaces where the authenticated user has active membership."""
    records = workspace_store.list_for_user(user_id=current_user.user_id)
    return WorkspaceListResponse(
        workspaces=[WorkspaceSummary.model_validate(rec.model_dump()) for rec in records]
    )


@router.post(
    "/workspaces",
    response_model=WorkspaceSummary,
    status_code=status.HTTP_201_CREATED,
)
def create_workspace(
    body: CreateWorkspaceRequest,
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    workspace_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> WorkspaceSummary:
    """Create a workspace and atomically enroll the creator as an active `admin`."""
    record = workspace_store.create_workspace(
        creator_user_id=current_user.user_id,
        name=body.name,
        workspace_type=body.workspace_type,
    )
    return WorkspaceSummary.model_validate(record.model_dump())


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceDetailResponse)
def get_workspace_detail(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    workspace_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> WorkspaceDetailResponse:
    """Return workspace metadata and the current user's active RBAC role."""
    record = workspace_store.get_workspace(
        workspace_id=auth_ctx.workspace_id,
        role=auth_ctx.role,
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace not found.",
        )
    return WorkspaceDetailResponse.model_validate(record.model_dump())


@router.get("/workspaces/{workspace_id}/sources", response_model=DataSourceListResponse)
def list_data_sources(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
) -> DataSourceListResponse:
    """List workspace-scoped data sources with their latest ingestion job summary."""
    sources = ingestion_store.list_sources(workspace_id=auth_ctx.workspace_id)
    return DataSourceListResponse(sources=sources)


@router.get("/workspaces/{workspace_id}/ingestions", response_model=IngestionJobListResponse)
def list_ingestion_jobs(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
    limit: int = Query(default=50, ge=1, le=100),
) -> IngestionJobListResponse:
    """List recent ingestion jobs for the workspace."""
    jobs = ingestion_store.list_jobs(workspace_id=auth_ctx.workspace_id, limit=limit)
    return IngestionJobListResponse(jobs=jobs)


@router.get(
    "/workspaces/{workspace_id}/ingestions/{job_id}",
    response_model=IngestionJobRecord,
)
def get_ingestion_job_detail(
    job_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
) -> IngestionJobRecord:
    """Return a single workspace-scoped ingestion job including structured row errors."""
    job = ingestion_store.get_job(workspace_id=auth_ctx.workspace_id, job_id=job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ingestion job not found.",
        )
    return job


@router.post(
    "/workspaces/{workspace_id}/sources/csv",
    response_model=IngestionRunResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_csv_source(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_csv_upload_role)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
    embedding_adapter: Annotated[EmbeddingAdapter | None, Depends(get_optional_embedding_adapter)],
    file: Annotated[UploadFile, File(...)],
    source_name: Annotated[str, Form(...)],
    csv_format: Annotated[CsvFormatType, Form()] = "standard",
    repository: Annotated[str | None, Form()] = None,
) -> IngestionRunResponse:
    """Upload a bounded UTF-8 CSV feedback or GitHub Issues export (<= 1 MB, <= 500 rows)."""
    raw_bytes = await file.read()
    try:
        source, job = await run_in_threadpool(
            ingest_csv_feedback,
            store=ingestion_store,
            workspace_id=auth_ctx.workspace_id,
            triggered_by=auth_ctx.user.user_id,
            source_name=source_name,
            raw_bytes=raw_bytes,
            embedding_adapter=embedding_adapter,
            csv_format=csv_format,
            repository=repository,
        )
    except CsvPayloadError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "INVALID_CSV",
                "message": str(exc),
                "errors": [{"row_number": None, "field": exc.field, "message": str(exc)}],
            },
        ) from exc
    return IngestionRunResponse(source=source, job=job)


@router.post(
    "/workspaces/{workspace_id}/sources/github",
    response_model=IngestionRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def sync_github_issues_source(
    body: GitHubSyncRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_integration_config_role)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
    github_client: Annotated[GitHubIssuesClient, Depends(get_github_issues_client)],
    embedding_adapter: Annotated[EmbeddingAdapter | None, Depends(get_optional_embedding_adapter)],
) -> IngestionRunResponse:
    """Sync bounded public GitHub repository issues (<= 50) into workspace Hybrid RAG."""
    try:
        source, job = ingest_github_issues(
            store=ingestion_store,
            github_client=github_client,
            workspace_id=auth_ctx.workspace_id,
            triggered_by=auth_ctx.user.user_id,
            repo=body.repo,
            limit=body.limit,
            embedding_adapter=embedding_adapter,
        )
    except GitHubRepoValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_GITHUB_REPO", "message": str(exc)},
        ) from exc
    except GitHubFetchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "GITHUB_FETCH_FAILED", "message": str(exc)},
        ) from exc
    return IngestionRunResponse(source=source, job=job)


@router.post(
    "/workspaces/{workspace_id}/embeddings/backfill",
    response_model=EmbeddingBackfillResult,
    status_code=status.HTTP_200_OK,
)
def backfill_workspace_feedback_embeddings(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_csv_upload_role)],
    ingestion_store: Annotated[IngestionStore, Depends(get_ingestion_store)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    embedding_adapter: Annotated[EmbeddingAdapter | None, Depends(get_optional_embedding_adapter)],
    body: EmbeddingBackfillRequest | None = None,
) -> EmbeddingBackfillResult:
    """Bounded, idempotent, workspace-scoped embedding backfill for NULL (or all) feedback rows."""
    req = body or EmbeddingBackfillRequest()
    if req.force_reembed and auth_ctx.role not in BUDGET_ADMIN_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_ROLE",
                "message": "Only workspace admins may trigger force_reembed.",
            },
        )
    try:
        return backfill_workspace_embeddings(
            store=ingestion_store,
            workspace_id=auth_ctx.workspace_id,
            embedding_adapter=embedding_adapter,
            governance_store=governance_store,
            limit=req.limit,
            force_reembed=req.force_reembed,
            cursor=req.cursor,
        )
    except BackfillCursorError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_BACKFILL_CURSOR", "message": str(exc)},
        ) from exc
    except BackfillInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "BACKFILL_IN_PROGRESS", "message": str(exc)},
        ) from exc
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "BUDGET_EXCEEDED", "message": str(exc)},
        ) from exc


@router.get("/workspaces/{workspace_id}/feedback", response_model=FeedbackListResponse)
def list_workspace_feedback(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
    q: str | None = Query(default=None, max_length=200),
    category: str | None = Query(default=None, max_length=80),
    sentiment: str | None = Query(default=None, max_length=40),
    segment: str | None = Query(default=None, max_length=80),
    provenance: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> FeedbackListResponse:
    """List workspace-scoped feedback records with pagination and deterministic filtering."""
    return feedback_store.list_feedback(
        workspace_id=auth_ctx.workspace_id,
        q=q,
        category=category,
        sentiment=sentiment,
        segment=segment,
        provenance=provenance,
        limit=limit,
        offset=offset,
    )


@router.get("/workspaces/{workspace_id}/feedback/themes", response_model=FeedbackThemesResponse)
def get_workspace_feedback_themes(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
) -> FeedbackThemesResponse:
    """Return deterministic SQL feedback breakdowns and feature requests at $0 LLM cost."""
    return feedback_store.get_themes(workspace_id=auth_ctx.workspace_id)


@router.get("/workspaces/{workspace_id}/analytics", response_model=WorkspaceAnalyticsResponse)
def get_workspace_analytics(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    analytics_store: Annotated[AnalyticsStore, Depends(get_analytics_store)],
    period_month: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    segment: str | None = Query(default=None, max_length=40),
) -> WorkspaceAnalyticsResponse:
    """Return governed read-only Product Analytics (MRR, ARR, churn, retention, adoption, funnel)."""
    return analytics_store.get_workspace_analytics(
        workspace_id=auth_ctx.workspace_id,
        period_month=period_month,
        segment=segment,
    )


@router.get("/workspaces/{workspace_id}/opportunities", response_model=OpportunityListResponse)
def list_workspace_opportunities(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
    opp_status: Annotated[OpportunityStatus | None, Query(alias="status")] = None,
) -> OpportunityListResponse:
    """List workspace opportunities ordered by latest deterministic RICE score DESC NULLS LAST."""
    all_items = opportunity_store.list_opportunities(workspace_id=auth_ctx.workspace_id)
    filtered = (
        [o for o in all_items if o.status == opp_status] if opp_status is not None else all_items
    )
    approved_count = sum(1 for o in all_items if o.status == "approved")
    scored_count = sum(
        1 for o in all_items if o.latest_score and o.latest_score.estimation_status == "scored"
    )
    needs_estimate_count = len(all_items) - scored_count
    return OpportunityListResponse(
        workspace_id=str(auth_ctx.workspace_id),
        items=filtered,
        total_count=len(filtered),
        approved_count=approved_count,
        scored_count=scored_count,
        needs_estimate_count=needs_estimate_count,
        applied_status=opp_status,
    )


@router.post(
    "/workspaces/{workspace_id}/opportunities/discover",
    response_model=DiscoverOpportunitiesResponse,
    status_code=status.HTTP_201_CREATED,
)
def discover_opportunities_route(
    body: DiscoverOpportunitiesRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_opportunity_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
    analytics_store: Annotated[AnalyticsStore, Depends(get_analytics_store)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
) -> DiscoverOpportunitiesResponse:
    """Run M07 Opportunity Discovery Agent on scoped workspace evidence and persist drafts."""
    inv_uuid: uuid.UUID | None = None
    if body.investigation_id:
        try:
            inv_uuid = uuid.UUID(body.investigation_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="investigation_id must be a valid UUID.",
            ) from exc

    try:
        payloads = discover_workspace_opportunities(
            workspace_id=auth_ctx.workspace_id,
            analytics_store=analytics_store,
            feedback_store=feedback_store,
            run_event_store=event_store,
            model_adapter=model_adapter,
            focus_query=body.focus_query,
            investigation_id=inv_uuid,
        )
    except (AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during opportunity discovery.",
        ) from exc

    created = [
        opportunity_store.create_opportunity_with_initial_score(
            workspace_id=auth_ctx.workspace_id,
            created_by=auth_ctx.user.user_id,
            payload=p,
        )
        for p in payloads
    ]
    return DiscoverOpportunitiesResponse(
        workspace_id=str(auth_ctx.workspace_id),
        opportunities=created,
    )


@router.get(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}",
    response_model=OpportunityDetailResponse,
)
def get_workspace_opportunity_detail(
    opportunity_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
) -> OpportunityDetailResponse:
    """Return full opportunity detail including RICE score revisions and PM decision audit log."""
    detail = opportunity_store.get_opportunity_detail(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    return OpportunityDetailResponse.model_validate(detail.model_dump())


@router.post(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}/scores",
    response_model=OpportunityDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def score_workspace_opportunity(
    opportunity_id: uuid.UUID,
    body: ScoreOpportunityRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_opportunity_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
) -> OpportunityDetailResponse:
    """Validate and persist a deterministic PM RICE score revision ($0 LLM cost)."""
    try:
        rice_res = calculate_rice(
            RiceInput(
                reach=body.reach,
                reach_unit=body.reach_unit,
                reach_period=body.reach_period,
                impact=body.impact,
                confidence=body.confidence,
                effort=body.effort,
                assumptions=body.assumptions,
            )
        )
    except RiceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_RICE_INPUT", "field": exc.field, "message": str(exc)},
        ) from exc

    updated = opportunity_store.add_rice_score(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        scored_by=auth_ctx.user.user_id,
        source="pm_manual",
        rice_result=rice_res,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    return OpportunityDetailResponse.model_validate(updated.model_dump())


@router.post(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}/decisions",
    response_model=OpportunityDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def decide_workspace_opportunity(
    opportunity_id: uuid.UUID,
    body: RecordDecisionRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_opportunity_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
) -> OpportunityDetailResponse:
    """Record a PM approve/reject/defer decision with actor_user_id and rationale."""
    updated = opportunity_store.record_decision(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        actor_user_id=auth_ctx.user.user_id,
        decision=body.decision,
        rationale=body.rationale,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    return OpportunityDetailResponse.model_validate(updated.model_dump())


@router.post("/demo/seed", response_model=DemoSeedResponse)
def seed_demo_workspace(
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db_url: Annotated[str, Depends(get_database_url)],
    embedding_adapter: Annotated[EmbeddingAdapter, Depends(get_embedding_adapter)],
) -> DemoSeedResponse:
    """Idempotently apply V0/V1 migrations, enroll the user as demo admin, and seed TaskFlow.

    Skips re-seeding if all expected synthetic rows and embeddings already exist
    so repeated clicks do not re-consume Gemini embedding quota.
    """
    apply_rls_poc_migration(db_url)
    apply_taskflow_migration(db_url)
    apply_auth_migration(db_url)
    apply_investigation_events_migration(db_url)
    apply_workspace_listing_rls_migration(db_url)
    apply_data_ingestion_migration(db_url)
    apply_v2_opportunities_migration(db_url)
    apply_v2_competitors_migration(db_url)
    apply_v3_artifacts_migration(db_url)
    apply_v3_governance_migration(db_url)
    apply_v3_discovery_roadmap_migration(db_url)
    apply_v4_github_execution_migration(db_url)
    ensure_demo_workspace_membership(
        db_url,
        workspace_id=DEMO_WORKSPACE_ID,
        user_id=current_user.user_id,
        role="admin",
    )

    existing = _inspect_seeded_workspace(db_url, DEMO_WORKSPACE_ID, DEFAULT_DATASET_VERSION)
    if (
        existing.customers_count == EXPECTED_DEMO_CUSTOMERS
        and existing.support_tickets_count == EXPECTED_DEMO_TICKETS
        and existing.embedded_tickets_count == EXPECTED_DEMO_TICKETS
    ):
        return DemoSeedResponse(
            workspace_id=str(DEMO_WORKSPACE_ID),
            dataset_version=DEFAULT_DATASET_VERSION,
            already_seeded=True,
            summary=existing,
        )

    try:
        seed_result = seed_taskflow_workspace(
            db_url,
            workspace_id=DEMO_WORKSPACE_ID,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedding_adapter,
        )
    except EmbeddingAdapterError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Embedding generation failed while seeding demo workspace.",
        ) from exc

    return DemoSeedResponse(
        workspace_id=str(DEMO_WORKSPACE_ID),
        dataset_version=DEFAULT_DATASET_VERSION,
        already_seeded=False,
        summary=DemoSeedSummary(
            customers_count=seed_result.customers_inserted,
            support_tickets_count=seed_result.support_tickets_inserted,
            embedded_tickets_count=(
                seed_result.support_tickets_inserted if seed_result.embeddings_populated else 0
            ),
            embeddings_populated=seed_result.embeddings_populated,
        ),
    )


@router.get("/workspaces/{workspace_id}/metrics", response_model=WorkspaceMetricsResponse)
def get_workspace_metrics(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    db_url: Annotated[str, Depends(get_database_url)],
) -> WorkspaceMetricsResponse:
    """Return governed TaskFlow KPIs, monthly churn trend (2026-08..11), and segment metrics."""
    workspace_id = auth_ctx.workspace_id
    churn_trend: list[MonthlyChurnPoint] = []
    evidence_items = []
    ent_churn_by_month: dict[str, float] = {}

    for period in PERIOD_MONTHS:
        ent_churn = get_monthly_churn(
            db_url, workspace_id, period, segment="enterprise", dataset_version=DEFAULT_DATASET_VERSION
        )
        overall_churn = get_monthly_churn(
            db_url, workspace_id, period, segment=None, dataset_version=DEFAULT_DATASET_VERSION
        )
        ent_val = float(ent_churn.value)
        overall_val = float(overall_churn.value)
        ent_churn_by_month[period] = ent_val
        churn_trend.append(
            MonthlyChurnPoint(
                period=period,
                enterprise_churn_pct=ent_val,
                overall_churn_pct=overall_val,
            )
        )
        evidence_items.extend([ent_churn, overall_churn])

    ent_mrr_nov = get_mrr(
        db_url, workspace_id, "2026-11", segment="enterprise", dataset_version=DEFAULT_DATASET_VERSION
    )
    overall_mrr_nov = get_mrr(
        db_url, workspace_id, "2026-11", segment=None, dataset_version=DEFAULT_DATASET_VERSION
    )
    segment_metrics = get_segment_metrics(
        db_url, workspace_id, "2026-11", dataset_version=DEFAULT_DATASET_VERSION
    )
    ent_perf_tickets = get_feedback_counts(
        db_url,
        workspace_id,
        category="performance",
        segment="enterprise",
        dataset_version=DEFAULT_DATASET_VERSION,
    )
    total_tickets = get_feedback_counts(
        db_url,
        workspace_id,
        category=None,
        segment=None,
        dataset_version=DEFAULT_DATASET_VERSION,
    )
    evidence_items.extend([ent_mrr_nov, overall_mrr_nov, ent_perf_tickets, total_tickets])

    kpis = WorkspaceKpiSummary(
        enterprise_churn_nov_pct=ent_churn_by_month["2026-11"],
        enterprise_churn_oct_pct=ent_churn_by_month["2026-10"],
        enterprise_mrr_nov_usd=float(ent_mrr_nov.value),
        overall_mrr_nov_usd=float(overall_mrr_nov.value),
        enterprise_performance_tickets=int(ent_perf_tickets.value),
        total_support_tickets=int(total_tickets.value),
    )

    return WorkspaceMetricsResponse(
        workspace_id=str(workspace_id),
        dataset_version=DEFAULT_DATASET_VERSION,
        kpis=kpis,
        churn_trend=churn_trend,
        segment_metrics=segment_metrics,
        evidence_items=evidence_items,
        limitations=list(DEFAULT_SYNTHETIC_LIMITATIONS),
    )


def _build_investigation_response(
    *,
    final_state: dict[str, Any],
    thread_id: str,
    cleaned_query: str,
    workspace_id: uuid.UUID,
    default_execution_mode: ExecutionMode,
    total_latency_ms: float,
) -> V0InvestigationResponse:
    merged = final_state.get("merged_evidence") or []
    metrics_evidence = [
        EvidenceItem.model_validate(item)
        for item in merged
        if item.get("source_type") == "governed_sql"
    ]
    feedback_evidence = [
        RetrievedEvidence.model_validate(item)
        for item in merged
        if item.get("source_type") == "hybrid_rag"
    ]

    synthesis_dict = final_state.get("synthesis") or {}
    synthesis = InvestigationSynthesisOutput(
        executive_summary=str(synthesis_dict.get("executive_summary") or ""),
        key_findings=[str(x) for x in synthesis_dict.get("key_findings", [])],
        hypotheses=[str(x) for x in synthesis_dict.get("hypotheses", [])],
        recommended_actions=[str(x) for x in synthesis_dict.get("recommended_actions", [])],
        cited_evidence_ids=[str(x) for x in synthesis_dict.get("cited_evidence_ids", [])],
    )

    tools_called = [
        ToolCallTrace.model_validate(t) for t in (final_state.get("tool_traces") or [])
    ]
    raw_llm_traces = final_state.get("llm_traces") or []
    in_tokens = [int(x["input_tokens"]) for x in raw_llm_traces if x.get("input_tokens") is not None]
    out_tokens = [int(x["output_tokens"]) for x in raw_llm_traces if x.get("output_tokens") is not None]
    tot_tokens = [int(x["total_tokens"]) for x in raw_llm_traces if x.get("total_tokens") is not None]
    providers = [str(x["provider"]) for x in raw_llm_traces if x.get("provider")]
    models = [str(x["actual_model"]) for x in raw_llm_traces if x.get("actual_model")]

    outcome = final_state.get("outcome", "COMPLETED")
    loop_exit_reason = final_state.get("loop_exit_reason", "passed")
    synthesis_retries = int(final_state.get("synthesis_retries", 0))
    execution_mode = final_state.get("execution_mode", default_execution_mode)
    frozen_nodes_reused = [str(n) for n in final_state.get("frozen_nodes_reused", [])]

    execution_trace = ExecutionTraceSummary(
        tools_called=tools_called,
        llm_calls=LlmCallsTrace(
            count=len(raw_llm_traces),
            provider=providers[-1] if providers else None,
            actual_model=models[-1] if models else None,
            retries=sum(int(x.get("retries", 0) or 0) for x in raw_llm_traces),
            input_tokens=sum(in_tokens) if in_tokens else None,
            output_tokens=sum(out_tokens) if out_tokens else None,
            total_tokens=sum(tot_tokens) if tot_tokens else None,
        ),
        total_latency_ms=total_latency_ms,
        outcome=outcome,
        loop_exit_reason=loop_exit_reason,
        synthesis_retries=synthesis_retries,
        execution_mode=execution_mode,
        frozen_nodes_reused=frozen_nodes_reused,
    )

    return V0InvestigationResponse(
        thread_id=str(final_state.get("thread_id") or thread_id),
        status=str(final_state.get("status") or "COMPLETED"),
        outcome=outcome,
        route=final_state.get("route", "both"),
        agents_executed=[str(a) for a in final_state.get("agents_executed", [])],
        query=cleaned_query,
        workspace_id=str(workspace_id),
        dataset_version=DEFAULT_DATASET_VERSION,
        provenance=final_state.get("resolved_provenance", "synthetic"),
        synthesis=synthesis,
        validation_passed=bool(final_state.get("validation_passed", False)),
        validation_warnings=[str(w) for w in final_state.get("validation_warnings", [])],
        metrics_evidence=metrics_evidence,
        feedback_evidence=feedback_evidence,
        limitations=[str(lim) for lim in final_state.get("limitations", [])],
        execution_trace=execution_trace,
    )


@router.get(
    "/workspaces/{workspace_id}/investigations",
    response_model=InvestigationHistoryListResponse,
)
def list_workspace_investigations(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    run_status: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvestigationHistoryListResponse:
    """List persisted investigation runs for the workspace (newest first, $0 LLM cost)."""
    items, total_count = event_store.list_runs(
        workspace_id=auth_ctx.workspace_id,
        status=run_status,
        limit=limit,
        offset=offset,
    )
    return InvestigationHistoryListResponse(
        workspace_id=str(auth_ctx.workspace_id),
        items=items,
        total_count=total_count,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total_count,
    )


@router.get(
    "/workspaces/{workspace_id}/investigations/{investigation_id}",
    response_model=InvestigationRunDetailResponse,
)
def get_workspace_investigation_detail(
    investigation_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
) -> InvestigationRunDetailResponse:
    """Return full persisted investigation detail (synthesis, evidence, trace, events)."""
    detail = event_store.get_run_detail(
        workspace_id=auth_ctx.workspace_id,
        investigation_id=investigation_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "INVESTIGATION_NOT_FOUND",
                "message": "Investigation run not found in this workspace.",
            },
        )
    return InvestigationRunDetailResponse.model_validate(detail.model_dump())


def _resolve_workspace_type(
    workspace_store: WorkspaceStore,
    *,
    workspace_id: uuid.UUID,
    role: Any,
) -> WorkspaceType:
    """Resolve trusted workspace_type ('synthetic' | 'real_world') from WorkspaceStore."""
    if workspace_id == DEMO_WORKSPACE_ID:
        return "synthetic"
    try:
        ws = workspace_store.get_workspace(workspace_id=workspace_id, role=role)
    except Exception:
        return "synthetic"
    return ws.workspace_type if ws is not None else "synthetic"


@router.post(
    "/workspaces/{workspace_id}/investigations/v0",
    response_model=V0InvestigationResponse,
)
def run_v0_investigation(
    body: V0InvestigationRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_investigation_role)],
    db_url: Annotated[str, Depends(get_database_url)],
    checkpoint_db_url: Annotated[str, Depends(get_checkpoint_database_url)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
    embedding_adapter: Annotated[EmbeddingAdapter, Depends(get_embedding_adapter)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    workspace_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    tracer: Annotated[LangfuseTracer, Depends(get_langfuse_tracer)],
) -> V0InvestigationResponse:
    """Run the POC-03 multi-agent LangGraph investigation backed by PostgresSaver + RLS."""
    workspace_id = auth_ctx.workspace_id
    workspace_type = _resolve_workspace_type(
        workspace_store, workspace_id=workspace_id, role=auth_ctx.role
    )
    cleaned_query = body.query.strip()
    if len(cleaned_query) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query must contain at least 3 non-whitespace characters.",
        )

    investigation_id = uuid.uuid4()
    thread_id = f"v0-inv-{investigation_id}"
    start_time = time.perf_counter()

    try:
        ledger_id = governance_store.reserve_budget(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
            estimated_tokens=0,
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "BUDGET_EXCEEDED", "message": str(exc)},
        ) from exc

    event_store.create_run(
        investigation_id=investigation_id,
        workspace_id=workspace_id,
        created_by=auth_ctx.user.user_id,
        query=cleaned_query,
        execution_mode=body.execution_mode,
        status="RUNNING",
    )

    try:
        with open_postgres_checkpointer(checkpoint_db_url, run_setup=True) as checkpointer:
            final_state = run_v0_investigation_graph(
                db_url=db_url,
                workspace_id=workspace_id,
                query=cleaned_query,
                model_adapter=model_adapter,
                embedding_adapter=embedding_adapter,
                checkpointer=checkpointer,
                thread_id=thread_id,
                dataset_version=DEFAULT_DATASET_VERSION,
                top_k=body.top_k,
                execution_mode=body.execution_mode,
                workspace_type=workspace_type,
            )
    except ValueError as exc:
        governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
        event_store.complete_run(
            investigation_id=investigation_id,
            workspace_id=workspace_id,
            status="FAILED",
            result_payload=None,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (EmbeddingAdapterError, AllProvidersFailedError, ModelAdapterError) as exc:
        governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
        event_store.complete_run(
            investigation_id=investigation_id,
            workspace_id=workspace_id,
            status="FAILED",
            result_payload=None,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during multi-agent investigation.",
        ) from exc

    total_latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
    response = _build_investigation_response(
        final_state=dict(final_state),
        thread_id=thread_id,
        cleaned_query=cleaned_query,
        workspace_id=workspace_id,
        default_execution_mode=body.execution_mode,
        total_latency_ms=total_latency_ms,
    )
    governance_store.reconcile_budget(
        workspace_id=workspace_id,
        ledger_id=ledger_id,
        actual_tokens=int(response.execution_trace.llm_calls.total_tokens or 0),
        actual_cost_usd=0.0,
    )
    event_store.complete_run(
        investigation_id=investigation_id,
        workspace_id=workspace_id,
        status=response.outcome,
        result_payload=response.model_dump(),
    )
    tracer.record_investigation(
        investigation_id=str(investigation_id),
        workspace_id=str(workspace_id),
        query=cleaned_query,
        execution_trace=response.execution_trace,
    )
    return response


@router.post("/workspaces/{workspace_id}/investigations/v0/stream")
def stream_v0_investigation(
    body: V0InvestigationRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_investigation_role)],
    db_url: Annotated[str, Depends(get_database_url)],
    checkpoint_db_url: Annotated[str, Depends(get_checkpoint_database_url)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
    embedding_adapter: Annotated[EmbeddingAdapter, Depends(get_embedding_adapter)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    workspace_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    tracer: Annotated[LangfuseTracer, Depends(get_langfuse_tracer)],
) -> StreamingResponse:
    """Stream live V0 investigation progress via SSE and persist ordered events for replay."""
    workspace_id = auth_ctx.workspace_id
    workspace_type = _resolve_workspace_type(
        workspace_store, workspace_id=workspace_id, role=auth_ctx.role
    )
    cleaned_query = body.query.strip()
    if len(cleaned_query) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query must contain at least 3 non-whitespace characters.",
        )

    investigation_id = uuid.uuid4()
    thread_id = f"v0-inv-{investigation_id}"

    try:
        ledger_id = governance_store.reserve_budget(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
            estimated_tokens=0,
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "BUDGET_EXCEEDED", "message": str(exc)},
        ) from exc

    def _event_generator() -> Iterator[str]:
        seq = 0
        start_time = time.perf_counter()

        def _emit(event_type: str, payload: dict[str, Any]) -> str:
            nonlocal seq
            seq += 1
            event_store.append_event(
                investigation_id=investigation_id,
                workspace_id=workspace_id,
                sequence=seq,
                event_type=event_type,
                event_payload=payload,
            )
            return format_sse_frame(seq, event_type, payload)

        event_store.create_run(
            investigation_id=investigation_id,
            workspace_id=workspace_id,
            created_by=auth_ctx.user.user_id,
            query=cleaned_query,
            execution_mode=body.execution_mode,
            status="RUNNING",
        )
        yield _emit(
            "investigation_started",
            {
                "investigation_id": str(investigation_id),
                "thread_id": thread_id,
                "execution_mode": body.execution_mode,
            },
        )

        try:
            with open_postgres_checkpointer(checkpoint_db_url, run_setup=True) as checkpointer:
                graph = build_investigation_graph(
                    db_url=db_url,
                    model_adapter=model_adapter,
                    embedding_adapter=embedding_adapter,
                    checkpointer=checkpointer,
                )
                config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
                initial_state: InvestigationState = {
                    "thread_id": thread_id,
                    "workspace_id": str(workspace_id),
                    "workspace_type": workspace_type,
                    "dataset_version": DEFAULT_DATASET_VERSION,
                    "query": cleaned_query,
                    "top_k": body.top_k,
                    "execution_mode": body.execution_mode,
                    "started_at_monotonic": time.monotonic(),
                    "synthesis_retries": 0,
                    "llm_call_count": 0,
                    "failure_signatures": [],
                    "dead_ends": [],
                    "last_feedback": None,
                    "should_retry_synthesis": False,
                    "frozen_nodes_reused": [LIST_RESET_SENTINEL],
                    "agents_executed": [],
                    "step_events": [],
                    "tool_traces": [],
                    "llm_traces": [],
                    "merged_evidence": [],
                }

                for update in graph.stream(initial_state, config=config, stream_mode="updates"):
                    if not isinstance(update, dict):
                        continue
                    for node_name, node_output in update.items():
                        node_dict = node_output if isinstance(node_output, dict) else {}
                        if node_name in {
                            "supervisor",
                            "analytics_agent",
                            "feedback_agent",
                            "market_agent",
                            "single_agent_worker",
                            "synthesize_answer",
                            "critic_agent",
                        }:
                            yield _emit(
                                "agent_completed",
                                {
                                    "investigation_id": str(investigation_id),
                                    "agent": node_name,
                                    "route": node_dict.get("route"),
                                    "step_events": list(node_dict.get("step_events") or []),
                                },
                            )
                        elif node_name == "validate_output":
                            yield _emit(
                                "validation_completed",
                                {
                                    "investigation_id": str(investigation_id),
                                    "passed": bool(node_dict.get("validation_passed", False)),
                                    "outcome": node_dict.get("outcome"),
                                    "loop_exit_reason": node_dict.get("loop_exit_reason"),
                                    "synthesis_retries": int(
                                        node_dict.get("synthesis_retries", 0)
                                    ),
                                },
                            )

                final_snapshot = graph.get_state(config)
                final_state = dict(final_snapshot.values)

            total_latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            response = _build_investigation_response(
                final_state=final_state,
                thread_id=thread_id,
                cleaned_query=cleaned_query,
                workspace_id=workspace_id,
                default_execution_mode=body.execution_mode,
                total_latency_ms=total_latency_ms,
            )
            result_dict = response.model_dump()
            governance_store.reconcile_budget(
                workspace_id=workspace_id,
                ledger_id=ledger_id,
                actual_tokens=int(response.execution_trace.llm_calls.total_tokens or 0),
                actual_cost_usd=0.0,
            )
            event_store.complete_run(
                investigation_id=investigation_id,
                workspace_id=workspace_id,
                status=response.outcome,
                result_payload=result_dict,
            )
            tracer.record_investigation(
                investigation_id=str(investigation_id),
                workspace_id=str(workspace_id),
                query=cleaned_query,
                execution_trace=response.execution_trace,
            )
            yield _emit(
                "investigation_completed",
                {
                    "investigation_id": str(investigation_id),
                    "outcome": response.outcome,
                    "result": result_dict,
                },
            )
        except Exception as exc:
            governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
            error_code = (
                "AI_PROVIDER_ERROR"
                if isinstance(exc, (EmbeddingAdapterError, AllProvidersFailedError, ModelAdapterError))
                else "INVESTIGATION_FAILED"
            )
            event_store.complete_run(
                investigation_id=investigation_id,
                workspace_id=workspace_id,
                status="FAILED",
                result_payload=None,
            )
            yield _emit(
                "investigation_error",
                {
                    "investigation_id": str(investigation_id),
                    "code": error_code,
                    "message": "Investigation execution failed. Please retry.",
                },
            )

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/workspaces/{workspace_id}/investigations/{investigation_id}/events",
    response_model=RunEventsSnapshot,
)
def replay_investigation_events(
    investigation_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    after_sequence: Annotated[int, Query(ge=0)] = 0,
) -> RunEventsSnapshot:
    """Replay persisted SSE events with `sequence > after_sequence` for disconnect recovery."""
    snapshot = event_store.get_events_after(
        investigation_id=investigation_id,
        workspace_id=auth_ctx.workspace_id,
        after_sequence=after_sequence,
    )
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Investigation run not found in this workspace.",
        )
    return snapshot


# ---------------------------------------------------------------------------
# V2-S2: Module M05 — Competitive Intelligence & Market Research Endpoints
# ---------------------------------------------------------------------------
@router.get(
    "/workspaces/{workspace_id}/competitors",
    response_model=CompetitorListResponse,
)
def list_workspace_competitors(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    competitor_store: Annotated[CompetitorStore, Depends(get_competitor_store)],
) -> CompetitorListResponse:
    """List workspace-scoped competitor profiles with latest fetch/analysis status."""
    items = competitor_store.list_profiles(workspace_id=auth_ctx.workspace_id)
    return CompetitorListResponse(
        workspace_id=str(auth_ctx.workspace_id),
        items=items,
        total_count=len(items),
    )


@router.post(
    "/workspaces/{workspace_id}/competitors",
    response_model=CompetitorProfileRecord,
    status_code=status.HTTP_201_CREATED,
)
def create_workspace_competitor(
    body: CreateCompetitorRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_competitor_mutation_role)],
    competitor_store: Annotated[CompetitorStore, Depends(get_competitor_store)],
) -> CompetitorProfileRecord:
    """Create a competitor profile after strict SSRF / public-HTTPS URL validation."""
    try:
        website_url = validate_public_https_url(body.website_url)
        pricing_url = (
            validate_public_https_url(body.pricing_url)
            if body.pricing_url and body.pricing_url.strip()
            else None
        )
        docs_url = (
            validate_public_https_url(body.docs_url)
            if body.docs_url and body.docs_url.strip()
            else None
        )
    except InvalidResearchUrlError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_RESEARCH_URL", "message": str(exc)},
        ) from exc

    return competitor_store.create_profile(
        workspace_id=auth_ctx.workspace_id,
        created_by=auth_ctx.user.user_id,
        name=body.name,
        website_url=website_url,
        pricing_url=pricing_url,
        docs_url=docs_url,
        notes=body.notes,
    )


@router.get(
    "/workspaces/{workspace_id}/competitors/{competitor_id}",
    response_model=CompetitorDetailResponse,
)
def get_workspace_competitor_detail(
    competitor_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    competitor_store: Annotated[CompetitorStore, Depends(get_competitor_store)],
) -> CompetitorDetailResponse:
    """Return competitor profile, dated snapshots, and latest structured analysis."""
    detail = competitor_store.get_detail(
        workspace_id=auth_ctx.workspace_id,
        competitor_id=competitor_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "COMPETITOR_NOT_FOUND",
                "message": "Competitor profile not found in this workspace.",
            },
        )
    return CompetitorDetailResponse.model_validate(detail.model_dump())


@router.post(
    "/workspaces/{workspace_id}/competitors/{competitor_id}/research",
    response_model=CompetitorDetailResponse,
)
def run_competitor_research(
    competitor_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_competitor_mutation_role)],
    competitor_store: Annotated[CompetitorStore, Depends(get_competitor_store)],
    research_provider: Annotated[MarketResearchProvider, Depends(get_market_research_provider)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
) -> CompetitorDetailResponse:
    """Fetch approved public URLs, persist dated snapshots, and run M05 analysis."""
    detail = competitor_store.get_detail(
        workspace_id=auth_ctx.workspace_id,
        competitor_id=competitor_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "COMPETITOR_NOT_FOUND",
                "message": "Competitor profile not found in this workspace.",
            },
        )

    profile = detail.profile
    candidate_urls: list[str] = []
    for raw_url in (profile.website_url, profile.pricing_url, profile.docs_url):
        if raw_url and raw_url.strip() and raw_url.strip() not in candidate_urls:
            candidate_urls.append(raw_url.strip())

    fetched_snapshots: list[MarketResearchSnapshot] = []
    fetch_errors: list[str] = []
    for target_url in candidate_urls:
        try:
            snap = research_provider.fetch_url(target_url)
            competitor_store.add_snapshot(
                workspace_id=auth_ctx.workspace_id,
                competitor_id=competitor_id,
                snapshot=snap,
            )
            fetched_snapshots.append(snap)
        except InvalidResearchUrlError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"code": "INVALID_RESEARCH_URL", "message": str(exc)},
            ) from exc
        except MarketResearchProviderError as exc:
            fetch_errors.append(str(exc))

    if not fetched_snapshots:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={
                "code": "MARKET_RESEARCH_FETCH_FAILED",
                "message": (
                    "Failed to fetch any approved public URL for this competitor."
                    + (f" Details: {'; '.join(fetch_errors)}" if fetch_errors else "")
                ),
            },
        )

    try:
        analysis = analyze_competitor_snapshots(
            competitor_name=profile.name,
            website_url=profile.website_url,
            snapshots=fetched_snapshots,
            model_adapter=model_adapter,
        )
    except (AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during competitive intelligence analysis.",
        ) from exc

    if fetch_errors:
        analysis.limitations.append(
            f"Some approved URLs could not be fetched during this run: {'; '.join(fetch_errors)}"
        )

    source_refs = [
        {
            "source_url": s.source_url,
            "fetched_at": s.fetched_at.isoformat(),
            "provider": s.provider,
        }
        for s in fetched_snapshots
    ]
    competitor_store.save_analysis(
        workspace_id=auth_ctx.workspace_id,
        competitor_id=competitor_id,
        analysis=analysis,
        source_refs=source_refs,
    )

    refreshed = competitor_store.get_detail(
        workspace_id=auth_ctx.workspace_id,
        competitor_id=competitor_id,
    )
    assert refreshed is not None
    return CompetitorDetailResponse.model_validate(refreshed.model_dump())


@router.delete(
    "/workspaces/{workspace_id}/competitors/{competitor_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_workspace_competitor(
    competitor_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_competitor_mutation_role)],
    competitor_store: Annotated[CompetitorStore, Depends(get_competitor_store)],
) -> None:
    """Delete a workspace-scoped competitor profile (cascades snapshots and analyses)."""
    deleted = competitor_store.delete_profile(
        workspace_id=auth_ctx.workspace_id,
        competitor_id=competitor_id,
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "COMPETITOR_NOT_FOUND",
                "message": "Competitor profile not found in this workspace.",
            },
        )


# ---------------------------------------------------------------------------
# V2-S3: Module M11 — Agent Control Center & AI Evaluations Read APIs
# ---------------------------------------------------------------------------
@router.get(
    "/workspaces/{workspace_id}/agents/overview",
    response_model=ControlCenterOverview,
)
def get_agent_control_center_overview(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    run_status: Annotated[str | None, Query(alias="status")] = None,
    execution_mode: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> ControlCenterOverview:
    """Return read-only workspace operational telemetry over investigation runs (FR-095..FR-099)."""
    return event_store.get_control_center_overview(
        workspace_id=auth_ctx.workspace_id,
        status=run_status,
        execution_mode=execution_mode,
        limit=limit,
    )


@router.get(
    "/workspaces/{workspace_id}/agents/runs/{investigation_id}",
    response_model=ControlCenterRunDetail,
)
def get_agent_control_center_run_detail(
    investigation_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
) -> ControlCenterRunDetail:
    """Return sanitized execution timeline and deterministic governance checks for one run."""
    detail = event_store.get_control_center_run_detail(
        workspace_id=auth_ctx.workspace_id,
        investigation_id=investigation_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "INVESTIGATION_NOT_FOUND",
                "message": "Investigation run not found in this workspace.",
            },
        )
    return detail


@router.get(
    "/workspaces/{workspace_id}/evaluations",
    response_model=EvaluationsSummaryResponse,
)
def get_workspace_evaluations(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    evals_dir: Annotated[Path, Depends(get_eval_artifacts_dir)],
) -> EvaluationsSummaryResponse:
    """Read verified V1, V2 FR-101, and V3 FR-102/103/104 evaluation artifacts from disk."""

    def _load_json_dict(filename: str) -> dict[str, object] | None:
        path = evals_dir / filename
        if not path.is_file():
            return None
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None

    v1_data = _load_json_dict("v1-baseline-results.json")
    v2_data = _load_json_dict("v2-fr101-comparison.json")
    v3_fr102 = _load_json_dict("v3-fr102-three-way-comparison.json")
    v3_fr103 = _load_json_dict("v3-fr103-model-comparison.json")
    v3_fr104 = _load_json_dict("v3-fr104-regression-report.json")

    return EvaluationsSummaryResponse(
        workspace_id=str(auth_ctx.workspace_id),
        v1_baseline_status="available" if v1_data is not None else "missing",
        v1_baseline=v1_data,
        v2_comparison_status="available" if v2_data is not None else "pending_live_run",
        v2_fr101_comparison=v2_data,
        v3_three_way_status="available" if v3_fr102 is not None else "pending_live_run",
        v3_fr102_three_way=v3_fr102,
        v3_model_comparison_status="available" if v3_fr103 is not None else "pending_live_run",
        v3_fr103_model_comparison=v3_fr103,
        v3_regression_status="available" if v3_fr104 is not None else "pending_live_run",
        v3_fr104_regression=v3_fr104,
    )


# ---------------------------------------------------------------------------
# V3-S1: Module M09 — Product Artifacts & Independent Critic Review Routes
# ---------------------------------------------------------------------------
@router.get(
    "/workspaces/{workspace_id}/artifacts",
    response_model=ArtifactListResponse,
)
def list_workspace_artifacts(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    artifact_store: Annotated[ArtifactStore, Depends(get_artifact_store)],
    opportunity_id: Annotated[uuid.UUID | None, Query()] = None,
    artifact_type: Annotated[ArtifactType | None, Query()] = None,
    artifact_status: Annotated[ArtifactStatus | None, Query(alias="status")] = None,
) -> ArtifactListResponse:
    """List workspace-scoped versioned product artifacts (read-only for all active roles)."""
    items = artifact_store.list_artifacts(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        artifact_type=artifact_type,
        status=artifact_status,
    )
    return ArtifactListResponse(
        workspace_id=str(auth_ctx.workspace_id),
        items=items,
        total_count=len(items),
    )


@router.post(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}/artifacts",
    response_model=ProductArtifactRecord,
    status_code=status.HTTP_201_CREATED,
)
def generate_workspace_artifact(
    opportunity_id: uuid.UUID,
    body: GenerateArtifactRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_artifact_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
    artifact_store: Annotated[ArtifactStore, Depends(get_artifact_store)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
) -> ProductArtifactRecord:
    """Generate a grounded, critic-reviewed product artifact draft from an Opportunity."""
    opp = opportunity_store.get_opportunity_detail(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
    )
    if opp is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )

    try:
        draft = generate_product_artifact(
            opportunity=opp,
            artifact_type=body.artifact_type,
            model_adapter=model_adapter,
            additional_instructions=body.additional_instructions,
        )
    except (AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during product artifact generation.",
        ) from exc

    return artifact_store.create_artifact(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        opportunity_title=opp.title,
        created_by=auth_ctx.user.user_id,
        draft=draft,
    )


@router.get(
    "/workspaces/{workspace_id}/artifacts/{artifact_id}",
    response_model=ProductArtifactRecord,
)
def get_workspace_artifact_detail(
    artifact_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    artifact_store: Annotated[ArtifactStore, Depends(get_artifact_store)],
) -> ProductArtifactRecord:
    """Return a single workspace-scoped product artifact including Critic review."""
    record = artifact_store.get_artifact(
        workspace_id=auth_ctx.workspace_id,
        artifact_id=artifact_id,
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "ARTIFACT_NOT_FOUND",
                "message": "Product artifact not found in this workspace.",
            },
        )
    return record


@router.patch(
    "/workspaces/{workspace_id}/artifacts/{artifact_id}",
    response_model=ProductArtifactRecord,
)
def update_workspace_artifact(
    artifact_id: uuid.UUID,
    body: UpdateArtifactRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_artifact_mutation_role)],
    artifact_store: Annotated[ArtifactStore, Depends(get_artifact_store)],
) -> ProductArtifactRecord:
    """Update title/markdown or transition status (draft -> approved/archived) for admin/pm."""
    updated = artifact_store.update_artifact(
        workspace_id=auth_ctx.workspace_id,
        artifact_id=artifact_id,
        actor_user_id=auth_ctx.user.user_id,
        title=body.title,
        content_markdown=body.content_markdown,
        status=body.status,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "ARTIFACT_NOT_FOUND",
                "message": "Product artifact not found in this workspace.",
            },
        )
    return updated


# ---------------------------------------------------------------------------
# V3-S2: FR-007 Budgets, POC-12/FR-094 HITL Approvals & FR-058 Run Resumption
# ---------------------------------------------------------------------------
@router.get(
    "/workspaces/{workspace_id}/budgets",
    response_model=WorkspaceBudgetStatus,
)
def get_workspace_budget_status(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
) -> WorkspaceBudgetStatus:
    """Return configured workspace AI usage limits alongside current monthly usage."""
    return governance_store.get_budget_status(workspace_id=auth_ctx.workspace_id)


@router.put(
    "/workspaces/{workspace_id}/budgets",
    response_model=WorkspaceBudgetStatus,
)
def update_workspace_budget(
    body: UpdateWorkspaceBudgetRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_budget_admin_role)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
) -> WorkspaceBudgetStatus:
    """Update workspace AI usage/spending caps (admin ONLY)."""
    return governance_store.upsert_budget(
        workspace_id=auth_ctx.workspace_id,
        updated_by=auth_ctx.user.user_id,
        monthly_run_limit=body.monthly_run_limit,
        monthly_token_limit=body.monthly_token_limit,
        monthly_cost_limit_usd=body.monthly_cost_limit_usd,
        per_run_token_limit=body.per_run_token_limit,
        per_run_llm_call_limit=body.per_run_llm_call_limit,
    )


@router.get(
    "/workspaces/{workspace_id}/approvals",
    response_model=ApprovalListResponse,
)
def list_workspace_approvals(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    approval_status: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
) -> ApprovalListResponse:
    """List workspace-scoped governed action approvals (read-only for all active roles)."""
    items = governance_store.list_approvals(
        workspace_id=auth_ctx.workspace_id,
        status=approval_status,
    )
    return ApprovalListResponse(
        workspace_id=str(auth_ctx.workspace_id),
        items=items,
        total_count=len(items),
    )


def get_github_issue_executor() -> GitHubIssueExecutor:
    """Injectable Tier-3 GitHub issue executor dependency (overridable in offline tests)."""
    return GitHubIssueExecutor()


def _validate_github_issue_proposal(
    payload_dict: dict[str, Any],
    executor: GitHubIssueExecutor,
) -> dict[str, Any]:
    """Validate Tier-3 `create_github_issue` payload schema, enable flag, and repo allow-list."""
    try:
        validated = CreateGitHubIssuePayload.model_validate(payload_dict)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "INVALID_GITHUB_ISSUE_PAYLOAD",
                "message": "Invalid create_github_issue payload.",
                "errors": [
                    {
                        "loc": [str(part) for part in err.get("loc", ())],
                        "msg": str(err.get("msg", "")),
                    }
                    for err in exc.errors()
                ],
            },
        ) from exc

    if not executor.settings.github_execution_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "EXECUTION_DISABLED",
                "message": "GitHub external execution is disabled (GITHUB_EXECUTION_ENABLED=false).",
            },
        )
    if validated.target_repo.lower() not in executor.settings.allowed_repos:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "REPO_NOT_ALLOWED",
                "message": (
                    f"Target repository '{validated.target_repo}' is not in GITHUB_EXECUTION_ALLOWED_REPOS."
                ),
            },
        )
    return validated.model_dump()


@router.post(
    "/workspaces/{workspace_id}/approvals",
    response_model=ActionApprovalRecord,
    status_code=status.HTTP_201_CREATED,
)
def propose_workspace_approval(
    body: CreateApprovalRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_approval_decision_role)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    cp_factory: Annotated[
        Callable[[], contextlib.AbstractContextManager[Any]],
        Depends(get_approval_checkpointer_factory),
    ],
    github_executor: Annotated[GitHubIssueExecutor, Depends(get_github_issue_executor)],
) -> ActionApprovalRecord:
    """Propose a governed action, persist immutable SHA-256 payload_hash, and pause via interrupt()."""
    inv_uuid: uuid.UUID | None = None
    if body.investigation_id:
        try:
            inv_uuid = uuid.UUID(body.investigation_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="investigation_id must be a valid UUID.",
            ) from exc

    approval_id = uuid.uuid4()
    thread_id = f"approval-{approval_id}"
    payload_dict: dict[str, Any] = dict(body.payload_json)
    if body.action_type == "create_github_issue":
        payload_dict = _validate_github_issue_proposal(payload_dict, github_executor)
    payload_hash = compute_payload_hash(payload_dict)
    idempotency_key = f"{auth_ctx.workspace_id}:{body.action_type}:{approval_id}"

    record = governance_store.create_approval(
        approval_id=approval_id,
        workspace_id=auth_ctx.workspace_id,
        investigation_id=inv_uuid,
        thread_id=thread_id,
        action_type=body.action_type,
        title=body.title,
        payload_json=payload_dict,
        payload_hash=payload_hash,
        idempotency_key=idempotency_key,
        requested_by=auth_ctx.user.user_id,
    )

    with cp_factory() as checkpointer:
        start_approval_graph(
            checkpointer=checkpointer,
            thread_id=thread_id,
            approval_id=str(approval_id),
            workspace_id=str(auth_ctx.workspace_id),
            action_type=body.action_type,
            title=body.title,
            payload_json=payload_dict,
            payload_hash=payload_hash,
            idempotency_key=idempotency_key,
        )

    return record


@router.post(
    "/workspaces/{workspace_id}/approvals/{approval_id}/decision",
    response_model=ActionApprovalRecord,
)
def decide_workspace_approval(
    approval_id: uuid.UUID,
    body: ApprovalDecisionRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_approval_decision_role)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    cp_factory: Annotated[
        Callable[[], contextlib.AbstractContextManager[Any]],
        Depends(get_approval_checkpointer_factory),
    ],
    github_executor: Annotated[GitHubIssueExecutor, Depends(get_github_issue_executor)],
) -> ActionApprovalRecord:
    """Verify immutable payload_hash, resume LangGraph thread via Command(resume=...), and persist."""
    existing = governance_store.get_approval(
        workspace_id=auth_ctx.workspace_id,
        approval_id=approval_id,
    )
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "APPROVAL_NOT_FOUND",
                "message": "Action approval not found in this workspace.",
            },
        )

    if existing.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "APPROVAL_ALREADY_DECIDED",
                "message": f"Approval is already in terminal state '{existing.status}'.",
            },
        )

    try:
        verify_payload_hash(
            expected_hash=existing.payload_hash,
            provided_hash=body.payload_hash,
        )
    except ApprovalPayloadMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "APPROVAL_PAYLOAD_MISMATCH", "message": str(exc)},
        ) from exc

    # V4-S1 Tier-3 external GitHub issue execution with atomic `pending -> executing` lease
    if existing.action_type == "create_github_issue" and body.decision == "approve":
        try:
            reserved = governance_store.reserve_approval_execution(
                workspace_id=auth_ctx.workspace_id,
                approval_id=approval_id,
                expected_payload_hash=body.payload_hash,
                decided_by=auth_ctx.user.user_id,
                decision_rationale=body.rationale.strip() or None,
            )
        except ApprovalStateConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "APPROVAL_ALREADY_DECIDED", "message": str(exc)},
            ) from exc
        except ApprovalPayloadMismatchError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "APPROVAL_PAYLOAD_MISMATCH", "message": str(exc)},
            ) from exc

        if reserved is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "APPROVAL_NOT_FOUND",
                    "message": "Action approval not found in this workspace.",
                },
            )

        with cp_factory() as checkpointer:
            resumed_state = resume_approval_graph(
                checkpointer=checkpointer,
                thread_id=existing.thread_id,
                decision="approve",
                actor_user_id=str(auth_ctx.user.user_id),
                actor_role=auth_ctx.role,
                expected_payload_hash=body.payload_hash,
                rationale=body.rationale,
                executor=github_executor.as_approval_executor(),
            )

        exec_res: dict[str, Any] = dict(resumed_state.get("execution_result") or {})
        raw_status = str(exec_res.get("status") or resumed_state.get("status") or "execution_failed")
        final_tier3_status: ApprovalStatus = (
            "executed"
            if raw_status == "executed"
            else "needs_reconciliation"
            if raw_status == "needs_reconciliation"
            else "execution_failed"
        )
        issue_num = exec_res.get("issue_number")
        issue_url = exec_res.get("issue_url")
        err_msg = exec_res.get("error_message")

        finalized = governance_store.finalize_approval_execution(
            workspace_id=auth_ctx.workspace_id,
            approval_id=approval_id,
            status=final_tier3_status,
            execution_result_json=exec_res,
            external_resource_id=str(issue_num) if issue_num is not None else None,
            external_resource_url=str(issue_url) if issue_url is not None else None,
            execution_error=str(err_msg) if err_msg is not None else None,
        )
        assert finalized is not None
        return finalized

    with cp_factory() as checkpointer:
        resumed_state = resume_approval_graph(
            checkpointer=checkpointer,
            thread_id=existing.thread_id,
            decision=body.decision,
            actor_user_id=str(auth_ctx.user.user_id),
            actor_role=auth_ctx.role,
            expected_payload_hash=body.payload_hash,
            rationale=body.rationale,
        )

    final_status: ApprovalStatus = (
        "executed" if resumed_state.get("status") == "executed" else "rejected"
    )
    updated = governance_store.record_approval_outcome(
        workspace_id=auth_ctx.workspace_id,
        approval_id=approval_id,
        status=final_status,
        decided_by=auth_ctx.user.user_id,
        decision_rationale=body.rationale.strip() or None,
        execution_result_json=resumed_state.get("execution_result"),
    )
    assert updated is not None
    return updated


@router.post(
    "/workspaces/{workspace_id}/approvals/{approval_id}/edit",
    response_model=EditApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def edit_workspace_approval(
    approval_id: uuid.UUID,
    body: EditApprovalRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_approval_decision_role)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
    cp_factory: Annotated[
        Callable[[], contextlib.AbstractContextManager[Any]],
        Depends(get_approval_checkpointer_factory),
    ],
    github_executor: Annotated[GitHubIssueExecutor, Depends(get_github_issue_executor)],
) -> EditApprovalResponse:
    """FR-081/FR-094 (SD Part 6.2): Supersede a pending approval and create a new pending version."""
    existing = governance_store.get_approval(
        workspace_id=auth_ctx.workspace_id,
        approval_id=approval_id,
    )
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "APPROVAL_NOT_FOUND",
                "message": "Action approval not found in this workspace.",
            },
        )

    payload_dict: dict[str, Any] = dict(body.payload_json)
    if existing.action_type == "create_github_issue":
        payload_dict = _validate_github_issue_proposal(payload_dict, github_executor)

    new_approval_id = uuid.uuid4()
    new_thread_id = f"approval-{new_approval_id}"
    new_payload_hash = compute_payload_hash(payload_dict)
    new_idempotency_key = f"{auth_ctx.workspace_id}:edit:{new_approval_id}"

    try:
        result = governance_store.supersede_and_create_approval(
            workspace_id=auth_ctx.workspace_id,
            previous_approval_id=approval_id,
            new_approval_id=new_approval_id,
            new_thread_id=new_thread_id,
            title=body.title,
            payload_json=payload_dict,
            payload_hash=new_payload_hash,
            idempotency_key=new_idempotency_key,
            edited_by=auth_ctx.user.user_id,
            rationale=body.rationale.strip() or None,
        )
    except ApprovalStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "APPROVAL_ALREADY_DECIDED", "message": str(exc)},
        ) from exc

    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "APPROVAL_NOT_FOUND",
                "message": "Action approval not found in this workspace.",
            },
        )

    superseded_rec, new_rec = result
    with cp_factory() as checkpointer:
        start_approval_graph(
            checkpointer=checkpointer,
            thread_id=new_rec.thread_id,
            approval_id=new_rec.id,
            workspace_id=str(auth_ctx.workspace_id),
            action_type=new_rec.action_type,
            title=new_rec.title,
            payload_json=payload_dict,
            payload_hash=new_payload_hash,
            idempotency_key=new_rec.idempotency_key,
        )

    return EditApprovalResponse(
        superseded_approval=superseded_rec,
        new_approval=new_rec,
    )


@router.post(
    "/workspaces/{workspace_id}/investigations/{investigation_id}/resume",
    response_model=V0InvestigationResponse,
)
def resume_interrupted_investigation(
    investigation_id: uuid.UUID,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_investigation_resume_role)],
    db_url: Annotated[str, Depends(get_database_url)],
    checkpoint_db_url: Annotated[str, Depends(get_checkpoint_database_url)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_model_adapter)],
    embedding_adapter: Annotated[EmbeddingAdapter, Depends(get_embedding_adapter)],
    event_store: Annotated[RunEventStore, Depends(get_run_event_store)],
    governance_store: Annotated[GovernanceStore, Depends(get_governance_store)],
) -> V0InvestigationResponse:
    """Resume an INTERRUPTED or WAITING_APPROVAL investigation from persisted checkpoints (FR-058)."""
    workspace_id = auth_ctx.workspace_id
    detail = event_store.get_run_detail(
        workspace_id=workspace_id,
        investigation_id=investigation_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "INVESTIGATION_NOT_FOUND",
                "message": "Investigation run not found in this workspace.",
            },
        )

    cur_status = detail.status.upper()
    if cur_status in {"COMPLETED", "FAILED", "CANCELLED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "INVESTIGATION_TERMINAL_STATE",
                "message": f"Cannot resume investigation in terminal state '{cur_status}'.",
            },
        )

    try:
        ledger_id = governance_store.reserve_budget(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
            estimated_tokens=0,
        )
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "BUDGET_EXCEEDED", "message": str(exc)},
        ) from exc

    thread_id = f"v0-inv-{investigation_id}"
    exec_mode: ExecutionMode = (
        "single_agent"
        if detail.execution_mode == "single_agent"
        else "fixed_workflow"
        if detail.execution_mode == "fixed_workflow"
        else "multi_agent"
    )
    start_time = time.perf_counter()

    try:
        with open_postgres_checkpointer(checkpoint_db_url, run_setup=True) as checkpointer:
            final_state = run_v0_investigation_graph(
                db_url=db_url,
                workspace_id=workspace_id,
                query=detail.query,
                model_adapter=model_adapter,
                embedding_adapter=embedding_adapter,
                checkpointer=checkpointer,
                thread_id=thread_id,
                dataset_version=DEFAULT_DATASET_VERSION,
                execution_mode=exec_mode,
            )
    except (EmbeddingAdapterError, AllProvidersFailedError, ModelAdapterError) as exc:
        governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed while resuming investigation.",
        ) from exc

    total_latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
    response = _build_investigation_response(
        final_state=dict(final_state),
        thread_id=thread_id,
        cleaned_query=detail.query,
        workspace_id=workspace_id,
        default_execution_mode=exec_mode,
        total_latency_ms=total_latency_ms,
    )
    governance_store.reconcile_budget(
        workspace_id=workspace_id,
        ledger_id=ledger_id,
        actual_tokens=int(response.execution_trace.llm_calls.total_tokens or 0),
        actual_cost_usd=0.0,
    )
    event_store.complete_run(
        investigation_id=investigation_id,
        workspace_id=workspace_id,
        status=response.outcome,
        result_payload=response.model_dump(),
    )
    return response


# ---------------------------------------------------------------------------
# V3-S4: Semantic Clustering (FR-019), Trends (FR-024), JTBD (FR-025),
#        OST (FR-066/FR-067), Multi-Framework Scoring (FR-073), Quarterly Roadmap (FR-074)
# ---------------------------------------------------------------------------


@router.get(
    "/workspaces/{workspace_id}/feedback/clusters",
    response_model=FeedbackClustersResponse,
)
def get_workspace_feedback_clusters(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
    distance_threshold: Annotated[float | None, Query(ge=0.05, le=0.95)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 250,
) -> FeedbackClustersResponse:
    """FR-019: Cluster workspace feedback semantically with an explicit unclustered outlier bucket."""
    records = feedback_store.list_records_for_analysis(
        workspace_id=auth_ctx.workspace_id,
        limit=limit,
    )
    cluster_inputs = [
        FeedbackClusterInput(
            id=r.id,
            subject=r.subject,
            body=r.body,
            category=r.category,
            sentiment=r.sentiment,
            segment=r.segment,
            embedding=r.embedding,
        )
        for r in records
    ]
    result = cluster_feedback_records(cluster_inputs, distance_threshold=distance_threshold)
    return FeedbackClustersResponse(
        workspace_id=str(auth_ctx.workspace_id),
        **result.model_dump(),
    )


@router.get(
    "/workspaces/{workspace_id}/feedback/trends",
    response_model=FeedbackTrendsResponse,
)
def get_workspace_feedback_trends(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
    window_days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> FeedbackTrendsResponse:
    """FR-024: Deterministic period-over-period feedback volume, category, and sentiment trends."""
    records = feedback_store.list_records_for_analysis(
        workspace_id=auth_ctx.workspace_id,
        limit=500,
    )
    trend_inputs = [
        FeedbackTrendInput(
            id=r.id,
            category=r.category,
            sentiment=r.sentiment,
            created_at=r.created_at,
        )
        for r in records
    ]
    result = compute_feedback_trends(trend_inputs, window_days=window_days)
    return FeedbackTrendsResponse(
        workspace_id=str(auth_ctx.workspace_id),
        **result.model_dump(),
    )


@router.post(
    "/workspaces/{workspace_id}/feedback/jtbd",
    response_model=JtbdInsightsResponse,
)
def generate_workspace_jtbd(
    body: GenerateJtbdRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_discovery_mutation_role)],
    feedback_store: Annotated[FeedbackStore, Depends(get_feedback_store)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_jtbd_model_adapter)],
) -> JtbdInsightsResponse:
    """FR-025: Generate evidence-grounded JTBD & Problem Statements (admin/pm only)."""
    try:
        output = generate_jtbd_insights(
            workspace_id=auth_ctx.workspace_id,
            feedback_store=feedback_store,
            model_adapter=model_adapter,
            focus_query=body.focus_query,
            limit=body.limit,
        )
    except (AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during JTBD synthesis.",
        ) from exc
    return JtbdInsightsResponse(
        workspace_id=str(auth_ctx.workspace_id),
        **output.model_dump(),
    )


@router.post(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}/ost",
    response_model=OpportunityOstResponse,
)
def generate_opportunity_ost(
    opportunity_id: uuid.UUID,
    body: GenerateOstRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_discovery_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
    model_adapter: Annotated[StructuredModelAdapter, Depends(get_ost_model_adapter)],
) -> OpportunityOstResponse:
    """FR-066/FR-067: Generate and persist Solution Hypotheses & Opportunity Solution Tree."""
    detail = opportunity_store.get_opportunity_detail(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    try:
        ost = generate_opportunity_solution_tree(
            opportunity=detail,
            model_adapter=model_adapter,
            desired_outcome_hint=body.desired_outcome_hint,
        )
    except (AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during Opportunity Solution Tree generation.",
        ) from exc

    updated = opportunity_store.save_ost(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        solution_hypotheses=[s.model_dump() for s in ost.solution_hypotheses],
        ost_tree=ost.model_dump(),
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    return OpportunityOstResponse(
        workspace_id=str(auth_ctx.workspace_id),
        ost=ost,
        opportunity=updated,
    )


@router.patch(
    "/workspaces/{workspace_id}/opportunities/{opportunity_id}/scoring",
    response_model=OpportunityScoringUpdateResponse,
)
def patch_opportunity_scoring_and_roadmap(
    opportunity_id: uuid.UUID,
    body: UpdateOpportunityScoringRequest,
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_discovery_mutation_role)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
) -> OpportunityScoringUpdateResponse:
    """FR-073/FR-074: Update active scoring framework, deterministic ICE/Weighted score, and quarter/theme."""
    ice_result: IceCalculationResult | None = None
    weighted_result: WeightedCalculationResult | None = None

    try:
        if body.ice_inputs is not None:
            ice_result = calculate_ice(body.ice_inputs)
        if body.weighted_inputs is not None:
            weighted_result = calculate_weighted_score(body.weighted_inputs)
    except PrioritizationValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "INVALID_PRIORITIZATION_INPUT", "field": exc.field, "message": str(exc)},
        ) from exc

    update_quarter = body.clear_target_quarter or body.target_quarter is not None
    quarter_val: RoadmapQuarter | None = None if body.clear_target_quarter else body.target_quarter
    update_theme = body.strategic_theme is not None

    updated = opportunity_store.update_scoring_and_roadmap(
        workspace_id=auth_ctx.workspace_id,
        opportunity_id=opportunity_id,
        active_scoring_framework=body.active_scoring_framework,
        ice_inputs=ice_result.model_dump() if ice_result is not None else None,
        ice_score=ice_result.ice_score if ice_result is not None else None,
        update_ice=ice_result is not None,
        weighted_inputs=weighted_result.model_dump() if weighted_result is not None else None,
        weighted_score=weighted_result.weighted_score if weighted_result is not None else None,
        update_weighted=weighted_result is not None,
        target_quarter=quarter_val,
        update_quarter=update_quarter,
        strategic_theme=body.strategic_theme,
        update_theme=update_theme,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "OPPORTUNITY_NOT_FOUND",
                "message": "Opportunity not found in this workspace.",
            },
        )
    return OpportunityScoringUpdateResponse(
        workspace_id=str(auth_ctx.workspace_id),
        opportunity=updated,
        ice_result=ice_result,
        weighted_result=weighted_result,
    )


def _active_framework_score(opp: OpportunityRecord) -> float | None:
    if opp.active_scoring_framework == "ice":
        return opp.ice_score
    if opp.active_scoring_framework == "weighted":
        return opp.weighted_score
    return opp.latest_score.rice_score if opp.latest_score is not None else None


@router.get(
    "/workspaces/{workspace_id}/roadmap/quarterly",
    response_model=QuarterlyRoadmapResponse,
)
def get_workspace_quarterly_roadmap(
    auth_ctx: Annotated[WorkspaceAuthContext, Depends(require_workspace_member)],
    opportunity_store: Annotated[OpportunityStore, Depends(get_opportunity_store)],
) -> QuarterlyRoadmapResponse:
    """FR-074: Group workspace opportunities into Q1-Q4 quarterly lanes plus Unscheduled."""
    items = opportunity_store.list_opportunities(workspace_id=auth_ctx.workspace_id)
    quarters: dict[RoadmapQuarter, list[OpportunityRecord]] = {
        "Q1": [],
        "Q2": [],
        "Q3": [],
        "Q4": [],
    }
    unscheduled: list[OpportunityRecord] = []

    for opp in items:
        if opp.target_quarter in quarters:
            quarters[opp.target_quarter].append(opp)
        else:
            unscheduled.append(opp)

    def _sort_key(o: OpportunityRecord) -> tuple[bool, float, str]:
        s = _active_framework_score(o)
        return (s is None, -(s if s is not None else 0.0), o.title.lower())

    for q in ("Q1", "Q2", "Q3", "Q4"):
        q_key: RoadmapQuarter = q
        quarters[q_key].sort(key=_sort_key)
    unscheduled.sort(key=_sort_key)

    return QuarterlyRoadmapResponse(
        workspace_id=str(auth_ctx.workspace_id),
        quarters=quarters,
        unscheduled=unscheduled,
        total_count=len(items),
    )
