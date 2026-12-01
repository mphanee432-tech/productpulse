"""V3-S4 Unit Tests: Semantic Clustering (FR-019), Trends (FR-024), JTBD (FR-025),
Solution Hypotheses & OST (FR-066/FR-067), ICE/Weighted Prioritization (FR-073),
Quarterly Roadmap (FR-074), and RBAC/Tenant Isolation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.jtbd import JtbdInsightItem, JtbdInsightOutput, generate_jtbd_insights
from app.agents.ost import (
    ExperimentProposal,
    OpportunitySolutionTreeOutput,
    SolutionHypothesis,
    generate_opportunity_solution_tree,
)
from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, WorkspaceAuthContext
from app.db.feedback import FeedbackRecordSeed, InMemoryFeedbackStore
from app.db.opportunities import InMemoryOpportunityStore, NewOpportunityPayload
from app.main import app
from app.services.feedback_clustering import FeedbackClusterInput, cluster_feedback_records
from app.services.feedback_trends import FeedbackTrendInput, compute_feedback_trends
from app.services.prioritization import (
    IceInput,
    PrioritizationValidationError,
    WeightedCriterionInput,
    WeightedScoreInput,
    calculate_ice,
    calculate_weighted_score,
)
from app.services.rice import RiceInput, calculate_rice

WS_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
USER_ADMIN = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
USER_PM = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
USER_ANALYST = uuid.UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
USER_VIEWER = uuid.UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")


class _StubRunnable:
    def __init__(self, output: BaseModel) -> None:
        self._output = output

    def invoke(self, _messages: Any) -> BaseModel:
        return self._output


class _StubModelAdapter:
    def __init__(self, output: BaseModel) -> None:
        self._output = output

    def get_structured_model(self, _schema: type[BaseModel]) -> _StubRunnable:
        return _StubRunnable(self._output)


def _seed_feedback_store() -> tuple[InMemoryFeedbackStore, list[uuid.UUID]]:
    store = InMemoryFeedbackStore()
    now = datetime.now(UTC)
    ids = [uuid.uuid4() for _ in range(5)]
    store.seed_records(
        WS_A,
        [
            FeedbackRecordSeed(
                id=ids[0],
                subject="SSO SAML login timeout on enterprise",
                body="Enterprise admins report SAML SSO login timeouts every morning.",
                category="bug",
                sentiment="negative",
                segment="enterprise",
                created_at=now - timedelta(days=2),
            ),
            FeedbackRecordSeed(
                id=ids[1],
                subject="SAML SSO redirect loop fails",
                body="Enterprise users hit a SAML SSO redirect loop when logging in.",
                category="bug",
                sentiment="negative",
                segment="enterprise",
                created_at=now - timedelta(days=4),
            ),
            FeedbackRecordSeed(
                id=ids[2],
                subject="Bulk CSV export freezes browser",
                body="Exporting large CSV tables freezes the analytics dashboard.",
                category="feature_request",
                sentiment="negative",
                segment="smb",
                created_at=now - timedelta(days=5),
            ),
            FeedbackRecordSeed(
                id=ids[3],
                subject="Scheduled CSV export to email",
                body="Need scheduled CSV export delivery for weekly analytics reports.",
                category="feature_request",
                sentiment="neutral",
                segment="smb",
                created_at=now - timedelta(days=35),
            ),
            FeedbackRecordSeed(
                id=ids[4],
                subject="Dark mode purple accent typo",
                body="Minor purple accent typo in the footer copyright notice.",
                category="general",
                sentiment="positive",
                segment="starter",
                created_at=now - timedelta(days=40),
            ),
        ],
    )
    return store, ids


def _seed_opportunity_store() -> tuple[InMemoryOpportunityStore, uuid.UUID, uuid.UUID]:
    store = InMemoryOpportunityStore()
    opp_a = store.create_opportunity_with_initial_score(
        workspace_id=WS_A,
        created_by=USER_PM,
        payload=NewOpportunityPayload(
            title="Stabilize Enterprise SAML SSO Flow",
            problem_statement="Enterprise admins face recurring SAML SSO login timeouts.",
            affected_segments=["enterprise"],
            supporting_evidence=["taskflow_support_tickets:demo-1"],
            contradictory_evidence=[],
            observed_facts=["Two enterprise tickets reported SAML SSO timeouts."],
            assumptions_and_hypotheses=["Fixing token refresh will cut login errors."],
            confidence_rationale="Moderate confidence from multiple enterprise reports.",
            limitations=["Sample size is small."],
            initial_rice=calculate_rice(
                RiceInput(reach=120, impact=2.0, confidence=0.8, effort=2.0)
            ),
        ),
    )
    opp_b = store.create_opportunity_with_initial_score(
        workspace_id=WS_B,
        created_by=USER_ADMIN,
        payload=NewOpportunityPayload(
            title="Other Workspace Opportunity",
            problem_statement="Belongs exclusively to workspace B.",
            affected_segments=["smb"],
            supporting_evidence=[],
            contradictory_evidence=[],
            observed_facts=[],
            assumptions_and_hypotheses=[],
            confidence_rationale="Workspace B isolation test.",
            limitations=[],
            initial_rice=calculate_rice(
                RiceInput(reach=10, impact=1.0, confidence=0.5, effort=1.0)
            ),
        ),
    )
    return store, uuid.UUID(opp_a.id), uuid.UUID(opp_b.id)


# ---------------------------------------------------------------------------
# 1. FR-019: Semantic Feedback Clustering
# ---------------------------------------------------------------------------


def test_feedback_clustering_groups_similar_embeddings_and_isolates_outliers() -> None:
    items = [
        FeedbackClusterInput(
            id="t1",
            subject="SAML SSO timeout",
            body="Enterprise SAML login timeout",
            category="bug",
            sentiment="negative",
            segment="enterprise",
            embedding=[1.0, 0.0, 0.0],
        ),
        FeedbackClusterInput(
            id="t2",
            subject="SSO redirect error",
            body="SAML SSO redirect fails",
            category="bug",
            sentiment="negative",
            segment="enterprise",
            embedding=[0.96, 0.1, 0.0],
        ),
        FeedbackClusterInput(
            id="t3",
            subject="CSV export slow",
            body="Bulk CSV export hangs",
            category="feature_request",
            sentiment="negative",
            segment="smb",
            embedding=[0.0, 1.0, 0.0],
        ),
        FeedbackClusterInput(
            id="t4",
            subject="CSV scheduled export",
            body="Schedule CSV export emails",
            category="feature_request",
            sentiment="neutral",
            segment="smb",
            embedding=[0.05, 0.98, 0.0],
        ),
        FeedbackClusterInput(
            id="t5",
            subject="Footer typo",
            body="Copyright year typo in footer",
            category="general",
            sentiment="positive",
            segment="starter",
            embedding=[0.0, 0.0, 1.0],
        ),
    ]

    result = cluster_feedback_records(items, distance_threshold=0.35)
    assert result.total_records == 5
    assert result.method == "embedding_cosine"
    assert len(result.clusters) == 2
    cluster_sets = [set(c.member_ids) for c in result.clusters]
    assert {"t1", "t2"} in cluster_sets
    assert {"t3", "t4"} in cluster_sets
    assert [u.id for u in result.unclustered_items] == ["t5"]


def test_feedback_clustering_tfidf_fallback_when_embeddings_absent() -> None:
    items = [
        FeedbackClusterInput(
            id="f1",
            subject="Billing invoice PDF broken",
            body="Billing invoice PDF download fails with error",
            category="bug",
            sentiment="negative",
            segment="enterprise",
            embedding=None,
        ),
        FeedbackClusterInput(
            id="f2",
            subject="Billing invoice PDF missing tax",
            body="Billing invoice PDF download missing VAT tax field",
            category="bug",
            sentiment="negative",
            segment="enterprise",
            embedding=None,
        ),
        FeedbackClusterInput(
            id="f3",
            subject="Mobile dark theme icon",
            body="Unrelated mobile dark theme splash icon request",
            category="general",
            sentiment="positive",
            segment="starter",
            embedding=None,
        ),
    ]
    result = cluster_feedback_records(items, distance_threshold=0.75)
    assert result.method == "tfidf_cosine"
    assert len(result.clusters) == 1
    assert set(result.clusters[0].member_ids) == {"f1", "f2"}
    assert [u.id for u in result.unclustered_items] == ["f3"]


# ---------------------------------------------------------------------------
# 2. FR-024: Deterministic Period-over-Period Trend Detection
# ---------------------------------------------------------------------------


def test_feedback_trends_computes_deltas_and_handles_zero_baseline() -> None:
    anchor = datetime(2026, 6, 1, tzinfo=UTC)
    records = [
        # Current 30d window: 3 records (2 negative, 1 neutral; 2 bug, 1 billing)
        FeedbackTrendInput(
            id="c1",
            category="bug",
            sentiment="negative",
            created_at=anchor - timedelta(days=5),
        ),
        FeedbackTrendInput(
            id="c2",
            category="bug",
            sentiment="negative",
            created_at=anchor - timedelta(days=10),
        ),
        FeedbackTrendInput(
            id="c3",
            category="billing",
            sentiment="neutral",
            created_at=anchor - timedelta(days=12),
        ),
        # Previous 30d window: 1 record (0 negative, 1 bug)
        FeedbackTrendInput(
            id="p1",
            category="bug",
            sentiment="positive",
            created_at=anchor - timedelta(days=40),
        ),
    ]
    trends = compute_feedback_trends(records, window_days=30, reference_time=anchor)
    assert trends.current_window_count == 3
    assert trends.previous_window_count == 1
    assert trends.volume_delta == 2
    assert trends.volume_pct_change == pytest.approx(200.0)
    assert trends.negative_share_current == pytest.approx(2 / 3, abs=1e-4)
    assert trends.negative_share_previous == pytest.approx(0.0)

    by_cat = {c.category: c for c in trends.category_trends}
    assert by_cat["bug"].current_count == 2
    assert by_cat["bug"].previous_count == 1
    assert by_cat["bug"].pct_change == pytest.approx(100.0)
    # Zero-baseline category: no division-by-zero error, pct_change is None
    assert by_cat["billing"].current_count == 1
    assert by_cat["billing"].previous_count == 0
    assert by_cat["billing"].pct_change is None
    assert by_cat["billing"].direction == "up"


# ---------------------------------------------------------------------------
# 3. FR-025: JTBD & Problem Statements Agent
# ---------------------------------------------------------------------------


def test_jtbd_agent_filters_invalid_evidence_refs() -> None:
    store, ids = _seed_feedback_store()
    valid_ref = f"taskflow_support_tickets:{ids[0]}"
    stub_output = JtbdInsightOutput(
        insights=[
            JtbdInsightItem(
                job_statement="When logging into TaskFlow, enterprise admins want reliable SAML SSO so teams avoid lockouts.",
                problem_statement="Recurring SAML SSO timeouts disrupt enterprise onboarding.",
                affected_segment="enterprise",
                observed_evidence_refs=[valid_ref, "taskflow_support_tickets:hallucinated-999"],
                ai_interpretations=["Timeout pattern may stem from session refresh race conditions."],
                assumptions_and_hypotheses=["Fixing SAML refresh could reduce enterprise support load."],
            )
        ]
    )
    result = generate_jtbd_insights(
        workspace_id=WS_A,
        feedback_store=store,
        model_adapter=_StubModelAdapter(stub_output),
    )
    assert len(result.insights) == 1
    assert result.insights[0].observed_evidence_refs == [valid_ref]
    assert len(result.insights[0].ai_interpretations) == 1


# ---------------------------------------------------------------------------
# 4. FR-066 / FR-067: Solution Hypotheses & OST Agent
# ---------------------------------------------------------------------------


def test_ost_agent_generates_solutions_and_linked_experiments() -> None:
    opp_store, opp_a_id, _ = _seed_opportunity_store()
    opp = opp_store.get_opportunity_detail(workspace_id=WS_A, opportunity_id=opp_a_id)
    assert opp is not None

    stub_ost = OpportunitySolutionTreeOutput(
        desired_outcome="Reduce enterprise login friction and SSO support tickets.",
        opportunity_summary=opp.problem_statement,
        solution_hypotheses=[
            SolutionHypothesis(
                id="sol-1",
                title="Proactive SAML Token Refresh",
                description="Refresh SAML session tokens before expiry with graceful fallback.",
                expected_benefits=["Eliminates morning timeout spikes"],
                risks=["Requires IdP compatibility testing"],
                assumptions=["IdP supports silent refresh"],
            ),
            SolutionHypothesis(
                id="sol-2",
                title="Self-Service SSO Diagnostics Panel",
                description="Expose clear SAML assertion errors to enterprise workspace admins.",
                expected_benefits=["Faster admin self-resolution"],
                risks=["Does not prevent underlying token expiry"],
                assumptions=["Admins have IdP configuration access"],
            ),
        ],
        proposed_experiments=[
            ExperimentProposal(
                id="exp-1",
                solution_id="sol-1",
                hypothesis="Silent token refresh reduces SAML timeout errors by >50% in pilot accounts.",
                method="Feature-flagged rollout to 5 enterprise beta workspaces for 14 days.",
                success_metric="SAML timeout error rate per 1,000 logins",
            )
        ],
    )
    ost = generate_opportunity_solution_tree(
        opportunity=opp,
        model_adapter=_StubModelAdapter(stub_ost),
    )
    assert len(ost.solution_hypotheses) == 2
    assert len(ost.proposed_experiments) == 1
    assert ost.proposed_experiments[0].solution_id == "sol-1"


# ---------------------------------------------------------------------------
# 5. FR-073: Deterministic ICE & Weighted Scoring (+ RICE Intact)
# ---------------------------------------------------------------------------


def test_ice_and_weighted_scoring_deterministic_bounds_and_needs_estimate() -> None:
    ice_ok = calculate_ice(IceInput(impact=8.0, confidence=7.5, ease=6.0, assumptions="Q3 estimate"))
    assert ice_ok.estimation_status == "scored"
    assert ice_ok.ice_score == pytest.approx(360.0)

    ice_missing = calculate_ice(IceInput(impact=8.0, confidence=None, ease=6.0))
    assert ice_missing.estimation_status == "needs_estimate"
    assert ice_missing.ice_score is None
    assert "confidence" in ice_missing.missing_inputs

    with pytest.raises(PrioritizationValidationError):
        calculate_ice(IceInput(impact=11.0, confidence=5.0, ease=5.0))

    weighted_ok = calculate_weighted_score(
        WeightedScoreInput(
            criteria=[
                WeightedCriterionInput(name="Retention Impact", weight=60.0, score=8.0),
                WeightedCriterionInput(name="Strategic Fit", weight=40.0, score=5.0),
            ],
            assumptions="Executive rubric",
        )
    )
    assert weighted_ok.estimation_status == "scored"
    assert weighted_ok.weighted_score == pytest.approx(6.8)

    weighted_missing = calculate_weighted_score(
        WeightedScoreInput(
            criteria=[WeightedCriterionInput(name="Retention Impact", weight=100.0, score=None)]
        )
    )
    assert weighted_missing.estimation_status == "needs_estimate"
    assert weighted_missing.weighted_score is None

    with pytest.raises(PrioritizationValidationError):
        calculate_weighted_score(
            WeightedScoreInput(
                criteria=[WeightedCriterionInput(name="Bad", weight=0.0, score=5.0)]
            )
        )

    # Confirm existing RICE calculator remains 100% intact
    rice_ok = calculate_rice(RiceInput(reach=100, impact=2.0, confidence=0.8, effort=2.0))
    assert rice_ok.rice_score == pytest.approx(80.0)


# ---------------------------------------------------------------------------
# 6. API Routes, RBAC & Tenant Isolation (FR-019/024/025/066/067/073/074)
# ---------------------------------------------------------------------------


def test_v3_s4_api_routes_rbac_and_quarterly_roadmap() -> None:
    fb_store, fb_ids = _seed_feedback_store()
    opp_store, opp_a_id, opp_b_id = _seed_opportunity_store()

    jtbd_stub = JtbdInsightOutput(
        insights=[
            JtbdInsightItem(
                job_statement="When authenticating, enterprise teams want seamless SSO.",
                problem_statement="SAML timeouts interrupt work.",
                affected_segment="enterprise",
                observed_evidence_refs=[f"taskflow_support_tickets:{fb_ids[0]}"],
                ai_interpretations=["Token lifecycle issue likely."],
                assumptions_and_hypotheses=["Refresh fix will reduce tickets."],
            )
        ]
    )
    ost_stub = OpportunitySolutionTreeOutput(
        desired_outcome="Reliable enterprise authentication",
        opportunity_summary="SAML SSO timeouts",
        solution_hypotheses=[
            SolutionHypothesis(
                id="sol-a",
                title="Token Refresh",
                description="Refresh tokens proactively.",
                expected_benefits=["Fewer timeouts"],
                risks=["IdP edge cases"],
                assumptions=["IdP allows refresh"],
            ),
            SolutionHypothesis(
                id="sol-b",
                title="Fallback Magic Link",
                description="Allow admin-approved fallback login.",
                expected_benefits=["Zero lockout"],
                risks=["Security review needed"],
                assumptions=["Enterprise policy allows fallback"],
            ),
        ],
        proposed_experiments=[
            ExperimentProposal(
                id="exp-a",
                solution_id="sol-a",
                hypothesis="Reduces SAML errors.",
                method="Beta flag rollout",
                success_metric="Error rate",
            )
        ],
    )

    current_role: dict[str, Any] = {"role": "pm", "user_id": USER_PM}

    def _override_member() -> WorkspaceAuthContext:
        return WorkspaceAuthContext(
            user=AuthenticatedUser(user_id=current_role["user_id"], email="pm@taskflow.io"),
            workspace_id=WS_A,
            role=current_role["role"],
        )

    app.dependency_overrides[v1_routes.require_workspace_member] = _override_member
    app.dependency_overrides[v1_routes.get_feedback_store] = lambda: fb_store
    app.dependency_overrides[v1_routes.get_opportunity_store] = lambda: opp_store
    app.dependency_overrides[v1_routes.get_jtbd_model_adapter] = lambda: _StubModelAdapter(
        jtbd_stub
    )
    app.dependency_overrides[v1_routes.get_ost_model_adapter] = lambda: _StubModelAdapter(ost_stub)

    try:
        client = TestClient(app)

        # Read endpoints work for viewer
        current_role["role"] = "viewer"
        current_role["user_id"] = USER_VIEWER
        r_clusters = client.get(f"/api/v1/workspaces/{WS_A}/feedback/clusters")
        assert r_clusters.status_code == 200
        assert r_clusters.json()["total_records"] == 5

        r_trends = client.get(f"/api/v1/workspaces/{WS_A}/feedback/trends?window_days=30")
        assert r_trends.status_code == 200
        assert r_trends.json()["current_window_count"] == 3

        r_quarterly = client.get(f"/api/v1/workspaces/{WS_A}/roadmap/quarterly")
        assert r_quarterly.status_code == 200
        assert len(r_quarterly.json()["unscheduled"]) == 1

        # Viewer & Analyst get 403 INSUFFICIENT_ROLE on mutations
        for restricted_role, uid in [("viewer", USER_VIEWER), ("analyst", USER_ANALYST)]:
            current_role["role"] = restricted_role
            current_role["user_id"] = uid
            r_jtbd_403 = client.post(f"/api/v1/workspaces/{WS_A}/feedback/jtbd", json={})
            assert r_jtbd_403.status_code == 403
            assert r_jtbd_403.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

            r_ost_403 = client.post(
                f"/api/v1/workspaces/{WS_A}/opportunities/{opp_a_id}/ost", json={}
            )
            assert r_ost_403.status_code == 403
            assert r_ost_403.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

            r_score_403 = client.patch(
                f"/api/v1/workspaces/{WS_A}/opportunities/{opp_a_id}/scoring",
                json={"active_scoring_framework": "ice", "target_quarter": "Q2"},
            )
            assert r_score_403.status_code == 403
            assert r_score_403.json()["detail"]["code"] == "INSUFFICIENT_ROLE"

        # PM can run JTBD, OST, and PATCH scoring + quarterly assignment
        current_role["role"] = "pm"
        current_role["user_id"] = USER_PM

        r_jtbd = client.post(f"/api/v1/workspaces/{WS_A}/feedback/jtbd", json={})
        assert r_jtbd.status_code == 200
        assert len(r_jtbd.json()["insights"]) == 1

        r_ost = client.post(f"/api/v1/workspaces/{WS_A}/opportunities/{opp_a_id}/ost", json={})
        assert r_ost.status_code == 200
        assert len(r_ost.json()["opportunity"]["solution_hypotheses"]) == 2
        assert r_ost.json()["opportunity"]["ost_tree"]["desired_outcome"] == (
            "Reliable enterprise authentication"
        )

        # Cross-workspace opportunity_id returns 404
        r_cross = client.post(f"/api/v1/workspaces/{WS_A}/opportunities/{opp_b_id}/ost", json={})
        assert r_cross.status_code == 404

        # Invalid ICE bounds -> 422
        r_bad_ice = client.patch(
            f"/api/v1/workspaces/{WS_A}/opportunities/{opp_a_id}/scoring",
            json={
                "active_scoring_framework": "ice",
                "ice_inputs": {"impact": 15, "confidence": 8, "ease": 7},
            },
        )
        assert r_bad_ice.status_code == 422

        # Valid ICE + Q2 + strategic_theme persists and moves item into Q2 bucket
        r_patch = client.patch(
            f"/api/v1/workspaces/{WS_A}/opportunities/{opp_a_id}/scoring",
            json={
                "active_scoring_framework": "ice",
                "ice_inputs": {"impact": 9, "confidence": 8, "ease": 5, "assumptions": "PM sizing"},
                "target_quarter": "Q2",
                "strategic_theme": "Enterprise Reliability",
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()["opportunity"]
        assert patched["active_scoring_framework"] == "ice"
        assert patched["ice_score"] == pytest.approx(360.0)
        assert patched["target_quarter"] == "Q2"
        assert patched["strategic_theme"] == "Enterprise Reliability"

        r_quarterly_after = client.get(f"/api/v1/workspaces/{WS_A}/roadmap/quarterly")
        assert r_quarterly_after.status_code == 200
        q_data = r_quarterly_after.json()
        assert len(q_data["quarters"]["Q2"]) == 1
        assert q_data["quarters"]["Q2"][0]["id"] == str(opp_a_id)
        assert len(q_data["unscheduled"]) == 0
    finally:
        app.dependency_overrides.clear()
