"""FR-101 Single-Agent vs. Multi-Agent Architecture Benchmark Runner (V0 TaskFlow S01).

Zero provider SDK imports: runs exclusively through `run_v0_investigation_graph` (or an
injected runner in offline unit tests) using identical `ToolResult[T]` tools and the
3-exit validation loop under `HLG-03` caps.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.orchestration.investigation_graph import LoopBudgetConfig
from app.orchestration.investigation_state import (
    ExecutionMode,
    InvestigationOutcome,
    InvestigationState,
    LoopExitReason,
)
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION

API_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[4]
GROUND_TRUTH_PATH = API_ROOT / "tests" / "fixtures" / "taskflow_s01_ground_truth.json"
DEFAULT_BENCHMARK_JSON_PATH = REPO_ROOT / "docs" / "poc" / "v0-fr101-benchmark-results.json"
DEFAULT_BENCHMARK_MD_PATH = (
    REPO_ROOT / "docs" / "poc" / "v0-fr101-single-vs-multi-agent-benchmark.md"
)

_PROHIBITED_CAUSAL_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bproven\s+cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bsole\s+cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bdefinitively\s+caused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bproves\s+(?:that\s+)?.*\bcaused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bactual\s+live\s+customer\s+revenue\b", re.IGNORECASE),
)


class BenchmarkCase(BaseModel):
    """Representative TaskFlow Scenario S01 benchmark prompt."""

    case_id: str
    category: str
    query: str


DEFAULT_BENCHMARK_CASES: tuple[BenchmarkCase, ...] = (
    BenchmarkCase(
        case_id="S01_METRIC_SIMPLE",
        category="simple_metric",
        query="What was enterprise monthly logo churn and MRR in November 2026?",
    ),
    BenchmarkCase(
        case_id="S01_FEEDBACK_ONLY",
        category="feedback_only",
        query="What are the main performance complaints from enterprise customers?",
    ),
    BenchmarkCase(
        case_id="S01_CHURN_COMPLEX",
        category="complex_churn",
        query="Why has enterprise customer churn increased?",
    ),
)


class ToolTraceEntry(BaseModel):
    tool_name: str
    status: str
    latency_ms: float = 0.0
    error_code: str | None = None


class BenchmarkRunResult(BaseModel):
    """Measured deterministic + observable trace record for a single benchmark run."""

    case_id: str
    query: str
    execution_mode: ExecutionMode
    thread_id: str
    route: str
    outcome: InvestigationOutcome
    loop_exit_reason: LoopExitReason
    total_latency_ms: float = Field(ge=0.0)
    llm_call_count: int = Field(ge=0)
    synthesis_retries: int = Field(ge=0)
    tools_called: list[ToolTraceEntry] = Field(default_factory=list)
    evidence_count: int = Field(ge=0)
    cited_evidence_count: int = Field(ge=0)
    citation_valid: bool
    no_prohibited_causal_claim: bool
    frozen_nodes_reused: list[str] = Field(default_factory=list)
    provider: str | None = None
    actual_model: str | None = None


class ModeAggregate(BaseModel):
    """Aggregate comparison metrics for an execution mode across the primary cases."""

    execution_mode: ExecutionMode
    total_runs: int
    completed_runs: int
    task_success_rate_pct: float
    avg_latency_ms: float
    total_llm_calls: int
    total_synthesis_retries: int
    citation_valid_runs: int
    causal_guardrail_pass_runs: int
    total_frozen_nodes_reused: int


class BenchmarkReport(BaseModel):
    """Complete FR-101 benchmark output (serializable to JSON and Markdown)."""

    generated_at_utc: str
    workspace_id: str
    dataset_version: str
    provenance: str = "synthetic"
    budget_caps: dict[str, Any]
    provider: str | None = None
    actual_model: str | None = None
    runs: list[BenchmarkRunResult]
    aggregates: dict[str, ModeAggregate]


class GraphRunnerFn(Protocol):
    """Callable protocol for invoking the investigation graph during benchmarking."""

    def __call__(
        self,
        *,
        workspace_id: uuid.UUID | str,
        query: str,
        execution_mode: ExecutionMode,
        thread_id: str,
        checkpointer: Any,
        dataset_version: str,
        top_k: int,
    ) -> InvestigationState: ...


def _load_prohibited_claims() -> list[str]:
    if not GROUND_TRUTH_PATH.exists():
        return []
    data = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    return [str(x).lower() for x in data.get("prohibited_causal_claims", [])]


def _check_no_prohibited_causal_claim(
    synthesis: dict[str, Any] | None,
    prohibited_phrases: Sequence[str],
) -> bool:
    if not synthesis:
        return True
    chunks: list[str] = [str(synthesis.get("executive_summary") or "")]
    for field_name in ("key_findings", "hypotheses", "recommended_actions"):
        chunks.extend(str(item) for item in (synthesis.get(field_name) or []))
    combined = "\n".join(chunks)
    lowered = combined.lower()

    for phrase in prohibited_phrases:
        if phrase and phrase in lowered:
            return False
    return all(not pattern.search(combined) for pattern in _PROHIBITED_CAUSAL_RE)


def _score_run(
    *,
    case_id: str,
    query: str,
    execution_mode: ExecutionMode,
    thread_id: str,
    state: InvestigationState,
    elapsed_ms: float,
    prohibited_phrases: Sequence[str],
) -> BenchmarkRunResult:
    merged = state.get("merged_evidence") or []
    synthesis = state.get("synthesis") or {}
    cited_ids = [str(cid) for cid in synthesis.get("cited_evidence_ids", [])]

    tools_called = [
        ToolTraceEntry(
            tool_name=str(t.get("tool_name", "unknown")),
            status=str(t.get("status", "unknown")),
            latency_ms=float(t.get("latency_ms", 0.0)),
            error_code=str(t["error_code"]) if t.get("error_code") else None,
        )
        for t in (state.get("tool_traces") or [])
    ]

    llm_traces = state.get("llm_traces") or []
    providers = [str(x["provider"]) for x in llm_traces if x.get("provider")]
    models = [str(x["actual_model"]) for x in llm_traces if x.get("actual_model")]

    no_prohibited = _check_no_prohibited_causal_claim(synthesis, prohibited_phrases)
    citation_valid = bool(state.get("validation_passed", False))

    return BenchmarkRunResult(
        case_id=case_id,
        query=query,
        execution_mode=execution_mode,
        thread_id=thread_id,
        route=str(state.get("route", "both")),
        outcome=state.get("outcome", "COMPLETED"),
        loop_exit_reason=state.get("loop_exit_reason", "passed"),
        total_latency_ms=round(elapsed_ms, 2),
        llm_call_count=int(state.get("llm_call_count", len(llm_traces))),
        synthesis_retries=int(state.get("synthesis_retries", 0)),
        tools_called=tools_called,
        evidence_count=len(merged),
        cited_evidence_count=len(cited_ids),
        citation_valid=citation_valid,
        no_prohibited_causal_claim=no_prohibited,
        frozen_nodes_reused=[str(n) for n in (state.get("frozen_nodes_reused") or [])],
        provider=providers[-1] if providers else None,
        actual_model=models[-1] if models else None,
    )


def _compute_mode_aggregate(
    mode: ExecutionMode,
    primary_runs: Sequence[BenchmarkRunResult],
) -> ModeAggregate:
    subset = [r for r in primary_runs if r.execution_mode == mode]
    total = len(subset)
    completed = sum(1 for r in subset if r.outcome == "COMPLETED")
    avg_latency = round(sum(r.total_latency_ms for r in subset) / total, 2) if total > 0 else 0.0
    success_rate = round((completed * 100.0 / total), 2) if total > 0 else 0.0
    return ModeAggregate(
        execution_mode=mode,
        total_runs=total,
        completed_runs=completed,
        task_success_rate_pct=success_rate,
        avg_latency_ms=avg_latency,
        total_llm_calls=sum(r.llm_call_count for r in subset),
        total_synthesis_retries=sum(r.synthesis_retries for r in subset),
        citation_valid_runs=sum(1 for r in subset if r.citation_valid),
        causal_guardrail_pass_runs=sum(1 for r in subset if r.no_prohibited_causal_claim),
        total_frozen_nodes_reused=sum(len(r.frozen_nodes_reused) for r in subset),
    )


def run_v0_architecture_benchmark(
    *,
    workspace_id: uuid.UUID | str,
    graph_runner: GraphRunnerFn,
    checkpointer: Any,
    cases: Sequence[BenchmarkCase] = DEFAULT_BENCHMARK_CASES,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    top_k: int = 6,
    budget: LoopBudgetConfig | None = None,
    pause_seconds: float = 0.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BenchmarkReport:
    """Execute Single-Agent vs. Multi-Agent benchmark cases plus frozen-node resume check."""
    active_budget = budget or LoopBudgetConfig()
    prohibited_phrases = _load_prohibited_claims()
    ws_str = str(workspace_id)
    run_prefix = f"fr101-{uuid.uuid4().hex[:8]}"

    runs: list[BenchmarkRunResult] = []
    complex_multi_thread_id: str | None = None
    complex_case: BenchmarkCase | None = None

    plan: list[tuple[BenchmarkCase, ExecutionMode, str]] = []
    for case in cases:
        for mode in ("single_agent", "multi_agent"):
            typed_mode: ExecutionMode = mode
            tid = f"{run_prefix}-{case.case_id.lower()}-{typed_mode}"
            plan.append((case, typed_mode, tid))
            if case.case_id == "S01_CHURN_COMPLEX" and typed_mode == "multi_agent":
                complex_multi_thread_id = tid
                complex_case = case

    # Append identical-input multi_agent resume check reusing the exact same thread_id
    resume_spec: tuple[BenchmarkCase, ExecutionMode, str] | None = None
    if complex_case is not None and complex_multi_thread_id is not None:
        resume_case = BenchmarkCase(
            case_id="S01_CHURN_COMPLEX_RESUME",
            category="frozen_node_resume",
            query=complex_case.query,
        )
        resume_spec = (resume_case, "multi_agent", complex_multi_thread_id)

    full_schedule = [*plan, *([resume_spec] if resume_spec is not None else [])]

    for idx, (case, mode, thread_id) in enumerate(full_schedule):
        if idx > 0 and pause_seconds > 0.0:
            sleep_fn(pause_seconds)

        start = time.perf_counter()
        state = graph_runner(
            workspace_id=ws_str,
            query=case.query,
            execution_mode=mode,
            thread_id=thread_id,
            checkpointer=checkpointer,
            dataset_version=dataset_version,
            top_k=top_k,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        runs.append(
            _score_run(
                case_id=case.case_id,
                query=case.query,
                execution_mode=mode,
                thread_id=thread_id,
                state=state,
                elapsed_ms=elapsed_ms,
                prohibited_phrases=prohibited_phrases,
            )
        )

    primary_runs = [r for r in runs if r.case_id != "S01_CHURN_COMPLEX_RESUME"]
    aggregates = {
        "single_agent": _compute_mode_aggregate("single_agent", primary_runs),
        "multi_agent": _compute_mode_aggregate("multi_agent", primary_runs),
    }

    providers = [r.provider for r in runs if r.provider]
    models = [r.actual_model for r in runs if r.actual_model]

    return BenchmarkReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        workspace_id=ws_str,
        dataset_version=dataset_version,
        budget_caps=active_budget.model_dump(),
        provider=providers[-1] if providers else None,
        actual_model=models[-1] if models else None,
        runs=runs,
        aggregates=aggregates,
    )


def render_markdown_report(report: BenchmarkReport) -> str:
    """Render a clean FR-101 comparison report separating deterministic and observable evidence."""
    lines: list[str] = [
        "# V0 FR-101 Benchmark Report: Single-Agent vs. Multi-Agent Architecture",
        "",
        "## 1. Run Metadata",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Workspace ID:** `{report.workspace_id}`",
        f"- **Dataset Version:** `{report.dataset_version}` (`provenance: {report.provenance}`)",
        f"- **Provider / Model:** `{report.provider or 'unknown'}` / `{report.actual_model or 'unknown'}`",
        (
            f"- **HLG-03 Budget Caps:** `max_synthesis_retries={report.budget_caps.get('max_synthesis_retries')}`, "
            f"`max_llm_calls={report.budget_caps.get('max_llm_calls')}`, "
            f"`deadline_seconds={report.budget_caps.get('deadline_seconds')}`"
        ),
        "",
        "## 2. Side-by-Side Comparison (`single_agent` vs. `multi_agent`)",
        "",
        "| Case ID | Mode | Route | Outcome | Exit Reason | Latency (ms) | LLM Calls | Retries | Citations Valid | No Prohibited Causal | Frozen Reused |",
        "|---|---|---|---|---|---:|---:|---:|---|---|---|",
    ]

    for run in report.runs:
        frozen_str = ", ".join(run.frozen_nodes_reused) if run.frozen_nodes_reused else "—"
        lines.append(
            f"| `{run.case_id}` | `{run.execution_mode}` | `{run.route}` | `{run.outcome}` | "
            f"`{run.loop_exit_reason}` | {run.total_latency_ms:.1f} | {run.llm_call_count} | "
            f"{run.synthesis_retries} | {'PASS' if run.citation_valid else 'FAIL'} | "
            f"{'PASS' if run.no_prohibited_causal_claim else 'FAIL'} | {frozen_str} |"
        )

    sa = report.aggregates["single_agent"]
    ma = report.aggregates["multi_agent"]
    resume_runs = [r for r in report.runs if r.case_id == "S01_CHURN_COMPLEX_RESUME"]
    resume_reused = (
        ", ".join(resume_runs[0].frozen_nodes_reused)
        if resume_runs and resume_runs[0].frozen_nodes_reused
        else "none"
    )

    lines.extend(
        [
            "",
            "## 3. Summary Aggregates (Primary Cases, n=3 per Mode)",
            "",
            "| Metric | `single_agent` | `multi_agent` |",
            "|---|---:|---:|",
            f"| **Task Success Rate (%)** | {sa.task_success_rate_pct:.1f}% ({sa.completed_runs}/{sa.total_runs}) | {ma.task_success_rate_pct:.1f}% ({ma.completed_runs}/{ma.total_runs}) |",
            f"| **Average Latency (ms)** | {sa.avg_latency_ms:.1f} | {ma.avg_latency_ms:.1f} |",
            f"| **Total LLM Calls** | {sa.total_llm_calls} | {ma.total_llm_calls} |",
            f"| **Total Synthesis Retries** | {sa.total_synthesis_retries} | {ma.total_synthesis_retries} |",
            f"| **Citation Validation Passes** | {sa.citation_valid_runs}/{sa.total_runs} | {ma.citation_valid_runs}/{ma.total_runs} |",
            f"| **Causal Guardrail Passes** | {sa.causal_guardrail_pass_runs}/{sa.total_runs} | {ma.causal_guardrail_pass_runs}/{ma.total_runs} |",
            f"| **Resume Frozen Nodes Reused (`S01_CHURN_COMPLEX_RESUME`)** | N/A | `{resume_reused}` |",
            "",
            "## 4. Evidence Classification",
            "- **Deterministic Evidence:** `outcome`, `loop_exit_reason`, `citation_valid` (verified against `merged_evidence` IDs), `no_prohibited_causal_claim` (verified against `taskflow_s01_ground_truth.json` and causal regex guardrails), and `frozen_nodes_reused` (SHA-256 `input_hash` cache match).",
            "- **Observable Trace Evidence:** `total_latency_ms`, `llm_call_count`, `synthesis_retries`, `tools_called` statuses/timings, and `provider` / `actual_model` metadata captured from `ExecutionTraceSummary` (zero secrets or raw prompts).",
            "",
            "## 5. Limitations",
            "- Evaluated strictly on the synthetic *TaskFlow* Scenario S01 dataset (`taskflow_v1`); figures do not represent live customer revenue.",
            "- Small sample size (`n=3` representative cases + 1 resume check) intended for V0 architectural validation (`FR-101`), not a statistically significant production benchmark.",
            "- Wall-clock latency reflects free-tier API and network variance.",
            "",
        ]
    )
    return "\n".join(lines)


def write_benchmark_artifacts(
    report: BenchmarkReport,
    *,
    json_path: Path = DEFAULT_BENCHMARK_JSON_PATH,
    markdown_path: Path = DEFAULT_BENCHMARK_MD_PATH,
) -> tuple[Path, Path]:
    """Persist measured benchmark JSON and Markdown reports to disk."""
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report.model_dump(), indent=2),
        encoding="utf-8",
    )
    markdown_path.write_text(
        render_markdown_report(report),
        encoding="utf-8",
    )
    return json_path, markdown_path
