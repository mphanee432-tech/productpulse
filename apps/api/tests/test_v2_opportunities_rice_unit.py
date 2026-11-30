"""Red-first offline unit tests for V2-S1 (M07 Opportunity Discovery + M08 Deterministic RICE).

Covers:
- 0007_v2_opportunities_rice.sql ENABLE + FORCE ROW LEVEL SECURITY on all 3 new tables
- Deterministic RICE calculator: exact formula, 422 invalid bounds (effort<=0, etc.),
  honest `needs_estimate` when reach/effort/impact/confidence is missing
- Opportunity Discovery Agent: grounded citations, supporting vs. contradictory evidence,
  facts vs. assumptions, hallucinated ref stripping, never fabricating Reach/Effort
- Persistence & revision history: score revisions, PM approve/reject/defer decisions
- RBAC (admin/pm mutate; analyst/viewer read-only -> 403) & cross-workspace 404 isolation
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agents.opportunity_discovery import (
    DiscoveredOpportunityDraft,
    OpportunityDiscoveryOutput,
)
from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.analytics import (
    AnalyticsCustomerSeed,
    AnalyticsSubscriptionSeed,
    AnalyticsUsageEventSeed,
    InMemoryAnalyticsStore,
)
from app.db.feedback import FeedbackRecordSeed, InMemoryFeedbackStore
from app.db.opportunities import InMemoryOpportunityStore
from app.db.run_events import InMemoryRunEventStore
from app.main import app
from app.services.rice import RiceInput, RiceValidationError, calculate_rice

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_0007_PATH = REPO_ROOT / "supabase" / "migrations" / "0007_v2_opportunities_rice.sql"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WS_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
TICKET_1 = uuid.UUID("f0000001-0000-4000-8000-000000000001")


class _StubOpportunityModelAdapter:
    """Offline structured model adapter returning deterministic M07 drafts (incl. 1 bad citation)."""

    def __init__(self, output: OpportunityDiscoveryOutput) -> None:
        self._output = output

    def get_structured_model(self, _schema: type[Any]) -> Any:
        out = self._output

        class _Runnable:
            def invoke(self, _messages: Any) -> Any:
                return out

        return _Runnable()


@pytest.fixture()
def client_with_opportunities() -> Any:
    opp_store = InMemoryOpportunityStore()
    analytics_store = InMemoryAnalyticsStore()
    feedback_store = InMemoryFeedbackStore()
    run_store = InMemoryRunEventStore()

    c1 = uuid.UUID("c0000001-0000-4000-8000-000000000001")
    c2 = uuid.UUID("c0000002-0000-4000-8000-000000000002")
    analytics_store.seed_workspace(
        WS_A,
        customers=[
            AnalyticsCustomerSeed(id=c1, segment="enterprise"),
            AnalyticsCustomerSeed(id=c2, segment="enterprise"),
        ],
        subscriptions=[
            AnalyticsSubscriptionSeed(
                customer_id=c1,
                period_month="2026-11",
                monthly_mrr=Decimal("2500.00"),
                status="active",
            ),
            AnalyticsSubscriptionSeed(
                customer_id=c2,
                period_month="2026-11",
                monthly_mrr=Decimal("2500.00"),
                status="churned",
            ),
        ],
        usage_events=[
            AnalyticsUsageEventSeed(customer_id=c1, event_name="dashboard_loaded"),
            AnalyticsUsageEventSeed(customer_id=c2, event_name="export_timeout_error"),
        ],
    )
    feedback_store.seed_records(
        WS_A,
        [
            FeedbackRecordSeed(
                id=TICKET_1,
                subject="Enterprise CSV export timeout after 30s",
                body="Large enterprise workspaces hit 504 gateway timeout on CSV export.",
                category="performance",
                severity="critical",
                sentiment="negative",
                segment="enterprise",
                provenance="synthetic",
                customer_id=c1,
                customer_name="Acme Corp",
            )
        ],
    )

    valid_ticket_ref = f"taskflow_support_tickets:{TICKET_1}"
    discovery_output = OpportunityDiscoveryOutput(
        opportunities=[
            DiscoveredOpportunityDraft(
                title="Optimize Enterprise CSV & Dashboard Query Latency",
                problem_statement="Enterprise accounts report 30s+ timeouts during CSV exports alongside elevated churn.",
                affected_segments=["enterprise"],
                supporting_evidence=[
                    valid_ticket_ref,
                    "analytics:kpis:2026-11",
                    "HALLUCINATED_REF_999",
                ],
                contradictory_evidence=["No contradictory evidence observed in current dataset."],
                observed_facts=[
                    "Enterprise churn reached 50.0% in 2026-11 in this sample.",
                    "Enterprise accounts logged export_timeout_error events.",
                ],
                assumptions_and_hypotheses=[
                    "Reducing export latency may improve enterprise retention (correlation only)."
                ],
                confidence_rationale="Moderate confidence grounded in synthetic analytics and support ticket evidence.",
                suggested_reach=80.0,
                suggested_impact=2.0,
                suggested_confidence=0.7,
                suggested_effort=None,  # Engineering effort unknown -> must stay needs_estimate!
                rice_assumptions="Reach reflects enterprise cohort; engineering effort requires PM/Eng sizing.",
            ),
            DiscoveredOpportunityDraft(
                title="Async Background Export Queue with Status Notifications",
                problem_statement="Synchronous export endpoints block browser sessions for large boards.",
                affected_segments=["enterprise", "mid_market"],
                supporting_evidence=[valid_ticket_ref],
                contradictory_evidence=["SMB accounts have not reported export timeouts."],
                observed_facts=["Ticket cites 30s+ synchronous export stall."],
                assumptions_and_hypotheses=["Async export delivery could eliminate 504 timeouts."],
                confidence_rationale="Grounded in ticket text; engineering effort not yet estimated.",
                suggested_reach=100.0,
                suggested_impact=2.0,
                suggested_confidence=0.8,
                suggested_effort=2.0,
                rice_assumptions="Illustrative draft estimate for async export queue.",
            ),
        ]
    )
    model_adapter = _StubOpportunityModelAdapter(discovery_output)

    role_map: dict[tuple[uuid.UUID, uuid.UUID], str] = {
        (WS_A, USER_ID): "pm",
        (WS_B, USER_ID): "admin",
    }

    def _verify_jwt(_token: str) -> AuthenticatedUser:
        return AuthenticatedUser(user_id=USER_ID, email="pm@productpulse.ai")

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
    app.dependency_overrides[v1_routes.get_opportunity_store] = lambda: opp_store
    app.dependency_overrides[v1_routes.get_analytics_store] = lambda: analytics_store
    app.dependency_overrides[v1_routes.get_feedback_store] = lambda: feedback_store
    app.dependency_overrides[v1_routes.get_run_event_store] = lambda: run_store
    app.dependency_overrides[v1_routes.get_model_adapter] = lambda: model_adapter

    try:
        yield TestClient(app), opp_store, role_map
    finally:
        app.dependency_overrides.clear()


def test_migration_0007_enforces_enable_and_force_rls() -> None:
    assert MIGRATION_0007_PATH.exists(), "0007_v2_opportunities_rice.sql must exist."
    sql = MIGRATION_0007_PATH.read_text(encoding="utf-8")
    for table in (
        "public.opportunities",
        "public.opportunity_rice_scores",
        "public.opportunity_decisions",
    ):
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql


def test_deterministic_rice_calculator_math_bounds_and_needs_estimate() -> None:
    # Exact formula: (100 * 2.0 * 0.8) / 2.0 = 80.0
    scored = calculate_rice(
        RiceInput(reach=100.0, impact=2.0, confidence=0.8, effort=2.0, assumptions="Q4 estimate")
    )
    assert scored.estimation_status == "scored"
    assert scored.rice_score == 80.0
    assert scored.missing_inputs == []
    assert "80.0" in scored.explanation

    # Missing effort -> needs_estimate (never fabricated)
    incomplete = calculate_rice(
        RiceInput(reach=80.0, impact=2.0, confidence=0.7, effort=None)
    )
    assert incomplete.estimation_status == "needs_estimate"
    assert incomplete.rice_score is None
    assert "effort" in incomplete.missing_inputs

    # Invalid bounds raise RiceValidationError
    for bad_kwargs in (
        {"reach": 100.0, "impact": 2.0, "confidence": 0.8, "effort": 0.0},
        {"reach": 100.0, "impact": 2.0, "confidence": 0.8, "effort": -1.0},
        {"reach": -5.0, "impact": 2.0, "confidence": 0.8, "effort": 1.0},
        {"reach": 100.0, "impact": 0.0, "confidence": 0.8, "effort": 1.0},
        {"reach": 100.0, "impact": 3.5, "confidence": 0.8, "effort": 1.0},
        {"reach": 100.0, "impact": 2.0, "confidence": 1.2, "effort": 1.0},
        {"reach": 100.0, "impact": 2.0, "confidence": -0.1, "effort": 1.0},
    ):
        with pytest.raises(RiceValidationError):
            calculate_rice(RiceInput(**bad_kwargs))


def test_discover_score_revision_history_and_pm_decisions_flow(
    client_with_opportunities: Any,
) -> None:
    client, _store, _roles = client_with_opportunities
    headers = {"Authorization": "Bearer valid-token"}

    # 1. Discover opportunities
    disc = client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/discover",
        headers=headers,
        json={"focus_query": "enterprise churn and timeouts"},
    )
    assert disc.status_code == 201, disc.text
    created = disc.json()["opportunities"]
    assert len(created) == 2

    # Hallucinated ref must be stripped; unknown effort stays needs_estimate
    opp_needs_est = next(o for o in created if "Optimize Enterprise CSV" in o["title"])
    assert "HALLUCINATED_REF_999" not in opp_needs_est["supporting_evidence"]
    assert len(opp_needs_est["supporting_evidence"]) >= 1
    assert opp_needs_est["latest_score"]["estimation_status"] == "needs_estimate"
    assert opp_needs_est["latest_score"]["rice_score"] is None

    opp_scored = next(o for o in created if "Async Background Export" in o["title"])
    assert opp_scored["latest_score"]["rice_score"] == 80.0

    # 2. List ordered by rice_score DESC NULLS LAST -> scored (80.0) first, needs_estimate second
    lst = client.get(f"/api/v1/workspaces/{WS_A}/opportunities", headers=headers)
    assert lst.status_code == 200
    items = lst.json()["items"]
    assert items[0]["id"] == opp_scored["id"]
    assert items[1]["id"] == opp_needs_est["id"]

    # 3. Invalid RICE score (effort = 0) -> 422
    bad_score = client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/{opp_needs_est['id']}/scores",
        headers=headers,
        json={"reach": 80, "impact": 3.0, "confidence": 0.8, "effort": 0, "assumptions": "Zero effort"},
    )
    assert bad_score.status_code == 422

    # 4. Valid PM score revision -> (80 * 3.0 * 0.8) / 1.5 = 128.0 (retains prior agent_suggested draft!)
    good_score = client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/{opp_needs_est['id']}/scores",
        headers=headers,
        json={
            "reach": 80,
            "reach_unit": "enterprise_accounts",
            "reach_period": "quarter",
            "impact": 3.0,
            "confidence": 0.8,
            "effort": 1.5,
            "assumptions": "Eng sized query indexing at 1.5 person-months.",
        },
    )
    assert good_score.status_code == 201, good_score.text
    scored_detail = good_score.json()
    assert scored_detail["latest_score"]["rice_score"] == 128.0
    assert scored_detail["latest_score"]["source"] == "pm_manual"
    assert len(scored_detail["score_history"]) == 2

    # 5. Record PM decision (approved) -> updates status and logs actor_user_id + rationale
    dec = client.post(
        f"/api/v1/workspaces/{WS_A}/opportunities/{opp_needs_est['id']}/decisions",
        headers=headers,
        json={"decision": "approved", "rationale": "Highest RICE score and aligns with Q4 retention goal."},
    )
    assert dec.status_code == 201, dec.text
    dec_detail = dec.json()
    assert dec_detail["status"] == "approved"
    assert len(dec_detail["decision_history"]) == 1
    assert dec_detail["decision_history"][0]["actor_user_id"] == str(USER_ID)
    assert dec_detail["decision_history"][0]["decision"] == "approved"

    # 6. Cross-workspace detail lookup -> 404 OPPORTUNITY_NOT_FOUND
    cross = client.get(
        f"/api/v1/workspaces/{WS_B}/opportunities/{opp_needs_est['id']}",
        headers=headers,
    )
    assert cross.status_code == 404
    assert cross.json()["detail"]["code"] == "OPPORTUNITY_NOT_FOUND"


def test_opportunities_rbac_blocks_analyst_and_viewer_mutations(
    client_with_opportunities: Any,
) -> None:
    client, _store, role_map = client_with_opportunities
    headers = {"Authorization": "Bearer valid-token"}

    # Unauthenticated -> 401
    assert client.get(f"/api/v1/workspaces/{WS_A}/opportunities").status_code == 401

    # Analyst & Viewer can read (200), but receive 403 on discover / scores / decisions
    for read_only_role in ("analyst", "viewer"):
        role_map[(WS_A, USER_ID)] = read_only_role
        assert client.get(f"/api/v1/workspaces/{WS_A}/opportunities", headers=headers).status_code == 200
        resp_disc = client.post(
            f"/api/v1/workspaces/{WS_A}/opportunities/discover",
            headers=headers,
            json={},
        )
        assert resp_disc.status_code == 403
        assert resp_disc.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

        fake_id = uuid.uuid4()
        assert (
            client.post(
                f"/api/v1/workspaces/{WS_A}/opportunities/{fake_id}/scores",
                headers=headers,
                json={"reach": 10, "impact": 1.0, "confidence": 0.5, "effort": 1.0},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/workspaces/{WS_A}/opportunities/{fake_id}/decisions",
                headers=headers,
                json={"decision": "approved", "rationale": "test"},
            ).status_code
            == 403
        )
