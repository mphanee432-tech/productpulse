"""Red-first unit tests for V3-S2 (POC-12 HITL Interrupts, FR-058 Resumption, FR-007 Budgets)."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.v1.routes import (
    get_approval_checkpointer_factory,
    get_checkpoint_database_url,
    get_database_url,
    get_embedding_adapter,
    get_governance_store,
    get_model_adapter,
    get_run_event_store,
    require_investigation_role,
    require_workspace_member,
)
from app.core.auth import (
    AuthenticatedUser,
    WorkspaceAuthContext,
    WorkspaceRole,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.governance import InMemoryGovernanceStore
from app.db.run_events import InMemoryRunEventStore
from app.main import create_app
from app.orchestration.approval_graph import (
    build_approval_graph,
    resume_approval_graph,
    start_approval_graph,
)
from app.services.governance import compute_payload_hash

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
WS_B = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
USER_PM = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
USER_ANALYST = uuid.UUID("00000000-0000-4000-8000-0000000000cc")
USER_VIEWER = uuid.UUID("00000000-0000-4000-8000-0000000000dd")


def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    gov_store: InMemoryGovernanceStore,
    event_store: InMemoryRunEventStore,
    saver: MemorySaver,
    model_adapter: Any = None,
) -> TestClient:
    app = create_app()
    uid_map = {
        "admin": USER_ADMIN,
        "pm": USER_PM,
        "analyst": USER_ANALYST,
        "viewer": USER_VIEWER,
    }

    def _override_member() -> WorkspaceAuthContext:
        return WorkspaceAuthContext(
            user=AuthenticatedUser(user_id=uid_map[role], email=f"{role}@productpulse.local"),
            workspace_id=workspace_id,
            role=role,
        )

    @contextlib.contextmanager
    def _mem_checkpointer() -> Iterator[MemorySaver]:
        yield saver

    app.dependency_overrides[require_workspace_member] = _override_member
    app.dependency_overrides[require_investigation_role] = _override_member
    app.dependency_overrides[get_governance_store] = lambda: gov_store
    app.dependency_overrides[get_run_event_store] = lambda: event_store
    app.dependency_overrides[get_approval_checkpointer_factory] = lambda: _mem_checkpointer
    app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    app.dependency_overrides[get_checkpoint_database_url] = lambda: "postgresql://unit-test-unused"
    class _DefaultDummyModelAdapter:
        def get_structured_model(self, _schema: type[Any]) -> Any:
            raise AssertionError("Unexpected live model invocation in offline unit test.")

    app.dependency_overrides[get_model_adapter] = lambda: (
        model_adapter if model_adapter is not None else _DefaultDummyModelAdapter()
    )

    class _DummyEmbed:
        def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 1536 for _ in texts]

    app.dependency_overrides[get_embedding_adapter] = lambda: _DummyEmbed()
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Direct LangGraph interrupt() Pause, Resume, Tamper & Reject Unit Tests
# ---------------------------------------------------------------------------
def test_approval_graph_interrupt_pause_resume_and_reject() -> None:
    saver = MemorySaver()
    payload = {"repo": "org/product", "title": "Fix async export timeout", "labels": ["enterprise"]}
    payload_hash = compute_payload_hash(payload)

    # A. Approve path: pauses at interrupt, then resumes once
    exec_counter = {"count": 0}

    def _executor(proposal: dict[str, Any]) -> dict[str, Any]:
        exec_counter["count"] += 1
        return {"dry_run": True, "action_type": proposal["action_type"], "recorded": True}

    tid = f"approval-{uuid.uuid4()}"
    paused = start_approval_graph(
        checkpointer=saver,
        thread_id=tid,
        approval_id=str(uuid.uuid4()),
        workspace_id=str(WS_A),
        action_type="create_github_issue_draft",
        title="Fix async export timeout",
        payload_json=payload,
        payload_hash=payload_hash,
        idempotency_key=f"idem-{uuid.uuid4()}",
        executor=_executor,
    )
    assert paused["status"] == "WAITING_APPROVAL"
    assert exec_counter["count"] == 0

    resumed = resume_approval_graph(
        checkpointer=saver,
        thread_id=tid,
        decision="approve",
        actor_user_id=str(USER_PM),
        actor_role="pm",
        expected_payload_hash=payload_hash,
        rationale="Backed by 36 enterprise tickets.",
        executor=_executor,
    )
    assert resumed["status"] == "executed"
    assert resumed["execution_result"]["dry_run"] is True
    assert exec_counter["count"] == 1

    # B. Reject path: resumes cleanly to rejected with zero execution
    tid2 = f"approval-{uuid.uuid4()}"
    start_approval_graph(
        checkpointer=saver,
        thread_id=tid2,
        approval_id=str(uuid.uuid4()),
        workspace_id=str(WS_A),
        action_type="approve_roadmap_change",
        title="Defer Q4 redesign",
        payload_json={"quarter": "Q4"},
        payload_hash=compute_payload_hash({"quarter": "Q4"}),
        idempotency_key=f"idem-{uuid.uuid4()}",
        executor=_executor,
    )
    rejected = resume_approval_graph(
        checkpointer=saver,
        thread_id=tid2,
        decision="reject",
        actor_user_id=str(USER_ADMIN),
        actor_role="admin",
        expected_payload_hash=compute_payload_hash({"quarter": "Q4"}),
        rationale="Insufficient evidence.",
        executor=_executor,
    )
    assert rejected["status"] == "rejected"
    assert rejected.get("execution_result") is None
    assert exec_counter["count"] == 1


# ---------------------------------------------------------------------------
# 2. Approval Routes: Propose, Tamper 409, Approve, Duplicate 409, RBAC, 404
# ---------------------------------------------------------------------------
def test_approval_routes_tamper_protection_idempotency_rbac_and_isolation() -> None:
    gov_store = InMemoryGovernanceStore()
    event_store = InMemoryRunEventStore()
    saver = MemorySaver()

    # Unauthenticated -> 401
    unauth = TestClient(create_app())
    assert unauth.get(f"/api/v1/workspaces/{WS_A}/approvals").status_code == 401
    assert unauth.get(f"/api/v1/workspaces/{WS_A}/budgets").status_code == 401

    # Non-member -> 403
    nm_app = create_app()
    nm_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _t: AuthenticatedUser(user_id=USER_ADMIN, email="outsider@productpulse.local")
    )
    nm_app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    nm_app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: None)
    nm_client = TestClient(nm_app, headers={"Authorization": "Bearer valid"})
    assert nm_client.get(f"/api/v1/workspaces/{WS_A}/approvals").status_code == 403

    pm_client = _build_client(
        role="pm", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )

    # Propose governed action -> 201 pending
    prop_resp = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue_draft",
            "title": "Draft GitHub issue: Async CSV export queue",
            "payload_json": {"repo": "taskflow/app", "priority": "P1"},
        },
    )
    assert prop_resp.status_code == 201
    approval = prop_resp.json()
    assert approval["status"] == "pending"
    assert len(approval["payload_hash"]) == 64
    approval_id = approval["id"]

    # Tampered payload_hash -> 409 APPROVAL_PAYLOAD_MISMATCH
    tamper_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "payload_hash": "0" * 64,
            "rationale": "Tampered hash test",
        },
    )
    assert tamper_resp.status_code == 409
    assert tamper_resp.json()["detail"]["code"] == "APPROVAL_PAYLOAD_MISMATCH"

    # Analyst & Viewer blocked with 403 INSUFFICIENT_ROLE on propose & decide, allowed on GET
    for ro_role in ("analyst", "viewer"):
        ro_client = _build_client(
            role=ro_role,  # type: ignore[arg-type]
            workspace_id=WS_A,
            gov_store=gov_store,
            event_store=event_store,
            saver=saver,
        )
        assert ro_client.get(f"/api/v1/workspaces/{WS_A}/approvals").status_code == 200
        bad_prop = ro_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals",
            json={
                "action_type": "create_jira_ticket_draft",
                "title": "Blocked",
                "payload_json": {"k": "v"},
            },
        )
        assert bad_prop.status_code == 403
        assert bad_prop.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

        bad_dec = ro_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{approval_id}/decision",
            json={"decision": "approve", "payload_hash": approval["payload_hash"]},
        )
        assert bad_dec.status_code == 403
        assert bad_dec.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

    # Valid approval resumes LangGraph thread and executes once (dry-run)
    ok_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "payload_hash": approval["payload_hash"],
            "rationale": "Approved for internal draft record.",
        },
    )
    assert ok_resp.status_code == 200
    decided = ok_resp.json()
    assert decided["status"] == "executed"
    assert decided["execution_result_json"]["dry_run"] is True

    # Re-approving already executed approval returns 409 (no duplicate execution)
    dup_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "payload_hash": approval["payload_hash"],
        },
    )
    assert dup_resp.status_code == 409

    # Cross-workspace approval_id returns 404
    ws_b_client = _build_client(
        role="admin", workspace_id=WS_B, gov_store=gov_store, event_store=event_store, saver=saver
    )
    cross_resp = ws_b_client.post(
        f"/api/v1/workspaces/{WS_B}/approvals/{approval_id}/decision",
        json={"decision": "approve", "payload_hash": approval["payload_hash"]},
    )
    assert cross_resp.status_code == 404


# ---------------------------------------------------------------------------
# 3. Recoverable Investigation Resumption (FR-058)
# ---------------------------------------------------------------------------
def test_investigation_resume_allows_interrupted_and_blocks_terminal_or_cross_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gov_store = InMemoryGovernanceStore()
    event_store = InMemoryRunEventStore()
    saver = MemorySaver()

    interrupted_id = uuid.uuid4()
    completed_id = uuid.uuid4()
    event_store.create_run(
        investigation_id=interrupted_id,
        workspace_id=WS_A,
        created_by=USER_PM,
        query="Why did enterprise churn rise?",
        execution_mode="multi_agent",
        status="INTERRUPTED",
    )
    event_store.create_run(
        investigation_id=completed_id,
        workspace_id=WS_A,
        created_by=USER_PM,
        query="Already done",
        execution_mode="single_agent",
        status="COMPLETED",
    )

    @contextlib.contextmanager
    def _dummy_pg_cp(*_a: Any, **_kw: Any) -> Iterator[MemorySaver]:
        yield saver

    monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _dummy_pg_cp)
    monkeypatch.setattr(
        "app.api.v1.routes.run_v0_investigation_graph",
        lambda **_kw: {
            "status": "COMPLETED",
            "outcome": "COMPLETED",
            "route": "both",
            "agents_executed": ["supervisor", "analytics_agent", "synthesize_answer"],
            "synthesis": {
                "executive_summary": "Resumed synthetic TaskFlow summary.",
                "key_findings": [],
                "hypotheses": [],
                "recommended_actions": [],
                "cited_evidence_ids": [],
            },
            "validation_passed": True,
            "validation_warnings": [],
            "merged_evidence": [],
            "limitations": ["Synthetic TaskFlow dataset."],
            "loop_exit_reason": "passed",
            "synthesis_retries": 0,
            "llm_call_count": 1,
            "tool_traces": [],
            "llm_traces": [{"total_tokens": 250}],
            "frozen_nodes_reused": ["analytics_agent"],
        },
    )

    analyst_client = _build_client(
        role="analyst", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )

    # Resuming INTERRUPTED succeeds
    res_ok = analyst_client.post(f"/api/v1/workspaces/{WS_A}/investigations/{interrupted_id}/resume")
    assert res_ok.status_code == 200
    assert res_ok.json()["outcome"] == "COMPLETED"

    # Resuming COMPLETED returns 409
    res_term = analyst_client.post(f"/api/v1/workspaces/{WS_A}/investigations/{completed_id}/resume")
    assert res_term.status_code == 409

    # Cross-workspace resume returns 404
    ws_b_client = _build_client(
        role="admin", workspace_id=WS_B, gov_store=gov_store, event_store=event_store, saver=saver
    )
    assert (
        ws_b_client.post(f"/api/v1/workspaces/{WS_B}/investigations/{interrupted_id}/resume").status_code
        == 404
    )


# ---------------------------------------------------------------------------
# 4. Atomic Workspace AI Budgets & Usage Ledger (FR-007)
# ---------------------------------------------------------------------------
def test_workspace_budgets_admin_rbac_and_429_enforcement() -> None:
    gov_store = InMemoryGovernanceStore()
    event_store = InMemoryRunEventStore()
    saver = MemorySaver()

    llm_invoked = {"count": 0}

    class _SpyAdapter:
        def get_structured_model(self, _schema: type[Any]) -> Any:
            llm_invoked["count"] += 1
            raise AssertionError("LLM must NOT be invoked when workspace budget is exceeded!")

    admin_client = _build_client(
        role="admin",
        workspace_id=WS_A,
        gov_store=gov_store,
        event_store=event_store,
        saver=saver,
        model_adapter=_SpyAdapter(),
    )

    # Non-admin roles cannot PUT /budgets (403 INSUFFICIENT_ROLE), but can GET /budgets
    for non_admin in ("pm", "analyst", "viewer"):
        c = _build_client(
            role=non_admin,  # type: ignore[arg-type]
            workspace_id=WS_A,
            gov_store=gov_store,
            event_store=event_store,
            saver=saver,
        )
        assert c.get(f"/api/v1/workspaces/{WS_A}/budgets").status_code == 200
        put_bad = c.put(
            f"/api/v1/workspaces/{WS_A}/budgets",
            json={"monthly_run_limit": 50},
        )
        assert put_bad.status_code == 403
        assert put_bad.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

    # Admin sets monthly_run_limit = 1
    put_ok = admin_client.put(
        f"/api/v1/workspaces/{WS_A}/budgets",
        json={"monthly_run_limit": 1, "monthly_token_limit": 5000},
    )
    assert put_ok.status_code == 200
    assert put_ok.json()["budget"]["monthly_run_limit"] == 1

    # Reserve and settle 1 run (consuming the entire monthly_run_limit)
    ledger_id = gov_store.reserve_budget(
        workspace_id=WS_A,
        investigation_id=uuid.uuid4(),
        estimated_tokens=1200,
    )
    gov_store.reconcile_budget(
        workspace_id=WS_A,
        ledger_id=ledger_id,
        actual_tokens=1100,
        actual_cost_usd=0.0,
    )

    summary = admin_client.get(f"/api/v1/workspaces/{WS_A}/budgets").json()
    assert summary["usage"]["runs_used"] == 1
    assert summary["usage"]["tokens_used"] == 1100
    assert summary["usage"]["runs_remaining"] == 0

    # Attempting a new investigation fails closed with 429 BUDGET_EXCEEDED before calling LLM
    blocked = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/investigations/v0",
        json={"query": "Why did enterprise churn spike?"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "BUDGET_EXCEEDED"
    assert llm_invoked["count"] == 0


# ---------------------------------------------------------------------------
# 5. FR-094 / SD Part 6.2: Backend-Restart Survival & Unanswered Pending Guard
# ---------------------------------------------------------------------------
def test_approval_graph_survives_backend_restart_and_unanswered_never_executes() -> None:
    from langgraph.types import Command

    persistent_saver = MemorySaver()
    exec_calls: list[dict[str, Any]] = []

    def _executor(proposal: dict[str, Any]) -> dict[str, Any]:
        exec_calls.append(proposal)
        return {"dry_run": True, "action_type": proposal["action_type"], "restarted": True}

    # 1. Pause an approval workflow using graph instance #1
    payload_a = {"repo": "taskflow/app", "title": "Restart survival approve"}
    hash_a = compute_payload_hash(payload_a)
    tid_a = f"approval-restart-{uuid.uuid4()}"
    graph_before_restart = build_approval_graph(checkpointer=persistent_saver, executor=_executor)
    graph_before_restart.invoke(
        {
            "approval_id": str(uuid.uuid4()),
            "workspace_id": str(WS_A),
            "action_type": "create_github_issue_draft",
            "title": "Restart survival approve",
            "payload_json": payload_a,
            "payload_hash": hash_a,
            "idempotency_key": f"idem-{uuid.uuid4()}",
        },
        config={"configurable": {"thread_id": tid_a}},
    )

    # 2. Pause a second workflow that remains unanswered (pending)
    payload_unanswered = {"repo": "taskflow/app", "title": "Never answered"}
    hash_unanswered = compute_payload_hash(payload_unanswered)
    tid_unanswered = f"approval-unanswered-{uuid.uuid4()}"
    graph_before_restart.invoke(
        {
            "approval_id": str(uuid.uuid4()),
            "workspace_id": str(WS_A),
            "action_type": "create_github_issue_draft",
            "title": "Never answered",
            "payload_json": payload_unanswered,
            "payload_hash": hash_unanswered,
            "idempotency_key": f"idem-{uuid.uuid4()}",
        },
        config={"configurable": {"thread_id": tid_unanswered}},
    )
    assert len(exec_calls) == 0

    # 3. Simulate backend restart: discard graph_before_restart and compile brand-new graph #2
    #    against the exact same persistent checkpointer
    del graph_before_restart
    graph_after_restart = build_approval_graph(checkpointer=persistent_saver, executor=_executor)

    resumed_a = graph_after_restart.invoke(
        Command(
            resume={
                "decision": "approve",
                "actor_user_id": str(USER_ADMIN),
                "actor_role": "admin",
                "expected_payload_hash": hash_a,
                "rationale": "Approved after backend restart.",
            }
        ),
        config={"configurable": {"thread_id": tid_a}},
    )
    assert resumed_a["status"] == "executed"
    assert resumed_a["execution_result"]["dry_run"] is True
    assert len(exec_calls) == 1

    # Unanswered thread remains paused and NEVER executes
    unanswered_snapshot = graph_after_restart.get_state(
        {"configurable": {"thread_id": tid_unanswered}}
    )
    assert unanswered_snapshot.values["status"] == "WAITING_APPROVAL"
    assert unanswered_snapshot.values.get("execution_result") is None
    assert len(exec_calls) == 1


# ---------------------------------------------------------------------------
# 6. FR-081 / FR-094 / SD Part 6.2: Edit -> Superseded + New Approval Version
# ---------------------------------------------------------------------------
def test_approval_edit_supersedes_old_version_creates_v2_and_audits_all_fields() -> None:
    gov_store = InMemoryGovernanceStore()
    event_store = InMemoryRunEventStore()
    saver = MemorySaver()

    pm_client = _build_client(
        role="pm", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )
    analyst_client = _build_client(
        role="analyst", workspace_id=WS_A, gov_store=gov_store, event_store=event_store, saver=saver
    )
    ws_b_admin = _build_client(
        role="admin", workspace_id=WS_B, gov_store=gov_store, event_store=event_store, saver=saver
    )

    # 1. Propose v1 approval
    v1_payload = {"repo": "taskflow/app", "priority": "P2", "scope": "initial"}
    v1_resp = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue_draft",
            "title": "Draft v1: Async Export",
            "payload_json": v1_payload,
        },
    )
    assert v1_resp.status_code == 201
    v1 = v1_resp.json()
    assert v1["action_version"] == 1
    assert v1["status"] == "pending"
    assert v1["execution_result_json"] is None

    # 2. Analyst cannot edit (403 INSUFFICIENT_ROLE); cross-workspace admin gets 404
    bad_role = analyst_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v1['id']}/edit",
        json={"payload_json": {"repo": "taskflow/app", "priority": "P1"}},
    )
    assert bad_role.status_code == 403
    assert bad_role.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

    bad_ws = ws_b_admin.post(
        f"/api/v1/workspaces/{WS_B}/approvals/{v1['id']}/edit",
        json={"payload_json": {"repo": "taskflow/app", "priority": "P1"}},
    )
    assert bad_ws.status_code == 404

    # 3. PM edits pending v1 -> v1 becomes 'superseded', v2 created as 'pending' with action_version=2
    v2_payload = {"repo": "taskflow/app", "priority": "P0", "scope": "revised-enterprise"}
    edit_resp = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v1['id']}/edit",
        json={
            "title": "Draft v2: Async Export (P0)",
            "payload_json": v2_payload,
            "rationale": "Escalated priority to P0 after reviewing enterprise churn impact.",
        },
    )
    assert edit_resp.status_code == 201
    edit_body = edit_resp.json()
    superseded = edit_body["superseded_approval"]
    v2 = edit_body["new_approval"]

    assert superseded["id"] == v1["id"]
    assert superseded["status"] == "superseded"
    assert superseded["decided_by"] == str(USER_PM)
    assert superseded["decided_at"] is not None
    assert superseded["execution_result_json"] is None

    assert v2["id"] != v1["id"]
    assert v2["action_version"] == 2
    assert v2["status"] == "pending"
    assert v2["title"] == "Draft v2: Async Export (P0)"
    assert v2["payload_json"] == v2_payload
    assert v2["payload_hash"] == compute_payload_hash(v2_payload)
    assert v2["payload_hash"] != v1["payload_hash"]
    assert v2["idempotency_key"] != v1["idempotency_key"]

    # 4. Prior superseded v1 can NEVER be approved or executed (409 APPROVAL_ALREADY_DECIDED)
    stale_v1 = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v1['id']}/decision",
        json={"decision": "approve", "payload_hash": v1["payload_hash"]},
    )
    assert stale_v1.status_code == 409
    assert stale_v1.json()["detail"]["code"] == "APPROVAL_ALREADY_DECIDED"

    # 5. Earlier v1 payload_hash cannot authorize revised v2 (409 APPROVAL_PAYLOAD_MISMATCH)
    stale_hash_on_v2 = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v2['id']}/decision",
        json={"decision": "approve", "payload_hash": v1["payload_hash"]},
    )
    assert stale_hash_on_v2.status_code == 409
    assert stale_hash_on_v2.json()["detail"]["code"] == "APPROVAL_PAYLOAD_MISMATCH"

    # 6. Admin approves v2 with revised payload_hash -> executes dry-run with complete audit trail
    approve_v2 = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v2['id']}/decision",
        json={
            "decision": "approve",
            "payload_hash": v2["payload_hash"],
            "rationale": "Approved revised P0 scope.",
        },
    )
    assert approve_v2.status_code == 200
    decided = approve_v2.json()
    assert decided["status"] == "executed"
    assert decided["decided_by"] == str(USER_ADMIN)
    assert decided["decided_at"] is not None
    assert decided["decision_rationale"] == "Approved revised P0 scope."
    assert decided["payload_json"] == v2_payload
    assert decided["payload_hash"] == v2["payload_hash"]
    assert decided["execution_result_json"]["dry_run"] is True

    # 7. Replay of v2 decision is idempotent-blocked (409) with zero duplicate execution
    replay_v2 = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v2['id']}/decision",
        json={"decision": "approve", "payload_hash": v2["payload_hash"]},
    )
    assert replay_v2.status_code == 409
    assert replay_v2.json()["detail"]["code"] == "APPROVAL_ALREADY_DECIDED"
