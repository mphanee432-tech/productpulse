"""Opt-in live V1-S5 (FR-100) 50-Case Single-Agent Baseline Evaluation entrypoint.

Skipped unless `RUN_LIVE_DB_TESTS=1`. Executes:
- 35 deterministic SQL, retrieval, and security checks against live Supabase stores
- 15 live `single_agent` investigations (with 2s pacing to respect free-tier RPM)
- Writes `docs/evals/v1-baseline-results.json` and `docs/evals/v1-single-agent-baseline-report.md`
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from app.api.v1.routes import DEMO_WORKSPACE_ID
from app.core.auth import apply_auth_migration
from app.core.db_config import load_database_settings
from app.db.analytics import PostgresAnalyticsStore
from app.db.feedback import PostgresFeedbackStore
from app.db.ingestion import apply_data_ingestion_migration
from app.db.rls_poc import apply_rls_poc_migration
from app.db.run_events import apply_investigation_events_migration
from app.db.workspaces import apply_workspace_listing_rls_migration
from app.evals.v1_baseline_evaluator import (
    DEFAULT_EVAL_JSON_PATH,
    DEFAULT_EVAL_MD_PATH,
    render_v1_baseline_markdown,
    run_v1_baseline_evaluation,
)
from app.integrations.embeddings.gemini_embedding import (
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.orchestration.checkpoint_poc import open_postgres_checkpointer
from app.orchestration.investigation_graph import run_v0_investigation_graph
from app.orchestration.investigation_state import ExecutionMode, InvestigationState
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    apply_taskflow_migration,
    seed_taskflow_workspace,
)

pytestmark = pytest.mark.live_db


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_DB_TESTS") != "1",
    reason="Opt-in live V1 Baseline Evaluation (FR-100); set RUN_LIVE_DB_TESTS=1 to execute.",
)
def test_live_v1_single_agent_baseline_eval_fr100() -> None:
    db_settings = load_database_settings()
    emb_settings = load_embedding_settings()
    llm_settings = load_fallback_settings()
    if not emb_settings.has_api_key():
        pytest.skip("GEMINI_API_KEY is not configured for Gemini embeddings.")

    db_url = db_settings.database_url.get_secret_value()
    checkpoint_url = db_settings.checkpoint_database_url.get_secret_value()

    apply_rls_poc_migration(db_url)
    apply_taskflow_migration(db_url)
    apply_auth_migration(db_url)
    apply_investigation_events_migration(db_url)
    apply_workspace_listing_rls_migration(db_url)
    apply_data_ingestion_migration(db_url)

    embedder = GeminiEmbeddingAdapter(settings=emb_settings)
    model_adapter = FallbackModelAdapter(settings=llm_settings)

    analytics_store = PostgresAnalyticsStore(db_url)
    feedback_store = PostgresFeedbackStore(db_url)

    # Seed TaskFlow demo workspace idempotently if not already populated
    themes = feedback_store.get_themes(workspace_id=DEMO_WORKSPACE_ID)
    if themes.total_records < 85:
        seed_taskflow_workspace(
            db_url,
            workspace_id=DEMO_WORKSPACE_ID,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedder,
        )

    with open_postgres_checkpointer(checkpoint_url, run_setup=True) as checkpointer:

        def _live_graph_runner(
            *,
            workspace_id: uuid.UUID | str,
            query: str,
            execution_mode: ExecutionMode,
            thread_id: str,
            checkpointer: Any,
            dataset_version: str,
            top_k: int,
        ) -> InvestigationState:
            del checkpointer
            return run_v0_investigation_graph(
                db_url=db_url,
                workspace_id=workspace_id,
                query=query,
                model_adapter=model_adapter,
                embedding_adapter=embedder,
                checkpointer=checkpointer_ctx,
                thread_id=thread_id,
                dataset_version=dataset_version,
                top_k=top_k,
                execution_mode=execution_mode,
            )

        checkpointer_ctx = checkpointer
        report = run_v1_baseline_evaluation(
            workspace_id=DEMO_WORKSPACE_ID,
            graph_runner=_live_graph_runner,
            analytics_store=analytics_store,
            feedback_store=feedback_store,
            run_mode="live_supabase",
            pace_seconds=2.0,
        )

    DEFAULT_EVAL_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_EVAL_JSON_PATH.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    DEFAULT_EVAL_MD_PATH.write_text(render_v1_baseline_markdown(report), encoding="utf-8")

    assert report.total_cases == 50
    assert DEFAULT_EVAL_JSON_PATH.exists()
    assert DEFAULT_EVAL_MD_PATH.exists()
