"""Opt-in live Supabase + Gemini tests for POC-06 (Governed Analytics) & POC-07 (Hybrid RAG).

Run explicitly via:
    $env:RUN_LIVE_DB_TESTS="1"
    .venv\\Scripts\\pytest.exe tests/test_live_poc06_07_supabase.py -m live_db -v -s
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.db_config import load_database_settings
from app.db.rls_poc import tenant_scoped_cursor
from app.integrations.embeddings.gemini_embedding import (
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.retrieval.hybrid_rag import hybrid_search_support_tickets
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    apply_taskflow_migration,
    cleanup_taskflow_workspace,
    seed_taskflow_workspace,
)
from app.tools.governed_analytics import (
    get_feedback_counts,
    get_monthly_churn,
    get_mrr,
    get_segment_metrics,
)

GROUND_TRUTH_PATH = Path(__file__).resolve().parent / "fixtures" / "taskflow_s01_ground_truth.json"

pytestmark = [
    pytest.mark.live_db,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_DB_TESTS") != "1",
        reason="Opt-in live Supabase + Gemini DB test; set RUN_LIVE_DB_TESTS=1 to execute.",
    ),
]


def _load_ground_truth() -> dict[str, Any]:
    return json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))


def test_live_poc06_governed_analytics_and_poc07_hybrid_rag_with_rls() -> None:
    db_settings = load_database_settings()
    emb_settings = load_embedding_settings()
    if not emb_settings.has_api_key():
        pytest.skip("GEMINI_API_KEY is not configured in apps/api/.env or environment.")

    db_url = db_settings.database_url.get_secret_value()
    embedding_adapter = GeminiEmbeddingAdapter(settings=emb_settings)
    gt = _load_ground_truth()

    # Apply idempotent migration 0002 (tables, pgvector 1536, GIN, HNSW, FORCE RLS)
    apply_taskflow_migration(db_url)

    ws_a = uuid.uuid4()
    ws_b = uuid.uuid4()
    ws_b_customer_id = uuid.uuid4()
    ws_b_sub_id = uuid.uuid4()

    try:
        # Seed ws_a with full deterministic TaskFlow S01 dataset + live 1536-dim embeddings
        summary = seed_taskflow_workspace(
            db_url,
            workspace_id=ws_a,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedding_adapter,
        )
        assert summary.customers_inserted == gt["counts"]["customers_total"]
        assert summary.support_tickets_inserted == gt["counts"]["support_tickets_total"]
        assert summary.embeddings_populated is True

        # Insert 1 isolated enterprise subscription into ws_b to prove ws_a cannot see ws_b rows
        with tenant_scoped_cursor(db_url, workspace_id=ws_b) as cur:
            cur.execute(
                """
                INSERT INTO public.taskflow_customers
                    (id, workspace_id, dataset_version, org_name, segment, created_at)
                VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)
                """,
                (
                    str(ws_b_customer_id),
                    str(ws_b),
                    DEFAULT_DATASET_VERSION,
                    "Isolated Workspace B Corp",
                    "enterprise",
                    datetime(2026, 10, 1, 9, 0, tzinfo=UTC),
                ),
            )
            cur.execute(
                """
                INSERT INTO public.taskflow_subscriptions
                    (id, workspace_id, dataset_version, customer_id, plan_tier, monthly_mrr,
                     status, period_month, churned_at)
                VALUES (%s::uuid, %s::uuid, %s, %s::uuid, %s, %s, %s, %s, %s)
                """,
                (
                    str(ws_b_sub_id),
                    str(ws_b),
                    DEFAULT_DATASET_VERSION,
                    str(ws_b_customer_id),
                    "enterprise_annual",
                    Decimal("99999.00"),
                    "active",
                    "2026-11",
                    None,
                ),
            )

        # ------------------------------------------------------------------
        # POC-06: Governed Analytics verified against golden ground truth
        # ------------------------------------------------------------------
        churn_oct = get_monthly_churn(db_url, ws_a, "2026-10", segment="enterprise")
        churn_nov = get_monthly_churn(db_url, ws_a, "2026-11", segment="enterprise")
        mrr_nov_ent = get_mrr(db_url, ws_a, "2026-11", segment="enterprise")
        mrr_nov_all = get_mrr(db_url, ws_a, "2026-11")
        seg_metrics_nov = get_segment_metrics(db_url, ws_a, "2026-11")
        perf_ent_tickets = get_feedback_counts(
            db_url, ws_a, category="performance", segment="enterprise"
        )

        exp_oct = gt["metrics"]["enterprise_churn_pct"]["2026-10"]
        exp_nov = gt["metrics"]["enterprise_churn_pct"]["2026-11"]
        assert abs(float(churn_oct.value) - exp_oct["exact"]) <= exp_oct["tolerance_pct"]
        assert abs(float(churn_nov.value) - exp_nov["exact"]) <= exp_nov["tolerance_pct"]
        assert round(float(churn_oct.value), 1) == 3.8
        assert round(float(churn_nov.value), 1) == 6.2
        assert churn_nov.provenance == "synthetic"
        assert churn_nov.source_type == "governed_sql"

        # ws_a MRR must NOT include ws_b's $99,999 subscription
        assert float(mrr_nov_ent.value) == pytest.approx(
            gt["metrics"]["active_mrr_usd"]["2026-11"]["enterprise"]
        )
        assert float(mrr_nov_all.value) == pytest.approx(
            gt["metrics"]["active_mrr_usd"]["2026-11"]["overall"]
        )
        assert len(seg_metrics_nov) == 6  # 3 segments x (churn + mrr)
        assert perf_ent_tickets.value == gt["counts"]["enterprise_performance_tickets"]

        # ws_b sees ONLY its own $99,999 enterprise MRR and 0 tickets
        ws_b_mrr = get_mrr(db_url, ws_b, "2026-11", segment="enterprise")
        ws_b_tickets = get_feedback_counts(db_url, ws_b)
        assert float(ws_b_mrr.value) == pytest.approx(99999.00)
        assert ws_b_tickets.value == 0

        # ------------------------------------------------------------------
        # POC-07: Hybrid RAG (pgvector 1536 + FTS + RRF k=60) under RLS
        # ------------------------------------------------------------------
        hits_a = hybrid_search_support_tickets(
            db_url,
            workspace_id=ws_a,
            query="enterprise dashboard query timeout and slow CSV export latency",
            embedding_adapter=embedding_adapter,
            top_k=8,
        )
        hits_b = hybrid_search_support_tickets(
            db_url,
            workspace_id=ws_b,
            query="enterprise dashboard query timeout and slow CSV export latency",
            embedding_adapter=embedding_adapter,
            top_k=8,
        )

        assert len(hits_a) > 0
        assert len(hits_b) == 0
        top_hit = hits_a[0]
        assert top_hit.category == "performance"
        assert top_hit.provenance == "synthetic"
        assert top_hit.source_ref.startswith("taskflow_support_tickets:")
        assert top_hit.rrf_score > 0.0
        assert any(
            kw in (top_hit.subject + " " + top_hit.excerpt).lower()
            for kw in ("timeout", "latency", "slow", "export")
        )

        print(
            f"\n[LIVE POC-06/07] ent_churn_2026_10={churn_oct.value}% "
            f"ent_churn_2026_11={churn_nov.value}% "
            f"ent_mrr_2026_11=${mrr_nov_ent.value:,.2f} "
            f"ent_perf_tickets={perf_ent_tickets.value} "
            f"rag_hits_a={len(hits_a)} rag_hits_b={len(hits_b)} "
            f"top_hit=({top_hit.category}, rrf={top_hit.rrf_score}, ref={top_hit.source_ref})"
        )
    finally:
        cleanup_taskflow_workspace(db_url, workspace_id=ws_a, dataset_version=DEFAULT_DATASET_VERSION)
        cleanup_taskflow_workspace(db_url, workspace_id=ws_b, dataset_version=DEFAULT_DATASET_VERSION)
