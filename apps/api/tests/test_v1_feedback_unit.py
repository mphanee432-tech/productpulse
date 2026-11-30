"""Red-first offline unit tests for V1-S2 (M03 — Customer Intelligence).

Covers:
- GET /api/v1/workspaces/{workspace_id}/feedback pagination, filtering (q, category,
  sentiment, segment, provenance), total_count, has_more, source_ref / source_url
- GET /api/v1/workspaces/{workspace_id}/feedback/themes deterministic SQL-style
  aggregates (total_records, distinct_customers, records_without_customer_id,
  by_category, by_sentiment, by_segment with 'unavailable', by_provenance,
  top_feature_requests, counting_rules, limitations)
- Mixed synthetic TaskFlow (with customer_id) + real-world GitHub/CSV (NULL customer_id)
- RBAC (all active roles read; 401 unauth; 403 non-member) & cross-workspace isolation
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.feedback import FeedbackRecordSeed, InMemoryFeedbackStore
from app.main import app

USER_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WS_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_B = uuid.UUID("22222222-2222-4222-8222-222222222222")
CUST_1 = uuid.UUID("c1111111-1111-4111-8111-111111111111")
CUST_2 = uuid.UUID("c2222222-2222-4222-8222-222222222222")


@pytest.fixture()
def client_with_feedback() -> Any:
    store = InMemoryFeedbackStore()
    # Workspace A: 2 synthetic tickets from CUST_1, 1 synthetic ticket from CUST_2,
    # 1 real-world GitHub feature request (no customer_id, no segment),
    # 1 customer-uploaded CSV record (no customer_id, explicit segment + sentiment).
    store.seed_records(
        WS_A,
        [
            FeedbackRecordSeed(
                id=uuid.UUID("f0000001-0000-4000-8000-000000000001"),
                subject="Dashboard timeout on large projects",
                body="Enterprise board takes 12s to load after v2.4 update.",
                category="performance",
                severity="critical",
                sentiment="negative",
                segment="enterprise",
                provenance="synthetic",
                customer_id=CUST_1,
                customer_name="Acme Corp",
                created_at=datetime(2026, 11, 20, 10, 0, tzinfo=UTC),
            ),
            FeedbackRecordSeed(
                id=uuid.UUID("f0000002-0000-4000-8000-000000000002"),
                subject="Slow search filter in reporting",
                body="Same enterprise account reporting slow search latency.",
                category="performance",
                severity="high",
                sentiment="negative",
                segment="enterprise",
                provenance="synthetic",
                customer_id=CUST_1,
                customer_name="Acme Corp",
                created_at=datetime(2026, 11, 19, 10, 0, tzinfo=UTC),
            ),
            FeedbackRecordSeed(
                id=uuid.UUID("f0000003-0000-4000-8000-000000000003"),
                subject="Need SSO role mapping",
                body="Please add Okta group-to-role mapping for SMB teams.",
                category="feature_request",
                severity="medium",
                sentiment="neutral",
                segment="smb",
                provenance="synthetic",
                customer_id=CUST_2,
                customer_name="Beta Labs",
                created_at=datetime(2026, 11, 18, 10, 0, tzinfo=UTC),
            ),
            FeedbackRecordSeed(
                id=uuid.UUID("f0000004-0000-4000-8000-000000000004"),
                subject="CSV export for retention cohorts",
                body="GitHub issue #103 requesting one-click CSV export on retention.",
                category="feature_request",
                severity="medium",
                sentiment=None,
                segment=None,
                provenance="real_world",
                customer_id=None,
                customer_name=None,
                external_id="103",
                source_url="https://github.com/PostHog/posthog/issues/103",
                created_at=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
            ),
            FeedbackRecordSeed(
                id=uuid.UUID("f0000005-0000-4000-8000-000000000005"),
                subject="Love the investigation timeline",
                body="The live evidence stream saves our PM team hours every week.",
                category="ux",
                severity="low",
                sentiment="positive",
                segment="mid_market",
                provenance="customer_uploaded",
                customer_id=None,
                customer_name=None,
                external_id="fb-5",
                source_url="https://example.com/tickets/5",
                created_at=datetime(2026, 11, 22, 9, 0, tzinfo=UTC),
            ),
        ],
    )
    # Workspace B: isolated record that must NEVER appear in Workspace A
    store.seed_records(
        WS_B,
        [
            FeedbackRecordSeed(
                id=uuid.UUID("f0000099-0000-4000-8000-000000000099"),
                subject="Workspace B confidential billing bug",
                body="Secret tenant B record.",
                category="billing",
                severity="high",
                sentiment="negative",
                segment="enterprise",
                provenance="real_world",
                customer_id=None,
                customer_name=None,
                external_id="999",
                source_url="https://github.com/org/private/issues/999",
                created_at=datetime(2026, 11, 22, 15, 0, tzinfo=UTC),
            )
        ],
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
    app.dependency_overrides[v1_routes.get_feedback_store] = lambda: store

    try:
        yield TestClient(app), store, role_map
    finally:
        app.dependency_overrides.clear()


def test_feedback_list_pagination_filters_and_traceable_refs(
    client_with_feedback: Any,
) -> None:
    client, _store, _roles = client_with_feedback

    # Paginated unfiltered list (viewer role is allowed)
    resp = client.get(
        f"/api/v1/workspaces/{WS_A}/feedback?limit=2&offset=0",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["workspace_id"] == str(WS_A)
    assert data["total_count"] == 5
    assert data["limit"] == 2
    assert data["offset"] == 0
    assert data["has_more"] is True
    assert len(data["items"]) == 2
    # Ordered newest first -> fb-5 (Nov 22), then GitHub #103 (Nov 21)
    assert data["items"][0]["external_id"] == "fb-5"
    assert data["items"][0]["source_ref"] == "taskflow_support_tickets:f0000005-0000-4000-8000-000000000005"
    assert data["items"][1]["source_url"] == "https://github.com/PostHog/posthog/issues/103"
    assert data["items"][1]["segment"] == "unavailable"
    assert data["items"][1]["sentiment"] == "unclassified"

    # Multi-filter: keyword + provenance + category
    resp_q = client.get(
        f"/api/v1/workspaces/{WS_A}/feedback?q=retention&provenance=real_world&category=feature_request",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_q.status_code == 200
    q_data = resp_q.json()
    assert q_data["total_count"] == 1
    assert q_data["has_more"] is False
    assert q_data["items"][0]["external_id"] == "103"

    # Segment filter including 'unavailable'
    resp_seg = client.get(
        f"/api/v1/workspaces/{WS_A}/feedback?segment=unavailable",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_seg.status_code == 200
    assert resp_seg.json()["total_count"] == 1


def test_feedback_themes_distinguishes_records_vs_customers_and_null_metadata(
    client_with_feedback: Any,
) -> None:
    client, _store, _roles = client_with_feedback

    resp = client.get(
        f"/api/v1/workspaces/{WS_A}/feedback/themes",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp.status_code == 200, resp.text
    themes = resp.json()

    # 5 total records, only 2 distinct customer_ids (CUST_1 has 2 tickets, CUST_2 has 1),
    # and 2 records without customer_id (GitHub + CSV)
    assert themes["total_records"] == 5
    assert themes["distinct_customers"] == 2
    assert themes["records_without_customer_id"] == 2

    by_cat = {b["label"]: b for b in themes["by_category"]}
    assert by_cat["performance"]["record_count"] == 2
    assert by_cat["performance"]["distinct_customer_count"] == 1
    assert by_cat["feature_request"]["record_count"] == 2
    assert by_cat["feature_request"]["distinct_customer_count"] == 1

    by_seg = {b["label"]: b for b in themes["by_segment"]}
    assert by_seg["enterprise"]["record_count"] == 2
    assert by_seg["unavailable"]["record_count"] == 1
    assert by_seg["unavailable"]["distinct_customer_count"] == 0

    by_sent = {b["label"]: b for b in themes["by_sentiment"]}
    assert by_sent["negative"]["record_count"] == 2
    assert by_sent["unclassified"]["record_count"] == 1

    by_prov = {b["label"]: b for b in themes["by_provenance"]}
    assert by_prov["synthetic"]["record_count"] == 3
    assert by_prov["real_world"]["record_count"] == 1
    assert by_prov["customer_uploaded"]["record_count"] == 1

    assert len(themes["top_feature_requests"]) == 2
    assert len(themes["counting_rules"]) >= 2
    assert len(themes["limitations"]) >= 2


def test_feedback_endpoints_enforce_auth_rbac_and_tenant_isolation(
    client_with_feedback: Any,
) -> None:
    client, _store, role_map = client_with_feedback

    # Unauthenticated -> 401
    resp_unauth = client.get(f"/api/v1/workspaces/{WS_A}/feedback")
    assert resp_unauth.status_code == 401

    # Non-member of Workspace B -> 403 WORKSPACE_ACCESS_DENIED
    resp_forbidden = client.get(
        f"/api/v1/workspaces/{WS_B}/feedback/themes",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_forbidden.status_code == 403
    assert resp_forbidden.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    # Even when granted access to WS_B, WS_A never sees WS_B's record
    role_map[(WS_B, USER_ID)] = "admin"
    resp_a = client.get(
        f"/api/v1/workspaces/{WS_A}/feedback?q=confidential",
        headers={"Authorization": "Bearer valid-token"},
    )
    resp_b = client.get(
        f"/api/v1/workspaces/{WS_B}/feedback?q=confidential",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert resp_a.status_code == 200 and resp_a.json()["total_count"] == 0
    assert resp_b.status_code == 200 and resp_b.json()["total_count"] == 1
