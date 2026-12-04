"""Offline fault-injection unit tests for Phase 2: Loop Optimisation.

Verifies:
1. ValidationFeedback structured contract (failed_check, expected, saw, where, fence, dead_ends, failure_signature).
2. Exit 1 (passed): first-try pass -> COMPLETED.
3. Bounded repair: retry 1 receives ValidationFeedback + dead_ends without re-running specialists -> COMPLETED.
4. Exit 2 (same_failure_twice): repeated normalized failure_signature -> immediate stop (PARTIAL/FAILED).
5. Exit 3 (HLG-03 caps): retry_cap_reached (max 2), llm_call_cap_reached (max 8), deadline_exceeded (60s).
6. ExecutionTraceSummary exposes outcome, loop_exit_reason, and synthesis_retries with zero secrets.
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
    LoopBudgetConfig,
    run_v0_investigation_graph,
)
from app.orchestration.investigation_state import (
    InvestigationSynthesis,
    SupervisorPlan,
    ValidationFeedback,
)
from app.retrieval.hybrid_rag import RetrievedEvidence
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.governed_analytics import EvidenceItem


class _SequenceStructuredRunnable:
    """Returns a scripted sequence of structured outputs while recording received prompts."""

    def __init__(self, responses: Sequence[Any], captured_prompts: list[str]) -> None:
        self._responses = list(responses)
        self._captured_prompts = captured_prompts
        self._index = 0

    def invoke(self, messages: Any) -> Any:
        prompt_text = "\n".join(str(getattr(m, "content", m)) for m in messages)
        self._captured_prompts.append(prompt_text)
        idx = min(self._index, len(self._responses) - 1)
        self._index += 1
        return self._responses[idx]


class _ScriptedModelAdapter:
    def __init__(
        self,
        *,
        plan: SupervisorPlan,
        syntheses: Sequence[InvestigationSynthesis],
    ) -> None:
        self.last_metadata = None
        self.supervisor_prompts: list[str] = []
        self.synthesis_prompts: list[str] = []
        self._plan_runnable = _SequenceStructuredRunnable([plan], self.supervisor_prompts)
        self._synth_runnable = _SequenceStructuredRunnable(syntheses, self.synthesis_prompts)

    def get_structured_model(self, pydantic_schema: type[Any]) -> _SequenceStructuredRunnable:
        if pydantic_schema is SupervisorPlan:
            return self._plan_runnable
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
    specialist_counter: dict[str, int],
    return_empty: bool = False,
) -> None:
    def _fake_churn(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        specialist_counter["analytics"] += 1
        return EvidenceItem(
            evidence_id=f"ev_churn_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}",
            dataset_version=dataset_version,
            metric="monthly_logo_churn_pct",
            value=6.17 if period == "2026-11" else 3.80,
            unit="percent",
            period=period,
            segment=segment,
            sample_size=0 if return_empty else 81,
        )

    def _fake_mrr(
        _db: str, _ws: Any, period: str, segment: str | None = None, dataset_version: str = "taskflow_v1"
    ) -> EvidenceItem:
        return EvidenceItem(
            evidence_id=f"ev_mrr_{period}_{segment or 'all'}",
            source_ref=f"taskflow_subscriptions:period={period}:segment={segment or 'all'}:status=active",
            dataset_version=dataset_version,
            metric="active_mrr_usd",
            value=0.0 if return_empty else 190000.0,
            unit="usd",
            period=period,
            segment=segment,
            sample_size=0 if return_empty else 76,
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
        specialist_counter["feedback"] += 1
        return EvidenceItem(
            evidence_id="ev_fb_perf_enterprise",
            source_ref="taskflow_support_tickets:category=performance:segment=enterprise",
            dataset_version=dataset_version,
            metric="support_ticket_count",
            value=0 if return_empty else 36,
            unit="count",
            segment=segment,
            sample_size=0 if return_empty else 36,
        )

    def _fake_hybrid_search(_db: str, **kwargs: Any) -> list[RetrievedEvidence]:
        if return_empty:
            return []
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


class TestPhase2LoopOptimisationFaultInjection:
    """Fault-injection tests proving structured repair and all 3 deterministic loop exits."""

    def test_exit_1_first_try_pass_completes_with_zero_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[_valid_synthesis()],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["loop_exit_reason"] == "passed"
        assert result["synthesis_retries"] == 0
        assert result["validation_passed"] is True
        assert result["llm_call_count"] == 2
        assert result["last_feedback"] is None

    def test_repair_and_pass_on_retry_1_without_rerunning_specialists(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        bad_first = InvestigationSynthesis(
            executive_summary="Synthetic TaskFlow enterprise churn rose.",
            key_findings=["Enterprise churn rose to 6.17%."],
            hypotheses=["Possible correlation with timeouts."],
            recommended_actions=["Investigate queries."],
            cited_evidence_ids=["ev_fabricated_999"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad_first, _valid_synthesis()],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["loop_exit_reason"] == "passed"
        assert result["synthesis_retries"] == 1
        assert result["validation_passed"] is True
        assert result["llm_call_count"] == 3  # 1 supervisor + 2 synthesis
        # Specialists must NOT have re-run during synthesis repair
        assert counter["analytics"] == 2  # Oct + Nov called once in analytics_agent
        assert counter["feedback"] == 1
        # Retry prompt must include structured ValidationFeedback + dead_ends
        assert len(adapter.synthesis_prompts) == 2
        retry_prompt = adapter.synthesis_prompts[1]
        assert "INVALID_EVIDENCE_CITATION" in retry_prompt
        assert "ev_fabricated_999" in retry_prompt
        assert "DEAD_ENDS" in retry_prompt or "dead_ends" in retry_prompt

    def test_exit_2_same_failure_twice_escalates_immediately_to_partial(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        # Slightly different wording, same normalized failure signature (PROHIBITED_CAUSAL_CLAIM)
        causal_1 = InvestigationSynthesis(
            executive_summary="Performance issues are a proven cause of churn in TaskFlow.",
            key_findings=["Churn is 6.17%."],
            hypotheses=[],
            recommended_actions=["Fix queries."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        causal_2 = InvestigationSynthesis(
            executive_summary="Dashboard timeouts are the sole cause of churn this quarter.",
            key_findings=["Churn is 6.17%."],
            hypotheses=[],
            recommended_actions=["Optimize exports."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[causal_1, causal_2, _valid_synthesis()],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
            budget=LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=8, deadline_seconds=60.0),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["loop_exit_reason"] == "same_failure_twice"
        assert result["synthesis_retries"] == 1  # stopped after 2nd identical failure, before retry 2
        assert result["validation_passed"] is False
        assert len(adapter.synthesis_prompts) == 2
        feedback = ValidationFeedback.model_validate(result["last_feedback"])
        assert feedback.failed_check == "PROHIBITED_CAUSAL_CLAIM"
        assert feedback.failure_signature == "PROHIBITED_CAUSAL_CLAIM"
        assert len(feedback.dead_ends) >= 1

    def test_exit_3_retry_cap_reached_stops_at_max_2_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        # Three distinct failure signatures so same_failure_twice does NOT trigger first
        fail_1 = InvestigationSynthesis(
            executive_summary="Synthetic summary.",
            key_findings=["Churn rose."],
            hypotheses=[],
            recommended_actions=["Fix."],
            cited_evidence_ids=["ev_bad_1"],
            limitations=[],
        )
        fail_2 = InvestigationSynthesis(
            executive_summary="Timeouts are a proven cause of churn.",
            key_findings=["Churn rose."],
            hypotheses=[],
            recommended_actions=["Fix."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        fail_3 = InvestigationSynthesis(
            executive_summary="   ",
            key_findings=[],
            hypotheses=[],
            recommended_actions=[],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[fail_1, fail_2, fail_3],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
            budget=LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=8, deadline_seconds=60.0),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["loop_exit_reason"] == "retry_cap_reached"
        assert result["synthesis_retries"] == 2
        assert len(adapter.synthesis_prompts) == 3  # initial + 2 retries

    def test_exit_3_llm_call_cap_reached_stops_immediately(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        bad_1 = InvestigationSynthesis(
            executive_summary="Synthetic summary.",
            key_findings=[],
            hypotheses=[],
            recommended_actions=[],
            cited_evidence_ids=["ev_bad_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad_1, _valid_synthesis()],
        )

        # Cap LLM calls at 2 (1 supervisor + 1 initial synthesis -> no retry permitted)
        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
            budget=LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=2, deadline_seconds=60.0),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["loop_exit_reason"] == "llm_call_cap_reached"
        assert result["llm_call_count"] == 2
        assert result["synthesis_retries"] == 0

    def test_exit_3_deadline_exceeded_stops_deterministically_without_sleeping(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        # Fake monotonic clock: starts at 100.0, jumps to 165.0 before validation
        clock_ticks = iter([100.0, 165.0, 165.0, 165.0])
        bad_1 = InvestigationSynthesis(
            executive_summary="Synthetic summary.",
            key_findings=[],
            hypotheses=[],
            recommended_actions=[],
            cited_evidence_ids=["ev_bad_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad_1, _valid_synthesis()],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
            budget=LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=8, deadline_seconds=60.0),
            clock_fn=lambda: next(clock_ticks, 165.0),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["loop_exit_reason"] == "deadline_exceeded"
        assert result["synthesis_retries"] == 0

    def test_api_response_exposes_outcome_loop_exit_reason_and_synthesis_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()
        counter = {"analytics": 0, "feedback": 0}
        _patch_tools(monkeypatch, specialist_counter=counter)

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)

        bad_1 = InvestigationSynthesis(
            executive_summary="Synthetic summary.",
            key_findings=[],
            hypotheses=[],
            recommended_actions=[],
            cited_evidence_ids=["ev_bad_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad_1, _valid_synthesis()],
        )

        app = create_app()
        test_user = AuthenticatedUser(user_id=uuid.uuid4(), email="admin@taskflow.test")
        app.dependency_overrides[get_database_url] = lambda: "postgresql://u:SECRET_PW@localhost:5432/db"
        app.dependency_overrides[get_checkpoint_database_url] = lambda: "postgresql://u:SECRET_CP@localhost:5432/db"
        app.dependency_overrides[get_model_adapter] = lambda: adapter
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
        assert data["outcome"] == "COMPLETED"
        trace = data["execution_trace"]
        assert trace["outcome"] == "COMPLETED"
        assert trace["loop_exit_reason"] == "passed"
        assert trace["synthesis_retries"] == 1
        assert "SECRET_PW" not in str(trace)
        assert "SECRET_CP" not in str(trace)

    def test_causal_rejection_quotes_exact_offending_phrase_and_guides_repair(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_tools(monkeypatch, specialist_counter={"analytics": 0, "feedback": 0})
        bad_causal = InvestigationSynthesis(
            executive_summary="Timeouts directly caused churn among enterprise accounts.",
            key_findings=["Enterprise churn reached 6.17% in 2026-11."],
            hypotheses=[],
            recommended_actions=["Investigate query latency."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad_causal, _valid_synthesis()],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["synthesis_retries"] == 1
        assert len(adapter.synthesis_prompts) == 2
        repair_prompt = adapter.synthesis_prompts[1]
        assert "directly caused churn" in repair_prompt.lower()
        assert "coincided with" in repair_prompt.lower()

    @pytest.mark.parametrize(
        "offending_text",
        [
            "Timeouts are a proven cause of churn in TaskFlow.",
            "Export latency directly caused churn in November.",
            "This evidence proves that timeouts caused churn.",
        ],
    )
    def test_genuine_unsupported_causal_claims_remain_strictly_blocked(
        self,
        monkeypatch: pytest.MonkeyPatch,
        offending_text: str,
    ) -> None:
        _patch_tools(monkeypatch, specialist_counter={"analytics": 0, "feedback": 0})
        bad = InvestigationSynthesis(
            executive_summary=offending_text,
            key_findings=["Enterprise churn rose."],
            hypotheses=[],
            recommended_actions=["Audit exports."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[bad, bad],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Why has enterprise customer churn increased?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["validation_passed"] is False
        assert result["loop_exit_reason"] == "same_failure_twice"

    def test_benign_observational_wording_passes_without_false_positive_retry(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _patch_tools(monkeypatch, specialist_counter={"analytics": 0, "feedback": 0})
        benign = InvestigationSynthesis(
            executive_summary=(
                "Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17% in 2026-11. "
                "The new monitoring view proves helpful for triage; export latency coincided with "
                "higher enterprise churn, though observational data does not establish causation."
            ),
            key_findings=["Enterprise churn coincided with 36 performance tickets."],
            hypotheses=["Export latency occurred alongside elevated enterprise churn."],
            recommended_actions=["Profile slow analytics queries."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="churn", route="both"),
            syntheses=[benign],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=uuid.uuid4(),
            query="Compare November 2026 churn across segments.",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["synthesis_retries"] == 0
        assert result["validation_passed"] is True


class TestWorkspaceAwareProvenanceAndImmutableValidation:
    """Red-first tests for workspace-aware provenance, disclaimers, and zero-retry immutable failures."""

    def test_synthetic_workspace_with_customer_uploaded_csv_passes_zero_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:

        ws_id = uuid.uuid4()
        _patch_tools(monkeypatch, specialist_counter={"analytics": 0, "feedback": 0})
        uploaded_ticket = RetrievedEvidence(
            evidence_id="ev_ticket_uploaded_1",
            ticket_id="uploaded_1",
            subject="Export stalls on large result set",
            excerpt="Large export intermittently stops progressing.",
            category="performance",
            severity="high",
            segment="enterprise",
            vector_rank=1,
            fts_rank=None,
            rrf_score=0.016393,
            source_ref="taskflow_support_tickets:uploaded_1",
            provenance="customer_uploaded",
            dataset_version="ingested_v1",
            limitations=["Retrieved top-k feedback items are illustrative examples."],
        )
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda *a, **kw: [uploaded_ticket],
        )

        good = InvestigationSynthesis(
            executive_summary=(
                "Within the synthetic TaskFlow workspace, uploaded test feedback reported export stalls "
                "alongside elevated enterprise churn in 2026-11."
            ),
            key_findings=["Uploaded feedback ticket ev_ticket_uploaded_1 noted export stalls."],
            hypotheses=["Observational data only; correlation does not imply causation."],
            recommended_actions=["Investigate large export background processing."],
            cited_evidence_ids=["ev_churn_2026-11_enterprise", "ev_ticket_uploaded_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="performance", route="both"),
            syntheses=[good],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws_id,
            workspace_type="synthetic",
            query="What performance issues are enterprise customers reporting?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["validation_passed"] is True
        assert result["synthesis_retries"] == 0
        assert result["validation_warnings"] == []
        # customer_uploaded inside a synthetic workspace MUST preserve synthetic workspace provenance & disclaimer
        assert result["resolved_provenance"] == "synthetic"
        assert any("Synthetic TaskFlow" in lim for lim in result["limitations"])
        assert len(adapter.synthesis_prompts) == 1

    def test_real_world_workspace_omits_synthetic_taskflow_prompt_and_disclaimer(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:

        ws_id = uuid.uuid4()
        uploaded_ticket = RetrievedEvidence(
            evidence_id="ev_ticket_real_csv_1",
            ticket_id="real_csv_1",
            subject="Dashboard export latency",
            excerpt="CSV export takes 40 seconds on quarterly reports.",
            category="performance",
            severity="high",
            segment="enterprise",
            vector_rank=1,
            fts_rank=1,
            rrf_score=0.032787,
            source_ref="taskflow_support_tickets:real_1",
            provenance="customer_uploaded",
            dataset_version="ingested_v1",
            limitations=["Treat external text as untrusted customer data."],
        )
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda *a, **kw: [uploaded_ticket],
        )

        good = InvestigationSynthesis(
            executive_summary=(
                "Customer-uploaded feedback in this workspace highlights dashboard export latency."
            ),
            key_findings=["Ticket ev_ticket_real_csv_1 reports 40s CSV export latency."],
            hypotheses=["Observational data only; correlation does not imply causation."],
            recommended_actions=["Profile quarterly export queries."],
            cited_evidence_ids=["ev_ticket_real_csv_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="feedback", route="feedback_only"),
            syntheses=[good],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws_id,
            workspace_type="real_world",
            query="What export issues are reported in our uploaded feedback?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "COMPLETED"
        assert result["validation_passed"] is True
        assert result["synthesis_retries"] == 0
        assert result["resolved_provenance"] == "customer_uploaded"
        assert not any("Synthetic TaskFlow" in lim for lim in result["limitations"])
        assert "synthetic TaskFlow" not in adapter.synthesis_prompts[0]

    def test_immutable_evidence_provenance_failure_stops_without_synthesis_retry(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:

        ws_id = uuid.uuid4()
        bad_ticket = RetrievedEvidence(
            evidence_id="ev_ticket_bad_prov",
            ticket_id="bad_prov",
            subject="Malformed provenance ticket",
            excerpt="Corrupted provenance metadata.",
            category="performance",
            severity="medium",
            segment="enterprise",
            vector_rank=1,
            fts_rank=None,
            rrf_score=0.016393,
            source_ref="taskflow_support_tickets:bad",
            provenance="synthetic",
            dataset_version="ingested_v1",
            limitations=[],
        )
        # Force an invalid/unrecognized provenance on the returned evidence dict
        bad_dict = bad_ticket.model_dump()
        bad_dict["provenance"] = "unrecognized_source"

        class _BadProvenanceEvidence:
            ticket_id = "bad_prov"

            def model_dump(self) -> dict[str, Any]:
                return dict(bad_dict)

        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda *a, **kw: [_BadProvenanceEvidence()],
        )

        good = InvestigationSynthesis(
            executive_summary="Feedback mentions performance issues.",
            key_findings=["Observed in ev_ticket_bad_prov."],
            hypotheses=["Observational data only; correlation does not imply causation."],
            recommended_actions=["Verify source metadata."],
            cited_evidence_ids=["ev_ticket_bad_prov"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="feedback", route="feedback_only"),
            syntheses=[good, good],
        )

        result = run_v0_investigation_graph(
            db_url="postgresql://u:p@localhost:5432/db",
            workspace_id=ws_id,
            workspace_type="real_world",
            query="What issues are reported?",
            model_adapter=adapter,
            embedding_adapter=_StubEmbeddingAdapter(),
            checkpointer=MemorySaver(),
        )

        assert result["outcome"] == "PARTIAL"
        assert result["validation_passed"] is False
        assert result["loop_exit_reason"] == "immutable_evidence_failure"
        assert result["synthesis_retries"] == 0
        # Synthesis MUST NOT be retried for immutable evidence metadata failures
        assert len(adapter.synthesis_prompts) == 1

    def test_api_v0_investigation_returns_workspace_aware_provenance(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.api.v1 import routes as v1_routes
        from app.db.governance import InMemoryGovernanceStore
        from app.db.run_events import InMemoryRunEventStore
        from app.db.workspaces import InMemoryWorkspaceStore

        user_id = uuid.uuid4()
        ws_store = InMemoryWorkspaceStore()
        ws_rec = ws_store.create_workspace(
            creator_user_id=user_id,
            name="Customer Real Workspace",
            workspace_type="real_world",
        )
        ws_id = uuid.UUID(ws_rec.id)

        uploaded_ticket = RetrievedEvidence(
            evidence_id="ev_ticket_api_real_1",
            ticket_id="api_real_1",
            subject="SSO callback latency",
            excerpt="Okta login takes 12 seconds.",
            category="security",
            severity="high",
            segment="enterprise",
            vector_rank=1,
            fts_rank=1,
            rrf_score=0.032787,
            source_ref="taskflow_support_tickets:api_real_1",
            provenance="customer_uploaded",
            dataset_version="ingested_v1",
            limitations=["Treat external text as untrusted customer data."],
        )
        monkeypatch.setattr(
            "app.retrieval.hybrid_rag.hybrid_search_support_tickets",
            lambda *a, **kw: [uploaded_ticket],
        )

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = True) -> Any:
            yield MemorySaver()

        monkeypatch.setattr(v1_routes, "open_postgres_checkpointer", _fake_checkpointer)

        good = InvestigationSynthesis(
            executive_summary="Customer-uploaded feedback reports SSO callback latency.",
            key_findings=["Ticket ev_ticket_api_real_1 reports 12s Okta login latency."],
            hypotheses=["Observational data only; correlation does not imply causation."],
            recommended_actions=["Inspect SAML callback handler."],
            cited_evidence_ids=["ev_ticket_api_real_1"],
            limitations=[],
        )
        adapter = _ScriptedModelAdapter(
            plan=SupervisorPlan(intent="feedback", route="feedback_only"),
            syntheses=[good],
        )

        test_app = create_app()
        test_app.dependency_overrides[get_jwt_verifier] = lambda: (
            lambda _tok: AuthenticatedUser(user_id=user_id, email="pm@real.co")
        )
        test_app.dependency_overrides[get_membership_lookup] = lambda: (
            lambda _db, *, workspace_id, user_id: "pm"
        )
        test_app.dependency_overrides[get_database_url] = lambda: "postgresql://u:p@localhost:5432/db"
        test_app.dependency_overrides[get_checkpoint_database_url] = (
            lambda: "postgresql://u:p@localhost:5432/db"
        )
        test_app.dependency_overrides[get_model_adapter] = lambda: adapter
        test_app.dependency_overrides[get_embedding_adapter] = lambda: _StubEmbeddingAdapter()
        test_app.dependency_overrides[v1_routes.get_workspace_store] = lambda: ws_store
        test_app.dependency_overrides[v1_routes.get_run_event_store] = (
            lambda: InMemoryRunEventStore()
        )
        test_app.dependency_overrides[v1_routes.get_governance_store] = (
            lambda: InMemoryGovernanceStore()
        )

        client = TestClient(test_app)
        resp = client.post(
            f"/api/v1/workspaces/{ws_id}/investigations/v0",
            headers={"Authorization": "Bearer valid-token"},
            json={"query": "What SSO issues are customers reporting?"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["outcome"] == "COMPLETED"
        assert body["validation_passed"] is True
        assert body["provenance"] == "customer_uploaded"
        assert not any("Synthetic TaskFlow" in lim for lim in body["limitations"])
