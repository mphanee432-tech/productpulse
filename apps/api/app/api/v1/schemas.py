"""Typed Pydantic request/response schemas for ProductPulse AI V0 API (`/api/v1/`)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.orchestration.investigation_state import (
    ExecutionMode,
    InvestigationOutcome,
    RouteChoice,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.tools.contracts import ExecutionTraceSummary
from app.tools.governed_analytics import EvidenceItem


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "productpulse-api"
    version: str = "0.1.0-v0"


class DemoSeedSummary(BaseModel):
    customers_count: int
    support_tickets_count: int
    embedded_tickets_count: int
    embeddings_populated: bool


class DemoSeedResponse(BaseModel):
    workspace_id: str
    dataset_version: str
    provenance: Literal["synthetic"] = "synthetic"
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
    provenance: Literal["synthetic"] = "synthetic"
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
    provenance: Literal["synthetic"] = "synthetic"
    synthesis: InvestigationSynthesisOutput
    validation_passed: bool
    validation_warnings: list[str]
    metrics_evidence: list[EvidenceItem]
    feedback_evidence: list[RetrievedEvidence]
    limitations: list[str]
    execution_trace: ExecutionTraceSummary = Field(default_factory=ExecutionTraceSummary)
