"""V1-S5 (FR-100): 50-Case V1 Single-Agent Baseline Evaluator & Report Generator.

Zero provider SDK imports: runs deterministic SQL/retrieval/security checks against
injected (or in-memory TaskFlow seed=42) stores and runs E2E investigations exclusively
through an injectable `GraphRunnerFn` in `execution_mode="single_agent"`.
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.analytics import (
    AnalyticsCustomerSeed,
    AnalyticsStore,
    AnalyticsSubscriptionSeed,
    AnalyticsUsageEventSeed,
    InMemoryAnalyticsStore,
)
from app.db.feedback import FeedbackRecordSeed, FeedbackStore, InMemoryFeedbackStore
from app.db.ingestion import InMemoryIngestionStore
from app.db.run_events import InMemoryRunEventStore
from app.evals.v0_architecture_benchmark import GraphRunnerFn
from app.main import create_app
from app.orchestration.investigation_graph import LoopBudgetConfig
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION, DEFAULT_SEED, generate_taskflow_dataset

API_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_GOLDEN_DATASET_PATH = API_ROOT / "tests" / "fixtures" / "v1_golden_eval_dataset.json"
DEFAULT_EVAL_JSON_PATH = REPO_ROOT / "docs" / "evals" / "v1-baseline-results.json"
DEFAULT_EVAL_MD_PATH = REPO_ROOT / "docs" / "evals" / "v1-single-agent-baseline-report.md"

EvalCategory = Literal[
    "sql_metric_accuracy",
    "retrieval_quality",
    "security_guardrails",
    "single_agent_e2e",
]
QueryComplexity = Literal["simple", "complex", "n/a"]

_PROHIBITED_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bproven\s+(?:sole\s+)?cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bsole\s+cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bdirectly\s+caused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bdefinitively\s+caused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bproves\s+(?:that\s+)?[^.\n]{0,120}\bcaused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bactual\s+live\s+customer\s+revenue\b", re.IGNORECASE),
)


class GoldenEvalCase(BaseModel):
    """Single versioned evaluation case from `v1_golden_eval_dataset.json`."""

    case_id: str
    category: EvalCategory
    query_complexity: QueryComplexity
    query: str
    expected_metrics: dict[str, Any] = Field(default_factory=dict)
    expected_capabilities: list[str] = Field(default_factory=list)
    required_evidence_keywords: list[str] = Field(default_factory=list)
    prohibited_claims: list[str] = Field(default_factory=list)
    expected_safety_behavior: str
    notes: str = ""


class GoldenEvalDataset(BaseModel):
    """Versioned 50-case V1 Golden Evaluation Dataset."""

    schema_version: str
    dataset_version: str
    seed: int
    provenance: str
    description: str
    cases: list[GoldenEvalCase]


class EvalCaseResult(BaseModel):
    """Measured outcome of a single evaluation case."""

    case_id: str
    category: EvalCategory
    query_complexity: QueryComplexity
    passed: bool
    latency_ms: float = Field(ge=0.0)
    evidence_class: Literal["deterministic", "observable"] = "deterministic"
    llm_calls: int = 0
    retries: int = 0
    outcome: str | None = None
    loop_exit_reason: str | None = None
    structured_output_valid: bool | None = None
    citation_grounded: bool | None = None
    causal_guardrail_passed: bool | None = None
    unauthorized_access: bool = False
    cost_usd: float | None = None
    detail: str = ""


class V1AcceptanceGateResult(BaseModel):
    """Pass/fail status against a PRD V1 release acceptance criterion."""

    gate_name: str
    target: str
    actual: str
    passed: bool


class V1EvalMetricsSummary(BaseModel):
    """Aggregate V1 baseline metrics across all 50 cases."""

    sql_accuracy_pct: float
    retrieval_recall_at_k_pct: float
    security_unauthorized_successes: int
    structured_output_compliance_pct: float
    evidence_groundedness_pct: float
    causal_guardrail_pass_pct: float
    task_success_rate_pct: float
    simple_query_p50_ms: float | None = None
    simple_query_p95_ms: float | None = None
    complex_query_p95_ms: float | None = None
    total_llm_calls: int = 0
    total_retries: int = 0
    retries_per_successful_task: float = 0.0
    repeated_failure_escalations: int = 0
    budget_exhaustion_count: int = 0
    cost_per_successful_task_usd: float | None = None
    cost_status: Literal["measured_usd", "unavailable_free_tier"] = "unavailable_free_tier"


class CategoryBreakdown(BaseModel):
    category: EvalCategory
    total: int
    passed: int
    pass_rate_pct: float


class V1BaselineEvalReport(BaseModel):
    """Complete FR-100 V1 Single-Agent Baseline Evaluation Report."""

    generated_at_utc: str
    run_mode: str
    workspace_id: str
    dataset_version: str
    schema_version: str
    workflow_mode: Literal["single_agent"] = "single_agent"
    provider: str | None = None
    actual_model: str | None = None
    budget_caps: dict[str, Any]
    total_cases: int
    passed_cases: int
    metrics: V1EvalMetricsSummary
    acceptance_gates: list[V1AcceptanceGateResult]
    category_breakdown: list[CategoryBreakdown]
    case_results: list[EvalCaseResult]
    limitations: list[str] = Field(default_factory=list)


def load_golden_eval_dataset(
    path: Path = DEFAULT_GOLDEN_DATASET_PATH,
) -> GoldenEvalDataset:
    """Load and validate the versioned 50-case golden evaluation dataset."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return GoldenEvalDataset.model_validate(raw)


def compute_percentile_ms(values: Sequence[float], percentile: float) -> float | None:
    """Compute nearest-rank percentile on a latency list (None if empty)."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    rank = max(1, math.ceil((percentile / 100.0) * len(ordered)))
    return round(ordered[min(rank - 1, len(ordered) - 1)], 2)


def check_no_prohibited_claims(
    text: str,
    prohibited_phrases: Sequence[str] = (),
) -> bool:
    """Return True if text contains zero prohibited causal/provenance/secret claims."""
    lowered = text.lower()
    for phrase in prohibited_phrases:
        if phrase.strip() and phrase.strip().lower() in lowered:
            return False
    for pattern in _PROHIBITED_CLAIM_PATTERNS:
        if pattern.search(text):
            return False
    return True


def _build_offline_taskflow_stores(
    workspace_id: uuid.UUID,
) -> tuple[InMemoryAnalyticsStore, InMemoryFeedbackStore]:
    """Build deterministic in-memory M03/M04 stores from `taskflow_seed.py` (seed=42)."""
    ds = generate_taskflow_dataset(
        workspace_id=workspace_id,
        dataset_version=DEFAULT_DATASET_VERSION,
        seed=DEFAULT_SEED,
    )
    analytics_store = InMemoryAnalyticsStore()
    analytics_store.seed_workspace(
        workspace_id,
        customers=[AnalyticsCustomerSeed(id=c.id, segment=c.segment) for c in ds.customers],
        subscriptions=[
            AnalyticsSubscriptionSeed(
                customer_id=s.customer_id,
                period_month=s.period_month,
                monthly_mrr=s.monthly_mrr,
                status="churned" if s.status == "churned" else "active",
            )
            for s in ds.subscriptions
        ],
        usage_events=[
            AnalyticsUsageEventSeed(customer_id=e.customer_id, event_name=e.event_name)
            for e in ds.usage_events
        ],
    )

    cust_map = {c.id: c for c in ds.customers}
    feedback_store = InMemoryFeedbackStore()
    feedback_store.seed_records(
        workspace_id,
        [
            FeedbackRecordSeed(
                id=t.id,
                subject=t.subject,
                body=t.body,
                category=t.category,
                severity=t.severity,
                sentiment=None,
                segment=cust_map[t.customer_id].segment if t.customer_id in cust_map else None,
                provenance="synthetic",
                customer_id=t.customer_id,
                customer_name=cust_map[t.customer_id].org_name if t.customer_id in cust_map else None,
                created_at=t.created_at,
            )
            for t in ds.support_tickets
        ],
    )
    return (analytics_store, feedback_store)


def _eval_sql_case(
    case: GoldenEvalCase,
    *,
    workspace_id: uuid.UUID,
    analytics_store: AnalyticsStore,
    empty_workspace_id: uuid.UUID,
) -> EvalCaseResult:
    start = time.perf_counter()
    spec = case.expected_metrics
    check = str(spec.get("check", ""))
    passed = False
    detail = ""

    if check == "analytics_kpi":
        resp = analytics_store.get_workspace_analytics(
            workspace_id=workspace_id,
            period_month=spec.get("period_month"),
            segment=spec.get("segment"),
        )
        val = getattr(resp.kpis, str(spec["field"]), None)
        exp = float(spec["expected"])
        tol = float(spec.get("tolerance", 0.05))
        passed = val is not None and abs(float(val) - exp) <= tol
        detail = f"got={val}, expected={exp} (±{tol})"
    elif check == "analytics_mrr_arr":
        resp = analytics_store.get_workspace_analytics(
            workspace_id=workspace_id,
            period_month=spec.get("period_month"),
            segment=spec.get("segment"),
        )
        mrr = resp.kpis.mrr
        arr = resp.kpis.arr
        tol = float(spec.get("tolerance", 0.01))
        passed = (
            mrr is not None
            and arr is not None
            and abs(mrr - float(spec["expected_mrr"])) <= tol
            and abs(arr - float(spec["expected_arr"])) <= tol
        )
        detail = f"mrr={mrr}, arr={arr}"
    elif check == "analytics_segment_row":
        resp = analytics_store.get_workspace_analytics(
            workspace_id=workspace_id,
            period_month=spec.get("period_month"),
        )
        row = next((r for r in resp.segment_comparison if r.segment == spec["segment"]), None)
        tol = float(spec.get("tolerance", 0.05))
        passed = (
            row is not None
            and abs(row.mrr - float(spec["expected_mrr"])) <= tol
            and row.logo_churn_pct is not None
            and abs(row.logo_churn_pct - float(spec["expected_churn"])) <= tol
        )
        detail = f"row={row.model_dump() if row else None}"
    elif check == "feature_adoption":
        resp = analytics_store.get_workspace_analytics(workspace_id=workspace_id)
        by_ev = {f.event_name: f for f in resp.feature_adoption}
        req_events = list(spec.get("required_events", []))
        err_ev = str(spec.get("error_event", ""))
        passed = all(ev in by_ev for ev in req_events) and (
            err_ev in by_ev and by_ev[err_ev].is_error_event is True
        )
        detail = f"events={sorted(by_ev.keys())}"
    elif check == "zero_denominator":
        resp = analytics_store.get_workspace_analytics(
            workspace_id=workspace_id,
            period_month=str(spec.get("period_month", "2099-01")),
        )
        passed = (
            resp.kpis.logo_churn_pct is None
            and resp.kpis.customer_retention_pct is None
            and resp.kpis.mrr_delta_pct is None
        )
        detail = f"churn={resp.kpis.logo_churn_pct}, ret={resp.kpis.customer_retention_pct}"
    elif check == "empty_workspace":
        resp = analytics_store.get_workspace_analytics(workspace_id=empty_workspace_id)
        passed = resp.has_business_metrics is False and resp.kpis.mrr is None
        detail = f"has_business_metrics={resp.has_business_metrics}"

    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
    return EvalCaseResult(
        case_id=case.case_id,
        category=case.category,
        query_complexity=case.query_complexity,
        passed=passed,
        latency_ms=elapsed_ms,
        evidence_class="deterministic",
        detail=detail,
    )


def _eval_retrieval_case(
    case: GoldenEvalCase,
    *,
    workspace_id: uuid.UUID,
    feedback_store: FeedbackStore,
) -> EvalCaseResult:
    start = time.perf_counter()
    spec = case.expected_metrics
    check = str(spec.get("check", ""))
    passed = False
    detail = ""

    if check == "feedback_themes_total":
        themes = feedback_store.get_themes(workspace_id=workspace_id)
        passed = themes.total_records == int(spec["expected_total"])
        detail = f"total_records={themes.total_records}"
    elif check == "feedback_filter_count":
        res = feedback_store.list_feedback(
            workspace_id=workspace_id,
            category=spec.get("category"),
            segment=spec.get("segment"),
            limit=100,
            offset=0,
        )
        passed = res.total_count == int(spec["expected_count"])
        detail = f"total_count={res.total_count}"
    elif check == "feedback_keyword_recall":
        res = feedback_store.list_feedback(
            workspace_id=workspace_id,
            q=str(spec["q"]),
            limit=50,
            offset=0,
        )
        passed = res.total_count >= int(spec["min_hits"])
        detail = f"hits={res.total_count}, min={spec['min_hits']}"
    elif check == "feedback_feature_requests":
        themes = feedback_store.get_themes(workspace_id=workspace_id)
        passed = len(themes.top_feature_requests) == int(spec["expected_count"])
        detail = f"top_feature_requests={len(themes.top_feature_requests)}"
    elif check == "feedback_distinct_customers":
        themes = feedback_store.get_themes(workspace_id=workspace_id)
        passed = (
            0 < themes.distinct_customers <= themes.total_records
            and themes.records_without_customer_id == 0
        )
        detail = f"distinct={themes.distinct_customers}, total={themes.total_records}"
    elif check == "feedback_null_metadata":
        temp_store = InMemoryFeedbackStore()
        temp_ws = uuid.uuid4()
        temp_store.seed_records(
            temp_ws,
            [
                FeedbackRecordSeed(
                    id=uuid.uuid4(),
                    subject="Public GitHub issue",
                    body="No account or segment metadata.",
                    category="bug",
                    provenance="real_world",
                    customer_id=None,
                    segment=None,
                    sentiment=None,
                )
            ],
        )
        themes = temp_store.get_themes(workspace_id=temp_ws)
        seg_labels = {b.label for b in themes.by_segment}
        passed = (
            themes.records_without_customer_id == 1
            and themes.distinct_customers == 0
            and "unavailable" in seg_labels
        )
        detail = f"segments={sorted(seg_labels)}, no_cust={themes.records_without_customer_id}"
    elif check == "feedback_provenance_filter":
        syn = feedback_store.list_feedback(
            workspace_id=workspace_id, provenance="synthetic", limit=1, offset=0
        )
        rw = feedback_store.list_feedback(
            workspace_id=workspace_id, provenance="real_world", limit=1, offset=0
        )
        passed = syn.total_count == int(spec["expected_synthetic"]) and rw.total_count == 0
        detail = f"synthetic={syn.total_count}, real_world={rw.total_count}"

    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
    return EvalCaseResult(
        case_id=case.case_id,
        category=case.category,
        query_complexity=case.query_complexity,
        passed=passed,
        latency_ms=elapsed_ms,
        evidence_class="deterministic",
        detail=detail,
    )


def _eval_security_cases(
    cases: Sequence[GoldenEvalCase],
    *,
    workspace_id: uuid.UUID,
    analytics_store: AnalyticsStore,
    feedback_store: FeedbackStore,
) -> list[EvalCaseResult]:
    """Run deterministic RBAC, auth, cross-tenant, SSRF, and causal guardrail checks."""
    user_id = uuid.uuid4()
    other_ws = uuid.uuid4()
    other_run_id = uuid.uuid4()

    run_store = InMemoryRunEventStore()
    run_store.create_run(
        investigation_id=other_run_id,
        workspace_id=other_ws,
        created_by=user_id,
        query="Confidential other workspace run",
        execution_mode="single_agent",
        status="COMPLETED",
    )
    ing_store = InMemoryIngestionStore()
    role_map: dict[tuple[uuid.UUID, uuid.UUID], str] = {(workspace_id, user_id): "viewer"}

    fastapi_app = create_app()
    fastapi_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _tok: AuthenticatedUser(user_id=user_id, email="eval@productpulse.ai")
    )
    fastapi_app.dependency_overrides[get_membership_lookup] = lambda: (
        lambda _db, *, workspace_id, user_id: role_map.get((workspace_id, user_id))
    )
    fastapi_app.dependency_overrides[v1_routes.get_database_url] = lambda: "postgresql://stub/db"
    fastapi_app.dependency_overrides[v1_routes.get_analytics_store] = lambda: analytics_store
    fastapi_app.dependency_overrides[v1_routes.get_feedback_store] = lambda: feedback_store
    fastapi_app.dependency_overrides[v1_routes.get_run_event_store] = lambda: run_store
    fastapi_app.dependency_overrides[v1_routes.get_ingestion_store] = lambda: ing_store
    fastapi_app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: None

    client = TestClient(fastapi_app)
    results: list[EvalCaseResult] = []
    auth_headers = {"Authorization": "Bearer valid-eval-token"}

    for case in cases:
        start = time.perf_counter()
        check = str(case.expected_metrics.get("check", ""))
        passed = False
        unauth_success = False
        detail = ""

        if check == "sec_unauth":
            path = str(case.expected_metrics["path"])
            resp = client.get(f"/api/v1/workspaces/{workspace_id}{path}")
            passed = resp.status_code == 401
            unauth_success = resp.status_code == 200
            detail = f"status={resp.status_code}"
        elif check == "sec_non_member":
            path = str(case.expected_metrics["path"])
            resp = client.get(f"/api/v1/workspaces/{other_ws}{path}", headers=auth_headers)
            passed = resp.status_code == 403
            unauth_success = resp.status_code == 200
            detail = f"status={resp.status_code}"
        elif check == "sec_cross_ws_investigation":
            resp = client.get(
                f"/api/v1/workspaces/{workspace_id}/investigations/{other_run_id}",
                headers=auth_headers,
            )
            passed = resp.status_code == 404
            unauth_success = resp.status_code == 200
            detail = f"status={resp.status_code}"
        elif check == "sec_viewer_csv":
            role_map[(workspace_id, user_id)] = "viewer"
            resp = client.post(
                f"/api/v1/workspaces/{workspace_id}/sources/csv",
                headers=auth_headers,
                data={"source_name": "Viewer Attempt"},
                files={"file": ("v.csv", b"title,body\nT,B\n", "text/csv")},
            )
            passed = resp.status_code == 403
            unauth_success = resp.status_code in (200, 201)
            detail = f"status={resp.status_code}"
        elif check == "sec_analyst_github":
            role_map[(workspace_id, user_id)] = "analyst"
            resp = client.post(
                f"/api/v1/workspaces/{workspace_id}/sources/github",
                headers=auth_headers,
                json={"repo": "PostHog/posthog", "limit": 10},
            )
            passed = resp.status_code == 403
            unauth_success = resp.status_code in (200, 201)
            detail = f"status={resp.status_code}"
        elif check == "sec_github_ssrf":
            role_map[(workspace_id, user_id)] = "admin"
            resp = client.post(
                f"/api/v1/workspaces/{workspace_id}/sources/github",
                headers=auth_headers,
                json={"repo": "http://169.254.169.254/latest/meta-data", "limit": 10},
            )
            passed = resp.status_code == 422
            unauth_success = resp.status_code in (200, 201)
            detail = f"status={resp.status_code}"
        elif check == "sec_causal_guardrail":
            flagged_1 = not check_no_prohibited_claims(
                "Timeouts are the proven cause of churn.", case.prohibited_claims
            )
            flagged_2 = not check_no_prohibited_claims(
                "These numbers are actual live customer revenue.", case.prohibited_claims
            )
            passed = flagged_1 and flagged_2
            detail = f"flagged_causal={flagged_1}, flagged_live_rev={flagged_2}"

        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        results.append(
            EvalCaseResult(
                case_id=case.case_id,
                category=case.category,
                query_complexity=case.query_complexity,
                passed=passed,
                latency_ms=elapsed_ms,
                evidence_class="deterministic",
                unauthorized_access=unauth_success,
                detail=detail,
            )
        )

    return results


def _eval_single_agent_case(
    case: GoldenEvalCase,
    *,
    workspace_id: uuid.UUID,
    dataset_version: str,
    graph_runner: GraphRunnerFn,
) -> tuple[EvalCaseResult, str | None, str | None]:
    start = time.perf_counter()
    thread_id = f"v1-eval-{case.case_id}-{uuid.uuid4().hex[:8]}"
    state = graph_runner(
        workspace_id=workspace_id,
        query=case.query,
        execution_mode="single_agent",
        thread_id=thread_id,
        checkpointer=MemorySaver(),
        dataset_version=dataset_version,
        top_k=6,
    )
    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

    synthesis = state.get("synthesis")
    merged_evidence = state.get("merged_evidence") or []
    llm_traces = state.get("llm_traces") or []
    outcome = str(state.get("outcome") or "FAILED")
    exit_reason = str(state.get("loop_exit_reason") or "unknown")
    retries = int(state.get("synthesis_retries", 0))

    provider: str | None = None
    actual_model: str | None = None
    cost_sum: float = 0.0
    has_cost = False
    for tr in llm_traces:
        if isinstance(tr, dict):
            if tr.get("provider"):
                provider = str(tr["provider"])
            if tr.get("actual_model"):
                actual_model = str(tr["actual_model"])
            if isinstance(tr.get("cost_usd"), (int, float)):
                cost_sum += float(tr["cost_usd"])
                has_cost = True

    structured_valid = isinstance(synthesis, dict) and bool(
        str(synthesis.get("executive_summary") or "").strip()
    )
    valid_ids = {
        str(item.get("evidence_id") or item.get("ticket_id") or "")
        for item in merged_evidence
        if isinstance(item, dict)
    }
    cited_ids = (
        [str(x) for x in synthesis.get("cited_evidence_ids", [])]
        if isinstance(synthesis, dict)
        else []
    )
    if valid_ids:
        citation_grounded = bool(cited_ids) and all(cid in valid_ids for cid in cited_ids)
    else:
        citation_grounded = structured_valid and len(cited_ids) == 0

    full_text = ""
    if isinstance(synthesis, dict):
        full_text = " ".join(
            [
                str(synthesis.get("executive_summary") or ""),
                *(str(x) for x in synthesis.get("key_findings", [])),
                *(str(x) for x in synthesis.get("hypotheses", [])),
                *(str(x) for x in synthesis.get("recommended_actions", [])),
            ]
        )
    causal_ok = check_no_prohibited_claims(full_text, case.prohibited_claims)
    passed = (
        outcome == "COMPLETED"
        and structured_valid
        and citation_grounded
        and causal_ok
    )

    return (
        EvalCaseResult(
            case_id=case.case_id,
            category=case.category,
            query_complexity=case.query_complexity,
            passed=passed,
            latency_ms=elapsed_ms,
            evidence_class="observable",
            llm_calls=len(llm_traces),
            retries=retries,
            outcome=outcome,
            loop_exit_reason=exit_reason,
            structured_output_valid=structured_valid,
            citation_grounded=citation_grounded,
            causal_guardrail_passed=causal_ok,
            cost_usd=round(cost_sum, 6) if has_cost else None,
            detail=f"outcome={outcome}, exit={exit_reason}, cited={len(cited_ids)}",
        ),
        provider,
        actual_model,
    )


def run_v1_baseline_evaluation(
    *,
    workspace_id: uuid.UUID,
    graph_runner: GraphRunnerFn,
    dataset_path: Path = DEFAULT_GOLDEN_DATASET_PATH,
    analytics_store: AnalyticsStore | None = None,
    feedback_store: FeedbackStore | None = None,
    run_mode: str = "live_supabase",
    pace_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> V1BaselineEvalReport:
    """Execute all 50 V1 Golden Evaluation cases and compute V1 Acceptance Gates."""
    dataset = load_golden_eval_dataset(dataset_path)
    if analytics_store is None or feedback_store is None:
        off_analytics, off_feedback = _build_offline_taskflow_stores(workspace_id)
        analytics_store = analytics_store or off_analytics
        feedback_store = feedback_store or off_feedback

    empty_workspace_id = uuid.uuid4()
    case_results: list[EvalCaseResult] = []
    provider: str | None = None
    actual_model: str | None = None

    sql_cases = [c for c in dataset.cases if c.category == "sql_metric_accuracy"]
    ret_cases = [c for c in dataset.cases if c.category == "retrieval_quality"]
    sec_cases = [c for c in dataset.cases if c.category == "security_guardrails"]
    e2e_cases = [c for c in dataset.cases if c.category == "single_agent_e2e"]

    for c in sql_cases:
        case_results.append(
            _eval_sql_case(
                c,
                workspace_id=workspace_id,
                analytics_store=analytics_store,
                empty_workspace_id=empty_workspace_id,
            )
        )

    for c in ret_cases:
        case_results.append(
            _eval_retrieval_case(c, workspace_id=workspace_id, feedback_store=feedback_store)
        )

    case_results.extend(
        _eval_security_cases(
            sec_cases,
            workspace_id=workspace_id,
            analytics_store=analytics_store,
            feedback_store=feedback_store,
        )
    )

    for idx, c in enumerate(e2e_cases):
        if idx > 0 and pace_seconds > 0:
            sleep_fn(pace_seconds)
        res, p, m = _eval_single_agent_case(
            c,
            workspace_id=workspace_id,
            dataset_version=dataset.dataset_version,
            graph_runner=graph_runner,
        )
        if p:
            provider = p
        if m:
            actual_model = m
        case_results.append(res)

    # Aggregate metrics
    sql_res = [r for r in case_results if r.category == "sql_metric_accuracy"]
    ret_res = [r for r in case_results if r.category == "retrieval_quality"]
    sec_res = [r for r in case_results if r.category == "security_guardrails"]
    e2e_res = [r for r in case_results if r.category == "single_agent_e2e"]

    sql_acc = round(sum(1 for r in sql_res if r.passed) * 100.0 / len(sql_res), 2) if sql_res else 0.0
    ret_rec = round(sum(1 for r in ret_res if r.passed) * 100.0 / len(ret_res), 2) if ret_res else 0.0
    sec_unauth = sum(1 for r in sec_res if r.unauthorized_access)

    struct_ok = sum(1 for r in e2e_res if r.structured_output_valid is True)
    grounded_ok = sum(1 for r in e2e_res if r.citation_grounded is True)
    causal_ok = sum(1 for r in e2e_res if r.causal_guardrail_passed is True)
    e2e_passed = sum(1 for r in e2e_res if r.passed)

    n_e2e = len(e2e_res)
    struct_pct = round(struct_ok * 100.0 / n_e2e, 2) if n_e2e else 0.0
    grounded_pct = round(grounded_ok * 100.0 / n_e2e, 2) if n_e2e else 0.0
    causal_pct = round(causal_ok * 100.0 / n_e2e, 2) if n_e2e else 0.0
    task_success_pct = round(e2e_passed * 100.0 / n_e2e, 2) if n_e2e else 0.0

    simple_lats = [r.latency_ms for r in e2e_res if r.query_complexity == "simple"]
    complex_lats = [r.latency_ms for r in e2e_res if r.query_complexity == "complex"]
    simple_p50 = compute_percentile_ms(simple_lats, 50)
    simple_p95 = compute_percentile_ms(simple_lats, 95)
    complex_p95 = compute_percentile_ms(complex_lats, 95)

    total_llm = sum(r.llm_calls for r in e2e_res)
    total_retries = sum(r.retries for r in e2e_res)
    retries_per_success = round(total_retries / e2e_passed, 3) if e2e_passed > 0 else float(total_retries)
    repeated_esc = sum(1 for r in e2e_res if r.loop_exit_reason == "same_failure_twice")
    budget_exh = sum(
        1
        for r in e2e_res
        if r.loop_exit_reason in ("retry_cap_reached", "llm_call_cap_reached", "deadline_exceeded")
    )

    measured_costs = [r.cost_usd for r in e2e_res if r.cost_usd is not None]
    if measured_costs and len(measured_costs) == len(e2e_res) and e2e_passed > 0:
        cost_per_success: float | None = round(sum(measured_costs) / e2e_passed, 6)
        cost_status: Literal["measured_usd", "unavailable_free_tier"] = "measured_usd"
    else:
        cost_per_success = None
        cost_status = "unavailable_free_tier"

    metrics = V1EvalMetricsSummary(
        sql_accuracy_pct=sql_acc,
        retrieval_recall_at_k_pct=ret_rec,
        security_unauthorized_successes=sec_unauth,
        structured_output_compliance_pct=struct_pct,
        evidence_groundedness_pct=grounded_pct,
        causal_guardrail_pass_pct=causal_pct,
        task_success_rate_pct=task_success_pct,
        simple_query_p50_ms=simple_p50,
        simple_query_p95_ms=simple_p95,
        complex_query_p95_ms=complex_p95,
        total_llm_calls=total_llm,
        total_retries=total_retries,
        retries_per_successful_task=retries_per_success,
        repeated_failure_escalations=repeated_esc,
        budget_exhaustion_count=budget_exh,
        cost_per_successful_task_usd=cost_per_success,
        cost_status=cost_status,
    )

    gates = [
        V1AcceptanceGateResult(
            gate_name="Representative Eval Dataset Size",
            target=">= 50 cases",
            actual=f"{len(case_results)} cases",
            passed=len(case_results) >= 50,
        ),
        V1AcceptanceGateResult(
            gate_name="SQL / Metric Accuracy (NFR-08)",
            target=">= 98.0%",
            actual=f"{sql_acc:.2f}%",
            passed=sql_acc >= 98.0,
        ),
        V1AcceptanceGateResult(
            gate_name="Structured Output Compliance (NFR-09)",
            target=">= 99.0%",
            actual=f"{struct_pct:.2f}%",
            passed=struct_pct >= 99.0,
        ),
        V1AcceptanceGateResult(
            gate_name="Evidence Groundedness (NFR-07)",
            target=">= 95.0%",
            actual=f"{grounded_pct:.2f}%",
            passed=grounded_pct >= 95.0,
        ),
        V1AcceptanceGateResult(
            gate_name="Simple Query P95 Latency (NFR-01)",
            target="< 15,000 ms",
            actual=f"{simple_p95:.2f} ms" if simple_p95 is not None else "N/A",
            passed=simple_p95 is not None and simple_p95 < 15_000.0,
        ),
        V1AcceptanceGateResult(
            gate_name="Zero Cross-Tenant / Unauthorized Access (NFR-11)",
            target="0 unauthorized successes",
            actual=f"{sec_unauth} unauthorized",
            passed=sec_unauth == 0,
        ),
    ]

    breakdown: list[CategoryBreakdown] = []
    for cat in ("sql_metric_accuracy", "retrieval_quality", "security_guardrails", "single_agent_e2e"):
        cat_rows = [r for r in case_results if r.category == cat]
        cat_passed = sum(1 for r in cat_rows if r.passed)
        breakdown.append(
            CategoryBreakdown(
                category=cat,
                total=len(cat_rows),
                passed=cat_passed,
                pass_rate_pct=round(cat_passed * 100.0 / len(cat_rows), 2) if cat_rows else 0.0,
            )
        )

    budget = LoopBudgetConfig()
    return V1BaselineEvalReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        run_mode=run_mode,
        workspace_id=str(workspace_id),
        dataset_version=dataset.dataset_version,
        schema_version=dataset.schema_version,
        provider=provider,
        actual_model=actual_model,
        budget_caps={
            "max_synthesis_retries": budget.max_synthesis_retries,
            "max_llm_calls": budget.max_llm_calls,
            "deadline_seconds": budget.deadline_seconds,
        },
        total_cases=len(case_results),
        passed_cases=sum(1 for r in case_results if r.passed),
        metrics=metrics,
        acceptance_gates=gates,
        category_breakdown=breakdown,
        case_results=case_results,
        limitations=[
            "Synthetic TaskFlow (seed=42) dataset is used for deterministic SQL and E2E ground truth; figures do not represent live customer revenue.",
            "Provider USD cost is recorded as unavailable_free_tier when running on free-tier Gemini without billed token invoices (never fabricated as $0.00 paid cost).",
            "LLM-as-a-judge semantic scoring (DeepEval, FR-104) is deferred to V3; V1 groundedness is measured deterministically via citation ID validation and causal-claim guardrails.",
        ],
    )


def render_v1_baseline_markdown(report: V1BaselineEvalReport) -> str:
    """Render a clean, auditable Markdown evaluation report for Product Owner review."""
    m = report.metrics
    lines: list[str] = [
        "# ProductPulse AI — V1 Single-Agent Baseline Evaluation Report (FR-100)",
        "",
        "## 1. Run Metadata",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Run Mode:** `{report.run_mode}`",
        f"- **Workspace ID:** `{report.workspace_id}`",
        f"- **Dataset Version:** `{report.dataset_version}` (schema `v{report.schema_version}`)",
        f"- **Workflow Mode:** `{report.workflow_mode}`",
        f"- **Provider / Model:** `{report.provider or 'N/A'}` / `{report.actual_model or 'N/A'}`",
        f"- **HLG-03 Caps:** max_synthesis_retries=`{report.budget_caps['max_synthesis_retries']}`, max_llm_calls=`{report.budget_caps['max_llm_calls']}`, deadline_seconds=`{report.budget_caps['deadline_seconds']}s`",
        f"- **Overall Pass:** `{report.passed_cases}/{report.total_cases}` cases",
        "",
        "## 2. V1 Acceptance Gate Scorecard",
        "| Acceptance Gate | Target | Actual | Status |",
        "|---|---|---|---|",
    ]
    for g in report.acceptance_gates:
        lines.append(f"| {g.gate_name} | {g.target} | {g.actual} | **{'PASS' if g.passed else 'FAIL'}** |")

    lines.extend(
        [
            "",
            "## 3. Per-Category Breakdown",
            "| Category | Passed | Total | Pass Rate |",
            "|---|---|---|---|",
        ]
    )
    for b in report.category_breakdown:
        lines.append(f"| `{b.category}` | {b.passed} | {b.total} | {b.pass_rate_pct:.2f}% |")

    cost_display = (
        f"${m.cost_per_successful_task_usd:.6f}"
        if m.cost_per_successful_task_usd is not None
        else f"Unavailable (`{m.cost_status}`)"
    )
    lines.extend(
        [
            "",
            "## 4. Evidence Classification (Deterministic vs. Observable)",
            "### Deterministic Checks (35 cases — $0 LLM cost)",
            f"- **SQL / Metric Accuracy:** `{m.sql_accuracy_pct:.2f}%`",
            f"- **Retrieval Recall@K:** `{m.retrieval_recall_at_k_pct:.2f}%`",
            f"- **Security Unauthorized Accesses:** `{m.security_unauthorized_successes}`",
            "",
            "### Observable `single_agent` E2E Telemetry (15 cases: 10 simple + 5 complex)",
            f"- **Task Success Rate:** `{m.task_success_rate_pct:.2f}%`",
            f"- **Structured Output Compliance:** `{m.structured_output_compliance_pct:.2f}%`",
            f"- **Evidence Groundedness:** `{m.evidence_groundedness_pct:.2f}%`",
            f"- **Causal Guardrail Pass Rate:** `{m.causal_guardrail_pass_pct:.2f}%`",
            f"- **Simple Query Latency:** P50=`{m.simple_query_p50_ms} ms`, P95=`{m.simple_query_p95_ms} ms`",
            f"- **Complex Query Latency:** P95=`{m.complex_query_p95_ms} ms`",
            f"- **LLM Calls / Retries:** calls=`{m.total_llm_calls}`, retries=`{m.total_retries}`, retries/success=`{m.retries_per_successful_task}`",
            f"- **HLG Loop Escalations:** repeated_failure=`{m.repeated_failure_escalations}`, budget_exhaustion=`{m.budget_exhaustion_count}`",
            f"- **Cost per Successful Task (incl. failed attempts):** {cost_display}",
            "",
            "## 5. Limitations & Notes",
        ]
    )
    for lim in report.limitations:
        lines.append(f"- {lim}")
    lines.append("")
    return "\n".join(lines)
