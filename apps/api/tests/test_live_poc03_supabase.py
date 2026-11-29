"""Opt-in live Supabase + Gemini end-to-end test for POC-03 Multi-Agent Investigation.

Run explicitly via:
    $env:RUN_LIVE_DB_TESTS="1"
    .venv\\Scripts\\pytest.exe tests/test_live_poc03_supabase.py -m live_db -v -s
"""

from __future__ import annotations

import os
import uuid

import pytest
from langchain_core.runnables import RunnableConfig

from app.core.db_config import load_database_settings
from app.db.rls_poc import apply_rls_poc_migration
from app.integrations.embeddings.gemini_embedding import (
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.orchestration.checkpoint_poc import open_postgres_checkpointer
from app.orchestration.investigation_graph import run_v0_investigation_graph
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    apply_taskflow_migration,
    cleanup_taskflow_workspace,
    seed_taskflow_workspace,
)

pytestmark = [
    pytest.mark.live_db,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_DB_TESTS") != "1",
        reason="Opt-in live Supabase + Gemini POC-03 test; set RUN_LIVE_DB_TESTS=1 to execute.",
    ),
]


def test_live_poc03_parallel_multi_agent_investigation_with_postgres_checkpoint() -> None:
    db_settings = load_database_settings()
    emb_settings = load_embedding_settings()
    llm_settings = load_fallback_settings()
    if not emb_settings.has_api_key():
        pytest.skip("GEMINI_API_KEY is not configured for Gemini embeddings.")

    db_url = db_settings.database_url.get_secret_value()
    checkpoint_url = db_settings.checkpoint_database_url.get_secret_value()
    embedding_adapter = GeminiEmbeddingAdapter(settings=emb_settings)
    model_adapter = FallbackModelAdapter(settings=llm_settings)

    apply_rls_poc_migration(db_url)
    apply_taskflow_migration(db_url)

    workspace_id = uuid.uuid4()
    thread_id = f"v0-poc03-live-{uuid.uuid4()}"

    try:
        seed_taskflow_workspace(
            db_url,
            workspace_id=workspace_id,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedding_adapter,
        )

        with open_postgres_checkpointer(checkpoint_url, run_setup=True) as checkpointer:
            result = run_v0_investigation_graph(
                db_url=db_url,
                workspace_id=workspace_id,
                query="Why has enterprise customer churn increased?",
                model_adapter=model_adapter,
                embedding_adapter=embedding_adapter,
                checkpointer=checkpointer,
                thread_id=thread_id,
                dataset_version=DEFAULT_DATASET_VERSION,
                top_k=6,
            )
            config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
            persisted_checkpoint = checkpointer.get_tuple(config)

        assert persisted_checkpoint is not None
        assert result["route"] == "both"
        assert "supervisor" in result["agents_executed"]
        assert "analytics_agent" in result["agents_executed"]
        assert "feedback_agent" in result["agents_executed"]
        assert "synthesize_answer" in result["agents_executed"]
        assert result["validation_passed"] is True

        merged = result.get("merged_evidence") or []
        churn_values = [
            float(item["value"])
            for item in merged
            if item.get("metric") == "monthly_logo_churn_pct"
            and item.get("segment") == "enterprise"
        ]
        assert any(abs(v - 3.80) <= 0.05 for v in churn_values)
        assert any(abs(v - 6.17) <= 0.05 for v in churn_values)

        rag_refs = [
            str(item["source_ref"])
            for item in merged
            if str(item.get("source_ref", "")).startswith("taskflow_support_tickets:")
            and item.get("source_type") == "hybrid_rag"
        ]
        assert len(rag_refs) > 0

        synthesis = result.get("synthesis") or {}
        assert synthesis.get("executive_summary")
        assert len(synthesis.get("cited_evidence_ids") or []) > 0

        print(
            f"\n[LIVE POC-03] thread_id={thread_id} route={result['route']} "
            f"agents={result['agents_executed']} validated={result['validation_passed']} "
            f"merged_evidence={len(merged)} cited={len(synthesis.get('cited_evidence_ids') or [])}"
        )
    finally:
        cleanup_taskflow_workspace(
            db_url,
            workspace_id=workspace_id,
            dataset_version=DEFAULT_DATASET_VERSION,
        )
