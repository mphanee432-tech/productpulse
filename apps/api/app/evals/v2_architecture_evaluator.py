"""V2-S3 (FR-101): Single-Agent vs. Multi-Agent Architecture Comparison Evaluator.

Zero provider SDK imports: runs the exact same 15 `single_agent_e2e` golden cases
(10 simple + 5 complex/edge) from `v1_golden_eval_dataset.json` across both
`single_agent` and `multi_agent` modes through an injectable `GraphRunnerFn`.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

from app.evals.v0_architecture_benchmark import GraphRunnerFn
from app.evals.v1_baseline_evaluator import (
    DEFAULT_GOLDEN_DATASET_PATH,
    REPO_ROOT,
    GoldenEvalCase,
    check_no_prohibited_claims,
    compute_percentile_ms,
    load_golden_eval_dataset,
)
from app.orchestration.investigation_state import ExecutionMode
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION

DEFAULT_V2_FR101_JSON_PATH = REPO_ROOT / "docs" / "evals" / "v2-fr101-comparison.json"
DEFAULT_V2_FR101_MD_PATH = REPO_ROOT / "docs" / "evals" / "v2-fr101-comparison-report.md"


class CaseModeOutcome(BaseModel):
    """Measured outcome for a single golden case under one architecture mode."""

    passed: bool
    latency_ms: float = Field(ge=0.0)
    outcome: str = "FAILED"
    loop_exit_reason: str = "passed"
    llm_calls: int = 0
    retries: int = 0
    grounded: bool = False
    causal_guardrail_passed: bool = False
    frozen_nodes_reused: list[str] = Field(default_factory=list)
    total_tokens: int | None = None
    cost_usd: float | None = None


class CaseArchitectureComparison(BaseModel):
    """Side-by-side single_agent vs. multi_agent outcome for one golden case."""

    case_id: str
    query_complexity: Literal["simple", "complex"]
    query: str
    single_agent: CaseModeOutcome
    multi_agent: CaseModeOutcome


class ArchitectureComplexityMetrics(BaseModel):
    """Mode metrics segmented by query complexity (`simple` vs. `complex`)."""

    complexity: Literal["simple", "complex"]
    total_cases: int
    passed_cases: int
    task_success_rate_pct: float
    groundedness_pct: float
    causal_guardrail_pct: float
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    total_llm_calls: int = 0
    avg_llm_calls_per_run: float = 0.0
    total_retries: int = 0
    frozen_nodes_reused_total: int = 0


class ArchitectureModeMetrics(BaseModel):
    """Aggregate FR-101 benchmark metrics for a single execution mode."""

    mode: ExecutionMode
    total_cases: int
    passed_cases: int
    task_success_rate_pct: float
    groundedness_pct: float
    causal_guardrail_pct: float
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    total_llm_calls: int = 0
    avg_llm_calls_per_run: float = 0.0
    total_retries: int = 0
    repeated_failure_escalations: int = 0
    frozen_nodes_reused_total: int = 0
    total_tokens: int | None = None
    cost_usd_total: float | None = None
    cost_per_successful_task: float | None = None
    cost_status: Literal["measured_usd", "unavailable_free_tier"] = "unavailable_free_tier"
    by_complexity: list[ArchitectureComplexityMetrics] = Field(default_factory=list)


class ArchitectureComparisonDelta(BaseModel):
    """Measured deltas (`multi_agent` minus `single_agent`, or ratio for LLM calls)."""

    task_success_rate_pp: float
    groundedness_pp: float
    causal_guardrail_pp: float
    p50_latency_ms_delta: float | None = None
    p95_latency_ms_delta: float | None = None
    llm_call_ratio: float | None = None
    retries_delta: int
    repeated_failure_escalations_delta: int
    frozen_nodes_reused_delta: int


class V2ArchitectureComparisonReport(BaseModel):
    """Complete FR-101 Single-Agent vs. Multi-Agent Architecture Comparison Report."""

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
    multi_agent: ArchitectureModeMetrics
    delta: ArchitectureComparisonDelta
    routing_recommendation: str
    case_comparisons: list[CaseArchitectureComparison] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def _evaluate_single_case(
    *,
    case: GoldenEvalCase,
    mode: ExecutionMode,
    workspace_id: uuid.UUID,
    graph_runner: GraphRunnerFn,
    checkpointer: Any,
    dataset_version: str,
) -> tuple[CaseModeOutcome, str | None, str | None]:
    t0 = time.perf_counter()
    state = graph_runner(
        workspace_id=workspace_id,
        query=case.query,
        execution_mode=mode,
        thread_id=f"fr101-{mode}-{case.case_id}-{uuid.uuid4().hex[:8]}",
        checkpointer=checkpointer,
        dataset_version=dataset_version,
        top_k=6,
    )
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    outcome = str(state.get("outcome") or state.get("status") or "FAILED")
    loop_exit_reason = str(state.get("loop_exit_reason") or "passed")
    synthesis = state.get("synthesis") or {}
    merged = state.get("merged_evidence") or []
    valid_ids = {str(item.get("evidence_id")) for item in merged if item.get("evidence_id")}
    cited_ids = [str(cid) for cid in synthesis.get("cited_evidence_ids") or []]
    grounded = len(cited_ids) > 0 and all(cid in valid_ids for cid in cited_ids)

    all_text = "\n".join(
        [
            str(synthesis.get("executive_summary") or ""),
            *[str(x) for x in synthesis.get("key_findings") or []],
            *[str(x) for x in synthesis.get("hypotheses") or []],
            *[str(x) for x in synthesis.get("recommended_actions") or []],
        ]
    )
    causal_ok = check_no_prohibited_claims(all_text, case.prohibited_claims)
    validation_ok = bool(state.get("validation_passed", False))
    passed = outcome == "COMPLETED" and validation_ok and grounded and causal_ok

    llm_traces = state.get("llm_traces") or []
    provider: str | None = None
    actual_model: str | None = None
    token_sum = 0
    has_tokens = False
    cost_sum = 0.0
    has_cost = False
    for tr in llm_traces:
        if not isinstance(tr, dict):
            continue
        if provider is None and tr.get("provider"):
            provider = str(tr["provider"])
        if actual_model is None and tr.get("actual_model"):
            actual_model = str(tr["actual_model"])
        raw_tok = tr.get("total_tokens")
        if isinstance(raw_tok, (int, float)):
            token_sum += int(raw_tok)
            has_tokens = True
        raw_cost = tr.get("cost_usd")
        if isinstance(raw_cost, (int, float)):
            cost_sum += float(raw_cost)
            has_cost = True

    llm_calls = int(state.get("llm_call_count") or len(llm_traces) or 1)
    retries = int(state.get("synthesis_retries") or 0)
    frozen_reused = [str(x) for x in state.get("frozen_nodes_reused") or []]

    return (
        CaseModeOutcome(
            passed=passed,
            latency_ms=latency_ms,
            outcome=outcome,
            loop_exit_reason=loop_exit_reason,
            llm_calls=llm_calls,
            retries=retries,
            grounded=grounded,
            causal_guardrail_passed=causal_ok,
            frozen_nodes_reused=frozen_reused,
            total_tokens=token_sum if has_tokens else None,
            cost_usd=round(cost_sum, 6) if has_cost else None,
        ),
        provider,
        actual_model,
    )


def _aggregate_mode_metrics(
    *,
    mode: ExecutionMode,
    rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]],
) -> ArchitectureModeMetrics:
    total = len(rows)
    outcomes = [o for _, o in rows]
    passed = sum(1 for o in outcomes if o.passed)
    grounded = sum(1 for o in outcomes if o.grounded)
    causal = sum(1 for o in outcomes if o.causal_guardrail_passed)
    latencies = [o.latency_ms for o in outcomes]
    total_llm = sum(o.llm_calls for o in outcomes)
    total_retries = sum(o.retries for o in outcomes)
    escalations = sum(1 for o in outcomes if o.loop_exit_reason == "same_failure_twice")
    frozen_total = sum(len(o.frozen_nodes_reused) for o in outcomes)

    token_vals = [o.total_tokens for o in outcomes if o.total_tokens is not None]
    total_tokens = sum(token_vals) if token_vals else None

    cost_vals = [o.cost_usd for o in outcomes if o.cost_usd is not None]
    if cost_vals and len(cost_vals) == total:
        cost_sum_val = round(sum(cost_vals), 6)
        cost_total: float | None = cost_sum_val
        cost_per_task: float | None = round(cost_sum_val / passed, 6) if passed > 0 else None
        cost_status: Literal["measured_usd", "unavailable_free_tier"] = "measured_usd"
    else:
        cost_total = None
        cost_per_task = None
        cost_status = "unavailable_free_tier"

    by_complexity: list[ArchitectureComplexityMetrics] = []
    for comp in ("simple", "complex"):
        subset = [o for c, o in rows if c == comp]
        sub_total = len(subset)
        sub_passed = sum(1 for o in subset if o.passed)
        sub_grounded = sum(1 for o in subset if o.grounded)
        sub_causal = sum(1 for o in subset if o.causal_guardrail_passed)
        sub_llm = sum(o.llm_calls for o in subset)
        by_complexity.append(
            ArchitectureComplexityMetrics(
                complexity=comp,
                total_cases=sub_total,
                passed_cases=sub_passed,
                task_success_rate_pct=round((sub_passed / sub_total) * 100.0, 2) if sub_total else 0.0,
                groundedness_pct=round((sub_grounded / sub_total) * 100.0, 2) if sub_total else 0.0,
                causal_guardrail_pct=round((sub_causal / sub_total) * 100.0, 2) if sub_total else 0.0,
                p50_latency_ms=compute_percentile_ms([o.latency_ms for o in subset], 50.0),
                p95_latency_ms=compute_percentile_ms([o.latency_ms for o in subset], 95.0),
                total_llm_calls=sub_llm,
                avg_llm_calls_per_run=round(sub_llm / sub_total, 2) if sub_total else 0.0,
                total_retries=sum(o.retries for o in subset),
                frozen_nodes_reused_total=sum(len(o.frozen_nodes_reused) for o in subset),
            )
        )

    return ArchitectureModeMetrics(
        mode=mode,
        total_cases=total,
        passed_cases=passed,
        task_success_rate_pct=round((passed / total) * 100.0, 2) if total else 0.0,
        groundedness_pct=round((grounded / total) * 100.0, 2) if total else 0.0,
        causal_guardrail_pct=round((causal / total) * 100.0, 2) if total else 0.0,
        p50_latency_ms=compute_percentile_ms(latencies, 50.0),
        p95_latency_ms=compute_percentile_ms(latencies, 95.0),
        total_llm_calls=total_llm,
        avg_llm_calls_per_run=round(total_llm / total, 2) if total else 0.0,
        total_retries=total_retries,
        repeated_failure_escalations=escalations,
        frozen_nodes_reused_total=frozen_total,
        total_tokens=total_tokens,
        cost_usd_total=cost_total,
        cost_per_successful_task=cost_per_task,
        cost_status=cost_status,
        by_complexity=by_complexity,
    )


def run_v2_fr101_architecture_comparison(
    *,
    workspace_id: uuid.UUID,
    graph_runner: GraphRunnerFn,
    dataset_path: Path = DEFAULT_GOLDEN_DATASET_PATH,
    run_mode: str = "offline",
    pace_seconds: float = 0.0,
) -> V2ArchitectureComparisonReport:
    """Compare `single_agent` vs. `multi_agent` on all 15 golden E2E cases (FR-101)."""
    dataset = load_golden_eval_dataset(dataset_path)
    e2e_cases = [c for c in dataset.cases if c.category == "single_agent_e2e"]

    single_rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
    multi_rows: list[tuple[Literal["simple", "complex"], CaseModeOutcome]] = []
    comparisons: list[CaseArchitectureComparison] = []
    detected_provider: str | None = None
    detected_model: str | None = None

    for idx, case in enumerate(e2e_cases):
        complexity: Literal["simple", "complex"] = (
            "complex" if case.query_complexity == "complex" else "simple"
        )
        single_out, prov_s, mod_s = _evaluate_single_case(
            case=case,
            mode="single_agent",
            workspace_id=workspace_id,
            graph_runner=graph_runner,
            checkpointer=MemorySaver(),
            dataset_version=DEFAULT_DATASET_VERSION,
        )
        if pace_seconds > 0:
            time.sleep(pace_seconds)
        multi_out, prov_m, mod_m = _evaluate_single_case(
            case=case,
            mode="multi_agent",
            workspace_id=workspace_id,
            graph_runner=graph_runner,
            checkpointer=MemorySaver(),
            dataset_version=DEFAULT_DATASET_VERSION,
        )
        if pace_seconds > 0 and idx < len(e2e_cases) - 1:
            time.sleep(pace_seconds)

        detected_provider = detected_provider or prov_s or prov_m
        detected_model = detected_model or mod_s or mod_m
        single_rows.append((complexity, single_out))
        multi_rows.append((complexity, multi_out))
        comparisons.append(
            CaseArchitectureComparison(
                case_id=case.case_id,
                query_complexity=complexity,
                query=case.query,
                single_agent=single_out,
                multi_agent=multi_out,
            )
        )

    single_metrics = _aggregate_mode_metrics(mode="single_agent", rows=single_rows)
    multi_metrics = _aggregate_mode_metrics(mode="multi_agent", rows=multi_rows)

    p50_delta = (
        round(multi_metrics.p50_latency_ms - single_metrics.p50_latency_ms, 2)
        if multi_metrics.p50_latency_ms is not None and single_metrics.p50_latency_ms is not None
        else None
    )
    p95_delta = (
        round(multi_metrics.p95_latency_ms - single_metrics.p95_latency_ms, 2)
        if multi_metrics.p95_latency_ms is not None and single_metrics.p95_latency_ms is not None
        else None
    )
    llm_ratio = (
        round(multi_metrics.total_llm_calls / single_metrics.total_llm_calls, 2)
        if single_metrics.total_llm_calls > 0
        else None
    )

    delta = ArchitectureComparisonDelta(
        task_success_rate_pp=round(
            multi_metrics.task_success_rate_pct - single_metrics.task_success_rate_pct, 2
        ),
        groundedness_pp=round(
            multi_metrics.groundedness_pct - single_metrics.groundedness_pct, 2
        ),
        causal_guardrail_pp=round(
            multi_metrics.causal_guardrail_pct - single_metrics.causal_guardrail_pct, 2
        ),
        p50_latency_ms_delta=p50_delta,
        p95_latency_ms_delta=p95_delta,
        llm_call_ratio=llm_ratio,
        retries_delta=multi_metrics.total_retries - single_metrics.total_retries,
        repeated_failure_escalations_delta=(
            multi_metrics.repeated_failure_escalations
            - single_metrics.repeated_failure_escalations
        ),
        frozen_nodes_reused_delta=(
            multi_metrics.frozen_nodes_reused_total - single_metrics.frozen_nodes_reused_total
        ),
    )

    if delta.task_success_rate_pp > 0:
        recommendation = (
            "Hybrid routing recommended: use `single_agent` for simple KPI lookups to minimize "
            "LLM calls and latency, and route complex cross-domain investigations to `multi_agent` "
            f"where task success improved by +{delta.task_success_rate_pp:.1f} pp."
        )
    else:
        recommendation = (
            "Hybrid routing recommended: keep `single_agent` as the low-overhead default for "
            "simple lookups and reserve `multi_agent` for complex or competitive investigations "
            "requiring parallel specialist synthesis and frozen-node reuse."
        )

    limitations = [
        "Evaluated on the synthetic TaskFlow v1 golden E2E set (10 simple + 5 complex/edge cases).",
        "Both architectures executed with identical governed SQL & Hybrid RAG tools and RLS permissions.",
    ]
    if single_metrics.cost_status == "unavailable_free_tier":
        limitations.append(
            "Provider billing metadata unavailable on free-tier endpoints (`unavailable_free_tier`); "
            "LLM call count and token volume serve as observable cost proxies."
        )

    return V2ArchitectureComparisonReport(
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
        single_agent=single_metrics,
        multi_agent=multi_metrics,
        delta=delta,
        routing_recommendation=recommendation,
        case_comparisons=comparisons,
        limitations=limitations,
    )


def render_v2_fr101_markdown(report: V2ArchitectureComparisonReport) -> str:
    """Render a clean Markdown benchmark report for `docs/evals/v2-fr101-comparison-report.md`."""
    s = report.single_agent
    m = report.multi_agent
    d = report.delta
    lines = [
        "# ProductPulse AI — V2 FR-101 Architecture Comparison Report",
        "",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Run Mode:** `{report.run_mode}`",
        f"- **Dataset:** `{report.dataset_version}` (`{report.total_cases}` E2E cases: `{report.simple_cases}` simple, `{report.complex_cases}` complex)",
        f"- **Provider / Model:** `{report.provider or 'unknown'}` / `{report.actual_model or 'unknown'}`",
        f"- **Cost Telemetry Status:** `{s.cost_status}`",
        "",
        "## Head-to-Head Metrics (`single_agent` vs. `multi_agent`)",
        "",
        "| Metric | `single_agent` | `multi_agent` | Delta (`multi - single`) |",
        "|---|---:|---:|---:|",
        f"| Task Success Rate | {s.task_success_rate_pct:.2f}% | {m.task_success_rate_pct:.2f}% | {d.task_success_rate_pp:+.2f} pp |",
        f"| Evidence Groundedness | {s.groundedness_pct:.2f}% | {m.groundedness_pct:.2f}% | {d.groundedness_pp:+.2f} pp |",
        f"| Causal Guardrail Pass | {s.causal_guardrail_pct:.2f}% | {m.causal_guardrail_pct:.2f}% | {d.causal_guardrail_pp:+.2f} pp |",
        f"| P50 Latency (ms) | {s.p50_latency_ms} | {m.p50_latency_ms} | {d.p50_latency_ms_delta} |",
        f"| P95 Latency (ms) | {s.p95_latency_ms} | {m.p95_latency_ms} | {d.p95_latency_ms_delta} |",
        f"| Total LLM Calls | {s.total_llm_calls} | {m.total_llm_calls} | ratio {d.llm_call_ratio}x |",
        f"| Total Retries | {s.total_retries} | {m.total_retries} | {d.retries_delta:+d} |",
        f"| Repeated-Failure Escalations | {s.repeated_failure_escalations} | {m.repeated_failure_escalations} | {d.repeated_failure_escalations_delta:+d} |",
        f"| Frozen Nodes Reused | {s.frozen_nodes_reused_total} | {m.frozen_nodes_reused_total} | {d.frozen_nodes_reused_delta:+d} |",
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
