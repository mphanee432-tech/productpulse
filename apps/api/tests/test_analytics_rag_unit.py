"""Offline unit tests for V0 TaskFlow seed, POC-06 Governed Analytics, and POC-07 Hybrid RAG."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from app.integrations.embeddings.gemini_embedding import (
    DEFAULT_GEMINI_EMBEDDING_DIMS,
    DEFAULT_GEMINI_EMBEDDING_MODEL,
    EmbeddingAdapterError,
    EmbeddingConfigError,
    EmbeddingSettings,
    GeminiEmbeddingAdapter,
    format_document_for_embedding,
    format_query_for_embedding,
    normalize_and_validate_vector,
)
from app.retrieval.hybrid_rag import (
    RetrievedEvidence,
    fuse_rrf_rankings,
    hybrid_search_support_tickets,
)
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    generate_taskflow_dataset,
    load_taskflow_migration_sql,
)
from app.tools.governed_analytics import (
    get_feedback_counts,
    get_monthly_churn,
    get_mrr,
    get_segment_metrics,
)

GROUND_TRUTH_PATH = Path(__file__).resolve().parent / "fixtures" / "taskflow_s01_ground_truth.json"


def _load_ground_truth() -> dict[str, Any]:
    return json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))


class TestTaskFlowMigrationContract:
    """Verify 0002_v0_taskflow_analytics_rag.sql enforces pgvector(1536), FTS GIN, HNSW, and RLS."""

    def test_migration_sql_contains_required_tables_indexes_and_rls(self) -> None:
        sql = load_taskflow_migration_sql()
        assert "CREATE EXTENSION IF NOT EXISTS vector;" in sql
        assert "VECTOR(1536)" in sql
        assert "USING gin(search_vector)" in sql
        assert "USING hnsw (embedding vector_cosine_ops)" in sql
        assert "GRANT USAGE ON SCHEMA extensions TO productpulse_rls_poc;" in sql
        assert "NULLIF(current_setting('app.current_workspace_id', true), '')::uuid" in sql

        for table in (
            "public.taskflow_customers",
            "public.taskflow_subscriptions",
            "public.taskflow_usage_events",
            "public.taskflow_support_tickets",
        ):
            assert f"CREATE TABLE IF NOT EXISTS {table}" in sql
            assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
            assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql
            assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO productpulse_rls_poc;" in sql


class TestTaskFlowSeedDeterminismAndScenarioS01:
    """Verify deterministic seed=42 reproducibility and exact Scenario S01 ground truth."""

    def test_seed_is_deterministic_and_workspace_isolated(self) -> None:
        ws_a = uuid.UUID("11111111-1111-4111-8111-111111111111")
        ws_b = uuid.UUID("22222222-2222-4222-8222-222222222222")

        ds_a1 = generate_taskflow_dataset(ws_a, seed=DEFAULT_SEED)
        ds_a2 = generate_taskflow_dataset(ws_a, seed=DEFAULT_SEED)
        ds_b = generate_taskflow_dataset(ws_b, seed=DEFAULT_SEED)

        assert ds_a1 == ds_a2
        assert {c.id for c in ds_a1.customers}.isdisjoint({c.id for c in ds_b.customers})
        assert {t.id for t in ds_a1.support_tickets}.isdisjoint({t.id for t in ds_b.support_tickets})

    def test_scenario_s01_matches_golden_ground_truth(self) -> None:
        gt = _load_ground_truth()
        ws = uuid.UUID("11111111-1111-4111-8111-111111111111")
        ds = generate_taskflow_dataset(ws, dataset_version=gt["dataset_version"], seed=gt["seed"])

        assert len(ds.customers) == gt["counts"]["customers_total"]
        assert len(ds.support_tickets) == gt["counts"]["support_tickets_total"]

        cust_segment = {c.id: c.segment for c in ds.customers}

        # Verify enterprise churn rises from 3.8% in 2026-10 to 6.2% in 2026-11
        for period_month in ("2026-10", "2026-11"):
            ent_subs = [
                s
                for s in ds.subscriptions
                if s.period_month == period_month and cust_segment[s.customer_id] == "enterprise"
            ]
            ent_churned = sum(1 for s in ent_subs if s.status == "churned")
            ent_churn_pct = round(ent_churned * 100.0 / len(ent_subs), 2)
            expected = gt["metrics"]["enterprise_churn_pct"][period_month]
            assert len(ent_subs) == expected["total"]
            assert ent_churned == expected["churned"]
            assert abs(ent_churn_pct - expected["exact"]) <= expected["tolerance_pct"]
            assert round(ent_churn_pct, 1) == expected["rounded_1dp"]

            # Verify overall churn and active MRR
            all_subs = [s for s in ds.subscriptions if s.period_month == period_month]
            all_churned = sum(1 for s in all_subs if s.status == "churned")
            overall_churn_pct = round(all_churned * 100.0 / len(all_subs), 2)
            expected_overall = gt["metrics"]["overall_churn_pct"][period_month]
            assert abs(overall_churn_pct - expected_overall["exact"]) <= expected_overall["tolerance_pct"]

            active_mrr_overall = sum(float(s.monthly_mrr) for s in all_subs if s.status == "active")
            assert active_mrr_overall == pytest.approx(gt["metrics"]["active_mrr_usd"][period_month]["overall"])

        # Verify support ticket counts by category and enterprise performance count
        for category, expected_count in gt["counts"]["support_tickets_by_category"].items():
            actual_count = sum(1 for t in ds.support_tickets if t.category == category)
            assert actual_count == expected_count

        ent_perf = sum(
            1
            for t in ds.support_tickets
            if t.category == "performance" and cust_segment[t.customer_id] == "enterprise"
        )
        assert ent_perf == gt["counts"]["enterprise_performance_tickets"]


class TestGeminiEmbeddingAdapterUnit:
    """Verify 1536-dim validation, normalization, and strict error handling."""

    def test_normalize_and_validate_vector_enforces_1536_dims(self) -> None:
        raw = [3.0, 4.0] + [0.0] * (DEFAULT_GEMINI_EMBEDDING_DIMS - 2)
        vec = normalize_and_validate_vector(raw, expected_dims=DEFAULT_GEMINI_EMBEDDING_DIMS)
        assert len(vec) == DEFAULT_GEMINI_EMBEDDING_DIMS
        assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-6)
        assert math.isclose(vec[0], 0.6, rel_tol=1e-6)
        assert math.isclose(vec[1], 0.8, rel_tol=1e-6)

        with pytest.raises(EmbeddingAdapterError, match="dimension mismatch"):
            normalize_and_validate_vector([0.1] * 768, expected_dims=1536)

        with pytest.raises(EmbeddingAdapterError, match="empty vector"):
            normalize_and_validate_vector([], expected_dims=1536)

        with pytest.raises(EmbeddingAdapterError, match="zero L2 norm"):
            normalize_and_validate_vector([0.0] * 1536, expected_dims=1536)

        with pytest.raises(EmbeddingAdapterError, match="non-finite"):
            normalize_and_validate_vector([float("nan")] + [0.1] * 1535, expected_dims=1536)

    def test_adapter_requires_api_key_when_no_client_injected(self) -> None:
        settings = EmbeddingSettings(_env_file=None, GEMINI_API_KEY=None)  # type: ignore[call-arg]
        with pytest.raises(EmbeddingConfigError, match="GEMINI_API_KEY"):
            GeminiEmbeddingAdapter(settings=settings)

    def test_adapter_passes_model_and_1536_dims_to_client(self) -> None:
        calls: list[dict[str, Any]] = []

        class _FakeEmbeddingItem:
            def __init__(self, values: list[float]) -> None:
                self.values = values

        class _FakeResponse:
            def __init__(self, contents: list[Any]) -> None:
                self.embeddings = []
                for content in contents:
                    # Encode first payload character ordinal after "| text: " or "| query: "
                    text = content.parts[0].text
                    payload = text.split("| text: ", 1)[-1].split("| query: ", 1)[-1]
                    vec = [float(ord(payload[0])), 1.0] + [0.0] * (
                        DEFAULT_GEMINI_EMBEDDING_DIMS - 2
                    )
                    self.embeddings.append(_FakeEmbeddingItem(vec))

        class _FakeModels:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                calls.append(
                    {
                        "model": model,
                        "contents": list(contents),
                        "output_dimensionality": config.output_dimensionality,
                        "task_type": config.task_type,
                    }
                )
                return _FakeResponse(contents)

        class _FakeClient:
            models = _FakeModels()

        settings = EmbeddingSettings(_env_file=None)  # type: ignore[call-arg]
        adapter = GeminiEmbeddingAdapter(settings=settings, client=_FakeClient(), batch_size=2)

        doc_vecs = adapter.embed_documents(
            [
                "alpha doc",
                format_document_for_embedding("beta doc", title="Beta Title"),
                "gamma doc",
            ]
        )
        query_vec = adapter.embed_query("slow dashboard timeout")

        assert len(doc_vecs) == 3
        assert all(len(v) == 1536 for v in doc_vecs)
        # Verify exact input order preserved (ord('a') < ord('b') < ord('g') -> v[0] strictly increases)
        assert doc_vecs[0][0] < doc_vecs[1][0] < doc_vecs[2][0]
        assert len(query_vec) == 1536
        assert len(calls) == 3
        assert calls[0]["model"] == DEFAULT_GEMINI_EMBEDDING_MODEL
        assert calls[0]["output_dimensionality"] == 1536
        assert calls[0]["task_type"] is None
        assert len(calls[0]["contents"]) == 2
        assert calls[0]["contents"][0].parts[0].text == "title: none | text: alpha doc"
        assert calls[0]["contents"][1].parts[0].text == "title: Beta Title | text: beta doc"
        assert calls[1]["contents"][0].parts[0].text == "title: none | text: gamma doc"
        assert calls[2]["task_type"] is None
        assert (
            calls[2]["contents"][0].parts[0].text
            == "task: search result | query: slow dashboard timeout"
        )
        # Verify idempotency of formatters
        assert (
            format_document_for_embedding("title: T | text: Body")
            == "title: T | text: Body"
        )
        assert (
            format_query_for_embedding("task: search result | query: slow")
            == "task: search result | query: slow"
        )

    def test_adapter_falls_back_per_item_when_batch_collapses_and_rejects_count_mismatch(
        self,
    ) -> None:
        class _FakeEmbeddingItem:
            def __init__(self, values: list[float]) -> None:
                self.values = values

        class _FakeResponse:
            def __init__(self, vectors: list[list[float]]) -> None:
                self.embeddings = [_FakeEmbeddingItem(v) for v in vectors]

        # 1. Batch call returns 1 collapsed vector -> adapter falls back per item preserving order
        class _CollapsingModels:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                text = contents[0].parts[0].text
                payload = text.split("| text: ", 1)[-1]
                vec = [float(ord(payload[0])), 1.0] + [0.0] * (DEFAULT_GEMINI_EMBEDDING_DIMS - 2)
                return _FakeResponse([vec])

        class _CollapsingClient:
            models = _CollapsingModels()

        settings = EmbeddingSettings(_env_file=None)  # type: ignore[call-arg]
        adapter = GeminiEmbeddingAdapter(settings=settings, client=_CollapsingClient(), batch_size=10)
        vecs = adapter.embed_documents(["alpha", "beta", "gamma"])
        assert len(vecs) == 3
        assert vecs[0][0] < vecs[1][0] < vecs[2][0]

        # 2. Partial count mismatch (2 vectors for 3 inputs) must still raise EmbeddingAdapterError
        class _MismatchModels:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                base = [1.0] + [0.0] * (DEFAULT_GEMINI_EMBEDDING_DIMS - 1)
                return _FakeResponse([base, base])

        class _MismatchClient:
            models = _MismatchModels()

        bad_adapter = GeminiEmbeddingAdapter(settings=settings, client=_MismatchClient(), batch_size=10)
        with pytest.raises(EmbeddingAdapterError, match="count mismatch"):
            bad_adapter.embed_documents(["doc1", "doc2", "doc3"])

    def test_adapter_bounded_429_retry_parses_delay_and_does_not_retry_400(self) -> None:
        class _FakeEmbeddingItem:
            def __init__(self, values: list[float]) -> None:
                self.values = values

        class _FakeResponse:
            def __init__(self, count: int) -> None:
                base = [1.0] + [0.0] * (DEFAULT_GEMINI_EMBEDDING_DIMS - 1)
                self.embeddings = [_FakeEmbeddingItem(base) for _ in range(count)]

        class _RateLimitError(RuntimeError):
            code = 429

        class _BadRequestError(RuntimeError):
            code = 400

        settings = EmbeddingSettings(_env_file=None)  # type: ignore[call-arg]

        # 1. Transient 429 RESOURCE_EXHAUSTED retries once with parsed retryDelay (54s) and succeeds
        sleeps: list[float] = []
        attempts = {"count": 0}

        class _FlakyModels:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise _RateLimitError(
                        "429 RESOURCE_EXHAUSTED: {'retryDelay': '54s', 'limit': 100}"
                    )
                return _FakeResponse(len(contents))

        class _FlakyClient:
            models = _FlakyModels()

        adapter = GeminiEmbeddingAdapter(
            settings=settings,
            client=_FlakyClient(),
            max_rate_limit_retries=1,
            sleep_fn=sleeps.append,
        )
        vecs = adapter.embed_documents(["ticket one", "ticket two"])
        assert len(vecs) == 2
        assert attempts["count"] == 2
        assert sleeps == [54.0]

        # 2. Persistent 429 exhausts bounded retry and raises EmbeddingAdapterError
        exhausted_sleeps: list[float] = []
        exhausted_attempts = {"count": 0}

        class _Always429Models:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                exhausted_attempts["count"] += 1
                raise _RateLimitError("429 RESOURCE_EXHAUSTED: retryDelay: 999s")

        class _Always429Client:
            models = _Always429Models()

        exhausted_adapter = GeminiEmbeddingAdapter(
            settings=settings,
            client=_Always429Client(),
            max_rate_limit_retries=1,
            max_retry_delay_seconds=65.0,
            sleep_fn=exhausted_sleeps.append,
        )
        with pytest.raises(EmbeddingAdapterError, match="Gemini embedding call failed"):
            exhausted_adapter.embed_query("slow export")
        assert exhausted_attempts["count"] == 2
        assert exhausted_sleeps == [65.0]  # capped at max_retry_delay_seconds

        # 3. Non-rate-limit 400 error must NOT be retried
        non_retry_sleeps: list[float] = []
        non_retry_attempts = {"count": 0}

        class _Always400Models:
            def embed_content(self, *, model: str, contents: list[Any], config: Any) -> _FakeResponse:
                non_retry_attempts["count"] += 1
                raise _BadRequestError("400 INVALID_ARGUMENT")

        class _Always400Client:
            models = _Always400Models()

        non_retry_adapter = GeminiEmbeddingAdapter(
            settings=settings,
            client=_Always400Client(),
            max_rate_limit_retries=1,
            sleep_fn=non_retry_sleeps.append,
        )
        with pytest.raises(EmbeddingAdapterError, match="Gemini embedding call failed"):
            non_retry_adapter.embed_query("invalid")
        assert non_retry_attempts["count"] == 1
        assert non_retry_sleeps == []

    def test_adapter_classifies_sanitized_errors_without_leaking_secrets_or_content(self) -> None:
        settings = EmbeddingSettings(_env_file=None)  # type: ignore[call-arg]
        secret_leak = "AIzaSySUPER_SECRET_KEY_12345"
        confidential_text = "CONFIDENTIAL_CUSTOMER_REVENUE_999"

        cases = [
            (400, "INVALID_ARGUMENT", "invalid_request"),
            (401, "UNAUTHENTICATED", "auth_error"),
            (403, "PERMISSION_DENIED", "auth_error"),
            (404, "NOT_FOUND", "model_not_found"),
            (429, "RESOURCE_EXHAUSTED", "quota_exhausted"),
            (503, "UNAVAILABLE", "service_error"),
        ]

        for code, api_status, expected_category in cases:
            class _FakeApiError(RuntimeError):
                pass

            err = _FakeApiError(
                f"HTTP {code} {api_status} key={secret_leak} doc={confidential_text}"
            )
            err.code = code  # type: ignore[attr-defined]
            err.status = api_status  # type: ignore[attr-defined]

            class _ErrorModels:
                def embed_content(
                    self, *, model: str, contents: list[Any], config: Any, _e: Exception = err
                ) -> Any:
                    raise _e

            class _ErrorClient:
                models = _ErrorModels()

            adapter = GeminiEmbeddingAdapter(
                settings=settings,
                client=_ErrorClient(),
                max_rate_limit_retries=0,
            )
            with pytest.raises(EmbeddingAdapterError) as exc_info:
                adapter.embed_documents([confidential_text])

            exc = exc_info.value
            assert exc.error_category == expected_category
            assert exc.http_status == code
            msg = str(exc)
            assert expected_category in msg
            assert f"HTTP {code}" in msg
            assert secret_leak not in msg
            assert confidential_text not in msg


class TestGovernedAnalyticsAndHybridRagOffline:
    """Verify SQL injection rejection, RRF math, deduplication, and mocked DB cursor calls."""

    def test_governed_analytics_rejects_raw_sql_and_invalid_filters(self) -> None:
        ws = uuid.uuid4()
        with pytest.raises(ValueError, match="prohibited"):
            get_monthly_churn("postgresql://u:p@h:5432/db", ws, "2026-11; DROP TABLE users")
        with pytest.raises(ValueError, match="Unsupported segment"):
            get_mrr("postgresql://u:p@h:5432/db", ws, "2026-11", segment="vip_hack")
        with pytest.raises(ValueError, match="Unsupported category"):
            get_feedback_counts("postgresql://u:p@h:5432/db", ws, category="unknown_cat")

    def test_governed_analytics_executes_read_only_and_returns_evidence_items(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        executed_sql: list[str] = []
        ws = uuid.uuid4()

        class _FakeCursor:
            def __init__(self, row: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None) -> None:
                self._row = row
                self._rows = rows or []

            def execute(self, sql: str, params: Any = None) -> None:
                executed_sql.append(sql.strip())

            def fetchone(self) -> dict[str, Any] | None:
                return self._row

            def fetchall(self) -> list[dict[str, Any]]:
                return self._rows

        responses = iter(
            [
                _FakeCursor(row={"total_accounts": 81, "churned_accounts": 5}),
                _FakeCursor(row={"active_accounts": 76, "active_mrr": 190000.00}),
                _FakeCursor(
                    rows=[
                        {
                            "segment": "enterprise",
                            "total_accounts": 81,
                            "churned_accounts": 5,
                            "active_accounts": 76,
                            "active_mrr": 190000.00,
                        }
                    ]
                ),
                _FakeCursor(row={"ticket_count": 36}),
            ]
        )

        @contextmanager
        def _fake_scoped_cursor(db_url: str, *, workspace_id: Any) -> Iterator[_FakeCursor]:
            yield next(responses)

        monkeypatch.setattr("app.tools.governed_analytics.tenant_scoped_cursor", _fake_scoped_cursor)

        churn = get_monthly_churn("postgresql://u:p@h:5432/db", ws, "2026-11", segment="enterprise")
        mrr = get_mrr("postgresql://u:p@h:5432/db", ws, "2026-11", segment="enterprise")
        seg_items = get_segment_metrics("postgresql://u:p@h:5432/db", ws, "2026-11")
        fb = get_feedback_counts("postgresql://u:p@h:5432/db", ws, category="performance", segment="enterprise")

        assert churn.value == 6.17
        assert churn.provenance == "synthetic"
        assert churn.source_type == "governed_sql"
        assert mrr.value == 190000.0
        assert len(seg_items) == 2
        assert fb.value == 36
        assert executed_sql.count("SET TRANSACTION READ ONLY") == 4

    def test_rrf_fusion_math_and_deduplication(self) -> None:
        row_a = {
            "id": "aaa",
            "subject": "Dashboard query timeout",
            "body": "Enterprise dashboard queries time out after 30 seconds.",
            "category": "performance",
            "severity": "critical",
            "segment": "enterprise",
        }
        row_b = {
            "id": "bbb",
            "subject": "Slow CSV export",
            "body": "Exporting CSV takes 45 seconds and fails.",
            "category": "performance",
            "severity": "high",
            "segment": "enterprise",
        }
        row_c = {
            "id": "ccc",
            "subject": "Billing invoice update",
            "body": "Add PO reference to invoice.",
            "category": "billing",
            "severity": "low",
            "segment": "smb",
        }

        # row_a is rank 2 in vector and rank 1 in FTS -> highest combined RRF score
        # duplicate row_b in vector_rows should be ignored after first occurrence
        fused = fuse_rrf_rankings(
            [row_b, row_a, row_b],
            [row_a, row_c],
            rrf_k=60,
            top_k=2,
            dataset_version=DEFAULT_DATASET_VERSION,
        )

        assert len(fused) == 2
        assert fused[0].ticket_id == "aaa"
        expected_a = round(1.0 / (60 + 2) + 1.0 / (60 + 1), 6)
        assert fused[0].rrf_score == expected_a
        assert fused[0].vector_rank == 2
        assert fused[0].fts_rank == 1
        assert fused[0].source_ref == "taskflow_support_tickets:aaa"
        assert fused[0].provenance == "synthetic"

        assert fused[1].ticket_id == "bbb"
        assert fused[1].rrf_score == round(1.0 / (60 + 1), 6)
        assert fused[1].vector_rank == 1
        assert fused[1].fts_rank is None

    def test_hybrid_search_uses_read_only_cursor_and_embedding_adapter(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = uuid.uuid4()
        executed_queries: list[str] = []

        class _FakeEmbeddingAdapter:
            model_id = DEFAULT_GEMINI_EMBEDDING_MODEL
            dimensions = DEFAULT_GEMINI_EMBEDDING_DIMS

            def embed_documents(self, texts: Any) -> list[list[float]]:
                return [[1.0] + [0.0] * 1535 for _ in texts]

            def embed_query(self, text: str) -> list[float]:
                return [1.0] + [0.0] * 1535

        class _FakeCursor:
            def __init__(self) -> None:
                self._call_idx = 0

            def execute(self, sql: str, params: Any = None) -> None:
                executed_queries.append(sql.strip())

            def fetchall(self) -> list[dict[str, Any]]:
                self._call_idx += 1
                if self._call_idx == 1:
                    return [
                        {
                            "id": "t-1",
                            "subject": "Timeout on analytics",
                            "body": "Query timeout on enterprise board.",
                            "category": "performance",
                            "severity": "critical",
                            "segment": "enterprise",
                        }
                    ]
                return [
                    {
                        "id": "t-1",
                        "subject": "Timeout on analytics",
                        "body": "Query timeout on enterprise board.",
                        "category": "performance",
                        "severity": "critical",
                        "segment": "enterprise",
                    }
                ]

        @contextmanager
        def _fake_scoped_cursor(db_url: str, *, workspace_id: Any) -> Iterator[_FakeCursor]:
            yield _FakeCursor()

        monkeypatch.setattr("app.retrieval.hybrid_rag.tenant_scoped_cursor", _fake_scoped_cursor)

        results = hybrid_search_support_tickets(
            "postgresql://u:p@h:5432/db",
            workspace_id=ws,
            query="enterprise dashboard timeout",
            embedding_adapter=_FakeEmbeddingAdapter(),
            top_k=5,
        )

        assert len(results) == 1
        assert isinstance(results[0], RetrievedEvidence)
        assert results[0].ticket_id == "t-1"
        assert results[0].vector_rank == 1
        assert results[0].fts_rank == 1
        assert executed_queries[0] == "SET TRANSACTION READ ONLY"
        assert any("<=>" in q for q in executed_queries)
        assert any("plainto_tsquery" in q for q in executed_queries)
