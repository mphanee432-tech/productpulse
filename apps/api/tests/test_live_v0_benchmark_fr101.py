"""Opt-in live Supabase + Gemini FR-101 Benchmark (Single-Agent vs. Multi-Agent).

Run explicitly via:
    $env:RUN_LIVE_DB_TESTS="1"
    .venv\\Scripts\\pytest.exe tests/test_live_v0_benchmark_fr101.py -m live_db -v -s
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from app.api.v1.routes import (
    DEMO_WORKSPACE_ID,
    EXPECTED_DEMO_CUSTOMERS,
    EXPECTED_DEMO_TICKETS,
    _inspect_seeded_workspace,
)
from app.core.db_config import load_database_settings
from app.db.rls_poc import apply_rls_poc_migration
from app.evals.v0_architecture_benchmark import (
    DEFAULT_BENCHMARK_JSON_PATH,
    DEFAULT_BENCHMARK_MD_PATH,
    run_v0_architecture_benchmark,
    write_benchmark_artifacts,
)
from app.integrations.embeddings.gemini_embedding import (
    GeminiEmbeddingAdapter,
    load_embedding_settings,
)
from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.integrations.llm.fallback_config import load_fallback_settings
from app.orchestration.checkpoint_poc import open_postgres_checkpointer
from app.orchestration.investigation_graph import (
    LoopBudgetConfig,
    run_v0_investigation_graph,
)
from app.orchestration.investigation_state import ExecutionMode, InvestigationState
from app.seed.taskflow_seed import (
    DEFAULT_DATASET_VERSION,
    DEFAULT_SEED,
    apply_taskflow_migration,
    seed_taskflow_workspace,
)

pytestmark = [
    pytest.mark.live_db,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_DB_TESTS") != "1",
        reason="Opt-in live FR-101 benchmark; set RUN_LIVE_DB_TESTS=1 to execute.",
    ),
]


def test_live_fr101_single_vs_multi_agent_benchmark() -> None:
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

    # Idempotently seed DEMO_WORKSPACE_ID only if not already seeded
    existing = _inspect_seeded_workspace(db_url, DEMO_WORKSPACE_ID, DEFAULT_DATASET_VERSION)
    if not (
        existing.customers_count == EXPECTED_DEMO_CUSTOMERS
        and existing.support_tickets_count == EXPECTED_DEMO_TICKETS
        and existing.embedded_tickets_count == EXPECTED_DEMO_TICKETS
    ):
        seed_taskflow_workspace(
            db_url,
            workspace_id=DEMO_WORKSPACE_ID,
            dataset_version=DEFAULT_DATASET_VERSION,
            seed=DEFAULT_SEED,
            embedding_adapter=embedding_adapter,
        )

    budget = LoopBudgetConfig(max_synthesis_retries=2, max_llm_calls=8, deadline_seconds=60.0)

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
        return run_v0_investigation_graph(
            db_url=db_url,
            workspace_id=workspace_id,
            query=query,
            model_adapter=model_adapter,
            embedding_adapter=embedding_adapter,
            checkpointer=checkpointer,
            thread_id=thread_id,
            dataset_version=dataset_version,
            top_k=top_k,
            execution_mode=execution_mode,
            budget=budget,
        )

    with open_postgres_checkpointer(checkpoint_url, run_setup=True) as checkpointer:
        report = run_v0_architecture_benchmark(
            workspace_id=DEMO_WORKSPACE_ID,
            graph_runner=_live_graph_runner,
            checkpointer=checkpointer,
            dataset_version=DEFAULT_DATASET_VERSION,
            top_k=6,
            budget=budget,
            pause_seconds=2.0,
        )

    json_path, md_path = write_benchmark_artifacts(
        report,
        json_path=DEFAULT_BENCHMARK_JSON_PATH,
        markdown_path=DEFAULT_BENCHMARK_MD_PATH,
    )

    assert len(report.runs) == 7
    resume_run = next(r for r in report.runs if r.case_id == "S01_CHURN_COMPLEX_RESUME")
    assert len(resume_run.frozen_nodes_reused) > 0
    assert json_path.exists() and json_path.stat().st_size > 0
    assert md_path.exists() and md_path.stat().st_size > 0

    print(
        f"\n[LIVE FR-101 BENCHMARK] runs={len(report.runs)} "
        f"single_agent_avg_ms={report.aggregates['single_agent'].avg_latency_ms} "
        f"multi_agent_avg_ms={report.aggregates['multi_agent'].avg_latency_ms} "
        f"resume_reused={resume_run.frozen_nodes_reused} "
        f"report={md_path}"
    )
