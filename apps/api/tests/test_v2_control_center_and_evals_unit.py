"""Red-first unit tests for V2-S3 (M11 Agent Control Center, AI Evaluations API, FR-101 Evaluator)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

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
from app.evals.v2_architecture_evaluator import (
    DEFAULT_V2_FR101_JSON_PATH,
    DEFAULT_V2_FR101_MD_PATH,
    render_v2_fr101_markdown,
    run_v2_fr101_architecture_comparison,
)
from app.main import create_app
from app.orchestration.investigation_state import ExecutionMode, InvestigationState

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
WS_B = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")


def _seed_store_with_runs() -> tuple[InMemoryRunEventStore, uuid.UUID, uuid.UUID, uuid.UUID]:
    store = InMemoryRunEventStore()
    run1_id = uuid.uuid4()
    run2_id = uuid.uuid4()
    run_b_id = uuid.uuid4()

    # Run 1 in WS_A: multi_agent, COMPLETED, 1200ms, 450 tokens, 0 retries, 1 frozen node reused
    store.create_run(
        investigation_id=run1_id,
        workspace_id=WS_A,
        created_by=USER_ADMIN,
        query="Why did enterprise churn spike in November 2026?",
        execution_mode="multi_agent",
        status="RUNNING",
    )
    store.append_event(
        investigation_id=run1_id,
        workspace_id=WS_A,
        sequence=1,
        event_type="agent_completed",
        event_payload={
            "agent": "supervisor",
            "route": "both",
            "step_events": ["supervisor:route=both"],
            "system_prompt": "SECRET_SYSTEM_PROMPT_SHOULD_NOT_LEAK",
            "api_key": "sk-secret-should-not-leak",
        },
    )
    store.append_event(
        investigation_id=run1_id,
        workspace_id=WS_A,
        sequence=2,
        event_type="validation_completed",
        event_payload={
            "passed": True,
            "outcome": "COMPLETED",
            "loop_exit_reason": "passed",
            "synthesis_retries": 0,
        },
    )
    store.complete_run(
        investigation_id=run1_id,
        workspace_id=WS_A,
        status="COMPLETED",
        result_payload={
            "outcome": "COMPLETED",
            "validation_passed": True,
            "validation_warnings": [],
            "metrics_evidence": [{"evidence_id": "ev_churn"}],
            "feedback_evidence": [{"ticket_id": "t1"}],
            "synthesis": {
                "executive_summary": "Enterprise churn rose alongside export timeouts.",
                "cited_evidence_ids": ["ev_churn"],
            },
            "execution_trace": {
                "total_latency_ms": 1200.0,
                "outcome": "COMPLETED",
                "loop_exit_reason": "passed",
                "synthesis_retries": 0,
                "execution_mode": "multi_agent",
                "frozen_nodes_reused": ["analytics_agent"],
                "llm_calls": {
                    "count": 2,
                    "provider": "gemini",
                    "actual_model": "gemini-3.5-flash-lite",
                    "retries": 0,
                    "input_tokens": 300,
                    "output_tokens": 150,
                    "total_tokens": 450,
                },
                "tools_called": [
                    {"tool_name": "monthly_churn", "status": "ok", "latency_ms": 42.0}
                ],
            },
        },
    )

    # Run 2 in WS_A: single_agent, PARTIAL, 4800ms, 900 tokens, 2 retries, same_failure_twice
    store.create_run(
        investigation_id=run2_id,
        workspace_id=WS_A,
        created_by=USER_ADMIN,
        query="What caused enterprise churn?",
        execution_mode="single_agent",
        status="RUNNING",
    )
    store.complete_run(
        investigation_id=run2_id,
        workspace_id=WS_A,
        status="PARTIAL",
        result_payload={
            "outcome": "PARTIAL",
            "validation_passed": False,
            "validation_warnings": ["Prohibited causal claim detected."],
            "metrics_evidence": [{"evidence_id": "ev_churn"}],
            "feedback_evidence": [],
            "synthesis": {"executive_summary": "Partial summary.", "cited_evidence_ids": ["ev_churn"]},
            "execution_trace": {
                "total_latency_ms": 4800.0,
                "outcome": "PARTIAL",
                "loop_exit_reason": "same_failure_twice",
                "synthesis_retries": 2,
                "execution_mode": "single_agent",
                "frozen_nodes_reused": [],
                "llm_calls": {
                    "count": 3,
                    "provider": "gemini",
                    "actual_model": "gemini-3.5-flash-lite",
                    "retries": 2,
                    "input_tokens": 600,
                    "output_tokens": 300,
                    "total_tokens": 900,
                },
                "tools_called": [],
            },
        },
    )

    # Run B in WS_B: must NEVER appear in WS_A overview or detail
    store.create_run(
        investigation_id=run_b_id,
        workspace_id=WS_B,
        created_by=USER_ADMIN,
        query="Other tenant secret query",
        execution_mode="multi_agent",
        status="COMPLETED",
    )
    return store, run1_id, run2_id, run_b_id


def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    store: InMemoryRunEventStore,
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
    app.dependency_overrides[get_run_event_store] = lambda: store
    if eval_dir is not None:
        app.dependency_overrides[get_eval_artifacts_dir] = lambda: eval_dir
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Agent Control Center Overview & Run Trace Detail (RBAC + Sanitization)
# ---------------------------------------------------------------------------
def test_control_center_overview_and_run_detail_rbac_and_isolation() -> None:
    store, run1_id, _run2_id, run_b_id = _seed_store_with_runs()

    # Unauthenticated -> 401
    unauth_client = TestClient(create_app())
    assert unauth_client.get(f"/api/v1/workspaces/{WS_A}/agents/overview").status_code == 401
    assert unauth_client.get(f"/api/v1/workspaces/{WS_A}/evaluations").status_code == 401

    # Non-member -> 403
    non_member_app = create_app()
    non_member_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _tok: AuthenticatedUser(user_id=USER_ADMIN, email="outsider@productpulse.local")
    )
    non_member_app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    non_member_app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: None)
    non_member_client = TestClient(non_member_app, headers={"Authorization": "Bearer valid"})
    assert non_member_client.get(f"/api/v1/workspaces/{WS_A}/agents/overview").status_code == 403

    # All active workspace roles (admin, pm, analyst, viewer) get read-only 200
    for role in ("admin", "pm", "analyst", "viewer"):
        client = _build_client(role=role, workspace_id=WS_A, store=store)  # type: ignore[arg-type]
        resp = client.get(f"/api/v1/workspaces/{WS_A}/agents/overview")
        assert resp.status_code == 200

    admin_client = _build_client(role="admin", workspace_id=WS_A, store=store)
    overview = admin_client.get(f"/api/v1/workspaces/{WS_A}/agents/overview").json()
    assert overview["total_runs"] == 2
    assert overview["completed_runs"] == 1
    assert overview["partial_runs"] == 1
    assert overview["failed_runs"] == 0
    assert overview["mode_breakdown"]["multi_agent"] == 1
    assert overview["mode_breakdown"]["single_agent"] == 1
    assert overview["total_tokens"] == 1350
    assert overview["total_llm_calls"] == 5
    assert overview["total_retries"] == 2
    assert overview["repeated_failure_escalations"] == 1
    assert overview["p50_latency_ms"] == 1200.0
    assert overview["p95_latency_ms"] == 4800.0
    assert overview["cost_status"] == "unavailable_free_tier"
    assert len(overview["recent_runs"]) == 2

    # Filtering by execution_mode & status
    filtered = admin_client.get(
        f"/api/v1/workspaces/{WS_A}/agents/overview",
        params={"execution_mode": "multi_agent", "status": "COMPLETED"},
    ).json()
    assert len(filtered["recent_runs"]) == 1
    assert filtered["recent_runs"][0]["id"] == str(run1_id)

    # Run detail trace: sanitized timeline + governance checklist
    detail_resp = admin_client.get(f"/api/v1/workspaces/{WS_A}/agents/runs/{run1_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["loop_exit_reason"] == "passed"
    assert detail["frozen_nodes_reused"] == ["analytics_agent"]
    assert detail["governance"]["workspace_access_verified"] is True
    assert detail["governance"]["citations_validated"] is True
    assert detail["governance"]["guardrails_passed"] is True
    assert len(detail["timeline"]) == 2
    # Must never leak raw system_prompt or api_key in serialized JSON
    raw_text = detail_resp.text
    assert "SECRET_SYSTEM_PROMPT_SHOULD_NOT_LEAK" not in raw_text
    assert "sk-secret-should-not-leak" not in raw_text

    # Cross-workspace investigation_id returns 404
    cross_resp = admin_client.get(f"/api/v1/workspaces/{WS_A}/agents/runs/{run_b_id}")
    assert cross_resp.status_code == 404


# ---------------------------------------------------------------------------
# 2. V2 FR-101 Architecture Evaluator (Offline Injectable Runner)
# ---------------------------------------------------------------------------
def test_v2_fr101_architecture_evaluator_offline_and_markdown() -> None:
    def _fake_runner(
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
        is_multi = execution_mode == "multi_agent"
        return {
            "outcome": "COMPLETED",
            "status": "COMPLETED",
            "loop_exit_reason": "passed",
            "validation_passed": True,
            "synthesis_retries": 0 if is_multi else 1,
            "llm_call_count": 2 if is_multi else 1,
            "frozen_nodes_reused": ["analytics_agent"] if is_multi else [],
            "merged_evidence": [
                {
                    "evidence_id": "ev_churn_2026_11",
                    "source_type": "governed_sql",
                    "provenance": "synthetic",
                }
            ],
            "synthesis": {
                "executive_summary": (
                    "Synthetic TaskFlow enterprise churn rose to 6.17% alongside export timeouts."
                ),
                "key_findings": ["Observed 6.17% churn in November 2026."],
                "hypotheses": ["Export timeouts coincided with churn."],
                "recommended_actions": ["Audit export pipeline."],
                "cited_evidence_ids": ["ev_churn_2026_11"],
                "limitations": ["Observational data only; correlation does not imply causation."],
            },
            "llm_traces": [
                {
                    "provider": "gemini",
                    "actual_model": "gemini-3.5-flash-lite",
                    "retries": 0 if is_multi else 1,
                    "total_tokens": 500 if is_multi else 350,
                }
            ],
        }

    report = run_v2_fr101_architecture_comparison(
        workspace_id=WS_A,
        graph_runner=_fake_runner,
        run_mode="offline_unit_test",
        pace_seconds=0.0,
    )
    assert report.total_cases == 15
    assert report.simple_cases == 10
    assert report.complex_cases == 5
    assert report.single_agent.task_success_rate_pct == 100.0
    assert report.multi_agent.task_success_rate_pct == 100.0
    assert report.single_agent.total_llm_calls == 15
    assert report.multi_agent.total_llm_calls == 30
    assert report.multi_agent.frozen_nodes_reused_total == 15
    assert report.single_agent.total_retries == 15
    assert report.multi_agent.total_retries == 0
    assert report.single_agent.cost_status == "unavailable_free_tier"
    assert report.delta.llm_call_ratio == 2.0
    assert report.delta.retries_delta == -15

    md = render_v2_fr101_markdown(report)
    assert "V2 FR-101 Architecture Comparison" in md
    assert "single_agent" in md
    assert "multi_agent" in md
    assert "unavailable_free_tier" in md


# ---------------------------------------------------------------------------
# 3. AI Evaluations API (Loads Real V1 Baseline + Honest V2 Pending/Available)
# ---------------------------------------------------------------------------
def test_evaluations_api_loads_real_v1_and_handles_v2_pending_and_available(
    tmp_path: Path,
) -> None:
    store = InMemoryRunEventStore()

    # A. Real docs/evals directory: V1 baseline loads cleanly; any V2 artifact on disk must be real live data
    real_client = _build_client(role="viewer", workspace_id=WS_A, store=store)
    real_resp = real_client.get(f"/api/v1/workspaces/{WS_A}/evaluations")
    assert real_resp.status_code == 200
    real_body = real_resp.json()
    assert real_body["v1_baseline"] is not None
    assert real_body["v1_baseline"]["total_cases"] == 50
    assert real_body["v1_baseline"]["passed_cases"] == 50
    if DEFAULT_V2_FR101_JSON_PATH.exists():
        assert real_body["v2_comparison_status"] == "available"
        assert real_body["v2_fr101_comparison"]["run_mode"] == "live_supabase"
        assert real_body["v2_fr101_comparison"]["total_cases"] == 15
    else:
        assert not DEFAULT_V2_FR101_MD_PATH.exists()
        assert real_body["v2_comparison_status"] == "pending_live_run"
        assert real_body["v2_fr101_comparison"] is None

    # B. When v2-fr101-comparison.json is absent in an isolated dir, API returns pending_live_run
    empty_client = _build_client(
        role="analyst",
        workspace_id=WS_A,
        store=store,
        eval_dir=tmp_path,
    )
    pending_resp = empty_client.get(f"/api/v1/workspaces/{WS_A}/evaluations")
    assert pending_resp.status_code == 200
    assert pending_resp.json()["v2_comparison_status"] == "pending_live_run"
    assert pending_resp.json()["v2_fr101_comparison"] is None

    # C. When v2-fr101-comparison.json IS present in tmp_path, API parses it cleanly
    def _quick_runner(**_kwargs: Any) -> InvestigationState:
        return {
            "outcome": "COMPLETED",
            "status": "COMPLETED",
            "loop_exit_reason": "passed",
            "validation_passed": True,
            "synthesis_retries": 0,
            "llm_call_count": 1,
            "frozen_nodes_reused": [],
            "merged_evidence": [{"evidence_id": "ev_1", "provenance": "synthetic"}],
            "synthesis": {
                "executive_summary": "Synthetic TaskFlow summary.",
                "cited_evidence_ids": ["ev_1"],
            },
            "llm_traces": [{"provider": "gemini", "actual_model": "gemini-3.5-flash-lite"}],
        }

    v2_report = run_v2_fr101_architecture_comparison(
        workspace_id=WS_A,
        graph_runner=_quick_runner,
        run_mode="offline_fixture",
        pace_seconds=0.0,
    )
    (tmp_path / "v2-fr101-comparison.json").write_text(
        v2_report.model_dump_json(indent=2),
        encoding="utf-8",
    )

    tmp_client = _build_client(
        role="analyst",
        workspace_id=WS_A,
        store=store,
        eval_dir=tmp_path,
    )
    tmp_resp = tmp_client.get(f"/api/v1/workspaces/{WS_A}/evaluations")
    assert tmp_resp.status_code == 200
    tmp_body = tmp_resp.json()
    assert tmp_body["v2_comparison_status"] == "available"
    assert tmp_body["v2_fr101_comparison"]["total_cases"] == 15
