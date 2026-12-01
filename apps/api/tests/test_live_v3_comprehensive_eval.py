"""Opt-in live V3-S3 (FR-102 3-Way, FR-103 Models, FR-104 Regression) Benchmark Entrypoint.

Skipped unless `RUN_LIVE_DB_TESTS=1`. Writes real measured artifacts into `docs/evals/v3-*`
only during explicit live execution against Supabase + FallbackModelAdapter.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from app.api.v1.routes import DEMO_WORKSPACE_ID
from app.core.auth import apply_auth_migration
from app.core.db_config import load_database_settings
from app.db.artifacts import apply_v3_artifacts_migration
from app.db.competitors import apply_v2_competitors_migration
from app.db.feedback import PostgresFeedbackStore
from app.db.governance import apply_v3_governance_migration
from app.db.ingestion import apply_data_ingestion_migration
from app.db.opportunities import apply_v2_opportunities_migration
from app.db.rls_poc import apply_rls_poc_migration
from app.db.run_events import apply_investigation_events_migration
from app.db.workspaces import apply_workspace_listing_rls_migration
from app.evals.v3_comprehensive_evaluator import (
    DEFAULT_V3_FR102_JSON_PATH,
    DEFAULT_V3_FR102_MD_PATH,
    DEFAULT_V3_FR103_JSON_PATH,
    DEFAULT_V3_FR103_MD_PATH,
    ModelEvalConfig,
    render_v3_model_comparison_markdown,
    render_v3_three_way_markdown,
    run_v3_model_comparison,
    run_v3_three_way_benchmark,
)
from app.evals.v3_deepeval_regression import (
    DEFAULT_V3_FR104_JSON_PATH,
    DEFAULT_V3_FR104_MD_PATH,
    render_v3_regression_markdown,
    run_v3_regression_suite,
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


def _bootstrap_live_env() -> tuple[str, str, GeminiEmbeddingAdapter, FallbackModelAdapter]:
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
    apply_v2_opportunities_migration(db_url)
    apply_v2_competitors_migration(db_url)
    apply_v3_artifacts_migration(db_url)
    apply_v3_governance_migration(db_url)

    embedder = GeminiEmbeddingAdapter(settings=emb_settings)
    model_adapter = FallbackModelAdapter(settings=llm_settings)
    feedback_store = PostgresFeedbackStore(db_url)
    if feedback_store.get_themes(workspace_id=DEMO_WORKSPACE_ID).total_records < 85:
        seed_taskflow_workspace(
            db_url,
            workspace_id=DEMO_WORKSPACE_ID,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedder,
        )
    return db_url, checkpoint_url, embedder, model_adapter


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_DB_TESTS") != "1",
    reason="Opt-in live V3 FR-102/FR-104 Comprehensive Eval; set RUN_LIVE_DB_TESTS=1 to execute.",
)
def test_live_v3_fr102_and_fr104_comprehensive_eval() -> None:
    db_url, checkpoint_url, embedder, model_adapter = _bootstrap_live_env()

    with open_postgres_checkpointer(checkpoint_url, run_setup=True) as checkpointer:
        cp_ctx = checkpointer

        def _live_runner(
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
                checkpointer=cp_ctx,
                thread_id=thread_id,
                dataset_version=dataset_version,
                top_k=top_k,
                execution_mode=execution_mode,
            )

        fr102 = run_v3_three_way_benchmark(
            workspace_id=DEMO_WORKSPACE_ID,
            graph_runner=_live_runner,
            run_mode="live_supabase",
            pace_seconds=2.0,
        )
        fr104 = run_v3_regression_suite(
            workspace_id=DEMO_WORKSPACE_ID,
            graph_runner=_live_runner,
            judge_adapter=model_adapter,
            max_e2e_cases=5,
            run_mode="live_supabase",
        )

    DEFAULT_V3_FR102_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_V3_FR102_JSON_PATH.write_text(fr102.model_dump_json(indent=2), encoding="utf-8")
    DEFAULT_V3_FR102_MD_PATH.write_text(render_v3_three_way_markdown(fr102), encoding="utf-8")
    DEFAULT_V3_FR104_JSON_PATH.write_text(fr104.model_dump_json(indent=2), encoding="utf-8")
    DEFAULT_V3_FR104_MD_PATH.write_text(render_v3_regression_markdown(fr104), encoding="utf-8")

    assert fr102.total_cases == 15
    assert DEFAULT_V3_FR102_JSON_PATH.exists()
    assert DEFAULT_V3_FR104_JSON_PATH.exists()


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_DB_TESTS") != "1",
    reason="Opt-in live V3 FR-103 Model Comparison; set RUN_LIVE_DB_TESTS=1 to execute.",
)
def test_live_v3_fr103_model_comparison() -> None:
    db_url, checkpoint_url, embedder, model_adapter = _bootstrap_live_env()
    llm_settings = load_fallback_settings()
    configs: list[ModelEvalConfig] = []
    for provider in llm_settings.configured_providers():
        configs.append(
            ModelEvalConfig(
                config_id=f"{provider}_default",
                provider=provider,
                model_id=llm_settings.model_for_provider(provider),
                prompt_version="v3.0",
            )
        )
    if len(configs) < 2:
        pytest.skip("Need at least 2 configured LLM providers for FR-103 live model comparison.")

    with open_postgres_checkpointer(checkpoint_url, run_setup=True) as checkpointer:
        cp_ctx = checkpointer

        def _runner_for_cfg(_cfg: ModelEvalConfig) -> Any:
            def _run(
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
                    checkpointer=cp_ctx,
                    thread_id=thread_id,
                    dataset_version=dataset_version,
                    top_k=top_k,
                    execution_mode=execution_mode,
                )

            return _run

        fr103 = run_v3_model_comparison(
            workspace_id=DEMO_WORKSPACE_ID,
            model_configs=configs[:2],
            runner_for_config=_runner_for_cfg,
            max_cases=5,
            run_mode="live_supabase",
            pace_seconds=2.0,
        )

    DEFAULT_V3_FR103_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_V3_FR103_JSON_PATH.write_text(fr103.model_dump_json(indent=2), encoding="utf-8")
    DEFAULT_V3_FR103_MD_PATH.write_text(render_v3_model_comparison_markdown(fr103), encoding="utf-8")
    assert DEFAULT_V3_FR103_JSON_PATH.exists()
