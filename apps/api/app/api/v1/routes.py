"""Versioned V0 FastAPI routes (`/api/v1/`) backed by POC-05, POC-06, and POC-07."""

from __future__ import annotations

import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.v1.schemas import (
    DemoSeedResponse,
    DemoSeedSummary,
    HealthResponse,
    InvestigationSynthesisOutput,
    MonthlyChurnPoint,
    V0InvestigationRequest,
    V0InvestigationResponse,
    WorkspaceKpiSummary,
    WorkspaceMetricsResponse,
)
from app.core.auth import (
    INVESTIGATION_ALLOWED_ROLES,
    AuthenticatedUser,
    WorkspaceAuthContext,
    apply_auth_migration,
    build_workspace_auth_dependency,
    ensure_demo_workspace_membership,
    get_current_user,
)
from app.core.db_config import DatabaseConfigError, load_database_settings
from app.core.exceptions import AllProvidersFailedError, ModelAdapterError
from app.db.rls_poc import apply_rls_poc_migration, tenant_scoped_cursor
from app.integrations.embeddings.gemini_embedding import (
    EmbeddingAdapter,
    EmbeddingAdapterError,
    EmbeddingConfigError,
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.orchestration.checkpoint_poc import open_postgres_checkpointer
from app.orchestration.investigation_graph import (
    StructuredModelAdapter,
    run_v0_investigation_graph,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    PERIOD_MONTHS,
    apply_taskflow_migration,
    seed_taskflow_workspace,
)
from app.tools.contracts import ExecutionTraceSummary, LlmCallsTrace, ToolCallTrace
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


@router.post("/demo/seed", response_model=DemoSeedResponse)
def seed_demo_workspace(
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    db_url: Annotated[str, Depends(get_database_url)],
    embedding_adapter: Annotated[EmbeddingAdapter, Depends(get_embedding_adapter)],
) -> DemoSeedResponse:
    """Idempotently apply V0 migrations, enroll the user as demo admin, and seed TaskFlow.

    Skips re-seeding if all expected synthetic rows and embeddings already exist
    so repeated clicks do not re-consume Gemini embedding quota.
    """
    apply_rls_poc_migration(db_url)
    apply_taskflow_migration(db_url)
    apply_auth_migration(db_url)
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
) -> V0InvestigationResponse:
    """Run the POC-03 multi-agent LangGraph investigation backed by PostgresSaver + RLS."""
    workspace_id = auth_ctx.workspace_id
    cleaned_query = body.query.strip()
    if len(cleaned_query) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query must contain at least 3 non-whitespace characters.",
        )

    thread_id = f"v0-inv-{uuid.uuid4()}"
    start_time = time.perf_counter()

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
            )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (EmbeddingAdapterError, AllProvidersFailedError, ModelAdapterError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider failed during multi-agent investigation.",
        ) from exc

    total_latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)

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
    execution_mode = final_state.get("execution_mode", body.execution_mode)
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
        synthesis=synthesis,
        validation_passed=bool(final_state.get("validation_passed", False)),
        validation_warnings=[str(w) for w in final_state.get("validation_warnings", [])],
        metrics_evidence=metrics_evidence,
        feedback_evidence=feedback_evidence,
        limitations=[str(lim) for lim in final_state.get("limitations", [])],
        execution_trace=execution_trace,
    )
