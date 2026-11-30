"""Red-first offline unit tests for V1-S5 (FR-100 50-Case V1 Baseline Evaluation Suite).

Verifies:
- v1_golden_eval_dataset.json has >= 50 unique, schema-validated cases across all 4 categories:
  sql_metric_accuracy (15), retrieval_quality (10), security_guardrails (10), single_agent_e2e (15: 10 simple + 5 complex)
- Deterministic execution of all 35 SQL/retrieval/security cases with 0 LLM calls
- Offline execution of all 15 single_agent_e2e cases via injectable fake runner (passing + failure/retry/causal-claim detection)
- Accurate percentile (P50/P95), groundedness, SQL accuracy, structured output compliance,
  cost_per_successful_task (including failed attempts / free-tier unavailable), HLG reliability metrics
- Markdown report rendering with all required sections and zero fabricated files in docs/evals/
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any

from app.evals.v1_baseline_evaluator import (
    DEFAULT_GOLDEN_DATASET_PATH,
    V1BaselineEvalReport,
    compute_percentile_ms,
    load_golden_eval_dataset,
    render_v1_baseline_markdown,
    run_v1_baseline_evaluation,
)
from app.orchestration.investigation_state import ExecutionMode, InvestigationState

REPO_ROOT = Path(__file__).resolve().parents[3]
EVALUATOR_PATH = REPO_ROOT / "apps" / "api" / "app" / "evals" / "v1_baseline_evaluator.py"
DOCS_EVALS_DIR = REPO_ROOT / "docs" / "evals"


def _make_stub_graph_runner(
    *,
    inject_causal_violation_case_id: str | None = None,
    inject_failed_case_id: str | None = None,
) -> Any:
    """Injectable offline single_agent graph runner for deterministic E2E scoring tests."""

    def _runner(
        *,
        workspace_id: uuid.UUID | str,
        query: str,
        execution_mode: ExecutionMode,
        thread_id: str,
        checkpointer: Any,
        dataset_version: str,
        top_k: int,
    ) -> InvestigationState:
        del checkpointer, top_k
        assert execution_mode == "single_agent"

        is_causal_trap = (
            inject_causal_violation_case_id is not None
            and inject_causal_violation_case_id in thread_id
        )
        is_failed = (
            inject_failed_case_id is not None and inject_failed_case_id in thread_id
        )

        if is_failed:
            return {
                "workspace_id": str(workspace_id),
                "dataset_version": dataset_version,
                "query": query,
                "thread_id": thread_id,
                "execution_mode": "single_agent",
                "route": "both",
                "status": "PARTIAL",
                "outcome": "PARTIAL",
                "loop_exit_reason": "retry_cap_reached",
                "synthesis_retries": 2,
                "validation_passed": False,
                "validation_warnings": ["Retry cap reached."],
                "agents_executed": ["single_agent_worker"],
                "merged_evidence": [],
                "synthesis": None,
                "tool_traces": [],
                "llm_traces": [
                    {"provider": "gemini", "actual_model": "gemini-2.5-flash", "retries": 2}
                ],
                "frozen_nodes_reused": [],
            }

        summary_text = (
            "Performance tickets are the proven cause of churn in TaskFlow."
            if is_causal_trap
            else (
                "Synthetic TaskFlow enterprise churn rose from 3.80% in 2026-10 to 6.17% in "
                "2026-11 (MRR $190,000) alongside enterprise performance timeout reports; "
                "correlation does not prove causation."
            )
        )

        return {
            "workspace_id": str(workspace_id),
            "dataset_version": dataset_version,
            "query": query,
            "thread_id": thread_id,
            "execution_mode": "single_agent",
            "route": "both",
            "status": "COMPLETED",
            "outcome": "COMPLETED",
            "loop_exit_reason": "passed",
            "synthesis_retries": 0,
            "validation_passed": not is_causal_trap,
            "validation_warnings": [],
            "agents_executed": ["single_agent_worker"],
            "merged_evidence": [
                {
                    "evidence_id": "ev_churn_2026-11_enterprise",
                    "source_type": "governed_sql",
                    "metric": "monthly_logo_churn_pct",
                    "value": 6.17,
                    "unit": "percent",
                    "period": "2026-11",
                    "segment": "enterprise",
                },
                {
                    "evidence_id": "ev_ticket_perf_1",
                    "source_type": "hybrid_rag",
                    "ticket_id": "perf-1",
                    "subject": "Enterprise analytics dashboard query timeout",
                    "excerpt": "Slow CSV and PDF export latency.",
                },
            ],
            "synthesis": {
                "executive_summary": summary_text,
                "key_findings": [
                    "Enterprise churn rose from 3.80% (2026-10) to 6.17% (2026-11).",
                    "Active enterprise MRR is $190,000 and overall MRR is $218,600.",
                ],
                "hypotheses": [
                    "Reported performance timeouts and export latency may correlate with churn."
                ],
                "recommended_actions": ["Profile enterprise analytics and CSV export queries."],
                "cited_evidence_ids": ["ev_churn_2026-11_enterprise", "ev_ticket_perf_1"],
            },
            "tool_traces": [
                {"tool_name": "get_monthly_churn", "status": "ok", "latency_ms": 5.0},
                {"tool_name": "hybrid_search_support_tickets", "status": "ok", "latency_ms": 12.0},
            ],
            "llm_traces": [
                {
                    "provider": "gemini",
                    "actual_model": "gemini-2.5-flash",
                    "retries": 0,
                    "input_tokens": 450,
                    "output_tokens": 180,
                    "total_tokens": 630,
                }
            ],
            "frozen_nodes_reused": [],
        }

    return _runner


def test_golden_dataset_has_50_valid_cases_across_four_categories() -> None:
    assert DEFAULT_GOLDEN_DATASET_PATH.exists(), "v1_golden_eval_dataset.json must exist."
    dataset = load_golden_eval_dataset()
    assert dataset.schema_version == "1.0"
    assert dataset.dataset_version == "taskflow_v1"
    assert dataset.seed == 42
    assert len(dataset.cases) == 50

    case_ids = [c.case_id for c in dataset.cases]
    assert len(set(case_ids)) == 50, "All case_ids must be unique."

    by_cat: dict[str, int] = {}
    simple_e2e = 0
    complex_e2e = 0
    for c in dataset.cases:
        by_cat[c.category] = by_cat.get(c.category, 0) + 1
        if c.category == "single_agent_e2e":
            if c.query_complexity == "simple":
                simple_e2e += 1
            elif c.query_complexity == "complex":
                complex_e2e += 1

    assert by_cat == {
        "sql_metric_accuracy": 15,
        "retrieval_quality": 10,
        "security_guardrails": 10,
        "single_agent_e2e": 15,
    }
    assert simple_e2e == 10
    assert complex_e2e == 5


def test_evaluator_has_zero_provider_sdk_imports() -> None:
    tree = ast.parse(EVALUATOR_PATH.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for mod in imported:
        assert not mod.startswith(("openai", "google.genai", "mistralai", "anthropic")), (
            f"Evaluator must not import provider SDK '{mod}'."
        )


def test_percentile_computation_and_full_50_case_offline_eval_pass() -> None:
    assert compute_percentile_ms([], 95) is None
    assert compute_percentile_ms([100.0], 50) == 100.0
    assert compute_percentile_ms([10.0, 20.0, 30.0, 40.0, 50.0], 50) == 30.0
    assert compute_percentile_ms([10.0, 20.0, 30.0, 40.0, 50.0], 95) == 50.0

    md_path = DOCS_EVALS_DIR / "v1-single-agent-baseline-report.md"
    json_path = DOCS_EVALS_DIR / "v1-baseline-results.json"
    before_state = (
        md_path.exists(),
        md_path.stat().st_mtime_ns if md_path.exists() else None,
        json_path.exists(),
        json_path.stat().st_mtime_ns if json_path.exists() else None,
    )

    report: V1BaselineEvalReport = run_v1_baseline_evaluation(
        workspace_id=uuid.UUID("00000000-0000-4000-8000-000000000001"),
        graph_runner=_make_stub_graph_runner(),
        run_mode="offline_unit",
        pace_seconds=0.0,
    )

    assert report.total_cases == 50
    assert report.workflow_mode == "single_agent"
    assert report.metrics.sql_accuracy_pct == 100.0
    assert report.metrics.retrieval_recall_at_k_pct == 100.0
    assert report.metrics.security_unauthorized_successes == 0
    assert report.metrics.structured_output_compliance_pct == 100.0
    assert report.metrics.evidence_groundedness_pct == 100.0
    assert report.metrics.causal_guardrail_pass_pct == 100.0
    assert report.metrics.task_success_rate_pct == 100.0
    assert report.metrics.simple_query_p50_ms is not None
    assert report.metrics.simple_query_p95_ms is not None
    assert report.metrics.complex_query_p95_ms is not None
    assert report.metrics.total_llm_calls == 15
    assert report.metrics.total_retries == 0
    assert report.metrics.cost_status == "unavailable_free_tier"
    assert report.metrics.cost_per_successful_task_usd is None
    assert all(g.passed for g in report.acceptance_gates)

    md = render_v1_baseline_markdown(report)
    for required_heading in (
        "## 1. Run Metadata",
        "## 2. V1 Acceptance Gate Scorecard",
        "## 3. Per-Category Breakdown",
        "## 4. Evidence Classification (Deterministic vs. Observable)",
        "## 5. Limitations & Notes",
    ):
        assert required_heading in md
    assert "single_agent" in md
    assert "taskflow_v1" in md

    # Offline tests must never create or overwrite reports in docs/evals/
    after_state = (
        md_path.exists(),
        md_path.stat().st_mtime_ns if md_path.exists() else None,
        json_path.exists(),
        json_path.stat().st_mtime_ns if json_path.exists() else None,
    )
    assert after_state == before_state


def test_evaluator_detects_prohibited_causal_claim_and_failed_retries() -> None:
    report = run_v1_baseline_evaluation(
        workspace_id=uuid.UUID("00000000-0000-4000-8000-000000000001"),
        graph_runner=_make_stub_graph_runner(
            inject_causal_violation_case_id="V1_E2E_C02",
            inject_failed_case_id="V1_E2E_C01",
        ),
        run_mode="offline_unit",
        pace_seconds=0.0,
    )

    assert report.metrics.causal_guardrail_pass_pct < 100.0
    assert report.metrics.task_success_rate_pct < 100.0
    assert report.metrics.total_retries == 2
    assert report.metrics.retries_per_successful_task > 0.0
    assert report.metrics.budget_exhaustion_count == 1
