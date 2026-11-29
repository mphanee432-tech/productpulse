"""Offline unit tests for POC-03 (Parallel Specialist Agents & Shared State Merging)."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver

from app.orchestration.investigation_graph import (
    MANDATORY_LIMITATIONS,
    run_v0_investigation_graph,
)
from app.orchestration.investigation_state import (
    InvestigationSynthesis,
    RouteChoice,
    SupervisorPlan,
    merge_evidence_reducer,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.governed_analytics import EvidenceItem

GRAPH_MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "orchestration" / "investigation_graph.py"
)


class _FakeStructuredRunnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    def invoke(self, _messages: Any) -> Any:
        return self._result


class _FakeModelAdapter:
    def __init__(
        self,
        *,
        plan: SupervisorPlan,
        synthesis: InvestigationSynthesis,
    ) -> None:
        self._plan = plan
        self._synthesis = synthesis

    def get_structured_model(self, pydantic_schema: type[Any]) -> _FakeStructuredRunnable:
        if pydantic_schema is SupervisorPlan:
            return _FakeStructuredRunnable(self._plan)
        if pydantic_schema is InvestigationSynthesis:
            return _FakeStructuredRunnable(self._synthesis)
        raise AssertionError(f"Unexpected schema requested: {pydantic_schema}")


class _FakeEmbeddingAdapter:
    model_id = "gemini-embedding-2"
    dimensions = 1536

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[1.0] + [0.0] * 1535 for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * 1535


def _patch_specialist_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    analytics_calls: list[str],
    feedback_calls: list[str],
) -> None:
    def _fake_churn(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        analytics_calls.append(f"churn:{period}:{segment}")
        return EvidenceItem(
            evidence_id=f"ev_churn_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}",
            dataset_version=dataset_version,
            metric="monthly_logo_churn_pct",
            value=6.17 if period == "2026-11" else 3.80,
            unit="percent",
            period=period,
            segment=segment,
        )

    def _fake_mrr(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        analytics_calls.append(f"mrr:{period}:{segment}")
        return EvidenceItem(
            evidence_id=f"ev_mrr_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}:status=active",
            dataset_version=dataset_version,
            metric="active_mrr_usd",
            value=190000.0,
            unit="usd",
            period=period,
            segment=segment,
        )

    def _fake_seg_metrics(
        _db: str, _ws: Any, period: str, dataset_version: str = "taskflow_v1"
    ) -> list[EvidenceItem]:
        analytics_calls.append(f"segment_metrics:{period}")
        return [
            EvidenceItem(
                evidence_id=f"ev_churn_{period}_enterprise",
                source_ref=f"taskflow_subscriptions:period={period}:segment=enterprise",
                dataset_version=dataset_version,
                metric="monthly_logo_churn_pct",
                value=6.17,
                unit="percent",
                period=period,
                segment="enterprise",
            )
        ]

    def _fake_feedback_counts(
        _db: str,
        _ws: Any,
        category: str | None = None,
        segment: str | None = None,
        dataset_version: str = "taskflow_v1",
    ) -> EvidenceItem:
        feedback_calls.append(f"feedback_counts:{category}:{segment}")
        return EvidenceItem(
            evidence_id="ev_fb_perf_enterprise",
            source_ref="taskflow_support_tickets:category=performance:segment=enterprise",
            dataset_version=dataset_version,
            metric="support_ticket_count",
            value=36,
            unit="count",
            segment=segment,
        )

    def _fake_hybrid_search(_db: str, **kwargs: Any) -> list[RetrievedEvidence]:
        feedback_calls.append(f"hybrid_rag:{kwargs.get('query')}")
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


class TestPoc03ArchitectureAndReducers:
    """Verify architectural boundaries and deterministic evidence merging."""

    def test_investigation_graph_has_zero_provider_sdk_imports(self) -> None:
        tree = ast.parse(GRAPH_MODULE_PATH.read_text(encoding="utf-8"))
        forbidden_prefixes = (
            "google.genai",
            "langchain_google_genai",
            "langchain_openai",
            "langchain_mistralai",
            "openai",
            "mistralai",
        )
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)

        for mod in imported:
            assert not mod.startswith(forbidden_prefixes), (
                f"Forbidden direct provider SDK import '{mod}' in investigation_graph.py"
            )

    def test_merge_evidence_reducer_deduplicates_by_id_and_source_ref(self) -> None:
        left = [
            {"evidence_id": "ev_1", "source_ref": "ref_1", "value": 3.8},
            {"evidence_id": "ev_2", "source_ref": "ref_2", "value": 6.17},
        ]
        right = [
            {"evidence_id": "ev_2", "source_ref": "ref_2", "value": 6.17},  # dup by ID & ref
            {"evidence_id": "ev_2_alt", "source_ref": "ref_2", "value": 6.17},  # dup by ref
            {"evidence_id": "ev_3", "source_ref": "ref_3", "value": 36},
        ]
        merged = merge_evidence_reducer(left, right)
        assert [m["evidence_id"] for m in merged] == ["ev_1", "ev_2", "ev_3"]


class TestPoc03RoutingValidationAndCheckpointSafety:
    """Verify dynamic routing, parallel execution, guardrails, and secret-free checkpoints."""

    @pytest.mark.parametrize(
        ("route", "expect_analytics", "expect_feedback"),
        [
            ("analytics_only", True, False),
            ("feedback_only", False, True),
            ("both", True, True),
        ],
    )
    def test_dynamic_routing_executes_only_selected_specialists(
        self,
        monkeypatch: pytest.MonkeyPatch,
        route: RouteChoice,
        expect_analytics: bool,
        expect_feedback: bool,
    ) -> None:
        analytics_calls: list[str] = []
        feedback_calls: list[str] = []
        _patch_specialist_tools(
            monkeypatch,
            analytics_calls=analytics_calls,
            feedback_calls=feedback_calls,
        )

        cited_ids = ["ev_churn_2026-11_enterprise"] if expect_analytics else ["ev_ticket_t-100"]
        adapter = _FakeModelAdapter(
            plan=SupervisorPlan(
                intent="investigate_churn",
                route=route,
                analytics_focus="enterprise churn",
                feedback_query="dashboard timeout",
            ),
            synthesis=InvestigationSynthesis(
                executive_summary="Observed synthetic TaskFlow findings.",
                key_findings=["Enterprise churn rose from 3.80% to 6.17%."],
                hypotheses=["Performance timeouts may correlate with higher enterprise churn."],
                recommended_actions=["Investigate slow analytics query paths."],
                cited_evidence_ids=cited_ids,
                limitations=[],
            ),
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://secret_user:super_secret_pw@db.example.com:5432/postgres",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_FakeEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        executed = result["agents_executed"]
        assert "supervisor" in executed
        assert "synthesize_answer" in executed
        assert ("analytics_agent" in executed) is expect_analytics
        assert ("feedback_agent" in executed) is expect_feedback
        assert bool(analytics_calls) is expect_analytics
        assert bool(feedback_calls) is expect_feedback
        assert result["validation_passed"] is True
        assert result["status"] == "COMPLETED"

    def test_validate_output_flags_fabricated_citation_and_prohibited_causal_claim(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_specialist_tools(monkeypatch, analytics_calls=[], feedback_calls=[])

        adapter = _FakeModelAdapter(
            plan=SupervisorPlan(intent="churn_why", route="both"),
            synthesis=InvestigationSynthesis(
                executive_summary="Performance degradation is a proven cause of churn in TaskFlow.",
                key_findings=["Enterprise churn rose to 6.17%."],
                hypotheses=[],
                recommended_actions=["Optimize queries."],
                cited_evidence_ids=["ev_churn_2026-11_enterprise", "ev_fabricated_999"],
                limitations=[],
            ),
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_FakeEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["validation_passed"] is False
        assert result["status"] == "COMPLETED_WITH_WARNINGS"
        assert result["synthesis"] is not None
        assert result["synthesis"]["cited_evidence_ids"] == ["ev_churn_2026-11_enterprise"]
        assert any("ev_fabricated_999" in w for w in result["validation_warnings"])
        assert any("Prohibited causal" in w for w in result["validation_warnings"])
        for mandatory in MANDATORY_LIMITATIONS:
            assert mandatory in result["limitations"]

    def test_checkpoint_contains_zero_secrets_or_db_urls(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_specialist_tools(monkeypatch, analytics_calls=[], feedback_calls=[])
        secret_db_url = "postgresql://postgres:TOP_SECRET_PASSWORD_12345@aws-1.pooler.supabase.com:5432/postgres"
        thread_id = f"test-thread-{uuid.uuid4()}"
        saver = MemorySaver()

        adapter = _FakeModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            synthesis=InvestigationSynthesis(
                executive_summary="Synthetic TaskFlow summary.",
                key_findings=["Observed 6.17% churn."],
                hypotheses=["Possible correlation with timeouts."],
                recommended_actions=["Profile slow queries."],
                cited_evidence_ids=["ev_churn_2026-11_enterprise"],
                limitations=[],
            ),
        )

        run_v0_investigation_graph(
            db_url=secret_db_url,
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_FakeEmbeddingAdapter(),
            checkpointer=saver,
            thread_id=thread_id,
        )

        config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        saved = saver.get_tuple(config)
        assert saved is not None
        serialized_repr = repr(saved.checkpoint)
        assert "TOP_SECRET_PASSWORD_12345" not in serialized_repr
        assert "pooler.supabase.com" not in serialized_repr
        assert "_FakeModelAdapter" not in serialized_repr
        assert "_FakeEmbeddingAdapter" not in serialized_repr
