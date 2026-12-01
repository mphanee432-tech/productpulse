"""Offline unit tests for Phase 1 Product Runtime Harness (ToolResult & ExecutionTraceSummary)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api.v1.routes import (
    get_checkpoint_database_url,
    get_database_url,
    get_embedding_adapter,
    get_model_adapter,
)
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.integrations.embeddings.gemini_embedding import EmbeddingAdapterError
from app.main import create_app
from app.orchestration.investigation_state import InvestigationSynthesis, SupervisorPlan
from app.retrieval.hybrid_rag import RetrievedEvidence, run_hybrid_search_tool
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.contracts import ToolResult
from app.tools.governed_analytics import (
    EvidenceItem,
    run_feedback_counts_tool,
    run_monthly_churn_tool,
    run_mrr_tool,
    run_segment_metrics_tool,
)


class _StubStructuredRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, _messages: Any) -> Any:
        return self._result


class _StubModelAdapter:
    def __init__(self) -> None:
        self.last_metadata = None

    def get_structured_model(self, pydantic_schema: type[Any]) -> _StubStructuredRunnable:
        if pydantic_schema is SupervisorPlan:
            return _StubStructuredRunnable(
                SupervisorPlan(
                    intent="enterprise_churn_investigation",
                    route="both",
                    analytics_focus="enterprise churn",
                    feedback_query="dashboard timeout",
                )
            )
        if pydantic_schema is InvestigationSynthesis:
            return _StubStructuredRunnable(
                InvestigationSynthesis(
                    executive_summary="Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17%.",
                    key_findings=["Observed 6.17% churn in 2026-11."],
                    hypotheses=["Reported timeouts may correlate with higher churn."],
                    recommended_actions=["Profile slow enterprise dashboard queries."],
                    cited_evidence_ids=["ev_churn_2026-11", "ev_ticket_t-1"],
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


class TestTypedToolContracts:
    """Verify governed analytics and Hybrid RAG wrappers return typed ToolResult states."""

    def test_analytics_tools_return_typed_error_on_invalid_input_without_raising(self) -> None:
        ws = uuid.uuid4()
        res = run_monthly_churn_tool(
            "postgresql://u:p@localhost:5432/db",
            ws,
            "2026-11; DROP TABLE users",
            segment="enterprise",
        )
        assert isinstance(res, ToolResult)
        assert res.tool_name == "get_monthly_churn"
        assert res.status == "error"
        assert res.data is None
        assert res.error_code == "INVALID_PARAMETER"
        assert res.retryable is False
        assert res.cost_of_undo_tier == "tier_1_read_only"
        assert res.latency_ms >= 0.0

    def test_analytics_tools_return_empty_and_retryable_db_error_states(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()

        class _EmptyCursor:
            def execute(self, sql: str, params: Any = None) -> None:
                return None

            def fetchone(self) -> dict[str, Any]:
                return {"total_accounts": 0, "churned_accounts": 0, "active_accounts": 0, "active_mrr": 0, "ticket_count": 0}

            def fetchall(self) -> list[dict[str, Any]]:
                return []

        @contextmanager
        def _fake_empty_cursor(_url: str, *, workspace_id: Any) -> Iterator[_EmptyCursor]:
            yield _EmptyCursor()

        monkeypatch.setattr("app.tools.governed_analytics.tenant_scoped_cursor", _fake_empty_cursor)

        churn_empty = run_monthly_churn_tool("postgresql://u:p@h:5432/db", ws, "2026-11")
        mrr_empty = run_mrr_tool("postgresql://u:p@h:5432/db", ws, "2026-11")
        seg_empty = run_segment_metrics_tool("postgresql://u:p@h:5432/db", ws, "2026-11")
        fb_empty = run_feedback_counts_tool("postgresql://u:p@h:5432/db", ws)

        assert churn_empty.status == "empty"
        assert mrr_empty.status == "empty"
        assert seg_empty.status == "empty"
        assert fb_empty.status == "empty"

        # Simulate DB OperationalError -> typed retryable error, never unhandled exception
        @contextmanager
        def _failing_cursor(_url: str, *, workspace_id: Any) -> Iterator[Any]:
            raise psycopg.OperationalError("connection timed out")
            yield  # pragma: no cover

        monkeypatch.setattr("app.tools.governed_analytics.tenant_scoped_cursor", _failing_cursor)
        db_err = run_mrr_tool("postgresql://u:p@h:5432/db", ws, "2026-11")
        assert db_err.status == "error"
        assert db_err.error_code == "DATABASE_ERROR"
        assert db_err.retryable is True
        assert db_err.data is None

    def test_hybrid_rag_tool_returns_typed_empty_and_embedding_error_states(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()

        # 1. Invalid empty query -> non-retryable INVALID_PARAMETER
        bad_q = run_hybrid_search_tool(
            "postgresql://u:p@h:5432/db",
            workspace_id=ws,
            query="   ",
            embedding_adapter=_StubEmbeddingAdapter(),
        )
        assert bad_q.status == "error"
        assert bad_q.error_code == "INVALID_PARAMETER"
        assert bad_q.retryable is False
        assert bad_q.cost_of_undo_tier == "tier_1_read_only"

        # 2. Embedding failure -> retryable EMBEDDING_ERROR
        class _FailingEmbedder(_StubEmbeddingAdapter):
            def embed_query(self, text: str) -> list[float]:
                raise EmbeddingAdapterError("429 RESOURCE_EXHAUSTED")

        emb_err = run_hybrid_search_tool(
            "postgresql://u:p@h:5432/db",
            workspace_id=ws,
            query="slow dashboard",
            embedding_adapter=_FailingEmbedder(),
        )
        assert emb_err.status == "error"
        assert emb_err.error_code == "EMBEDDING_ERROR"
        assert emb_err.retryable is True

        # 3. Zero rows -> status="empty"
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda *args, **kwargs: [],
        )
        empty_res = run_hybrid_search_tool(
            "postgresql://u:p@h:5432/db",
            workspace_id=ws,
            query="nonexistent topic",
            embedding_adapter=_StubEmbeddingAdapter(),
        )
        assert empty_res.status == "empty"
        assert empty_res.data == []


class TestInvestigationExecutionTraceMetadata:
    """Verify V0 investigation API returns structured ExecutionTraceSummary without secrets."""

    def test_investigation_response_includes_execution_trace_without_secrets(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)
        monkeypatch.setattr(
            "app.orchestration.investigation_graph.run_monthly_churn_tool",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": ToolResult(
                tool_name="get_monthly_churn",
                status="ok",
                data=EvidenceItem(
                    evidence_id=f"ev_churn_{period}",
                    source_ref=f"taskflow_subscriptions:period={period}:segment={segment}",
                    dataset_version=dataset_version,
                    metric="monthly_logo_churn_pct",
                    value=6.17 if period == "2026-11" else 3.80,
                    unit="percent",
                    period=period,
                    segment=segment,
                    sample_size=81,
                ),
                latency_ms=4.2,
            ),
        )
        monkeypatch.setattr(
            "app.orchestration.investigation_graph.run_mrr_tool",
            lambda _db, _ws, period, segment=None, dataset_version="taskflow_v1": ToolResult(
                tool_name="get_mrr",
                status="ok",
                data=EvidenceItem(
                    evidence_id="ev_mrr_nov",
                    source_ref=f"taskflow_subscriptions:period={period}:segment={segment}:status=active",
                    dataset_version=dataset_version,
                    metric="active_mrr_usd",
                    value=190000.0,
                    unit="usd",
                    period=period,
                    segment=segment,
                    sample_size=76,
                ),
                latency_ms=3.1,
            ),
        )
        monkeypatch.setattr(
            "app.orchestration.investigation_graph.run_segment_metrics_tool",
            lambda _db, _ws, period, dataset_version="taskflow_v1": ToolResult(
                tool_name="get_segment_metrics",
                status="ok",
                data=[],
                latency_ms=2.5,
            ),
        )
        monkeypatch.setattr(
            "app.orchestration.investigation_graph.run_feedback_counts_tool",
            lambda _db, _ws, category=None, segment=None, dataset_version="taskflow_v1": ToolResult(
                tool_name="get_feedback_counts",
                status="ok",
                data=EvidenceItem(
                    evidence_id="ev_fb_perf",
                    source_ref=f"taskflow_support_tickets:category={category}:segment={segment}",
                    dataset_version=dataset_version,
                    metric="support_ticket_count",
                    value=36,
                    unit="count",
                    segment=segment,
                    sample_size=36,
                ),
                latency_ms=2.0,
            ),
        )
        monkeypatch.setattr(
            "app.orchestration.investigation_graph.run_hybrid_search_tool",
            lambda _db, **kwargs: ToolResult(
                tool_name="hybrid_search_support_tickets",
                status="ok",
                data=[
                    RetrievedEvidence(
                        ticket_id="t-1",
                        subject="Dashboard query timeout",
                        excerpt="Queries time out after 30s.",
                        category="performance",
                        severity="critical",
                        segment="enterprise",
                        rrf_score=0.032787,
                        vector_rank=1,
                        fts_rank=1,
                        source_ref="taskflow_support_tickets:t-1",
                        dataset_version=DEFAULT_DATASET_VERSION,
                    )
                ],
                latency_ms=11.4,
            ),
        )

        app = create_app()
        test_user = AuthenticatedUser(user_id=uuid.uuid4(), email="admin@taskflow.test")
        app.dependency_overrides[get_database_url] = (
            lambda: "postgresql://postgres:SECRET_DB_PW_999@localhost:5432/test"
        )
        app.dependency_overrides[get_checkpoint_database_url] = (
            lambda: "postgresql://postgres:SECRET_CP_PW_888@localhost:5432/test"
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

        client = TestClient(app, headers={"Authorization": "Bearer test-admin-jwt"})
        resp = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0",
            json={"query": "Why has enterprise customer churn increased?", "top_k": 6},
        )
        assert resp.status_code == 200
        data = resp.json()

        trace = data["execution_trace"]
        assert trace["total_latency_ms"] >= 0.0
        assert len(trace["tools_called"]) >= 5
        assert {t["tool_name"] for t in trace["tools_called"]} >= {
            "get_monthly_churn",
            "get_mrr",
            "get_feedback_counts",
            "hybrid_search_support_tickets",
        }
        assert trace["llm_calls"]["count"] == 2
        trace_str = str(trace)
        assert "SECRET_DB_PW_999" not in trace_str
        assert "SECRET_CP_PW_888" not in trace_str
