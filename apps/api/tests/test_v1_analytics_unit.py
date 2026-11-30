"""Red-first offline unit tests for V1-S3 (M04 — Product Analytics).

Covers:
- GET /api/v1/workspaces/{workspace_id}/analytics deterministic MRR, ARR (MRR * 12),
  logo_churn_pct, customer_retention_pct (100 - logo_churn_pct), monthly trends,
  segment comparison, feature adoption, and onboarding/usage funnel
- Zero-denominator safety (percentage/rate fields return None with explicit limitations,
  never 0.0 or ZeroDivisionError)
- Public / feedback-only workspace returns has_business_metrics=False and zero fabricated numbers
- Versioned Governed Metric Dictionary (v1.0) attributes
- RBAC (all active roles read; 401 unauth; 403 non-member) & cross-workspace isolation
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.analytics import (
    AnalyticsCustomerSeed,
    AnalyticsSubscriptionSeed,
    AnalyticsUsageEventSeed,
    InMemoryAnalyticsStore,
)
from app.main import app

USER_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WS_TASKFLOW = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_PUBLIC = uuid.UUID("22222222-2222-4222-8222-222222222222")
WS_ZERO_DENOM = uuid.UUID("33333333-3333-4333-8333-333333333333")


@pytest.fixture()
def client_with_analytics() -> Any:
    store = InMemoryAnalyticsStore()

    c1 = uuid.UUID("c0000001-0000-4000-8000-000000000001")
    c2 = uuid.UUID("c0000002-0000-4000-8000-000000000002")
    c3 = uuid.UUID("c0000003-0000-4000-8000-000000000003")
    c4 = uuid.UUID("c0000004-0000-4000-8000-000000000004")

    # Workspace 1: Deterministic multi-month, multi-segment dataset
    store.seed_workspace(
        WS_TASKFLOW,
        customers=[
            AnalyticsCustomerSeed(id=c1, segment="enterprise"),
            AnalyticsCustomerSeed(id=c2, segment="enterprise"),
            AnalyticsCustomerSeed(id=c3, segment="mid_market"),
            AnalyticsCustomerSeed(id=c4, segment="smb"),
        ],
        subscriptions=[
            # 2026-10: 4 active, 0 churned -> MRR = 2500+2500+800+200 = 6000
            AnalyticsSubscriptionSeed(customer_id=c1, period_month="2026-10", monthly_mrr=Decimal("2500.00"), status="active"),
            AnalyticsSubscriptionSeed(customer_id=c2, period_month="2026-10", monthly_mrr=Decimal("2500.00"), status="active"),
            AnalyticsSubscriptionSeed(customer_id=c3, period_month="2026-10", monthly_mrr=Decimal("800.00"), status="active"),
            AnalyticsSubscriptionSeed(customer_id=c4, period_month="2026-10", monthly_mrr=Decimal("200.00"), status="active"),
            # 2026-11: c2 churned (enterprise 1/2 = 50%), 3 active -> MRR = 2500+800+200 = 3500
            AnalyticsSubscriptionSeed(customer_id=c1, period_month="2026-11", monthly_mrr=Decimal("2500.00"), status="active"),
            AnalyticsSubscriptionSeed(customer_id=c2, period_month="2026-11", monthly_mrr=Decimal("2500.00"), status="churned"),
            AnalyticsSubscriptionSeed(customer_id=c3, period_month="2026-11", monthly_mrr=Decimal("800.00"), status="active"),
            AnalyticsSubscriptionSeed(customer_id=c4, period_month="2026-11", monthly_mrr=Decimal("200.00"), status="active"),
        ],
        usage_events=[
            AnalyticsUsageEventSeed(customer_id=c1, event_name="dashboard_loaded"),
            AnalyticsUsageEventSeed(customer_id=c1, event_name="workflow_created"),
            AnalyticsUsageEventSeed(customer_id=c1, event_name="report_exported"),
            AnalyticsUsageEventSeed(customer_id=c2, event_name="dashboard_loaded"),
            AnalyticsUsageEventSeed(customer_id=c2, event_name="export_timeout_error"),
            AnalyticsUsageEventSeed(customer_id=c3, event_name="dashboard_loaded"),
            AnalyticsUsageEventSeed(customer_id=c3, event_name="api_query_executed"),
        ],
    )

    # Workspace 3: Zero-denominator period edge case (has 1 customer but 0 subscriptions in 2026-11)
    store.seed_workspace(
        WS_ZERO_DENOM,
        customers=[AnalyticsCustomerSeed(id=c1, segment="enterprise")],
        subscriptions=[],
        usage_events=[],
    )

    role_map: dict[tuple[uuid.UUID, uuid.UUID], str] = {
        (WS_TASKFLOW, USER_ID): "viewer",
        (WS_PUBLIC, USER_ID): "admin",
        (WS_ZERO_DENOM, USER_ID): "analyst",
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
    app.dependency_overrides[v1_routes.get_analytics_store] = lambda: store

    try:
        yield TestClient(app), store, role_map
    finally:
        app.dependency_overrides.clear()


def test_analytics_returns_deterministic_kpis_trends_segments_adoption_and_funnel(
    client_with_analytics: Any,
) -> None:
    client, _store, _roles = client_with_analytics

    resp = client.get(
        f"/api/v1/workspaces/{WS_TASKFLOW}/analytics",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["workspace_id"] == str(WS_TASKFLOW)
    assert data["has_business_metrics"] is True
    assert data["selected_period"] == "2026-11"
    assert data["available_periods"] == ["2026-10", "2026-11"]

    # Headline KPIs (2026-11): 3 active, MRR=3500, ARR=42000, churn=1/4=25.0%, retention=75.0%
    kpis = data["kpis"]
    assert kpis["active_accounts"] == 3
    assert kpis["mrr"] == 3500.0
    assert kpis["arr"] == 42000.0
    assert kpis["logo_churn_pct"] == 25.0
    assert kpis["customer_retention_pct"] == 75.0
    # MoM MRR delta: (3500 - 6000) / 6000 = -41.67%
    assert kpis["mrr_delta_pct"] == -41.67

    # Monthly trends
    assert len(data["monthly_trends"]) == 2
    assert data["monthly_trends"][0]["period_month"] == "2026-10"
    assert data["monthly_trends"][1]["enterprise_churn_pct"] == 50.0

    # Segment comparison
    seg_map = {s["segment"]: s for s in data["segment_comparison"]}
    assert seg_map["enterprise"]["active_accounts"] == 1
    assert seg_map["enterprise"]["mrr"] == 2500.0
    assert seg_map["enterprise"]["arr"] == 30000.0
    assert seg_map["enterprise"]["logo_churn_pct"] == 50.0
    assert seg_map["enterprise"]["customer_retention_pct"] == 50.0

    # Feature adoption (eligible_customers = 4)
    adopt_map = {f["event_name"]: f for f in data["feature_adoption"]}
    assert adopt_map["dashboard_loaded"]["distinct_customers"] == 3
    assert adopt_map["dashboard_loaded"]["adoption_pct"] == 75.0
    assert adopt_map["export_timeout_error"]["is_error_event"] is True

    # Funnel stages
    assert len(data["funnel_stages"]) >= 4
    assert data["funnel_stages"][0]["customer_count"] == 4
    assert data["funnel_stages"][0]["conversion_from_start_pct"] == 100.0

    # Versioned Governed Metric Dictionary (v1)
    metric_ids = {m["metric_id"] for m in data["metric_definitions"]}
    assert {"mrr", "arr", "logo_churn", "customer_retention", "feature_adoption", "funnel_conversion"} <= metric_ids
    for m in data["metric_definitions"]:
        assert m["version"] == "1.0"
        assert m["formula"]
        assert m["numerator"]
        assert m["denominator"]
        assert m["grain"]
        assert m["missing_data_behaviour"]


def test_analytics_handles_public_empty_workspace_and_zero_denominators(
    client_with_analytics: Any,
) -> None:
    client, _store, _roles = client_with_analytics

    # Public/empty workspace -> has_business_metrics=False, no fabricated numbers
    resp_pub = client.get(
        f"/api/v1/workspaces/{WS_PUBLIC}/analytics",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_pub.status_code == 200, resp_pub.text
    pub = resp_pub.json()
    assert pub["has_business_metrics"] is False
    assert pub["kpis"]["mrr"] is None
    assert pub["kpis"]["arr"] is None
    assert pub["kpis"]["logo_churn_pct"] is None
    assert pub["kpis"]["customer_retention_pct"] is None
    assert pub["monthly_trends"] == []
    assert pub["segment_comparison"] == []
    assert len(pub["metric_definitions"]) >= 6
    assert any("unavailable" in lim.lower() or "not available" in lim.lower() for lim in pub["limitations"])

    # Zero-denominator subscription period -> None percentages, never 0.0 or ZeroDivisionError
    resp_zero = client.get(
        f"/api/v1/workspaces/{WS_ZERO_DENOM}/analytics?period_month=2026-11",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_zero.status_code == 200, resp_zero.text
    z = resp_zero.json()
    assert z["kpis"]["logo_churn_pct"] is None
    assert z["kpis"]["customer_retention_pct"] is None
    assert z["kpis"]["mrr_delta_pct"] is None


def test_analytics_enforces_auth_rbac_and_tenant_isolation(
    client_with_analytics: Any,
) -> None:
    client, _store, role_map = client_with_analytics

    # Unauthenticated -> 401
    resp_unauth = client.get(f"/api/v1/workspaces/{WS_TASKFLOW}/analytics")
    assert resp_unauth.status_code == 401

    # Non-member -> 403 WORKSPACE_ACCESS_DENIED
    other_ws = uuid.uuid4()
    resp_forbidden = client.get(
        f"/api/v1/workspaces/{other_ws}/analytics",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_forbidden.status_code == 403
    assert resp_forbidden.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    # Segment filter works and stays isolated to WS_TASKFLOW
    role_map[(WS_TASKFLOW, USER_ID)] = "pm"
    resp_seg = client.get(
        f"/api/v1/workspaces/{WS_TASKFLOW}/analytics?segment=enterprise",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_seg.status_code == 200
    assert resp_seg.json()["kpis"]["mrr"] == 2500.0
    assert resp_seg.json()["kpis"]["logo_churn_pct"] == 50.0
