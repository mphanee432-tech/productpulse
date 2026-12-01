"""Offline unit tests for Phase 3: Graph Optimisation.

Verifies:
1. Single-Loop Baseline (`execution_mode="single_agent"`) using identical ToolResult tools
   and 3-exit validation loop, producing comparable ExecutionTraceSummary metrics.
2. Frozen Node Outputs (`FrozenNodeRecord` + SHA-256 `input_hash`):
   - Reused (`call_count == 1`) across synthesis retries and identical-input checkpoint resumes.
   - Invalidated and re-executed (`call_count == 2`) when `query` or `dataset_version` changes.
3. Scoped Worker Contexts: `analytics_agent` and `feedback_agent` receive strictly scoped
   inputs without cross-branch opinions or intermediate synthesis text.
4. API + ExecutionTraceSummary expose `execution_mode` and `frozen_nodes_reused` without secrets.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from typing import Any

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
from app.main import create_app
from app.orchestration.investigation_graph import (
    extract_analytics_worker_scope,
    extract_feedback_worker_scope,
    run_v0_investigation_graph,
)
from app.orchestration.investigation_state import (
    FrozenNodeRecord,
    InvestigationState,
    InvestigationSynthesis,
    SupervisorPlan,
    compute_node_input_hash,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.governed_analytics import EvidenceItem


class _SequenceStructuredRunnable:
    def __init__(self, responses: Sequence[Any]) -> None:
        self._responses = list(responses)
        self._index = 0

    def invoke(self, _messages: Any) -> Any:
        idx = min(self._index, len(self._responses) - 1)
        self._index += 1
        return self._responses[idx]


class _ScriptedModelAdapter:
    def __init__(
        self,
        *,
        plan: SupervisorPlan | None = None,
        syntheses: Sequence[InvestigationSynthesis],
    ) -> None:
        self.last_metadata = None
        self.supervisor_calls = 0
        self._plan = plan or SupervisorPlan(intent="churn", route="both")
        self._synth_runnable = _SequenceStructuredRunnable(syntheses)

    def get_structured_model(self, pydantic_schema: type[Any]) -> Any:
        if pydantic_schema is SupervisorPlan:
            adapter = self

            class _PlanRunnable:
                def invoke(self, _messages: Any) -> SupervisorPlan:
                    adapter.supervisor_calls += 1
                    return adapter._plan

            return _PlanRunnable()
        if pydantic_schema is InvestigationSynthesis:
            return self._synth_runnable
        raise AssertionError(f"Unexpected schema requested: {pydantic_schema}")


class _StubEmbeddingAdapter:
    model_id = "gemini-embedding-2"
    dimensions = 1536

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0] + [0.0] * 1535 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 1535


def _patch_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    counts: dict[str, int],
) -> None:
    def _fake_churn(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        if period == "2026-11":
            counts["analytics_agent"] += 1
        return EvidenceItem(
            evidence_id=f"ev_churn_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}",
            dataset_version=dataset_version,
            metric="monthly_logo_churn_pct",
            value=6.17 if period == "2026-11" else 3.80,
            unit="percent",
            period=period,
            segment=segment,
            sample_size=81,
        )

    def _fake_mrr(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        return EvidenceItem(
            evidence_id=f"ev_mrr_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}:status=active",
            dataset_version=dataset_version,
            metric="active_mrr_usd",
            value=190000.0,
            unit="usd",
            period=period,
            segment=segment,
            sample_size=76,
        )

    def _fake_seg_metrics(
        _db: str, _ws: Any, period: str, dataset_version: str = "taskflow_v1"
    ) -> list[EvidenceItem]:
        return []

    def _fake_feedback_counts(
        _db: str,
        _ws: Any,
        category: str | None = None,
        segment: str | None = None,
        dataset_version: str = "taskflow_v1",
    ) -> EvidenceItem:
        counts["feedback_agent"] += 1
        return EvidenceItem(
            evidence_id="ev_fb_perf_enterprise",
            source_ref="taskflow_support_tickets:category=performance:segment=enterprise",
            dataset_version=dataset_version,
            metric="support_ticket_count",
            value=36,
            unit="count",
            segment=segment,
            sample_size=36,
        )

    def _fake_hybrid_search(_db: str, **kwargs: Any) -> list[RetrievedEvidence]:
        return [
            RetrievedEvidence(
                ticket_id="t-100",
                subject="Enterprise analytics dashboard query timeout",
                excerpt="Large rollups time out after 30 seconds.",
                category="performance",
                severity="critical",
                segment="enterprise",
                rrf_score=0.032787,
                vector_rank=1,
                fts_rank=1,
                source_ref="taskflow_support_tickets:t-100",
                dataset_version=DEFAULT_DATASET_VERSION,
            )
        ]

    monkeypatch.setattr("app.tools.governed_analytics.get_monthly_churn", _fake_churn)
    monkeypatch.setattr("app.tools.governed_analytics.get_mrr", _fake_mrr)
    monkeypatch.setattr("app.tools.governed_analytics.get_segment_metrics", _fake_seg_metrics)
    monkeypatch.setattr("app.tools.governed_analytics.get_feedback_counts", _fake_feedback_counts)
    monkeypatch.setattr(
        "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
        _fake_hybrid_search,
    )


def _valid_synthesis() -> InvestigationSynthesis:
    return InvestigationSynthesis(
        executive_summary="Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17%.",
        key_findings=["Observed 6.17% enterprise churn in 2026-11."],
        hypotheses=["Performance timeouts may correlate with higher churn."],
        recommended_actions=["Profile slow enterprise dashboard queries."],
        cited_evidence_ids=["ev_churn_2026-11_enterprise", "ev_ticket_t-100"],
        limitations=[],
    )


class TestPhase3GraphOptimisation:
    """Verify single_agent baseline, frozen node reuse/invalidation, and scoped contexts."""

    def test_single_agent_baseline_completes_with_comparable_trace_and_3_exit_loop(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counts = {"analytics_agent": 0, "feedback_agent": 0}
        _patch_tools(monkeypatch, counts=counts)

        bad_first = InvestigationSynthesis(
            executive_summary="Synthetic summary.",
            key_findings=["Churn rose."],
            hypotheses=[],
            recommended_actions=["Fix."],
            cited_evidence_ids=["ev_fabricated_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(syntheses=[bad_first, _valid_synthesis()])

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
            execution_mode="single_agent",
        )

        assert result["execution_mode"] == "single_agent"
        assert adapter.supervisor_calls == 0  # single_agent skips supervisor LLM call
        assert "single_agent" in result["agents_executed"]
        assert "supervisor" not in result["agents_executed"]
        assert result["outcome"] == "COMPLETED"
        assert result["loop_exit_reason"] == "passed"
        assert result["synthesis_retries"] == 1
        assert result["llm_call_count"] == 2  # initial synthesis + 1 repair
        assert counts["analytics_agent"] == 1
        assert counts["feedback_agent"] == 1

    def test_frozen_nodes_reused_on_identical_resume_and_invalidated_on_input_change(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counts = {"analytics_agent": 0, "feedback_agent": 0}
        _patch_tools(monkeypatch, counts=counts)
        saver = MemorySaver()
        ws = uuid.uuid4()
        thread_id = f"v0-freeze-{uuid.uuid4()}"

        # Run 1: populates and freezes analytics_agent + feedback_agent
        adapter_1 = _ScriptedModelAdapter(syntheses=[_valid_synthesis()])
        res_1 = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws,
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter_1,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=saver,
            thread_id=thread_id,
            dataset_version="taskflow_v1",
        )
        assert counts["analytics_agent"] == 1
        assert counts["feedback_agent"] == 1
        assert res_1["frozen_nodes_reused"] == []
        frozen_analytics = FrozenNodeRecord.model_validate(res_1["frozen_nodes"]["analytics_agent"])
        assert frozen_analytics.passed is True
        assert frozen_analytics.input_hash == compute_node_input_hash(
            "analytics_agent",
            workspace_id=str(ws),
            query="Why has enterprise customer churn increased?",
            dataset_version="taskflow_v1",
        )

        # Run 2: identical inputs on same thread -> reuses frozen specialist outputs (call_count stays 1)
        adapter_2 = _ScriptedModelAdapter(syntheses=[_valid_synthesis()])
        res_2 = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws,
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter_2,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=saver,
            thread_id=thread_id,
            dataset_version="taskflow_v1",
        )
        assert counts["analytics_agent"] == 1
        assert counts["feedback_agent"] == 1
        assert set(res_2["frozen_nodes_reused"]) == {"analytics_agent", "feedback_agent"}

        # Run 3: dataset_version changes -> invalidates frozen nodes and re-executes (call_count becomes 2)
        adapter_3 = _ScriptedModelAdapter(syntheses=[_valid_synthesis()])
        res_3 = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws,
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter_3,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=saver,
            thread_id=thread_id,
            dataset_version="taskflow_v2",
        )
        assert counts["analytics_agent"] == 2
        assert counts["feedback_agent"] == 2
        assert res_3["frozen_nodes_reused"] == []

    def test_scoped_worker_contexts_exclude_cross_branch_opinions(self) -> None:
        ws = str(uuid.uuid4())
        state: InvestigationState = {
            "workspace_id": ws,
            "dataset_version": "taskflow_v1",
            "query": "Why has enterprise customer churn increased?",
            "top_k": 6,
            "analytics_focus": "enterprise churn",
            "feedback_query": "dashboard timeout",
            "analytics_summary": "CROSS_BRANCH_ANALYTICS_OPINION",
            "feedback_summary": "CROSS_BRANCH_FEEDBACK_OPINION",
            "synthesis": {"executive_summary": "INTERMEDIATE_SYNTHESIS_OPINION"},
            "analytics_evidence": [{"evidence_id": "ev_a"}],
            "feedback_evidence": [{"evidence_id": "ev_f"}],
        }

        analytics_scope = extract_analytics_worker_scope(state)
        feedback_scope = extract_feedback_worker_scope(state)

        assert set(analytics_scope.keys()) == {"workspace_id", "dataset_version", "query"}
        assert set(feedback_scope.keys()) == {
            "workspace_id",
            "dataset_version",
            "query",
            "feedback_query",
            "top_k",
        }
        assert "CROSS_BRANCH_FEEDBACK_OPINION" not in str(analytics_scope)
        assert "INTERMEDIATE_SYNTHESIS_OPINION" not in str(analytics_scope)
        assert "CROSS_BRANCH_ANALYTICS_OPINION" not in str(feedback_scope)
        assert "INTERMEDIATE_SYNTHESIS_OPINION" not in str(feedback_scope)

    def test_api_supports_single_agent_mode_and_exposes_trace_fields(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()
        counts = {"analytics_agent": 0, "feedback_agent": 0}
        _patch_tools(monkeypatch, counts=counts)

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)

        app = create_app()
        test_user = AuthenticatedUser(user_id=uuid.uuid4(), email="admin@taskflow.test")
        app.dependency_overrides[get_database_url] = lambda: "postgresql://u:SECRET@localhost:5432/db"
        app.dependency_overrides[get_checkpoint_database_url] = lambda: "postgresql://u:SECRET@localhost:5432/db"
        app.dependency_overrides[get_model_adapter] = lambda: _ScriptedModelAdapter(
            syntheses=[_valid_synthesis()]
        )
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
            json={
                "query": "Why has enterprise customer churn increased?",
                "top_k": 6,
                "execution_mode": "single_agent",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        trace = data["execution_trace"]
        assert trace["execution_mode"] == "single_agent"
        assert trace["frozen_nodes_reused"] == []
        assert trace["llm_calls"]["count"] == 1
        assert "SECRET" not in str(trace)
