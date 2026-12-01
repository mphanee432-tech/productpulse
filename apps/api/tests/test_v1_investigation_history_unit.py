"""Red-first offline unit tests for V1-S4 (M06 — Investigation History & Evidence Inspector).

Covers:
- GET /api/v1/workspaces/{workspace_id}/investigations pagination, newest-first ordering,
  optional status filter, lightweight metadata extraction (evidence_count, total_latency_ms,
  loop_exit_reason, summary_preview), total_count, has_more
- GET /api/v1/workspaces/{workspace_id}/investigations/{investigation_id} full run detail
  with persisted result_payload and ordered run_events
- Missing or cross-workspace investigation_id returns 404 INVESTIGATION_NOT_FOUND
- RBAC (all active workspace roles read; 401 unauth; 403 non-member) & tenant isolation
- FAILED and PARTIAL runs retain their actual status and are never reported as COMPLETED
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.run_events import InMemoryRunEventStore
from app.main import app

USER_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WS_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_B = uuid.UUID("22222222-2222-4222-8222-222222222222")

RUN_COMPLETED = uuid.UUID("a0000001-0000-4000-8000-000000000001")
RUN_PARTIAL = uuid.UUID("a0000002-0000-4000-8000-000000000002")
RUN_FAILED = uuid.UUID("a0000003-0000-4000-8000-000000000003")
RUN_WS_B = uuid.UUID("b0000001-0000-4000-8000-000000000001")


def _sample_result_payload(
    *,
    outcome: str = "COMPLETED",
    loop_exit_reason: str = "passed",
    latency_ms: float = 4200.5,
) -> dict[str, Any]:
    return {
        "thread_id": f"v0-inv-{RUN_COMPLETED}",
        "status": outcome,
        "outcome": outcome,
        "route": "both",
        "agents_executed": ["analytics_agent", "feedback_agent"],
        "query": "Why has enterprise customer churn increased?",
        "workspace_id": str(WS_A),
        "dataset_version": "taskflow_v1",
        "provenance": "synthetic",
        "synthesis": {
            "executive_summary": "Enterprise churn rose from 3.80% to 6.17% in Nov 2026 alongside performance tickets.",
            "key_findings": ["Enterprise churn hit 6.17% in 2026-11."],
            "hypotheses": ["Export timeouts may contribute to enterprise friction."],
            "recommended_actions": ["Audit export query latency."],
            "cited_evidence_ids": ["ev_churn_nov", "ticket_1"],
        },
        "validation_passed": outcome == "COMPLETED",
        "validation_warnings": [] if outcome == "COMPLETED" else ["Retry cap reached."],
        "metrics_evidence": [
            {
                "evidence_id": "ev_churn_nov",
                "source_type": "governed_sql",
                "source_ref": "taskflow_subscriptions:period=2026-11:segment=enterprise",
                "dataset_version": "taskflow_v1",
                "provenance": "synthetic",
                "metric": "monthly_logo_churn_pct",
                "value": 6.17,
                "unit": "percent",
                "period": "2026-11",
                "segment": "enterprise",
                "sample_size": 81,
                "limitations": ["Synthetic dataset."],
            }
        ],
        "feedback_evidence": [
            {
                "ticket_id": "ticket_1",
                "subject": "Enterprise export timeout",
                "excerpt": "CSV export stalls after 30s.",
                "category": "performance",
                "severity": "critical",
                "segment": "enterprise",
                "rrf_score": 0.032,
                "vector_rank": 1,
                "fts_rank": 1,
                "source_ref": "taskflow_support_tickets:ticket_1",
                "dataset_version": "taskflow_v1",
                "provenance": "synthetic",
                "limitations": ["Illustrative sample."],
            }
        ],
        "limitations": ["Correlation does not prove causation."],
        "execution_trace": {
            "tools_called": [],
            "llm_calls": {"count": 2, "provider": "gemini", "actual_model": "gemini-2.5-flash", "retries": 0},
            "total_latency_ms": latency_ms,
            "outcome": outcome,
            "loop_exit_reason": loop_exit_reason,
            "synthesis_retries": 0 if outcome == "COMPLETED" else 2,
            "execution_mode": "multi_agent",
            "frozen_nodes_reused": [],
        },
    }


@pytest.fixture()
def client_with_history() -> Any:
    store = InMemoryRunEventStore()

    # Seed 3 runs in Workspace A in chronological order
    store.create_run(
        investigation_id=RUN_COMPLETED,
        workspace_id=WS_A,
        created_by=USER_ID,
        query="Why has enterprise customer churn increased?",
        execution_mode="multi_agent",
        status="RUNNING",
    )
    store.append_event(
        investigation_id=RUN_COMPLETED,
        workspace_id=WS_A,
        sequence=1,
        event_type="investigation_started",
        event_payload={"investigation_id": str(RUN_COMPLETED)},
    )
    store.append_event(
        investigation_id=RUN_COMPLETED,
        workspace_id=WS_A,
        sequence=2,
        event_type="agent_completed",
        event_payload={"agent": "analytics_agent"},
    )
    store.complete_run(
        investigation_id=RUN_COMPLETED,
        workspace_id=WS_A,
        status="COMPLETED",
        result_payload=_sample_result_payload(outcome="COMPLETED", loop_exit_reason="passed", latency_ms=3850.0),
    )

    store.create_run(
        investigation_id=RUN_PARTIAL,
        workspace_id=WS_A,
        created_by=USER_ID,
        query="What drives SMB onboarding dropoff?",
        execution_mode="single_agent",
        status="RUNNING",
    )
    store.complete_run(
        investigation_id=RUN_PARTIAL,
        workspace_id=WS_A,
        status="PARTIAL",
        result_payload=_sample_result_payload(outcome="PARTIAL", loop_exit_reason="retry_cap_reached", latency_ms=9100.0),
    )

    store.create_run(
        investigation_id=RUN_FAILED,
        workspace_id=WS_A,
        created_by=USER_ID,
        query="Summarize provider outage",
        execution_mode="multi_agent",
        status="RUNNING",
    )
    store.complete_run(
        investigation_id=RUN_FAILED,
        workspace_id=WS_A,
        status="FAILED",
        result_payload=None,
    )

    # Seed 1 isolated run in Workspace B
    store.create_run(
        investigation_id=RUN_WS_B,
        workspace_id=WS_B,
        created_by=USER_ID,
        query="Confidential Workspace B query",
        execution_mode="multi_agent",
        status="RUNNING",
    )
    store.complete_run(
        investigation_id=RUN_WS_B,
        workspace_id=WS_B,
        status="COMPLETED",
        result_payload=_sample_result_payload(outcome="COMPLETED"),
    )

    role_map: dict[tuple[uuid.UUID, uuid.UUID], str] = {
        (WS_A, USER_ID): "viewer",
    }

    def _verify_jwt(_token: str) -> AuthenticatedUser:
        return AuthenticatedUser(user_id=USER_ID, email="viewer@productpulse.ai")

    def _lookup_role(
        _db_url: str,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> str | None:
        return role_map.get((workspace_id, user_id))

    app.dependency_overrides[get_jwt_verifier] = lambda: _verify_jwt
    app.dependency_overrides[get_membership_lookup] = lambda: _lookup_role
    app.dependency_overrides[v1_routes.get_database_url] = lambda: "postgresql://stub/db"
    from app.db.governance import InMemoryGovernanceStore

    gov_store = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_run_event_store] = lambda: store
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov_store

    try:
        yield TestClient(app), store, role_map
    finally:
        app.dependency_overrides.clear()


def test_list_investigations_paginated_newest_first_and_status_filter(
    client_with_history: Any,
) -> None:
    client, _store, _roles = client_with_history

    resp = client.get(
        f"/api/v1/workspaces/{WS_A}/investigations?limit=2&offset=0",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["workspace_id"] == str(WS_A)
    assert data["total_count"] == 3
    assert data["limit"] == 2
    assert data["offset"] == 0
    assert data["has_more"] is True
    assert len(data["items"]) == 2

    # Newest first: RUN_FAILED (3rd), RUN_PARTIAL (2nd)
    assert data["items"][0]["id"] == str(RUN_FAILED)
    assert data["items"][0]["status"] == "FAILED"
    assert data["items"][0]["evidence_count"] == 0
    assert data["items"][1]["id"] == str(RUN_PARTIAL)
    assert data["items"][1]["status"] == "PARTIAL"
    assert data["items"][1]["loop_exit_reason"] == "retry_cap_reached"
    assert data["items"][1]["evidence_count"] == 2
    assert data["items"][1]["total_latency_ms"] == 9100.0

    # Status filter -> COMPLETED only
    resp_completed = client.get(
        f"/api/v1/workspaces/{WS_A}/investigations?status=COMPLETED",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_completed.status_code == 200
    comp = resp_completed.json()
    assert comp["total_count"] == 1
    assert comp["items"][0]["id"] == str(RUN_COMPLETED)
    assert comp["items"][0]["total_latency_ms"] == 3850.0


def test_get_investigation_detail_returns_payload_events_and_blocks_cross_workspace(
    client_with_history: Any,
) -> None:
    client, _store, _roles = client_with_history

    resp = client.get(
        f"/api/v1/workspaces/{WS_A}/investigations/{RUN_COMPLETED}",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    assert detail["id"] == str(RUN_COMPLETED)
    assert detail["status"] == "COMPLETED"
    assert detail["result_payload"]["synthesis"]["cited_evidence_ids"] == ["ev_churn_nov", "ticket_1"]
    assert [e["sequence"] for e in detail["events"]] == [1, 2]

    # Cross-workspace investigation_id must return 404 INVESTIGATION_NOT_FOUND
    resp_cross = client.get(
        f"/api/v1/workspaces/{WS_A}/investigations/{RUN_WS_B}",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_cross.status_code == 404
    assert resp_cross.json()["detail"]["code"] == "INVESTIGATION_NOT_FOUND"

    # Unknown investigation_id returns 404 INVESTIGATION_NOT_FOUND
    resp_missing = client.get(
        f"/api/v1/workspaces/{WS_A}/investigations/{uuid.uuid4()}",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_missing.status_code == 404
    assert resp_missing.json()["detail"]["code"] == "INVESTIGATION_NOT_FOUND"


def test_investigation_history_enforces_auth_and_rbac(
    client_with_history: Any,
) -> None:
    client, _store, _roles = client_with_history

    # Unauthenticated -> 401
    resp_unauth = client.get(f"/api/v1/workspaces/{WS_A}/investigations")
    assert resp_unauth.status_code == 401

    # Non-member of Workspace B -> 403 WORKSPACE_ACCESS_DENIED
    resp_forbidden = client.get(
        f"/api/v1/workspaces/{WS_B}/investigations",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_forbidden.status_code == 403
    assert resp_forbidden.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"
