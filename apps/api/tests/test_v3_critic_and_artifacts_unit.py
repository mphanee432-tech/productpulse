"""Red-first unit tests for V3-S1 (Agent #6 Critic + Agent #7 Product Artifact / M09)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agents.critic import CriticReviewOutput, review_draft_with_critic
from app.agents.product_artifact import (
    BacklogItemsArtifactContent,
    BacklogItemSpec,
    ExperimentPlanArtifactContent,
    PrdArtifactContent,
    UserStoriesArtifactContent,
    UserStoryItem,
    generate_product_artifact,
)
from app.api.v1.routes import (
    get_artifact_store,
    get_database_url,
    get_model_adapter,
    get_opportunity_store,
    require_workspace_member,
)
from app.core.auth import (
    AuthenticatedUser,
    WorkspaceAuthContext,
    WorkspaceRole,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.artifacts import InMemoryArtifactStore
from app.db.opportunities import InMemoryOpportunityStore, NewOpportunityPayload
from app.main import create_app
from app.orchestration.investigation_graph import LoopBudgetConfig, run_v0_investigation_graph
from app.orchestration.investigation_state import InvestigationSynthesis, SupervisorPlan
from app.services.rice import RiceInput, calculate_rice
from app.tools.contracts import ToolResult
from app.tools.governed_analytics import EvidenceItem

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
WS_B = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
USER_PM = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
USER_ANALYST = uuid.UUID("00000000-0000-4000-8000-0000000000cc")
USER_VIEWER = uuid.UUID("00000000-0000-4000-8000-0000000000dd")


class _FakeRunnable:
    def __init__(self, result: Any, capture: list[str] | None = None) -> None:
        self._result = result
        self._capture = capture

    def invoke(self, messages: list[Any]) -> Any:
        if self._capture is not None:
            self._capture.append("\n".join(str(m.content) for m in messages))
        return self._result


def _seed_opportunity(store: InMemoryOpportunityStore, workspace_id: uuid.UUID) -> uuid.UUID:
    rice = calculate_rice(RiceInput(reach=40, impact=2.0, confidence=0.8, effort=2.0))
    rec = store.create_opportunity_with_initial_score(
        workspace_id=workspace_id,
        created_by=USER_ADMIN,
        payload=NewOpportunityPayload(
            title="Async Enterprise CSV Export Jobs",
            problem_statement="Enterprise teams experience synchronous export timeouts on large reports.",
            affected_segments=["enterprise"],
            supporting_evidence=["ev_churn_2026_11", "ev_ticket_101"],
            contradictory_evidence=["ev_ticket_205"],
            observed_facts=[
                "Enterprise churn rose from 3.80% to 6.17% in Nov 2026 (synthetic TaskFlow).",
                "36 enterprise performance tickets reported export timeouts.",
            ],
            assumptions_and_hypotheses=[
                "Moving large exports to background workers may reduce timeout friction."
            ],
            confidence_rationale="Backed by governed SQL metrics and 36 enterprise tickets.",
            limitations=["Synthetic TaskFlow dataset; correlation does not prove causation."],
            provenance="synthetic",
            initial_rice=rice,
        ),
    )
    return uuid.UUID(rec.id)


class _ArtifactAndCriticFakeAdapter:
    """Returns typed content for all 4 artifact schemas + CriticReviewOutput."""

    def __init__(self, critic_verdict: str = "pass") -> None:
        self._critic_verdict = critic_verdict
        self.critic_prompts: list[str] = []

    def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
        if pydantic_schema is CriticReviewOutput:
            return _FakeRunnable(
                CriticReviewOutput(
                    verdict="pass" if self._critic_verdict == "pass" else "needs_revision",
                    evidence_coverage="Grounded in ev_churn_2026_11 and ev_ticket_101.",
                    unsupported_claims=(
                        [] if self._critic_verdict == "pass" else ["Unverified 50% churn drop claim."]
                    ),
                    contradictions_found=[],
                    missing_evidence=[],
                    revision_instructions=(
                        ""
                        if self._critic_verdict == "pass"
                        else "Remove unverified 50% churn drop claim."
                    ),
                ),
                capture=self.critic_prompts,
            )
        if pydantic_schema is PrdArtifactContent:
            return _FakeRunnable(
                PrdArtifactContent(
                    title="PRD: Async Enterprise CSV Export Jobs",
                    problem_statement="Enterprise accounts hit timeouts during large synchronous exports.",
                    business_objectives=["Reduce export timeout friction for enterprise accounts."],
                    target_users_and_segments=["Enterprise admins and analysts"],
                    functional_requirements=[
                        "Queue exports exceeding 10k rows into asynchronous background jobs.",
                        "Notify users with a downloadable link upon completion.",
                    ],
                    non_goals=["Real-time streaming BI connector replacement"],
                    proposed_success_metrics=[
                        "Target: Reduce export_timeout_error rate by 80% within 30 days (proposed target)."
                    ],
                    risks_and_assumptions=["Assumes background worker queue fits current DB pool."],
                    evidence_refs=["ev_churn_2026_11", "ev_hallucinated_999"],
                )
            )
        if pydantic_schema is UserStoriesArtifactContent:
            return _FakeRunnable(
                UserStoriesArtifactContent(
                    title="User Stories: Async Enterprise Exports",
                    stories=[
                        UserStoryItem(
                            persona="Enterprise Analyst",
                            capability="trigger an asynchronous CSV export for large datasets",
                            business_value="avoid browser timeouts during quarterly reporting",
                            acceptance_criteria=[
                                "Given a report > 10k rows, when exported, then a job ID is returned within 2s."
                            ],
                            evidence_refs=["ev_ticket_101", "ev_fake_ref"],
                        )
                    ],
                    assumptions=["Email delivery is configured for completion notifications."],
                )
            )
        if pydantic_schema is ExperimentPlanArtifactContent:
            return _FakeRunnable(
                ExperimentPlanArtifactContent(
                    title="Experiment Plan: Async Export Rollout",
                    hypothesis="Async background exports will coincide with lower export error rates.",
                    target_population="Enterprise workspaces with > 5 exports/month",
                    primary_metrics=["Proposed Target: Export completion rate >= 99.5%"],
                    guardrail_metrics=["P95 API latency < 500ms", "Zero cross-tenant export leakage"],
                    variant_design="50/50 feature-flagged rollout across enterprise cohorts for 14 days.",
                    success_criteria="Statistically significant reduction in export_timeout_error events.",
                    assumptions_and_limitations=["Synthetic baseline; observational until A/B test runs."],
                    evidence_refs=["ev_churn_2026_11"],
                )
            )
        if pydantic_schema is BacklogItemsArtifactContent:
            return _FakeRunnable(
                BacklogItemsArtifactContent(
                    title="Backlog Items: Async Export Pipeline",
                    items=[
                        BacklogItemSpec(
                            title="Implement export_jobs queue table with FORCE RLS",
                            implementation_context="Persist job status scoped by workspace_id.",
                            dependencies=["Migration 0010"],
                            acceptance_criteria=["RLS policy blocks cross-workspace reads."],
                            effort_notes="2 engineering days",
                        )
                    ],
                    assumptions=["Existing worker process can poll job table."],
                    evidence_refs=["ev_ticket_101"],
                )
            )
        raise AssertionError(f"Unexpected schema requested: {pydantic_schema}")


# ---------------------------------------------------------------------------
# 1. Critic Agent Context Isolation & Structured Review
# ---------------------------------------------------------------------------
def test_critic_agent_runs_in_isolated_context_and_flags_issues() -> None:
    adapter = _ArtifactAndCriticFakeAdapter(critic_verdict="needs_revision")
    review = review_draft_with_critic(
        draft_kind="investigation",
        draft_text="Enterprise churn will drop by 50% immediately.",
        evidence_items=[{"evidence_id": "ev_churn_2026_11", "excerpt": "Churn was 6.17%."}],
        model_adapter=adapter,
    )
    assert review.verdict == "needs_revision"
    assert len(review.unsupported_claims) == 1
    assert len(adapter.critic_prompts) == 1
    assert "ev_churn_2026_11" in adapter.critic_prompts[0]
    assert "You are the Product Intelligence Synthesizer" not in adapter.critic_prompts[0]


# ---------------------------------------------------------------------------
# 2. Bounded Critic Revision Loop in multi_agent Graph (Frozen Specialists)
# ---------------------------------------------------------------------------
def test_multi_agent_critic_revision_preserves_frozen_specialists_and_cannot_override_guardrails(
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

    def _analytics_tool(*_args: Any, **_kwargs: Any) -> ToolResult[EvidenceItem]:
        tool_calls["analytics"] += 1
        return ToolResult(tool_name="monthly_churn", status="ok", data=sample_metric, latency_ms=1.0)

    def _feedback_tool(*_args: Any, **_kwargs: Any) -> ToolResult[list[Any]]:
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

    class _DummyEmbed:
        def embed_texts(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 1536 for _ in texts]

    # Case A: Critic rejects 1st synthesis, passes 2nd -> specialists NOT re-run
    critic_calls = {"count": 0}
    synth_calls = {"count": 0}

    class _RepairAdapter:
        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            if pydantic_schema is SupervisorPlan:
                return _FakeRunnable(SupervisorPlan(intent="churn", route="both"))
            if pydantic_schema is InvestigationSynthesis:
                synth_calls["count"] += 1
                return _FakeRunnable(
                    InvestigationSynthesis(
                        executive_summary="Synthetic TaskFlow enterprise churn rose to 6.17%.",
                        key_findings=["Observed 6.17% churn."],
                        hypotheses=["Timeouts coincided with churn."],
                        recommended_actions=["Investigate export latency."],
                        cited_evidence_ids=["ev_churn_2026_11"],
                        limitations=["Observational data only."],
                    )
                )
            if pydantic_schema is CriticReviewOutput:
                critic_calls["count"] += 1
                if critic_calls["count"] == 1:
                    return _FakeRunnable(
                        CriticReviewOutput(
                            verdict="needs_revision",
                            evidence_coverage="Partial coverage.",
                            unsupported_claims=["Missing segment nuance."],
                            contradictions_found=[],
                            missing_evidence=[],
                            revision_instructions="Clarify enterprise segment scope.",
                        )
                    )
                return _FakeRunnable(
                    CriticReviewOutput(
                        verdict="pass",
                        evidence_coverage="Full coverage.",
                        unsupported_claims=[],
                        contradictions_found=[],
                        missing_evidence=[],
                        revision_instructions="",
                    )
                )
            raise AssertionError(f"Unexpected schema: {pydantic_schema}")

    state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="Why did enterprise churn rise?",
        model_adapter=_RepairAdapter(),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        execution_mode="multi_agent",
        enable_critic=True,
    )
    assert state["outcome"] == "COMPLETED"
    assert state["synthesis_retries"] == 1
    assert synth_calls["count"] == 2
    assert critic_calls["count"] == 2
    assert "critic_agent" in state["agents_executed"]
    # Monthly churn called twice inside a single analytics_agent run (Oct + Nov), never re-run on retry
    assert tool_calls["analytics"] == 2
    assert tool_calls["feedback"] == 1

    # Case B: Deterministic guardrail failure cannot be overridden even if critic returns pass
    class _CausalFailAdapter:
        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            if pydantic_schema is SupervisorPlan:
                return _FakeRunnable(SupervisorPlan(intent="churn", route="analytics_only"))
            if pydantic_schema is InvestigationSynthesis:
                return _FakeRunnable(
                    InvestigationSynthesis(
                        executive_summary="Export timeouts directly caused churn in enterprise.",
                        cited_evidence_ids=["ev_churn_2026_11"],
                    )
                )
            if pydantic_schema is CriticReviewOutput:
                return _FakeRunnable(
                    CriticReviewOutput(
                        verdict="pass",
                        evidence_coverage="Looks ok",
                        unsupported_claims=[],
                        contradictions_found=[],
                        missing_evidence=[],
                        revision_instructions="",
                    )
                )
            raise AssertionError(f"Unexpected schema: {pydantic_schema}")

    fail_state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="Why did enterprise churn rise?",
        model_adapter=_CausalFailAdapter(),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        execution_mode="multi_agent",
        enable_critic=True,
        budget=LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=8, deadline_seconds=60.0),
    )
    assert fail_state["validation_passed"] is False
    assert fail_state["outcome"] == "PARTIAL"
    assert fail_state["loop_exit_reason"] == "same_failure_twice"

    # Case C: single_agent mode NEVER invokes critic_agent even if enable_critic=True
    sa_critic_calls = {"count": 0}

    class _SingleAgentAdapter:
        def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
            if pydantic_schema is CriticReviewOutput:
                sa_critic_calls["count"] += 1
            return _FakeRunnable(
                InvestigationSynthesis(
                    executive_summary="Synthetic TaskFlow enterprise churn was 6.17%.",
                    cited_evidence_ids=["ev_churn_2026_11"],
                )
            )

    sa_state = run_v0_investigation_graph(
        db_url="postgresql://unused",
        workspace_id=WS_A,
        query="What was enterprise churn?",
        model_adapter=_SingleAgentAdapter(),
        embedding_adapter=_DummyEmbed(),  # type: ignore[arg-type]
        execution_mode="single_agent",
        enable_critic=True,
    )
    assert sa_critic_calls["count"] == 0
    assert "critic_agent" not in sa_state["agents_executed"]


# ---------------------------------------------------------------------------
# 3. Product Artifact Agent (All 4 Types + Grounding + Critic Attached)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "artifact_type",
    ["prd", "user_stories", "experiment_plan", "backlog_items"],
)
def test_product_artifact_agent_generates_all_four_types_with_critic(
    artifact_type: str,
) -> None:
    opp_store = InMemoryOpportunityStore()
    opp_id = _seed_opportunity(opp_store, WS_A)
    opp = opp_store.get_opportunity_detail(workspace_id=WS_A, opportunity_id=opp_id)
    assert opp is not None

    adapter = _ArtifactAndCriticFakeAdapter(critic_verdict="pass")
    draft = generate_product_artifact(
        opportunity=opp,
        artifact_type=artifact_type,  # type: ignore[arg-type]
        model_adapter=adapter,
    )
    assert draft.artifact_type == artifact_type
    assert len(draft.content_markdown) > 40
    # Hallucinated refs dropped; valid refs preserved
    assert "ev_hallucinated_999" not in draft.evidence_refs
    assert "ev_fake_ref" not in draft.evidence_refs
    assert len(draft.evidence_refs) >= 1
    assert draft.critic_review.verdict == "pass"
    assert "Observed" in draft.content_markdown or "Evidence" in draft.content_markdown


# ---------------------------------------------------------------------------
# 4. Artifact Routes: Versioning, Approval PATCH, RBAC (403 INSUFFICIENT_ROLE), 404 Isolation
# ---------------------------------------------------------------------------
def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    opp_store: InMemoryOpportunityStore,
    art_store: InMemoryArtifactStore,
    adapter: _ArtifactAndCriticFakeAdapter,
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

    app.dependency_overrides[require_workspace_member] = _override_member
    app.dependency_overrides[get_opportunity_store] = lambda: opp_store
    app.dependency_overrides[get_artifact_store] = lambda: art_store
    app.dependency_overrides[get_model_adapter] = lambda: adapter
    return TestClient(app)


def test_artifact_routes_versioning_approval_rbac_and_tenant_isolation() -> None:
    opp_store = InMemoryOpportunityStore()
    art_store = InMemoryArtifactStore()
    adapter = _ArtifactAndCriticFakeAdapter(critic_verdict="pass")
    opp_id = _seed_opportunity(opp_store, WS_A)

    # Unauthenticated -> 401
    unauth = TestClient(create_app())
    assert unauth.get(f"/api/v1/workspaces/{WS_A}/artifacts").status_code == 401

    # Non-member -> 403
    nm_app = create_app()
    nm_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _t: AuthenticatedUser(user_id=USER_ADMIN, email="outsider@productpulse.local")
    )
    nm_app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    nm_app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: None)
    nm_client = TestClient(nm_app, headers={"Authorization": "Bearer valid"})
    assert nm_client.get(f"/api/v1/workspaces/{WS_A}/artifacts").status_code == 403

    # Admin generates v1 PRD, PM generates v2 PRD -> both retained
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, opp_store=opp_store, art_store=art_store, adapter=adapter
    )
    pm_client = _build_client(
        role="pm", workspace_id=WS_A, opp_store=opp_store, art_store=art_store, adapter=adapter
    )

    v1_resp = admin_client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/{opp_id}/artifacts",
        json={"artifact_type": "prd"},
    )
    assert v1_resp.status_code == 201
    v1 = v1_resp.json()
    assert v1["version"] == 1
    assert v1["status"] == "draft"
    assert v1["critic_review"]["verdict"] == "pass"

    v2_resp = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/{opp_id}/artifacts",
        json={"artifact_type": "prd", "additional_instructions": "Emphasize SLA targets."},
    )
    assert v2_resp.status_code == 201
    v2 = v2_resp.json()
    assert v2["version"] == 2
    assert v2["id"] != v1["id"]

    # List returns both v1 and v2
    list_resp = pm_client.get(f"/api/v1/workspaces/{WS_A}/artifacts")
    assert list_resp.status_code == 200
    assert list_resp.json()["total_count"] == 2

    # PM approves v2 -> records approved_by and approved_at
    patch_resp = pm_client.patch(
        f"/api/v1/workspaces/{WS_A}/artifacts/{v2['id']}",
        json={"title": "PRD v2: Async Exports (Approved)", "status": "approved"},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["status"] == "approved"
    assert patched["approved_by"] == str(USER_PM)
    assert patched["approved_at"] is not None

    # Analyst & Viewer can GET, but receive 403 INSUFFICIENT_ROLE on POST/PATCH
    for ro_role in ("analyst", "viewer"):
        ro_client = _build_client(
            role=ro_role,  # type: ignore[arg-type]
            workspace_id=WS_A,
            opp_store=opp_store,
            art_store=art_store,
            adapter=adapter,
        )
        assert ro_client.get(f"/api/v1/workspaces/{WS_A}/artifacts").status_code == 200
        assert ro_client.get(f"/api/v1/workspaces/{WS_A}/artifacts/{v1['id']}").status_code == 200

        post_bad = ro_client.post(
            f"/api/v1/workspaces/{WS_A}/opportunities/{opp_id}/artifacts",
            json={"artifact_type": "prd"},
        )
        assert post_bad.status_code == 403
        assert post_bad.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

        patch_bad = ro_client.patch(
            f"/api/v1/workspaces/{WS_A}/artifacts/{v1['id']}",
            json={"status": "approved"},
        )
        assert patch_bad.status_code == 403
        assert patch_bad.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

    # Cross-workspace isolation returns 404
    ws_b_client = _build_client(
        role="admin", workspace_id=WS_B, opp_store=opp_store, art_store=art_store, adapter=adapter
    )
    assert ws_b_client.get(f"/api/v1/workspaces/{WS_B}/artifacts/{v1['id']}").status_code == 404
    assert (
        ws_b_client.post(
            f"/api/v1/workspaces/{WS_B}/opportunities/{opp_id}/artifacts",
            json={"artifact_type": "prd"},
        ).status_code
        == 404
    )
