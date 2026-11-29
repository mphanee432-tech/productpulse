"""Offline unit tests for FR-101 Single-Agent vs. Multi-Agent Benchmark Runner."""

from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from app.evals.v0_architecture_benchmark import (
    DEFAULT_BENCHMARK_CASES,
    BenchmarkReport,
    render_markdown_report,
    run_v0_architecture_benchmark,
    write_benchmark_artifacts,
)
from app.orchestration.investigation_state import (
    FrozenNodeRecord,
    InvestigationState,
    compute_node_input_hash,
)

EVAL_MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "evals" / "v0_architecture_benchmark.py"
)


class TestV0ArchitectureBenchmarkOffline:
    """Verify deterministic scoring, report generation, and boundary isolation offline."""

    def test_eval_module_has_zero_provider_sdk_imports(self) -> None:
        tree = ast.parse(EVAL_MODULE_PATH.read_text(encoding="utf-8"))
        forbidden_prefixes = (
            "openai",
            "google.genai",
            "mistralai",
            "anthropic",
            "langchain_google_genai",
            "langchain_openai",
            "langchain_mistralai",
        )
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)

        for mod in imported:
            assert not mod.startswith(forbidden_prefixes), (
                f"Forbidden direct provider SDK import '{mod}' in v0_architecture_benchmark.py"
            )

    def test_benchmark_runner_scores_modes_resume_and_renders_reports(
        self,
        tmp_path: Path,
    ) -> None:
        ws = uuid.UUID("00000000-0000-4000-8000-000000000001")
        call_log: list[tuple[str, str, str]] = []
        sleeps: list[float] = []

        def _fake_graph_runner(
            *,
            workspace_id: uuid.UUID | str,
            query: str,
            execution_mode: str,
            thread_id: str,
            checkpointer: Any,
            dataset_version: str,
            top_k: int,
        ) -> InvestigationState:
            call_log.append((execution_mode, thread_id, query))
            is_resume = (
                execution_mode == "multi_agent"
                and sum(1 for _, tid, _ in call_log if tid == thread_id) > 1
            )
            reused = ["analytics_agent", "feedback_agent"] if is_resume else []
            llm_count = 1 if execution_mode == "single_agent" else 2
            input_hash = compute_node_input_hash(
                "analytics_agent",
                workspace_id=str(workspace_id),
                query=query,
                dataset_version=dataset_version,
            )
            return {
                "thread_id": thread_id,
                "workspace_id": str(workspace_id),
                "dataset_version": dataset_version,
                "query": query,
                "execution_mode": "single_agent" if execution_mode == "single_agent" else "multi_agent",
                "route": "both",
                "status": "COMPLETED",
                "outcome": "COMPLETED",
                "loop_exit_reason": "passed",
                "validation_passed": True,
                "validation_warnings": [],
                "synthesis_retries": 0,
                "llm_call_count": llm_count,
                "agents_executed": (
                    ["single_agent", "synthesize_answer"]
                    if execution_mode == "single_agent"
                    else ["supervisor", "analytics_agent", "feedback_agent", "synthesize_answer"]
                ),
                "frozen_nodes": {
                    "analytics_agent": FrozenNodeRecord(
                        node_name="analytics_agent",
                        input_hash=input_hash,
                        passed=True,
                        frozen_at_iso="2026-11-29T00:00:00+00:00",
                    ).model_dump()
                },
                "frozen_nodes_reused": reused,
                "merged_evidence": [
                    {
                        "evidence_id": "ev_churn_2026-11_enterprise",
                        "source_type": "governed_sql",
                        "source_ref": "taskflow_subscriptions:period=2026-11:segment=enterprise",
                        "provenance": "synthetic",
                    },
                    {
                        "evidence_id": "ev_ticket_t-1",
                        "source_type": "hybrid_rag",
                        "source_ref": "taskflow_support_tickets:t-1",
                        "provenance": "synthetic",
                    },
                ],
                "tool_traces": [
                    {
                        "tool_name": "get_monthly_churn",
                        "status": "ok",
                        "latency_ms": 5.0,
                        "error_code": None,
                        "retryable": False,
                        "cost_of_undo_tier": "tier_1_read_only",
                    }
                ],
                "llm_traces": [
                    {
                        "provider": "gemini",
                        "actual_model": "gemini-3.5-flash-lite",
                        "retries": 0,
                        "input_tokens": 200,
                        "output_tokens": 120,
                        "total_tokens": 320,
                    }
                ],
                "synthesis": {
                    "executive_summary": "Synthetic TaskFlow enterprise churn rose from 3.80% to 6.17%.",
                    "key_findings": ["Observed 6.17% churn in 2026-11."],
                    "hypotheses": ["Performance timeouts may correlate with higher enterprise churn."],
                    "recommended_actions": ["Profile slow analytics queries."],
                    "cited_evidence_ids": ["ev_churn_2026-11_enterprise", "ev_ticket_t-1"],
                    "limitations": ["Synthetic TaskFlow dataset."],
                },
            }

        report = run_v0_architecture_benchmark(
            workspace_id=ws,
            graph_runner=_fake_graph_runner,
            checkpointer=MemorySaver(),
            pause_seconds=1.5,
            sleep_fn=sleeps.append,
        )

        assert isinstance(report, BenchmarkReport)
        # 3 cases x 2 modes + 1 frozen-node resume = 7 runs
        assert len(DEFAULT_BENCHMARK_CASES) == 3
        assert len(report.runs) == 7
        assert len(sleeps) == 6  # polite pause between runs

        resume_run = next(r for r in report.runs if r.case_id == "S01_CHURN_COMPLEX_RESUME")
        assert resume_run.execution_mode == "multi_agent"
        assert resume_run.frozen_nodes_reused == ["analytics_agent", "feedback_agent"]
        assert resume_run.citation_valid is True
        assert resume_run.no_prohibited_causal_claim is True

        assert report.aggregates["single_agent"].completed_runs == 3
        assert report.aggregates["multi_agent"].completed_runs == 3
        assert report.aggregates["single_agent"].total_llm_calls == 3
        assert report.aggregates["multi_agent"].total_llm_calls == 6

        md = render_markdown_report(report)
        assert "Single-Agent vs. Multi-Agent" in md
        assert "Deterministic Evidence" in md
        assert "Observable Trace Evidence" in md
        assert "S01_METRIC_SIMPLE" in md
        assert "S01_FEEDBACK_ONLY" in md
        assert "S01_CHURN_COMPLEX" in md
        assert "S01_CHURN_COMPLEX_RESUME" in md

        # Verify artifact writing to tmp_path (never writing fake reports to docs/poc/)
        json_out = tmp_path / "results.json"
        md_out = tmp_path / "report.md"
        write_benchmark_artifacts(report, json_path=json_out, markdown_path=md_out)
        parsed_json = json.loads(json_out.read_text(encoding="utf-8"))
        assert len(parsed_json["runs"]) == 7
        assert md_out.read_text(encoding="utf-8") == md
