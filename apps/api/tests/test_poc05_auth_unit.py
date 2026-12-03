"""Offline unit tests for POC-05 (Supabase Auth JWT + Workspace Membership & RBAC)."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.v1.routes import (
    DEMO_WORKSPACE_ID,
    EXPECTED_DEMO_CUSTOMERS,
    EXPECTED_DEMO_TICKETS,
    get_checkpoint_database_url,
    get_database_url,
    get_embedding_adapter,
    get_model_adapter,
)
from app.api.v1.schemas import DemoSeedSummary
from app.core.auth import (
    AUTH_REQUIRED_CODE,
    WORKSPACE_ACCESS_DENIED_CODE,
    AuthenticatedUser,
    AuthenticationError,
    get_jwt_verifier,
    get_membership_lookup,
    load_auth_migration_sql,
)
from app.main import create_app
from app.orchestration.investigation_state import InvestigationSynthesis, SupervisorPlan
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.governed_analytics import EvidenceItem


class _StubModelAdapter:
    last_metadata = None

    def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
        class _Runnable:
            def invoke(self, _messages: Any) -> Any:
                if pydantic_schema is SupervisorPlan:
                    return SupervisorPlan(intent="churn", route="both")
                return InvestigationSynthesis(
                    executive_summary="Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17%.",
                    key_findings=["Observed 6.17% churn."],
                    hypotheses=["Timeouts may correlate with churn."],
                    recommended_actions=["Profile queries."],
                    cited_evidence_ids=["ev_churn_2026-11"],
                    limitations=[],
                )

        return _Runnable()


class _StubEmbeddingAdapter:
    model_id = "gemini-embedding-2"
    dimensions = 1536

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0] + [0.0] * 1535 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 1535


def _build_auth_test_client(
    *,
    valid_tokens: dict[str, AuthenticatedUser],
    memberships: dict[tuple[uuid.UUID, uuid.UUID], str],
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_database_url] = lambda: "postgresql://u:p@localhost:5432/test"
    app.dependency_overrides[get_checkpoint_database_url] = (
        lambda: "postgresql://u:p@localhost:5432/test"
    )
    app.dependency_overrides[get_model_adapter] = lambda: _StubModelAdapter()
    app.dependency_overrides[get_embedding_adapter] = lambda: _StubEmbeddingAdapter()
    from app.api.v1.routes import get_governance_store, get_run_event_store
    from app.db.governance import InMemoryGovernanceStore
    from app.db.run_events import InMemoryRunEventStore

    store = InMemoryRunEventStore()
    gov_store = InMemoryGovernanceStore()
    app.dependency_overrides[get_run_event_store] = lambda: store
    app.dependency_overrides[get_governance_store] = lambda: gov_store

    def _fake_verify(token: str) -> AuthenticatedUser:
        if token not in valid_tokens:
            raise AuthenticationError("Invalid or expired token.")
        return valid_tokens[token]

    def _fake_membership_lookup(
        _db_url: str,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> str | None:
        return memberships.get((workspace_id, user_id))

    app.dependency_overrides[get_jwt_verifier] = lambda: _fake_verify
    app.dependency_overrides[get_membership_lookup] = lambda: _fake_membership_lookup
    return TestClient(app)


class TestPoc05AuthMigrationAndRbac:
    """Verify 0003 SQL RLS migration, JWT verification (401), membership & RBAC (403)."""

    def test_migration_0003_enforces_enable_and_force_rls_on_auth_tables(self) -> None:
        sql = load_auth_migration_sql()
        for table in ("public.workspaces", "public.workspace_memberships"):
            assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
            assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
            assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql
            assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO productpulse_rls_poc;" in sql
        assert "NULLIF(current_setting('app.current_workspace_id', true), '')::uuid" in sql

    def test_health_remains_public_without_bearer_token(self) -> None:
        client = _build_auth_test_client(valid_tokens={}, memberships={})
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_missing_or_invalid_jwt_returns_401_auth_required(self) -> None:
        ws = uuid.uuid4()
        client = _build_auth_test_client(valid_tokens={}, memberships={})

        for method, path, payload in (
            ("GET", f"/api/v1/workspaces/{ws}/metrics", None),
            ("POST", f"/api/v1/workspaces/{ws}/investigations/v0", {"query": "Why did churn rise?"}),
            ("POST", "/api/v1/demo/seed", None),
        ):
            # Missing header
            resp_missing = client.request(method, path, json=payload)
            assert resp_missing.status_code == 401
            assert resp_missing.json()["detail"]["code"] == AUTH_REQUIRED_CODE

            # Invalid token
            resp_bad = client.request(
                method,
                path,
                json=payload,
                headers={"Authorization": "Bearer expired-or-fake-jwt"},
            )
            assert resp_bad.status_code == 401
            assert resp_bad.json()["detail"]["code"] == AUTH_REQUIRED_CODE

    def test_non_member_returns_403_workspace_access_denied(self) -> None:
        user_id = uuid.uuid4()
        ws_allowed = uuid.uuid4()
        ws_other = uuid.uuid4()
        user = AuthenticatedUser(user_id=user_id, email="pm@taskflow.test")

        client = _build_auth_test_client(
            valid_tokens={"valid-jwt": user},
            memberships={(ws_allowed, user_id): "pm"},
        )

        resp = client.get(
            f"/api/v1/workspaces/{ws_other}/metrics",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert resp.status_code == 403
        assert resp.json()["detail"]["code"] == WORKSPACE_ACCESS_DENIED_CODE

    def test_viewer_can_read_metrics_but_cannot_run_investigations(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user_id = uuid.uuid4()
        ws = uuid.uuid4()
        viewer = AuthenticatedUser(user_id=user_id, email="viewer@taskflow.test")

        monkeypatch.setattr(
            "app.api.v1.routes.get_monthly_churn",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id=f"ev_churn_{period}",
                source_ref=f"taskflow_subscriptions:period={period}",
                dataset_version=dataset_version,
                metric="monthly_logo_churn_pct",
                value=6.17,
                unit="percent",
                period=period,
                segment=segment,
            ),
        )
        monkeypatch.setattr(
            "app.api.v1.routes.get_mrr",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_mrr",
                source_ref="taskflow_subscriptions:mrr",
                dataset_version=dataset_version,
                metric="active_mrr_usd",
                value=190000.0,
                unit="usd",
                period=period,
                segment=segment,
            ),
        )
        monkeypatch.setattr("app.api.v1.routes.get_segment_metrics", lambda *_a, **_kw: [])
        monkeypatch.setattr(
            "app.api.v1.routes.get_feedback_counts",
            lambda _db, _ws, category=None, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_fb",
                source_ref="taskflow_support_tickets:count",
                dataset_version=dataset_version,
                metric="support_ticket_count",
                value=36,
                unit="count",
                segment=segment,
            ),
        )

        client = _build_auth_test_client(
            valid_tokens={"viewer-jwt": viewer},
            memberships={(ws, user_id): "viewer"},
        )

        # Viewer CAN read workspace metrics (200)
        resp_metrics = client.get(
            f"/api/v1/workspaces/{ws}/metrics",
            headers={"Authorization": "Bearer viewer-jwt"},
        )
        assert resp_metrics.status_code == 200

        # Viewer CANNOT run investigations (403 WORKSPACE_ACCESS_DENIED)
        resp_inv = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0",
            json={"query": "Why has enterprise customer churn increased?"},
            headers={"Authorization": "Bearer viewer-jwt"},
        )
        assert resp_inv.status_code == 403
        assert resp_inv.json()["detail"]["code"] == WORKSPACE_ACCESS_DENIED_CODE

    def test_authorized_analyst_succeeds_and_demo_seed_enrolls_authenticated_user(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user_id = uuid.uuid4()
        ws = uuid.uuid4()
        analyst = AuthenticatedUser(user_id=user_id, email="analyst@taskflow.test")
        enrolled_calls: list[tuple[uuid.UUID, uuid.UUID, str]] = []

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)
        monkeypatch.setattr("app.api.v1.routes.apply_rls_poc_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_taskflow_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_auth_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_investigation_events_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_workspace_listing_rls_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_data_ingestion_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_v2_opportunities_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_v2_competitors_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_v3_artifacts_migration", lambda _: None)
        monkeypatch.setattr("app.api.v1.routes.apply_v3_governance_migration", lambda _: None)
        monkeypatch.setattr(
            "app.api.v1.routes.apply_v3_discovery_roadmap_migration", lambda _: None
        )
        monkeypatch.setattr("app.api.v1.routes.apply_v4_github_execution_migration", lambda _: None)
        monkeypatch.setattr(
            "app.api.v1.routes.ensure_demo_workspace_membership",
            lambda _db, *, workspace_id, user_id, role="admin": enrolled_calls.append(
                (workspace_id, user_id, role)
            ),
        )
        monkeypatch.setattr(
            "app.api.v1.routes._inspect_seeded_workspace",
            lambda _db, _ws, _ver: DemoSeedSummary(
                customers_count=EXPECTED_DEMO_CUSTOMERS,
                support_tickets_count=EXPECTED_DEMO_TICKETS,
                embedded_tickets_count=EXPECTED_DEMO_TICKETS,
                embeddings_populated=True,
            ),
        )
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_monthly_churn",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id=f"ev_churn_{period}",
                source_ref=f"taskflow_subscriptions:period={period}",
                dataset_version=dataset_version,
                metric="monthly_logo_churn_pct",
                value=6.17 if period == "2026-11" else 3.80,
                unit="percent",
                period=period,
                segment=segment,
                sample_size=81,
            ),
        )
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_mrr",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_mrr",
                source_ref="taskflow_subscriptions:mrr",
                dataset_version=dataset_version,
                metric="active_mrr_usd",
                value=190000.0,
                unit="usd",
                period=period,
                segment=segment,
                sample_size=76,
            ),
        )
        monkeypatch.setattr("app.tools.governed_analytics.get_segment_metrics", lambda *_a, **_kw: [])
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_feedback_counts",
            lambda _db, _ws, category=None, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_fb",
                source_ref="taskflow_support_tickets:count",
                dataset_version=dataset_version,
                metric="support_ticket_count",
                value=36,
                unit="count",
                segment=segment,
                sample_size=36,
            ),
        )
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda _db, **_kw: [
                RetrievedEvidence(
                    ticket_id="t-1",
                    subject="Dashboard timeout",
                    excerpt="Slow queries.",
                    category="performance",
                    severity="critical",
                    segment="enterprise",
                    rrf_score=0.032,
                    vector_rank=1,
                    fts_rank=1,
                    source_ref="taskflow_support_tickets:t-1",
                    dataset_version=DEFAULT_DATASET_VERSION,
                )
            ],
        )

        client = _build_auth_test_client(
            valid_tokens={"analyst-jwt": analyst},
            memberships={(ws, user_id): "analyst"},
        )

        # Analyst can run investigation (200)
        resp_inv = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0",
            json={"query": "Why has enterprise customer churn increased?"},
            headers={"Authorization": "Bearer analyst-jwt"},
        )
        assert resp_inv.status_code == 200
        assert resp_inv.json()["outcome"] == "COMPLETED"

        # Authenticated demo seed auto-enrolls user as admin of DEMO_WORKSPACE_ID
        resp_seed = client.post(
            "/api/v1/demo/seed",
            headers={"Authorization": "Bearer analyst-jwt"},
        )
        assert resp_seed.status_code == 200
        assert enrolled_calls == [(DEMO_WORKSPACE_ID, user_id, "admin")]


class TestJwtVerificationCacheAndResilience:
    """Verify TTL caching, 401 non-caching, TTL expiry, and 503 separation."""

    def test_invalid_token_returns_401_and_is_never_cached(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.core.auth import clear_jwt_verification_cache, verify_supabase_jwt

        clear_jwt_verification_cache()
        calls = {"count": 0}

        def _fake_get(*_args: Any, **_kwargs: Any) -> Any:
            calls["count"] += 1

            class _Resp:
                status_code = 401

                def json(self) -> dict[str, Any]:
                    return {"error": "invalid_jwt"}

            return _Resp()

        monkeypatch.setattr("app.core.auth.httpx.get", _fake_get)

        for _ in range(2):
            with pytest.raises(AuthenticationError):
                verify_supabase_jwt(
                    "bad-token",
                    supabase_url="https://demo.supabase.co",
                    publishable_key="sb_publishable_test",
                )
        assert calls["count"] == 2

    def test_valid_token_cache_hit_and_ttl_expiry_reverification(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.core.auth import clear_jwt_verification_cache, verify_supabase_jwt

        clear_jwt_verification_cache()
        uid = uuid.uuid4()
        calls = {"count": 0}
        now = {"t": 100.0}

        def _fake_get(*_args: Any, **_kwargs: Any) -> Any:
            calls["count"] += 1

            class _Resp:
                status_code = 200

                def json(self) -> dict[str, Any]:
                    return {"id": str(uid), "email": "demo@productpulse.local"}

            return _Resp()

        monkeypatch.setattr("app.core.auth.httpx.get", _fake_get)

        # First call hits upstream
        user1 = verify_supabase_jwt(
            "valid-jwt-token",
            supabase_url="https://demo.supabase.co",
            publishable_key="sb_publishable_test",
            cache_ttl_seconds=30.0,
            clock_fn=lambda: now["t"],
        )
        assert user1.user_id == uid
        assert calls["count"] == 1

        # Second call within 30s TTL hits cache (zero extra upstream calls)
        now["t"] = 120.0
        user2 = verify_supabase_jwt(
            "valid-jwt-token",
            supabase_url="https://demo.supabase.co",
            publishable_key="sb_publishable_test",
            cache_ttl_seconds=30.0,
            clock_fn=lambda: now["t"],
        )
        assert user2.user_id == uid
        assert calls["count"] == 1

        # After TTL expires (>= 130.0), upstream is re-verified
        now["t"] = 131.0
        user3 = verify_supabase_jwt(
            "valid-jwt-token",
            supabase_url="https://demo.supabase.co",
            publishable_key="sb_publishable_test",
            cache_ttl_seconds=30.0,
            clock_fn=lambda: now["t"],
        )
        assert user3.user_id == uid
        assert calls["count"] == 2
        clear_jwt_verification_cache()

    def test_transient_timeout_retries_once_and_maps_persistent_outage_to_503(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import httpx

        from app.core.auth import (
            AUTH_SERVICE_UNAVAILABLE_CODE,
            AuthServiceUnavailableError,
            clear_jwt_verification_cache,
            verify_supabase_jwt,
        )

        clear_jwt_verification_cache()
        attempts = {"count": 0}

        def _always_timeout(*_args: Any, **_kwargs: Any) -> Any:
            attempts["count"] += 1
            raise httpx.ReadTimeout("timed out")

        monkeypatch.setattr("app.core.auth.httpx.get", _always_timeout)

        with pytest.raises(AuthServiceUnavailableError):
            verify_supabase_jwt(
                "transient-jwt",
                supabase_url="https://demo.supabase.co",
                publishable_key="sb_publishable_test",
                sleep_fn=lambda _s: None,
            )
        # 1 initial attempt + 1 bounded retry = 2
        assert attempts["count"] == 2

        # Verify FastAPI maps AuthServiceUnavailableError to 503 (NOT 401 AUTH_REQUIRED)
        from app.main import app as fastapi_app

        ws = uuid.uuid4()

        def _failing_verifier(_token: str) -> AuthenticatedUser:
            raise AuthServiceUnavailableError("Supabase Auth timed out")

        fastapi_app.dependency_overrides[get_jwt_verifier] = lambda: _failing_verifier
        fastapi_app.dependency_overrides[get_database_url] = lambda: "postgresql://stub/db"
        try:
            client = TestClient(fastapi_app)
            resp = client.get(
                f"/api/v1/workspaces/{ws}",
                headers={"Authorization": "Bearer transient-jwt"},
            )
            assert resp.status_code == 503
            assert resp.json()["detail"]["code"] == AUTH_SERVICE_UNAVAILABLE_CODE
        finally:
            fastapi_app.dependency_overrides.clear()
