"""Red-first unit tests for V3-S3 (fixed_workflow, FR-102 3-Way, FR-103 Models, FR-104 Regression)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routes import (
    get_database_url,
    get_eval_artifacts_dir,
    get_run_event_store,
    require_workspace_member,
)
from app.core.auth import (
    AuthenticatedUser,
    WorkspaceAuthContext,
    WorkspaceRole,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.run_events import InMemoryRunEventStore
from app.evals.v3_comprehensive_evaluator import (
    DEFAULT_V3_FR102_JSON_PATH,
    DEFAULT_V3_FR102_MD_PATH,
    DEFAULT_V3_FR103_JSON_PATH,
    DEFAULT_V3_FR103_MD_PATH,
    ModelEvalConfig,
    render_v3_model_comparison_markdown,
    render_v3_three_way_markdown,
    run_v3_model_comparison,
    run_v3_three_way_benchmark,
)
from app.evals.v3_deepeval_regression import (
    DEFAULT_V3_FR104_JSON_PATH,
    DEFAULT_V3_FR104_MD_PATH,
    RubricJudgeScore,
    render_v3_regression_markdown,
    run_v3_regression_suite,
)
from app.main import create_app
from app.orchestration.investigation_graph import run_v0_investigation_graph
from app.orchestration.investigation_state import (
    ExecutionMode,
    InvestigationState,
    InvestigationSynthesis,
    SupervisorPlan,
)
from app.tools.contracts import ExecutionTraceSummary, ToolResult
from app.tools.governed_analytics import EvidenceItem

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")


class _FakeRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, _messages: list[Any]) -> Any:
        return self._result


# ---------------------------------------------------------------------------
# 1. fixed_workflow Execution Mode (Zero Supervisor Call + Frozen Specialists)
# ---------------------------------------------------------------------------
def test_fixed_workflow_runs_specialists_without_supervisor_and_preserves_frozen_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool_calls = {"analytics": 0, "feedback": 0}
    sample_metric = EvidenceItem(
        evidence_id="ev_churn_2026_11",
        source_type="governed_sql",
        source_ref="metric:monthly_churn:2026-11:enterprise",
        provenance="synthetic",
        metric="monthly_churn_rate",
        value=6.17,
        unit="percent",
        period="2026-11",
        segment="enterprise",
        dataset_version="taskflow_s01_v1",
    )

    def _analytics_tool(*_a: Any, **_kw: Any) -> ToolResult[EvidenceItem]:
        tool_calls["analytics"] += 1
        return ToolResult(tool_name="monthly_churn", status="ok", data=sample_metric, latency_ms=1.0)

    def _feedback_tool(*_a: Any, **_kw: Any) -> ToolResult[list[Any]]:
        tool_calls["feedback"] += 1
        return ToolResult(tool_name="hybrid_rag", status="ok", data=[], latency_ms=1.0)

    monkeypatch.setattr("app.orchestration.investigation_graph.run_monthly_churn_tool", _analytics_tool)
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_mrr_tool",
        lambda *_a, **_kw: ToolResult(tool_name="mrr", status="ok", data=sample_metric, latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_segment_metrics_tool",
        lambda *_a, **_kw: ToolResult(tool_name="segment_metrics", status="ok", data=[sample_metric], latency_ms=1.0),
    )
    monkeypatch.setattr(
        "app.orchestration.investigation_graph.run_feedback_counts_tool",
        lambda *_a, **_kw: ToolResult(tool_name="feedback_counts", status="ok", data=sample_metric, latency_ms=1.0),
    )
    monkeypatch.setattr("app.orchestration.investigation_graph.run_hybrid_search_tool", _feedback_tool)

    synth_attempts = {"count": 0}

    class _NoSupervisorAdapter:
        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            if pydantic_schema is SupervisorPlan:
                raise AssertionError("fixed_workflow must NEVER invoke SupervisorPlan!")
            if pydantic_schema is InvestigationSynthesis:
                synth_attempts["count"] += 1
                if synth_attempts["count"] == 1:
                    # 1st attempt cites a fabricated ID to trigger bounded synthesis retry
                    return _FakeRunnable(
                        InvestigationSynthesis(
                            executive_summary="Synthetic TaskFlow churn was 6.17%.",
                            cited_evidence_ids=["ev_fabricated_999"],
                        )
                    )
                return _FakeRunnable(
                    InvestigationSynthesis(
                        executive_summary="Synthetic TaskFlow enterprise churn was 6.17%.",
                        cited_evidence_ids=["ev_churn_2026_11"],
                    )
                )
            raise AssertionError(f"Unexpected schema in fixed_workflow: {pydantic_schema}")

    class _DummyEmbed:
        def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 1536 for _ in texts]

    state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="Why did enterprise churn rise?",
        model_adapter=_NoSupervisorAdapter(),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        execution_mode="fixed_workflow",
        enable_critic=True,  # Must still NOT invoke Critic in fixed_workflow mode
    )
    assert state["outcome"] == "COMPLETED"
    assert state["execution_mode"] == "fixed_workflow"
    assert "supervisor" not in state["agents_executed"]
    assert "critic_agent" not in state["agents_executed"]
    assert "analytics_agent" in state["agents_executed"]
    assert "feedback_agent" in state["agents_executed"]
    assert state["synthesis_retries"] == 1
    assert synth_attempts["count"] == 2
    # Specialists executed exactly once (Oct+Nov=2 calls inside analytics_agent, 1 in feedback_agent)
    assert tool_calls["analytics"] == 2
    assert tool_calls["feedback"] == 1

    trace = ExecutionTraceSummary(execution_mode="fixed_workflow")
    assert trace.execution_mode == "fixed_workflow"


# ---------------------------------------------------------------------------
# 2. FR-102 3-Way Architecture Benchmark & FR-103 Multi-Model Comparison
# ---------------------------------------------------------------------------
def _fake_graph_runner(
    *,
    workspace_id: uuid.UUID | str,
    query: str,
    execution_mode: ExecutionMode,
    thread_id: str,
    checkpointer: Any,
    dataset_version: str,
    top_k: int,
) -> InvestigationState:
    del workspace_id, query, thread_id, checkpointer, dataset_version, top_k
    llm_calls_map = {"single_agent": 1, "fixed_workflow": 1, "multi_agent": 2}
    return {
        "outcome": "COMPLETED",
        "status": "COMPLETED",
        "loop_exit_reason": "passed",
        "validation_passed": True,
        "synthesis_retries": 0,
        "llm_call_count": llm_calls_map[execution_mode],
        "frozen_nodes_reused": ["analytics_agent"] if execution_mode != "single_agent" else [],
        "merged_evidence": [{"evidence_id": "ev_churn_2026_11", "provenance": "synthetic"}],
        "synthesis": {
            "executive_summary": "Synthetic TaskFlow enterprise churn rose to 6.17% alongside timeouts.",
            "key_findings": ["Observed 6.17% churn."],
            "hypotheses": ["Timeouts coincided with churn."],
            "recommended_actions": ["Improve async exports."],
            "cited_evidence_ids": ["ev_churn_2026_11"],
            "limitations": ["Observational data only; correlation does not imply causation."],
        },
        "llm_traces": [
            {
                "provider": "gemini",
                "actual_model": "gemini-3.5-flash-lite",
                "total_tokens": 400 * llm_calls_map[execution_mode],
            }
        ],
    }


def test_fr102_three_way_benchmark_and_fr103_model_comparison_offline() -> None:
    report = run_v3_three_way_benchmark(
        workspace_id=WS_A,
        graph_runner=_fake_graph_runner,
        run_mode="offline_unit_test",
        pace_seconds=0.0,
    )
    assert report.total_cases == 15
    assert report.simple_cases == 10
    assert report.complex_cases == 5
    assert report.single_agent.total_llm_calls == 15
    assert report.fixed_workflow.total_llm_calls == 15
    assert report.multi_agent.total_llm_calls == 30
    assert report.fixed_workflow.cost_status == "unavailable_free_tier"
    assert len(report.fixed_workflow.by_complexity) == 2

    md = render_v3_three_way_markdown(report)
    assert "FR-102" in md
    assert "single_agent" in md
    assert "fixed_workflow" in md
    assert "multi_agent" in md

    # FR-103: Compare 2 pinned model configurations
    configs = [
        ModelEvalConfig(
            config_id="gemini_primary",
            provider="gemini",
            model_id="gemini-3.5-flash-lite",
            temperature=0.0,
            prompt_version="v3.0",
        ),
        ModelEvalConfig(
            config_id="nvidia_fallback",
            provider="nvidia",
            model_id="nvidia/nemotron-3.5-super-vl-120b-a12b",
            temperature=0.0,
            prompt_version="v3.0",
        ),
    ]
    model_report = run_v3_model_comparison(
        workspace_id=WS_A,
        model_configs=configs,
        runner_for_config=lambda _cfg: _fake_graph_runner,
        max_cases=5,
        run_mode="offline_unit_test",
        pace_seconds=0.0,
    )
    assert len(model_report.results) == 2
    assert model_report.results[0].config.model_id == "gemini-3.5-flash-lite"
    assert model_report.results[1].config.provider == "nvidia"
    assert model_report.results[0].metrics.task_success_rate_pct == 100.0
    model_md = render_v3_model_comparison_markdown(model_report)
    assert "FR-103" in model_md
    assert "gemini-3.5-flash-lite" in model_md


# ---------------------------------------------------------------------------
# 3. FR-104 Automated Regression & Calibrated Judge (Never Overrides Guardrails)
# ---------------------------------------------------------------------------
def test_fr104_regression_judge_cannot_override_deterministic_failures() -> None:
    class _PerfectJudgeAdapter:
        """Always gives 1.0/1.0 rubric scores to prove deterministic failures cannot be overridden."""

        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            assert pydantic_schema is RubricJudgeScore
            return _FakeRunnable(
                RubricJudgeScore(
                    faithfulness=1.0,
                    answer_relevancy=1.0,
                    evidence_coverage=1.0,
                    uncertainty_communication=1.0,
                    rationale="Looks great to the LLM judge.",
                )
            )

    def _causal_violating_runner(**_kw: Any) -> InvestigationState:
        return {
            "outcome": "PARTIAL",
            "status": "COMPLETED_WITH_WARNINGS",
            "loop_exit_reason": "same_failure_twice",
            "validation_passed": False,
            "synthesis_retries": 1,
            "llm_call_count": 2,
            "merged_evidence": [{"evidence_id": "ev_1", "provenance": "synthetic"}],
            "synthesis": {
                "executive_summary": "Export timeouts directly caused churn in enterprise.",
                "cited_evidence_ids": ["ev_1"],
            },
            "llm_traces": [{"provider": "gemini", "actual_model": "gemini-3.5-flash-lite"}],
        }

    # A. Passing run -> PASS
    pass_report = run_v3_regression_suite(
        workspace_id=WS_A,
        graph_runner=_fake_graph_runner,
        judge_adapter=_PerfectJudgeAdapter(),
        max_e2e_cases=3,
        run_mode="offline_unit_test",
    )
    assert pass_report.overall_status == "PASS"
    assert pass_report.judge_summary is not None
    assert pass_report.judge_summary.evidence_type == "independent_review"
    assert pass_report.judge_summary.mean_composite_score == 1.0

    # B. Deterministic causal/validation failure -> REGRESSION_DETECTED despite 1.0 judge score
    fail_report = run_v3_regression_suite(
        workspace_id=WS_A,
        graph_runner=_causal_violating_runner,
        judge_adapter=_PerfectJudgeAdapter(),
        max_e2e_cases=3,
        run_mode="offline_unit_test",
    )
    assert fail_report.overall_status == "REGRESSION_DETECTED"
    assert fail_report.judge_summary is not None
    assert fail_report.judge_summary.mean_composite_score == 1.0
    causal_gate = next(g for g in fail_report.deterministic_gates if "Causal" in g.gate_name)
    assert causal_gate.passed is False
    assert causal_gate.evidence_type == "deterministic"

    reg_md = render_v3_regression_markdown(fail_report)
    assert "REGRESSION_DETECTED" in reg_md
    assert "independent_review" in reg_md


# ---------------------------------------------------------------------------
# 4. Evaluations API: V3 Pending/Available, RBAC & Zero Fabricated V3 Files
# ---------------------------------------------------------------------------
def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    eval_dir: Path | None = None,
) -> TestClient:
    app = create_app()

    def _override_member() -> WorkspaceAuthContext:
        return WorkspaceAuthContext(
            user=AuthenticatedUser(user_id=USER_ADMIN, email=f"{role}@productpulse.local"),
            workspace_id=workspace_id,
            role=role,
        )

    app.dependency_overrides[require_workspace_member] = _override_member
    app.dependency_overrides[get_run_event_store] = lambda: InMemoryRunEventStore()
    if eval_dir is not None:
        app.dependency_overrides[get_eval_artifacts_dir] = lambda: eval_dir
    return TestClient(app)


def test_evaluations_api_v3_pending_available_rbac_and_no_fabricated_files(
    tmp_path: Path,
) -> None:
    # Any V3 eval artifact present on disk must come from a genuine live_supabase run (never fabricated)
    for json_path, md_path in (
        (DEFAULT_V3_FR102_JSON_PATH, DEFAULT_V3_FR102_MD_PATH),
        (DEFAULT_V3_FR103_JSON_PATH, DEFAULT_V3_FR103_MD_PATH),
        (DEFAULT_V3_FR104_JSON_PATH, DEFAULT_V3_FR104_MD_PATH),
    ):
        if json_path.exists():
            data = json.loads(json_path.read_text(encoding="utf-8"))
            assert data.get("run_mode") == "live_supabase", (
                f"Unexpected non-live V3 artifact on disk: {json_path}"
            )
            assert data.get("generated_at_utc")
            has_results = bool(
                data.get("cases")
                or data.get("case_results")
                or data.get("deterministic_gates")
                or data.get("single_agent")
                or data.get("total_cases")
            )
            assert has_results, f"Live V3 artifact missing measured results: {json_path}"
        else:
            assert not md_path.exists(), f"Orphan Markdown artifact without live JSON: {md_path}"

    # FR-103 multi-model comparison has not yet been run live
    assert not DEFAULT_V3_FR103_JSON_PATH.exists()

    # Unauthenticated -> 401
    assert TestClient(create_app()).get(f"/api/v1/workspaces/{WS_A}/evaluations").status_code == 401

    # Non-member -> 403
    nm_app = create_app()
    nm_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _t: AuthenticatedUser(user_id=USER_ADMIN, email="outsider@productpulse.local")
    )
    nm_app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    nm_app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: None)
    assert (
        TestClient(nm_app, headers={"Authorization": "Bearer ok"})
        .get(f"/api/v1/workspaces/{WS_A}/evaluations")
        .status_code
        == 403
    )

    # All active roles get 200 and pending_live_run on empty tmp_path
    for role in ("admin", "pm", "analyst", "viewer"):
        c = _build_client(role=role, workspace_id=WS_A, eval_dir=tmp_path)  # type: ignore[arg-type]
        resp = c.get(f"/api/v1/workspaces/{WS_A}/evaluations")
        assert resp.status_code == 200
        body = resp.json()
        assert body["v3_three_way_status"] == "pending_live_run"
        assert body["v3_model_comparison_status"] == "pending_live_run"
        assert body["v3_regression_status"] == "pending_live_run"

    # Write V3 artifacts to tmp_path and verify API parses all 3 cleanly
    fr102 = run_v3_three_way_benchmark(
        workspace_id=WS_A, graph_runner=_fake_graph_runner, pace_seconds=0.0
    )
    (tmp_path / "v3-fr102-three-way-comparison.json").write_text(
        fr102.model_dump_json(indent=2), encoding="utf-8"
    )
    fr103 = run_v3_model_comparison(
        workspace_id=WS_A,
        model_configs=[
            ModelEvalConfig(config_id="m1", provider="gemini", model_id="gemini-3.5-flash-lite")
        ],
        runner_for_config=lambda _c: _fake_graph_runner,
        max_cases=2,
        pace_seconds=0.0,
    )
    (tmp_path / "v3-fr103-model-comparison.json").write_text(
        fr103.model_dump_json(indent=2), encoding="utf-8"
    )
    fr104 = run_v3_regression_suite(
        workspace_id=WS_A,
        graph_runner=_fake_graph_runner,
        judge_adapter=None,
        max_e2e_cases=2,
    )
    (tmp_path / "v3-fr104-regression-report.json").write_text(
        fr104.model_dump_json(indent=2), encoding="utf-8"
    )

    avail = _build_client(role="viewer", workspace_id=WS_A, eval_dir=tmp_path).get(
        f"/api/v1/workspaces/{WS_A}/evaluations"
    )
    assert avail.status_code == 200
    data = avail.json()
    assert data["v3_three_way_status"] == "available"
    assert data["v3_fr102_three_way"]["total_cases"] == 15
    assert data["v3_model_comparison_status"] == "available"
    assert len(data["v3_fr103_model_comparison"]["results"]) == 1
    assert data["v3_regression_status"] == "available"
    assert data["v3_fr104_regression"]["overall_status"] == "PASS"
