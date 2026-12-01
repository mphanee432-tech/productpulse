"""Offline unit tests for POC-10 (SSE Progress Streaming, Disconnection & Event Replay)."""

from __future__ import annotations

import json
import uuid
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
    get_run_event_store,
)
from app.core.auth import (
    AUTH_REQUIRED_CODE,
    WORKSPACE_ACCESS_DENIED_CODE,
    AuthenticatedUser,
    AuthenticationError,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.run_events import (
    InMemoryRunEventStore,
    format_sse_frame,
    load_investigation_events_migration_sql,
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
                    key_findings=["Observed 6.17% churn in 2026-11."],
                    hypotheses=["Timeouts may correlate with higher enterprise churn."],
                    recommended_actions=["Profile slow queries."],
                    cited_evidence_ids=["ev_churn_2026-11", "ev_ticket_t-1"],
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


def _parse_sse_stream(raw_text: str) -> list[dict[str, Any]]:
    """Parse SSE text/event-stream blocks into structured {id, event, data} dicts."""
    frames: list[dict[str, Any]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        frame: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("id:"):
                frame["id"] = int(line[3:].strip())
            elif line.startswith("event:"):
                frame["event"] = line[6:].strip()
            elif line.startswith("data:"):
                frame["data"] = json.loads(line[5:].strip())
        if frame:
            frames.append(frame)
    return frames


def _build_sse_test_client(
    *,
    role: str = "admin",
    valid_token: str = "valid-jwt",
    store: InMemoryRunEventStore | None = None,
) -> tuple[TestClient, InMemoryRunEventStore, uuid.UUID]:
    app = create_app()
    user_id = uuid.uuid4()
    user = AuthenticatedUser(user_id=user_id, email="pm@taskflow.test")
    event_store = store or InMemoryRunEventStore()

    app.dependency_overrides[get_database_url] = lambda: "postgresql://u:p@localhost:5432/test"
    app.dependency_overrides[get_checkpoint_database_url] = (
        lambda: "postgresql://u:p@localhost:5432/test"
    )
    app.dependency_overrides[get_model_adapter] = lambda: _StubModelAdapter()
    app.dependency_overrides[get_embedding_adapter] = lambda: _StubEmbeddingAdapter()
    from app.api.v1.routes import get_governance_store
    from app.db.governance import InMemoryGovernanceStore

    gov_store = InMemoryGovernanceStore()
    app.dependency_overrides[get_run_event_store] = lambda: event_store
    app.dependency_overrides[get_governance_store] = lambda: gov_store

    def _verify(token: str) -> AuthenticatedUser:
        if token != valid_token:
            raise AuthenticationError("Invalid token")
        return user

    app.dependency_overrides[get_jwt_verifier] = lambda: _verify
    app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: role)
    return TestClient(app), event_store, user_id


class TestPoc10SseStreamingAndReplay:
    """Verify 0004 RLS migration, SSE frames, RBAC enforcement, and after_sequence replay."""

    def test_migration_0004_enforces_rls_and_unique_sequence_constraint(self) -> None:
        sql = load_investigation_events_migration_sql()
        for table in ("public.investigation_runs", "public.run_events"):
            assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
            assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
            assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql
            assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO productpulse_rls_poc;" in sql
        assert "UNIQUE (investigation_id, sequence)" in sql
        assert "NULLIF(current_setting('app.current_workspace_id', true), '')::uuid" in sql

    def test_format_sse_frame_produces_valid_wire_format(self) -> None:
        raw = format_sse_frame(1, "investigation_started", {"investigation_id": "abc"})
        assert raw == 'id: 1\nevent: investigation_started\ndata: {"investigation_id": "abc"}\n\n'

    def test_sse_stream_enforces_auth_and_viewer_rbac(self) -> None:
        ws = uuid.uuid4()
        client, _, _ = _build_sse_test_client(role="viewer")

        # Missing token -> 401 AUTH_REQUIRED
        resp_unauth = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0/stream",
            json={"query": "Why has enterprise customer churn increased?"},
        )
        assert resp_unauth.status_code == 401
        assert resp_unauth.json()["detail"]["code"] == AUTH_REQUIRED_CODE

        # Viewer role -> 403 WORKSPACE_ACCESS_DENIED
        resp_viewer = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0/stream",
            json={"query": "Why has enterprise customer churn increased?"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert resp_viewer.status_code == 403
        assert resp_viewer.json()["detail"]["code"] == WORKSPACE_ACCESS_DENIED_CODE

    def test_sse_stream_emits_ordered_events_persists_and_replays_after_sequence(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()
        client, _, _ = _build_sse_test_client(role="analyst")

        @contextmanager
        def _fake_checkpointer(_url: str, *, run_setup: bool = False):
            yield MemorySaver()

        monkeypatch.setattr("app.api.v1.routes.open_postgres_checkpointer", _fake_checkpointer)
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
                    excerpt="Queries time out after 30s.",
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

        resp = client.post(
            f"/api/v1/workspaces/{ws}/investigations/v0/stream",
            json={"query": "Why has enterprise customer churn increased?", "top_k": 6},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"

        frames = _parse_sse_stream(resp.text)
        assert len(frames) >= 4
        # Strictly increasing sequence IDs
        seq_ids = [f["id"] for f in frames]
        assert seq_ids == list(range(1, len(frames) + 1))
        assert frames[0]["event"] == "investigation_started"
        assert frames[-1]["event"] == "investigation_completed"
        assert any(f["event"] == "validation_completed" for f in frames)

        investigation_id = frames[0]["data"]["investigation_id"]
        final_payload = frames[-1]["data"]["result"]
        assert final_payload["outcome"] == "COMPLETED"
        assert final_payload["validation_passed"] is True

        # Replay endpoint returns ONLY events with sequence > after_sequence
        replay_resp = client.get(
            f"/api/v1/workspaces/{ws}/investigations/{investigation_id}/events?after_sequence=2",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert replay_resp.status_code == 200
        replay_data = replay_resp.json()
        assert replay_data["investigation_id"] == investigation_id
        assert replay_data["status"] == "COMPLETED"
        assert replay_data["result_payload"] is not None
        assert all(ev["sequence"] > 2 for ev in replay_data["events"])
        assert len(replay_data["events"]) == len(frames) - 2
