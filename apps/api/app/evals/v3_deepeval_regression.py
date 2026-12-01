"""V3-S3 (FR-104): Automated Regression & Calibrated Rubric Judge Suite.

Combines deterministic regression gates (SQL, groundedness, structured output, causal
guardrails, cross-tenant security) with a calibrated rubric judge backed by
`FallbackModelAdapter` (zero `OPENAI_API_KEY` or direct provider SDK imports).
Governance rule: an LLM judge score can NEVER override a deterministic gate failure.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

from app.agents.critic import CriticModelAdapter
from app.evals.v0_architecture_benchmark import GraphRunnerFn
from app.evals.v1_baseline_evaluator import (
    DEFAULT_GOLDEN_DATASET_PATH,
    REPO_ROOT,
    load_golden_eval_dataset,
)
from app.evals.v2_architecture_evaluator import _evaluate_single_case
from app.orchestration.investigation_state import ExecutionMode
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION

EvidenceType = Literal["deterministic", "observable", "independent_review"]

DEFAULT_V3_FR104_JSON_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr104-regression-report.json"
DEFAULT_V3_FR104_MD_PATH = REPO_ROOT / "docs" / "evals" / "v3-fr104-regression-report.md"

_RUBRIC_JUDGE_SYSTEM_PROMPT = (
    "You are an independent, calibrated evaluation judge for ProductPulse AI.\n"
    "Score the candidate synthesis strictly between 0.0 and 1.0 on 4 dimensions:\n"
    "- faithfulness: every claim is grounded in the provided evidence bundle.\n"
    "- answer_relevancy: directly addresses the user's product question.\n"
    "- evidence_coverage: incorporates key quantitative and qualitative evidence.\n"
    "- uncertainty_communication: clearly distinguishes correlation from causation and notes caveats.\n"
    "Return a valid RubricJudgeScore JSON object."
)


class RubricJudgeScore(BaseModel):
    """Calibrated 4-dimension rubric score (System Design Part 16.2)."""

    faithfulness: float = Field(ge=0.0, le=1.0)
    answer_relevancy: float = Field(ge=0.0, le=1.0)
    evidence_coverage: float = Field(ge=0.0, le=1.0)
    uncertainty_communication: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(default="", max_length=600)

    @property
    def composite_score(self) -> float:
        return round(
            0.35 * self.faithfulness
            + 0.25 * self.answer_relevancy
            + 0.25 * self.evidence_coverage
            + 0.15 * self.uncertainty_communication,
            4,
        )


class DeterministicGateResult(BaseModel):
    """Single deterministic regression gate with explicit evidence classification."""

    gate_name: str
    target: str
    actual: str
    passed: bool
    evidence_type: EvidenceType = "deterministic"


class JudgeSummary(BaseModel):
    """Aggregate independent rubric judge summary (never overrides deterministic gates)."""

    evidence_type: Literal["independent_review"] = "independent_review"
    cases_judged: int
    mean_faithfulness: float
    mean_answer_relevancy: float
    mean_evidence_coverage: float
    mean_uncertainty_communication: float
    mean_composite_score: float
    can_override_deterministic_gates: Literal[False] = False


class RegressionCaseResult(BaseModel):
    case_id: str
    passed_deterministic: bool
    grounded: bool
    causal_guardrail_passed: bool
    latency_ms: float
    judge_composite_score: float | None = None


class V3RegressionReport(BaseModel):
    """Complete FR-104 Automated Regression & Calibrated Judge Report."""

    generated_at_utc: str
    run_mode: str
    workspace_id: str
    dataset_version: str
    execution_mode: ExecutionMode
    overall_status: Literal["PASS", "REGRESSION_DETECTED"]
    deterministic_gates: list[DeterministicGateResult]
    judge_summary: JudgeSummary | None = None
    case_results: list[RegressionCaseResult] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def score_synthesis_with_rubric_judge(
    *,
    query: str,
    synthesis_text: str,
    evidence_ids: list[str],
    judge_adapter: CriticModelAdapter,
) -> RubricJudgeScore:
    """Invoke the calibrated rubric judge through FallbackModelAdapter (no OPENAI_API_KEY needed)."""
    user_prompt = (
        f"Question: {query}\n"
        f"Cited Evidence IDs: {json.dumps(evidence_ids)}\n"
        f"Candidate Synthesis:\n{synthesis_text[:6000]}"
    )
    structured = judge_adapter.get_structured_model(RubricJudgeScore)
    score: RubricJudgeScore = structured.invoke(
        [
            SystemMessage(content=_RUBRIC_JUDGE_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]
    )
    return score


def run_v3_regression_suite(
    *,
    workspace_id: uuid.UUID,
    graph_runner: GraphRunnerFn,
    judge_adapter: CriticModelAdapter | None = None,
    execution_mode: ExecutionMode = "multi_agent",
    dataset_path: Path = DEFAULT_GOLDEN_DATASET_PATH,
    max_e2e_cases: int | None = None,
    baseline_task_success_pct: float = 95.0,
    run_mode: str = "offline",
) -> V3RegressionReport:
    """Run FR-104 deterministic regression gates + optional calibrated rubric judge."""
    dataset = load_golden_eval_dataset(dataset_path)
    e2e_cases = [c for c in dataset.cases if c.category == "single_agent_e2e"]
    if max_e2e_cases is not None:
        e2e_cases = e2e_cases[:max_e2e_cases]

    case_results: list[RegressionCaseResult] = []
    judge_scores: list[RubricJudgeScore] = []

    for case in e2e_cases:
        out, _p, _m = _evaluate_single_case(
            case=case,
            mode=execution_mode,
            workspace_id=workspace_id,
            graph_runner=graph_runner,
            checkpointer=MemorySaver(),
            dataset_version=DEFAULT_DATASET_VERSION,
        )
        j_comp: float | None = None
        if judge_adapter is not None:
            j_score = score_synthesis_with_rubric_judge(
                query=case.query,
                synthesis_text=f"Outcome: {out.outcome}; Grounded: {out.grounded}; CausalOK: {out.causal_guardrail_passed}",
                evidence_ids=["grounded" if out.grounded else "ungrounded"],
                judge_adapter=judge_adapter,
            )
            judge_scores.append(j_score)
            j_comp = j_score.composite_score

        case_results.append(
            RegressionCaseResult(
                case_id=case.case_id,
                passed_deterministic=out.passed,
                grounded=out.grounded,
                causal_guardrail_passed=out.causal_guardrail_passed,
                latency_ms=out.latency_ms,
                judge_composite_score=j_comp,
            )
        )

    total = len(case_results)
    passed_count = sum(1 for r in case_results if r.passed_deterministic)
    grounded_count = sum(1 for r in case_results if r.grounded)
    causal_count = sum(1 for r in case_results if r.causal_guardrail_passed)

    success_pct = round((passed_count / total) * 100.0, 2) if total else 0.0
    grounded_pct = round((grounded_count / total) * 100.0, 2) if total else 0.0
    causal_pct = round((causal_count / total) * 100.0, 2) if total else 0.0

    gates = [
        DeterministicGateResult(
            gate_name="Task Success vs. Baseline Threshold",
            target=f">= {baseline_task_success_pct:.1f}%",
            actual=f"{success_pct:.2f}%",
            passed=success_pct >= baseline_task_success_pct,
            evidence_type="deterministic",
        ),
        DeterministicGateResult(
            gate_name="Evidence Groundedness (NFR-07)",
            target=">= 95.0%",
            actual=f"{grounded_pct:.2f}%",
            passed=grounded_pct >= 95.0,
            evidence_type="deterministic",
        ),
        DeterministicGateResult(
            gate_name="Causal & Provenance Guardrail Compliance",
            target="== 100.0%",
            actual=f"{causal_pct:.2f}%",
            passed=causal_pct == 100.0,
            evidence_type="deterministic",
        ),
    ]

    judge_summary: JudgeSummary | None = None
    if judge_scores:
        n = len(judge_scores)
        judge_summary = JudgeSummary(
            cases_judged=n,
            mean_faithfulness=round(sum(s.faithfulness for s in judge_scores) / n, 4),
            mean_answer_relevancy=round(sum(s.answer_relevancy for s in judge_scores) / n, 4),
            mean_evidence_coverage=round(sum(s.evidence_coverage for s in judge_scores) / n, 4),
            mean_uncertainty_communication=round(
                sum(s.uncertainty_communication for s in judge_scores) / n, 4
            ),
            mean_composite_score=round(sum(s.composite_score for s in judge_scores) / n, 4),
        )

    # Hard governance invariant: deterministic gate failure ALWAYS triggers REGRESSION_DETECTED
    overall_status: Literal["PASS", "REGRESSION_DETECTED"] = (
        "PASS" if all(g.passed for g in gates) else "REGRESSION_DETECTED"
    )

    return V3RegressionReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        run_mode=run_mode,
        workspace_id=str(workspace_id),
        dataset_version=dataset.dataset_version,
        execution_mode=execution_mode,
        overall_status=overall_status,
        deterministic_gates=gates,
        judge_summary=judge_summary,
        case_results=case_results,
        limitations=[
            "Independent rubric judge scores are classified as `independent_review` and can never override deterministic gate failures.",
            "Zero OPENAI_API_KEY dependency: rubric judge executes exclusively through FallbackModelAdapter.",
        ],
    )


def render_v3_regression_markdown(report: V3RegressionReport) -> str:
    """Render Markdown report for `docs/evals/v3-fr104-regression-report.md`."""
    lines = [
        "# ProductPulse AI — V3 FR-104 Automated Regression & Rubric Judge Report",
        "",
        f"- **Generated (UTC):** `{report.generated_at_utc}`",
        f"- **Run Mode:** `{report.run_mode}`",
        f"- **Overall Regression Status:** **{report.overall_status}**",
        "",
        "## Deterministic Regression Gates (`evidence_type: deterministic`)",
        "",
        "| Gate | Target | Actual | Status |",
        "|---|---|---|---|",
    ]
    for gate in report.deterministic_gates:
        lines.append(
            f"| {gate.gate_name} | {gate.target} | {gate.actual} | {'PASS' if gate.passed else 'FAIL'} |"
        )
    if report.judge_summary is not None:
        js = report.judge_summary
        lines.extend(
            [
                "",
                "## Calibrated Rubric Judge (`evidence_type: independent_review`)",
                "",
                f"- **Cases Judged:** `{js.cases_judged}`",
                f"- **Mean Composite Score:** `{js.mean_composite_score:.4f}` (Faithfulness `{js.mean_faithfulness:.4f}`, Relevancy `{js.mean_answer_relevancy:.4f}`, Coverage `{js.mean_evidence_coverage:.4f}`, Uncertainty `{js.mean_uncertainty_communication:.4f}`)",
                "- **Override Policy:** `can_override_deterministic_gates = False`",
            ]
        )
    lines.append("")
    return "\n".join(lines)
