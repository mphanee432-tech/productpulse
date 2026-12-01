"""V3-S3 (FR-102 & FR-103): 3-Way Architecture Benchmark & Multi-Model Comparison.

Zero provider SDK imports: runs `single_agent`, `fixed_workflow`, and `multi_agent`
through injectable `GraphRunnerFn` callables on identical golden E2E cases, tools,
and RLS permissions.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

from app.evals.v0_architecture_benchmark import GraphRunnerFn
from app.evals.v1_baseline_evaluator import (
    DEFAULT_GOLDEN_DATASET_PATH,
    REPO_ROOT,
    load_golden_eval_dataset,
)
from app.evals.v2_architecture_evaluator import (
    ArchitectureComparisonDelta,
    ArchitectureModeMetrics,
    CaseModeOutcome,
    _aggregate_mode_metrics,
    _evaluate_single_case,
)
from app.orchestration.investigation_state import ExecutionMode
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION

DEFAULT_V3_FR102_JSON_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr102-three-way-comparison.json"
DEFAULT_V3_FR102_MD_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr102-three-way-comparison-report.md"
DEFAULT_V3_FR103_JSON_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr103-model-comparison.json"
DEFAULT_V3_FR103_MD_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr103-model-comparison-report.md"


class ThreeWayCaseComparison(BaseModel):
    """Side-by-side single_agent vs. fixed_workflow vs. multi_agent outcome for one case."""

    case_id: str
    query_complexity: Literal["simple", "complex"]
    query: str
    single_agent: CaseModeOutcome
    fixed_workflow: CaseModeOutcome
    multi_agent: CaseModeOutcome


class V3ThreeWayComparisonReport(BaseModel):
    """Complete FR-102 3-Way Architecture Comparison Report."""

    generated_at_utc: str
    run_mode: str
    workspace_id: str
    dataset_version: str
    schema_version: str
    provider: str | None = None
    actual_model: str | None = None
    total_cases: int
    simple_cases: int
    complex_cases: int
    single_agent: ArchitectureModeMetrics
    fixed_workflow: ArchitectureModeMetrics
    multi_agent: ArchitectureModeMetrics
    multi_vs_single_delta: ArchitectureComparisonDelta
    multi_vs_fixed_delta: ArchitectureComparisonDelta
    fixed_vs_single_delta: ArchitectureComparisonDelta
    routing_recommendation: str
    case_comparisons: list[ThreeWayCaseComparison] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class ModelEvalConfig(BaseModel):
    """Pinned model configuration evaluated under FR-103."""

    config_id: str
    provider: str
    model_id: str
    temperature: float = 0.0
    max_tokens: int | None = None
    prompt_version: str = "v3.0"


class ModelComparisonEntry(BaseModel):
    """Benchmark metrics for one pinned model configuration."""

    config: ModelEvalConfig
    metrics: ArchitectureModeMetrics


class V3ModelComparisonReport(BaseModel):
    """Complete FR-103 Multi-Model Configuration Comparison Report."""

    generated_at_utc: str
    run_mode: str
    workspace_id: str
    dataset_version: str
    execution_mode: ExecutionMode = "multi_agent"
    total_cases: int
    results: list[ModelComparisonEntry] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def _compute_delta(
    candidate: ArchitectureModeMetrics,
    baseline: ArchitectureModeMetrics,
) -> ArchitectureComparisonDelta:
    p50_delta = (
        round(candidate.p50_latency_ms - baseline.p50_latency_ms, 2)
        if candidate.p50_latency_ms is not None and baseline.p50_latency_ms is not None
        else None
    )
    p95_delta = (
        round(candidate.p95_latency_ms - baseline.p95_latency_ms, 2)
        if candidate.p95_latency_ms is not None and baseline.p95_latency_ms is not None
        else None
    )
    llm_ratio = (
        round(candidate.total_llm_calls / baseline.total_llm_calls, 2)
        if baseline.total_llm_calls > 0
        else None
    )
    return ArchitectureComparisonDelta(
        task_success_rate_pp=round(
            candidate.task_success_rate_pct - baseline.task_success_rate_pct, 2
        ),
        groundedness_pp=round(candidate.groundedness_pct - baseline.groundedness_pct, 2),
        causal_guardrail_pp=round(
            candidate.causal_guardrail_pct - baseline.causal_guardrail_pct, 2
        ),
        p50_latency_ms_delta=p50_delta,
        p95_latency_ms_delta=p95_delta,
        llm_call_ratio=llm_ratio,
        retries_delta=candidate.total_retries - baseline.total_retries,
        repeated_failure_escalations_delta=(
            candidate.repeated_failure_escalations - baseline.repeated_failure_escalations
        ),
        frozen_nodes_reused_delta=(
            candidate.frozen_nodes_reused_total - baseline.frozen_nodes_reused_total
        ),
    )


def run_v3_three_way_benchmark(
    *,
    workspace_id: uuid.UUID,
    graph_runner: GraphRunnerFn,
    dataset_path: Path = DEFAULT_GOLDEN_DATASET_PATH,
    run_mode: str = "offline",
    pace_seconds: float = 0.0,
) -> V3ThreeWayComparisonReport:
    """Compare single_agent vs. fixed_workflow vs. multi_agent across all 15 golden E2E cases."""
    dataset = load_golden_eval_dataset(dataset_path)
    e2e_cases = [c for c in dataset.cases if c.category == "single_agent_e2e"]

    single_rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
    fixed_rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
    multi_rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
    comparisons: list[ThreeWayCaseComparison] = []
    detected_provider: str | None = None
    detected_model: str | None = None

    for idx, case in enumerate(e2e_cases):
        complexity: Literal["simple", "complex"] = (
            "complex" if case.query_complexity == "complex" else "simple"
        )
        outcomes: dict[ExecutionMode, CaseModeOutcome] = {}
        for m_idx, mode in enumerate(("single_agent", "fixed_workflow", "multi_agent")):
            out, prov, mod = _evaluate_single_case(
                case=case,
                mode=mode,  # type: ignore[arg-type]
                workspace_id=workspace_id,
                graph_runner=graph_runner,
                checkpointer=MemorySaver(),
                dataset_version=DEFAULT_DATASET_VERSION,
            )
            outcomes[mode] = out  # type: ignore[index]
            detected_provider = detected_provider or prov
            detected_model = detected_model or mod
            if pace_seconds > 0 and not (idx == len(e2e_cases) - 1 and m_idx == 2):
                time.sleep(pace_seconds)

        single_rows.append((complexity, outcomes["single_agent"]))
        fixed_rows.append((complexity, outcomes["fixed_workflow"]))
        multi_rows.append((complexity, outcomes["multi_agent"]))
        comparisons.append(
            ThreeWayCaseComparison(
                case_id=case.case_id,
                query_complexity=complexity,
                query=case.query,
                single_agent=outcomes["single_agent"],
                fixed_workflow=outcomes["fixed_workflow"],
                multi_agent=outcomes["multi_agent"],
            )
        )

    single_m = _aggregate_mode_metrics(mode="single_agent", rows=single_rows)
    fixed_m = _aggregate_mode_metrics(mode="fixed_workflow", rows=fixed_rows)
    multi_m = _aggregate_mode_metrics(mode="multi_agent", rows=multi_rows)

    recommendation = (
        "Tiered routing recommended: use `single_agent` for simple lookups, `fixed_workflow` "
        "for predictable dual-source analytics+feedback briefs without Supervisor overhead, and "
        "`multi_agent` for open-ended, competitive, or critic-verified investigations."
    )
    limitations = [
        "Evaluated on the synthetic TaskFlow v1 golden E2E set (10 simple + 5 complex/edge cases).",
        "All 3 modes executed against identical governed SQL & Hybrid RAG tools and RLS policies.",
    ]
    if single_m.cost_status == "unavailable_free_tier":
        limitations.append(
            "Provider billing metadata unavailable on free-tier endpoints (`unavailable_free_tier`); "
            "LLM call counts and tokens serve as observable cost proxies."
        )

    return V3ThreeWayComparisonReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        run_mode=run_mode,
        workspace_id=str(workspace_id),
        dataset_version=dataset.dataset_version,
        schema_version=dataset.schema_version,
        provider=detected_provider,
        actual_model=detected_model,
        total_cases=len(e2e_cases),
        simple_cases=sum(1 for c in e2e_cases if c.query_complexity != "complex"),
        complex_cases=sum(1 for c in e2e_cases if c.query_complexity == "complex"),
        single_agent=single_m,
        fixed_workflow=fixed_m,
        multi_agent=multi_m,
        multi_vs_single_delta=_compute_delta(multi_m, single_m),
        multi_vs_fixed_delta=_compute_delta(multi_m, fixed_m),
        fixed_vs_single_delta=_compute_delta(fixed_m, single_m),
        routing_recommendation=recommendation,
        case_comparisons=comparisons,
        limitations=limitations,
    )


def render_v3_three_way_markdown(report: V3ThreeWayComparisonReport) -> str:
    """Render Markdown report for `docs/evals/v3-fr102-three-way-comparison-report.md`."""
    s, f, m = report.single_agent, report.fixed_workflow, report.multi_agent
    lines = [
        "# ProductPulse AI — V3 FR-102 3-Way Architecture Comparison Report",
        "",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Run Mode:** `{report.run_mode}`",
        f"- **Dataset:** `{report.dataset_version}` (`{report.total_cases}` E2E cases: `{report.simple_cases}` simple, `{report.complex_cases}` complex)",
        f"- **Provider / Model:** `{report.provider or 'unknown'}` / `{report.actual_model or 'unknown'}`",
        f"- **Cost Telemetry Status:** `{s.cost_status}`",
        "",
        "## 3-Way Architecture Comparison (`single_agent` vs. `fixed_workflow` vs. `multi_agent`)",
        "",
        "| Metric | `single_agent` | `fixed_workflow` | `multi_agent` |",
        "|---|---:|---:|---:|",
        f"| Task Success Rate | {s.task_success_rate_pct:.2f}% | {f.task_success_rate_pct:.2f}% | {m.task_success_rate_pct:.2f}% |",
        f"| Evidence Groundedness | {s.groundedness_pct:.2f}% | {f.groundedness_pct:.2f}% | {m.groundedness_pct:.2f}% |",
        f"| Causal Guardrail Pass | {s.causal_guardrail_pct:.2f}% | {f.causal_guardrail_pct:.2f}% | {m.causal_guardrail_pct:.2f}% |",
        f"| P50 Latency (ms) | {s.p50_latency_ms} | {f.p50_latency_ms} | {m.p50_latency_ms} |",
        f"| P95 Latency (ms) | {s.p95_latency_ms} | {f.p95_latency_ms} | {m.p95_latency_ms} |",
        f"| Total LLM Calls | {s.total_llm_calls} | {f.total_llm_calls} | {m.total_llm_calls} |",
        f"| Total Retries | {s.total_retries} | {f.total_retries} | {m.total_retries} |",
        f"| Frozen Nodes Reused | {s.frozen_nodes_reused_total} | {f.frozen_nodes_reused_total} | {m.frozen_nodes_reused_total} |",
        "",
        "## Routing Recommendation",
        "",
        report.routing_recommendation,
        "",
        "## Limitations",
        "",
        *[f"- {lim}" for lim in report.limitations],
        "",
    ]
    return "\n".join(lines)


def run_v3_model_comparison(
    *,
    workspace_id: uuid.UUID,
    model_configs: list[ModelEvalConfig],
    runner_for_config: Callable[[ModelEvalConfig], GraphRunnerFn],
    execution_mode: ExecutionMode = "multi_agent",
    dataset_path: Path = DEFAULT_GOLDEN_DATASET_PATH,
    max_cases: int | None = None,
    run_mode: str = "offline",
    pace_seconds: float = 0.0,
) -> V3ModelComparisonReport:
    """Compare 2+ pinned model configurations under identical tools & golden cases (FR-103)."""
    dataset = load_golden_eval_dataset(dataset_path)
    e2e_cases = [c for c in dataset.cases if c.category == "single_agent_e2e"]
    if max_cases is not None:
        e2e_cases = e2e_cases[:max_cases]

    entries: list[ModelComparisonEntry] = []
    for cfg in model_configs:
        runner = runner_for_config(cfg)
        rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
        for idx, case in enumerate(e2e_cases):
            complexity: Literal["simple", "complex"] = (
                "complex" if case.query_complexity == "complex" else "simple"
            )
            out, _p, _m = _evaluate_single_case(
                case=case,
                mode=execution_mode,
                workspace_id=workspace_id,
                graph_runner=runner,
                checkpointer=MemorySaver(),
                dataset_version=DEFAULT_DATASET_VERSION,
            )
            rows.append((complexity, out))
            if pace_seconds > 0 and idx < len(e2e_cases) - 1:
                time.sleep(pace_seconds)
        metrics = _aggregate_mode_metrics(mode=execution_mode, rows=rows)
        entries.append(ModelComparisonEntry(config=cfg, metrics=metrics))

    return V3ModelComparisonReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        run_mode=run_mode,
        workspace_id=str(workspace_id),
        dataset_version=dataset.dataset_version,
        execution_mode=execution_mode,
        total_cases=len(e2e_cases),
        results=entries,
        limitations=[
            "Evaluated on identical golden E2E cases, tools, and workspace RLS permissions.",
            "Free-tier endpoints report `unavailable_free_tier` for USD cost.",
        ],
    )


def render_v3_model_comparison_markdown(report: V3ModelComparisonReport) -> str:
    """Render Markdown report for `docs/evals/v3-fr103-model-comparison-report.md`."""
    lines = [
        "# ProductPulse AI — V3 FR-103 Multi-Model Comparison Report",
        "",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Run Mode:** `{report.run_mode}`",
        f"- **Execution Mode:** `{report.execution_mode}`",
        f"- **Dataset:** `{report.dataset_version}` (`{report.total_cases}` cases)",
        "",
        "| Config ID | Provider | Model ID | Prompt Ver | Success | Groundedness | P50 (ms) | LLM Calls | Cost Status |",
        "|---|---|---|---|---:|---:|---:|---:|---|",
    ]
    for entry in report.results:
        c, m = entry.config, entry.metrics
        lines.append(
            f"| `{c.config_id}` | `{c.provider}` | `{c.model_id}` | `{c.prompt_version}` | "
            f"{m.task_success_rate_pct:.1f}% | {m.groundedness_pct:.1f}% | "
            f"{m.p50_latency_ms} | {m.total_llm_calls} | `{m.cost_status}` |"
        )
    lines.append("")
    return "\n".join(lines)
