"""Shared typed LangGraph state, structured schemas, and reducers for POC-03."""

from __future__ import annotations

import hashlib
import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

RouteChoice = Literal["analytics_only", "feedback_only", "both", "market_only", "all"]
ExecutionMode = Literal["single_agent", "fixed_workflow", "multi_agent"]
WorkspaceType = Literal["synthetic", "real_world"]
InvestigationProvenance = Literal["synthetic", "real_world", "customer_uploaded", "mixed"]
InvestigationOutcome = Literal["COMPLETED", "PARTIAL", "FAILED"]
LoopExitReason = Literal[
    "passed",
    "same_failure_twice",
    "retry_cap_reached",
    "llm_call_cap_reached",
    "deadline_exceeded",
    "immutable_evidence_failure",
]

LIST_RESET_SENTINEL = "__RESET__"


class FrozenNodeRecord(BaseModel):
    """Serializable cache record for a passed specialist node keyed by input hash."""

    node_name: str
    input_hash: str
    passed: bool
    frozen_at_iso: str


def compute_node_input_hash(
    node_name: str,
    *,
    workspace_id: str,
    query: str,
    dataset_version: str,
) -> str:
    """Compute a deterministic SHA-256 hash over a specialist node's scoped inputs."""
    payload = f"{node_name}|{workspace_id.strip()}|{query.strip()}|{dataset_version.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def merge_frozen_nodes_reducer(
    left: dict[str, dict[str, Any]] | None,
    right: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Parallel-safe reducer merging frozen node records by node_name."""
    merged = dict(left or {})
    if right:
        merged.update(right)
    return merged


def merge_reused_nodes_reducer(
    left: list[str] | None,
    right: list[str] | None,
) -> list[str]:
    """Parallel-safe reducer tracking frozen nodes reused during the current run."""
    if right == [LIST_RESET_SENTINEL]:
        return []
    merged = [item for item in (left or []) if item != LIST_RESET_SENTINEL]
    for item in right or []:
        if item != LIST_RESET_SENTINEL and item not in merged:
            merged.append(item)
    return merged


class ValidationFeedback(BaseModel):
    """Structured failure feedback passed back to synthesis on bounded repair retries."""

    failed_check: str = Field(
        description="Normalized check identifier (e.g., INVALID_EVIDENCE_CITATION, PROHIBITED_CAUSAL_CLAIM)."
    )
    expected: str = Field(description="Concrete invariant required to pass validation.")
    saw: str = Field(description="Observed violation in the rejected synthesis draft.")
    where: str = Field(description="Field path where the violation occurred.")
    fence: str = Field(description="Allowed scope of repair for the next synthesis attempt.")
    dead_ends: list[str] = Field(
        default_factory=list,
        description="Accumulated failed attempts so synthesis does not repeat them.",
    )
    failure_signature: str = Field(
        description="Deterministic normalized signature used for same-failure-twice detection."
    )


class SupervisorPlan(BaseModel):
    """Structured routing decision emitted by the Supervisor agent."""

    intent: str = Field(
        description="Concise classification of the user's product intelligence intent."
    )
    route: RouteChoice = Field(
        description=(
            "Routing choice: 'analytics_only' for pure KPI/MRR/churn metric lookups, "
            "'feedback_only' for pure support ticket/qualitative theme lookups, or "
            "'both' when quantitative metrics and qualitative customer feedback are both needed."
        )
    )
    analytics_focus: str = Field(
        default="enterprise churn and MRR trend",
        description="Focused quantitative angle for the analytics specialist.",
    )
    feedback_query: str = Field(
        default="",
        description="Focused retrieval query for the customer feedback Hybrid RAG specialist.",
    )
    include_market: bool = Field(
        default=False,
        description=(
            "Set to true ONLY when the user's question involves competitors, market positioning, "
            "pricing comparisons, or competitive feature gaps."
        ),
    )


class InvestigationSynthesis(BaseModel):
    """Structured grounded report emitted by the synthesis node."""

    executive_summary: str = Field(
        description="Concise executive summary grounded strictly in observed synthetic evidence."
    )
    key_findings: list[str] = Field(
        default_factory=list,
        description="Observed quantitative and qualitative findings grounded in cited evidence.",
    )
    hypotheses: list[str] = Field(
        default_factory=list,
        description="Plausible hypotheses clearly framed as observational, never proven causation.",
    )
    recommended_actions: list[str] = Field(
        default_factory=list,
        description="Concrete, actionable next steps for product and engineering teams.",
    )
    cited_evidence_ids: list[str] = Field(
        default_factory=list,
        description="Exact evidence_id strings from the provided evidence bundle supporting the report.",
    )
    limitations: list[str] = Field(
        default_factory=list,
        description="Explicit caveats including synthetic provenance and correlation vs. causation.",
    )


def merge_evidence_reducer(
    left: list[dict[str, Any]] | None,
    right: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Deterministic LangGraph reducer deduplicating evidence by `evidence_id` and `source_ref`."""
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_refs: set[str] = set()

    for bucket in (left or [], right or []):
        for item in bucket:
            ev_id = str(item.get("evidence_id") or "").strip()
            src_ref = str(item.get("source_ref") or "").strip()
            if ev_id and ev_id in seen_ids:
                continue
            if src_ref and src_ref in seen_refs:
                continue
            if ev_id:
                seen_ids.add(ev_id)
            if src_ref:
                seen_refs.add(src_ref)
            merged.append(dict(item))
    return merged


class InvestigationState(TypedDict, total=False):
    """Serializable LangGraph state for V0 POC-03 multi-agent investigations.

    Zero credentials, DB URLs, adapters, or database connections may ever be stored here.
    """

    # Inputs
    thread_id: str
    workspace_id: str
    workspace_type: WorkspaceType
    dataset_version: str
    query: str
    top_k: int
    execution_mode: ExecutionMode

    # Planning (written only by supervisor)
    intent: str
    route: RouteChoice
    analytics_focus: str
    feedback_query: str
    include_market: bool

    # Disjoint parallel specialist outputs
    analytics_evidence: list[dict[str, Any]]
    analytics_summary: str
    feedback_evidence: list[dict[str, Any]]
    feedback_summary: str
    market_evidence: list[dict[str, Any]]
    market_summary: str

    # Frozen specialist node cache & per-run reuse tracking
    frozen_nodes: Annotated[dict[str, dict[str, Any]], merge_frozen_nodes_reducer]
    frozen_nodes_reused: Annotated[list[str], merge_reused_nodes_reducer]

    # Merged & deduplicated evidence
    merged_evidence: Annotated[list[dict[str, Any]], merge_evidence_reducer]

    # Execution trace (secret-free metadata only)
    agents_executed: Annotated[list[str], operator.add]
    step_events: Annotated[list[str], operator.add]
    tool_traces: Annotated[list[dict[str, Any]], operator.add]
    llm_traces: Annotated[list[dict[str, Any]], operator.add]

    # Final output, bounded loop state & deterministic validation
    synthesis: dict[str, Any] | None
    critic_review: dict[str, Any] | None
    resolved_provenance: InvestigationProvenance
    validation_passed: bool
    validation_warnings: list[str]
    limitations: list[str]
    status: str
    outcome: InvestigationOutcome
    loop_exit_reason: LoopExitReason
    synthesis_retries: int
    llm_call_count: int
    started_at_monotonic: float
    failure_signatures: list[str]
    dead_ends: list[str]
    last_feedback: dict[str, Any] | None
    should_retry_synthesis: bool
