"""Offline FastAPI TestClient unit tests for ProductPulse AI V0 `/api/v1/` routes."""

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
    AuthenticatedUser,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.main import create_app
from app.orchestration.investigation_state import InvestigationSynthesis, SupervisorPlan
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION, SeedSummary
from app.tools.governed_analytics import EvidenceItem


class _StubStructuredRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, _messages: Any) -> Any:
        return self._result


class _StubModelAdapter:
    def get_structured_model(self, pydantic_schema: type[Any]) -> _StubStructuredRunnable:
        if pydantic_schema is SupervisorPlan:
            return _StubStructuredRunnable(
                SupervisorPlan(
                    intent="enterprise_churn_investigation",
                    route="both",
                    analytics_focus="enterprise churn",
                    feedback_query="enterprise dashboard timeout",
                )
            )
        if pydantic_schema is InvestigationSynthesis:
            return _StubStructuredRunnable(
                InvestigationSynthesis(
                    executive_summary="Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17%.",
                    key_findings=["Enterprise churn rose from 3.80% in 2026-10 to 6.17% in 2026-11."],
                    hypotheses=["Reported dashboard timeouts may correlate with higher enterprise churn."],
                    recommended_actions=["Audit slow enterprise analytics queries."],
                    cited_evidence_ids=["ev_churn_2026-11", "ev_ticket_ticket-001"],
                    limitations=[],
                )
            )
        raise AssertionError(f"Unexpected schema: {pydantic_schema}")


class _StubEmbeddingAdapter:
    model_id = "gemini-embedding-2"
    dimensions = 1536

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0] + [0.0] * 1535 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 1535


_TEST_AUTH_HEADERS = {"Authorization": "Bearer test-admin-jwt"}


def _build_test_client() -> TestClient:
    app = create_app()
    test_user = AuthenticatedUser(user_id=uuid.uuid4(), email="admin@taskflow.test")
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
    app.dependency_overrides[get_jwt_verifier] = lambda: (lambda _token: test_user)
    app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: "admin")
    return TestClient(app, headers=_TEST_AUTH_HEADERS)


class TestV0ApiRoutesOffline:
    """Verify V0 FastAPI route contracts, CORS, idempotency, and evidence schemas offline."""

    def test_health_endpoint_and_cors_headers(self) -> None:
        client = _build_test_client()
        resp = client.get("/api/v1/health", headers={"Origin": "http://localhost:3000"})
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "ok",
            "service": "productpulse-api",
            "version": "0.1.0-v0",
        }
        assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

    def test_demo_seed_skips_reseed_when_already_populated(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_called = {"count": 0}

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
            "app.api.v1.routes.ensure_demo_workspace_membership", lambda *_a, **_kw: None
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

        def _fake_seed(*args: Any, **kwargs: Any) -> SeedSummary:
            seed_called["count"] += 1
            return SeedSummary(
                workspace_id=str(DEMO_WORKSPACE_ID),
                dataset_version=DEFAULT_DATASET_VERSION,
                customers_inserted=EXPECTED_DEMO_CUSTOMERS,
                subscriptions_inserted=535,
                usage_events_inserted=240,
                support_tickets_inserted=EXPECTED_DEMO_TICKETS,
                embeddings_populated=True,
            )

        monkeypatch.setattr("app.api.v1.routes.seed_taskflow_workspace", _fake_seed)

        client = _build_test_client()
        resp = client.post("/api/v1/demo/seed")
        assert resp.status_code == 200
        data = resp.json()
        assert data["workspace_id"] == str(DEMO_WORKSPACE_ID)
        assert data["already_seeded"] is True
        assert data["summary"]["embedded_tickets_count"] == EXPECTED_DEMO_TICKETS
        assert seed_called["count"] == 0

    def test_workspace_metrics_returns_kpi_and_trend_contract(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()
        churn_values = {
            ("2026-08", "enterprise"): 2.53,
            ("2026-09", "enterprise"): 3.80,
            ("2026-10", "enterprise"): 3.80,
            ("2026-11", "enterprise"): 6.17,
            ("2026-08", None): 3.01,
            ("2026-09", None): 3.76,
            ("2026-10", None): 3.76,
            ("2026-11", None): 5.15,
        }

        def _fake_churn(
            _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
        ) -> EvidenceItem:
            return EvidenceItem(
                evidence_id=f"ev_churn_{period}_{segment or 'all'}",
                source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}",
                dataset_version=dataset_version,
                metric="monthly_logo_churn_pct",
                value=churn_values[(period, segment)],
                unit="percent",
                period=period,
                segment=segment,
            )

        def _fake_mrr(
            _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
        ) -> EvidenceItem:
            val = 190000.0 if segment == "enterprise" else 218600.0
            return EvidenceItem(
                evidence_id=f"ev_mrr_{period}_{segment or 'all'}",
                source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}:status=active",
                dataset_version=dataset_version,
                metric="active_mrr_usd",
                value=val,
                unit="usd",
                period=period,
                segment=segment,
            )

        def _fake_seg_metrics(_db: str, _ws: Any, period: str, dataset_version: str = "taskflow_v1") -> list[EvidenceItem]:
            return [
                EvidenceItem(
                    evidence_id="ev_seg_ent_churn",
                    source_ref=f"taskflow_subscriptions:period={period}:segment=enterprise",
                    dataset_version=dataset_version,
                    metric="monthly_logo_churn_pct",
                    value=6.17,
                    unit="percent",
                    period=period,
                    segment="enterprise",
                )
            ]

        def _fake_feedback(
            _db: str,
            _ws: Any,
            category: str | None = None,
            segment: str | None = None,
            dataset_version: str = "taskflow_v1",
        ) -> EvidenceItem:
            val = 36 if category == "performance" else 85
            return EvidenceItem(
                evidence_id=f"ev_fb_{category or 'all'}",
                source_ref=f"taskflow_support_tickets:category={category or 'all'}:segment={segment or 'all'}",
                dataset_version=dataset_version,
                metric="support_ticket_count",
                value=val,
                unit="count",
                segment=segment,
            )

        monkeypatch.setattr("app.api.v1.routes.get_monthly_churn", _fake_churn)
        monkeypatch.setattr("app.api.v1.routes.get_mrr", _fake_mrr)
        monkeypatch.setattr("app.api.v1.routes.get_segment_metrics", _fake_seg_metrics)
        monkeypatch.setattr("app.api.v1.routes.get_feedback_counts", _fake_feedback)

        client = _build_test_client()
        resp = client.get(f"/api/v1/workspaces/{ws}/metrics")
        assert resp.status_code == 200
        data = resp.json()
        assert data["workspace_id"] == str(ws)
        assert data["provenance"] == "synthetic"
        assert len(data["churn_trend"]) == 4
        assert data["kpis"]["enterprise_churn_nov_pct"] == 6.17
        assert data["kpis"]["enterprise_mrr_nov_usd"] == 190000.0
        assert data["kpis"]["enterprise_performance_tickets"] == 36

    def test_v0_investigation_returns_metrics_and_rag_citations(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_monthly_churn",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id=f"ev_churn_{period}",
                source_ref=f"taskflow_subscriptions:period={period}:segment={segment}",
                dataset_version=dataset_version,
                metric="monthly_logo_churn_pct",
                value=6.17 if period == "2026-11" else 3.80,
                unit="percent",
                period=period,
                segment=segment,
            ),
        )
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_mrr",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_mrr_nov",
                source_ref=f"taskflow_subscriptions:period={period}:segment={segment}:status=active",
                dataset_version=dataset_version,
                metric="active_mrr_usd",
                value=190000.0,
                unit="usd",
                period=period,
                segment=segment,
            ),
        )
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_segment_metrics",
            lambda _db, _ws, period, dataset_version="taskflow_v1": [],
        )
        monkeypatch.setattr(
            "app.tools.governed_analytics.get_feedback_counts",
            lambda _db, _ws, category=None, segment=None, dataset_version="taskflow_v1": EvidenceItem(
                evidence_id="ev_fb_perf",
                source_ref=f"taskflow_support_tickets:category={category}:segment={segment}",
                dataset_version=dataset_version,
                metric="support_ticket_count",
                value=36,
                unit="count",
                segment=segment,
            ),
        )
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda _db, **kwargs: [
                RetrievedEvidence(
                    ticket_id="ticket-001",
                    subject="Enterprise analytics dashboard query timeout after 30 seconds",
                    excerpt="Reporting queries are timing out during peak hours.",
                    category="performance",
                    severity="critical",
                    segment="enterprise",
                    rrf_score=0.032787,
                    vector_rank=1,
                    fts_rank=1,
                    source_ref="taskflow_support_tickets:ticket-001",
                    dataset_version=DEFAULT_DATASET_VERSION,
                )
            ],
        )

        client = _build_test_client()
        resp = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0",
            json={"query": "Why has enterprise customer churn increased?", "top_k": 6},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["thread_id"].startswith("v0-inv-")
        assert data["status"] == "COMPLETED"
        assert data["route"] == "both"
        assert "supervisor" in data["agents_executed"]
        assert "analytics_agent" in data["agents_executed"]
        assert "feedback_agent" in data["agents_executed"]
        assert data["validation_passed"] is True
        assert data["provenance"] == "synthetic"
        assert data["synthesis"]["cited_evidence_ids"] == ["ev_churn_2026-11", "ev_ticket_ticket-001"]
        assert len(data["metrics_evidence"]) == 4
        assert len(data["feedback_evidence"]) == 1
        assert data["feedback_evidence"][0]["source_ref"] == "taskflow_support_tickets:ticket-001"
        assert any("correlation does not prove causation" in item for item in data["limitations"])

    def test_v0_investigation_rejects_short_query(self) -> None:
        ws = uuid.uuid4()
        client = _build_test_client()
        resp = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0",
            json={"query": "hi"},
        )
        assert resp.status_code == 422
