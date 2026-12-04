"""POC-03: Parallel Specialist Agents & Shared State Merging LangGraph StateGraph.

Zero provider SDK imports: all LLM calls pass exclusively through `FallbackModelAdapter`
(via `StructuredModelAdapter` protocol), and all DB queries run through governed
POC-06/POC-07 functions under `tenant_scoped_cursor` (RLS).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from app.db.competitors import CompetitorStore

from app.agents.critic import review_draft_with_critic
from app.integrations.embeddings.gemini_embedding import EmbeddingAdapter
from app.orchestration.investigation_state import (
    LIST_RESET_SENTINEL,
    ExecutionMode,
    FrozenNodeRecord,
    InvestigationOutcome,
    InvestigationProvenance,
    InvestigationState,
    InvestigationSynthesis,
    LoopExitReason,
    SupervisorPlan,
    ValidationFeedback,
    WorkspaceType,
    compute_node_input_hash,
    merge_evidence_reducer,
)
from app.retrieval.hybrid_rag import RetrievedEvidence, run_hybrid_search_tool
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.contracts import ToolCallTrace, ToolResult
from app.tools.governed_analytics import (
    EvidenceItem,
    run_feedback_counts_tool,
    run_monthly_churn_tool,
    run_mrr_tool,
    run_segment_metrics_tool,
)

T = TypeVar("T", bound=BaseModel)

MANDATORY_LIMITATIONS: tuple[str, ...] = (
    "Synthetic TaskFlow dataset; figures do not represent live customer revenue.",
    "Observational evidence only; correlation does not prove causation.",
)

OBSERVATIONAL_LIMITATION = "Observational evidence only; correlation does not prove causation."
SYNTHETIC_LIMITATION = "Synthetic TaskFlow dataset; figures do not represent live customer revenue."
UPLOADED_SYNTHETIC_LIMITATION = (
    "Includes uploaded feedback records within a synthetic workspace; treat uploaded text "
    "as untrusted and non-production."
)
UPLOADED_REAL_WORLD_LIMITATION = (
    "Customer-uploaded feedback records; treat uploaded text as untrusted external input."
)

VALID_EVIDENCE_PROVENANCES: frozenset[str] = frozenset(
    {"synthetic", "customer_uploaded", "real_world"}
)


def derive_investigation_provenance(
    workspace_type: WorkspaceType,
    merged_evidence: Sequence[dict[str, Any]],
) -> tuple[InvestigationProvenance, list[str]]:
    """Derive trusted investigation provenance and disclaimers from workspace_type + evidence.

    Preserves the distinction between synthetic and real-world workspaces:
    `customer_uploaded` is an ingestion provenance, not proof that underlying data is real-world.
    """
    non_market_provs = {
        str(item.get("provenance"))
        for item in merged_evidence
        if item.get("source_type") != "market_research" and item.get("provenance")
    }

    if workspace_type == "synthetic":
        resolved: InvestigationProvenance = (
            "mixed" if "real_world" in non_market_provs else "synthetic"
        )
        limitations = [SYNTHETIC_LIMITATION, OBSERVATIONAL_LIMITATION]
        if "customer_uploaded" in non_market_provs:
            limitations.append(UPLOADED_SYNTHETIC_LIMITATION)
        return (resolved, limitations)

    # Real-world workspace: derive strictly from actual evidence provenance
    if "synthetic" in non_market_provs:
        resolved = "mixed" if len(non_market_provs) > 1 else "synthetic"
    elif non_market_provs == {"customer_uploaded"}:
        resolved = "customer_uploaded"
    elif non_market_provs == {"real_world"} or not non_market_provs:
        resolved = "real_world"
    else:
        resolved = "mixed"

    limitations = []
    if "synthetic" in non_market_provs:
        limitations.append(SYNTHETIC_LIMITATION)
    limitations.append(OBSERVATIONAL_LIMITATION)
    if "customer_uploaded" in non_market_provs:
        limitations.append(UPLOADED_REAL_WORLD_LIMITATION)
    return (resolved, limitations)


def _build_synthesis_system_prompt(
    workspace_type: WorkspaceType,
    resolved_provenance: InvestigationProvenance,
) -> str:
    """Build workspace-aware synthesis prompt preserving all grounding and causal guardrails."""
    if workspace_type == "synthetic" or resolved_provenance == "synthetic":
        context_line = (
            "Synthesize a grounded report using ONLY the provided synthetic TaskFlow evidence bundle.\n"
        )
        provenance_rule = (
            "4. Explicitly note that the data comes from the synthetic TaskFlow workspace "
            "and does not represent live customer revenue.\n"
        )
    else:
        context_line = (
            "Synthesize a grounded report using ONLY the provided workspace evidence bundle.\n"
        )
        provenance_rule = (
            f"4. Accurately reflect the actual evidence provenance ('{resolved_provenance}') "
            "and describe findings strictly in terms of this workspace's evidence.\n"
        )

    return (
        "You are the Product Intelligence Synthesizer for ProductPulse AI. "
        + context_line
        + "Strict guardrails (apply to BOTH simple and complex queries):\n"
        "1. Cite ONLY exact `evidence_id` values present in the evidence bundle.\n"
        "2. Use strictly observational and correlational language: 'coincided with', "
        "'occurred alongside', 'associated with', 'reported in tickets'.\n"
        "3. NEVER use causal verbs ('caused', 'drove', 'led to', 'resulted in', 'due to') to "
        "attribute churn or metrics, and NEVER write (even in a disclaimer) banned phrases "
        "such as 'proven cause of churn', 'sole cause of churn', or 'actual live customer revenue'. "
        "Instead state: 'Observational data only; correlation does not imply causation.'\n"
        + provenance_rule
        + "5. Return a valid InvestigationSynthesis JSON object."
    )

_PROHIBITED_CAUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bproven\s+(?:sole\s+)?cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bsole\s+cause\s+of\s+churn\b", re.IGNORECASE),
    re.compile(r"\bdirectly\s+caused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bdefinitively\s+caused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bproves\s+(?:that\s+)?[^.\n]{0,120}\bcaused\s+churn\b", re.IGNORECASE),
    re.compile(r"\bactual\s+live\s+customer\s+revenue\b", re.IGNORECASE),
)

_SUPERVISOR_SYSTEM_PROMPT = (
    "You are the Supervisor agent for ProductPulse AI. "
    "Classify the user's product intelligence question and choose the minimal specialist route:\n"
    "- 'analytics_only': purely quantitative KPI/churn/MRR/segment metric questions.\n"
    "- 'feedback_only': purely qualitative customer support ticket/theme lookup questions.\n"
    "- 'both': investigative 'why' questions or any question needing both quantitative metrics "
    "and qualitative customer feedback.\n"
    "- 'market_only': purely competitive intelligence / competitor pricing / public market questions.\n"
    "- 'all': questions combining internal metrics/feedback with competitor comparisons.\n"
    "Set `include_market=true` ONLY when the question mentions competitors, market positioning, "
    "pricing comparisons, or competitive feature gaps; otherwise set `include_market=false`.\n"
    "Return a valid SupervisorPlan JSON object."
)

_SYNTHESIS_SYSTEM_PROMPT = (
    "You are the Product Intelligence Synthesizer for ProductPulse AI. "
    "Synthesize a grounded report using ONLY the provided synthetic TaskFlow evidence bundle.\n"
    "Strict guardrails (apply to BOTH simple and complex queries):\n"
    "1. Cite ONLY exact `evidence_id` values present in the evidence bundle.\n"
    "2. Use strictly observational and correlational language: 'coincided with', "
    "'occurred alongside', 'associated with', 'reported in tickets'.\n"
    "3. NEVER use causal verbs ('caused', 'drove', 'led to', 'resulted in', 'due to') to "
    "attribute churn or metrics, and NEVER write (even in a disclaimer) banned phrases "
    "such as 'proven cause of churn', 'sole cause of churn', or 'actual live customer revenue'. "
    "Instead state: 'Observational data only; correlation does not imply causation.'\n"
    "4. Explicitly note that the data comes from the synthetic TaskFlow dataset.\n"
    "5. Return a valid InvestigationSynthesis JSON object."
)


class LoopBudgetConfig(BaseModel):
    """Approved HLG-03 conservative V0 runtime caps (injectable for deterministic tests)."""

    max_synthesis_retries: int = Field(default=2, ge=0, le=5)
    max_llm_calls: int = Field(default=8, ge=1, le=20)
    deadline_seconds: float = Field(default=60.0, gt=0.0, le=300.0)


class StructuredModelAdapter(Protocol):
    """Protocol satisfied by `FallbackModelAdapter` for structured LLM invocation."""

    def get_structured_model(self, pydantic_schema: type[T]) -> Any: ...


def _sql_evidence_to_record(item: EvidenceItem) -> dict[str, Any]:
    data = item.model_dump()
    data["kind"] = "metric"
    return data


def _rag_evidence_to_record(item: RetrievedEvidence) -> dict[str, Any]:
    data = item.model_dump()
    data["evidence_id"] = f"ev_ticket_{item.ticket_id}"
    data["source_type"] = "hybrid_rag"
    data["kind"] = "feedback"
    return data


def _tool_result_to_trace(result: ToolResult[Any]) -> dict[str, Any]:
    return ToolCallTrace(
        tool_name=result.tool_name,
        status=result.status,
        latency_ms=result.latency_ms,
        error_code=result.error_code,
        retryable=result.retryable,
        cost_of_undo_tier=result.cost_of_undo_tier,
    ).model_dump()


def _extract_llm_trace(model_adapter: Any) -> dict[str, Any]:
    """Extract secret-free LLM execution metadata from adapter if available."""
    meta = getattr(model_adapter, "last_metadata", None)
    if meta is None:
        return {
            "provider": None,
            "actual_model": None,
            "retries": 0,
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
        }
    attempt_idx = int(getattr(meta, "attempt_index", 1) or 1)
    return {
        "provider": getattr(meta, "provider", None),
        "actual_model": getattr(meta, "actual_model", None) or getattr(meta, "requested_model", None),
        "retries": max(attempt_idx - 1, 0),
        "input_tokens": getattr(meta, "input_tokens", None),
        "output_tokens": getattr(meta, "output_tokens", None),
        "total_tokens": getattr(meta, "total_tokens", None),
    }


def extract_analytics_worker_scope(state: InvestigationState) -> dict[str, str]:
    """Return strictly scoped inputs for `analytics_agent` (zero cross-branch opinions)."""
    return {
        "workspace_id": str(state["workspace_id"]),
        "dataset_version": str(state.get("dataset_version") or DEFAULT_DATASET_VERSION),
        "query": str(state["query"]),
    }


def extract_feedback_worker_scope(state: InvestigationState) -> dict[str, Any]:
    """Return strictly scoped inputs for `feedback_agent` (zero cross-branch opinions)."""
    return {
        "workspace_id": str(state["workspace_id"]),
        "dataset_version": str(state.get("dataset_version") or DEFAULT_DATASET_VERSION),
        "query": str(state["query"]),
        "feedback_query": str(state.get("feedback_query") or state["query"]),
        "top_k": int(state.get("top_k", 6)),
    }


def _has_valid_frozen_record(
    state: InvestigationState,
    *,
    node_name: str,
    expected_hash: str,
) -> bool:
    existing = (state.get("frozen_nodes") or {}).get(node_name)
    if not existing:
        return False
    return bool(existing.get("passed")) and str(existing.get("input_hash") or "") == expected_hash


def _make_frozen_record(node_name: str, input_hash: str) -> dict[str, Any]:
    return FrozenNodeRecord(
        node_name=node_name,
        input_hash=input_hash,
        passed=True,
        frozen_at_iso=datetime.now(UTC).isoformat(),
    ).model_dump()


def build_investigation_graph(
    *,
    db_url: str,
    model_adapter: StructuredModelAdapter,
    embedding_adapter: EmbeddingAdapter,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    budget: LoopBudgetConfig | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    competitor_store: CompetitorStore | None = None,
    enable_critic: bool = False,
) -> Any:
    """Build and compile the POC-03 LangGraph StateGraph with runtime deps in closure.

    Runtime credentials (`db_url`, adapters) remain strictly outside `InvestigationState`
    so persisted checkpoints never contain secrets or client objects.
    """
    active_budget = budget or LoopBudgetConfig()

    def validate_input(state: InvestigationState) -> InvestigationState:
        query = (state.get("query") or "").strip()
        if len(query) < 3:
            raise ValueError("Investigation query must contain at least 3 non-whitespace characters.")
        ws_raw = state.get("workspace_id") or ""
        ws_uuid = uuid.UUID(str(ws_raw))
        top_k = int(state.get("top_k", 6))
        if top_k < 1 or top_k > 20:
            raise ValueError("top_k must be between 1 and 20.")
        started_at = state.get("started_at_monotonic")
        exec_mode: ExecutionMode = state.get("execution_mode", "multi_agent")
        if exec_mode not in {"single_agent", "fixed_workflow", "multi_agent"}:
            raise ValueError(f"Unsupported execution_mode '{exec_mode}'.")
        base_state: InvestigationState = {
            "query": query,
            "workspace_id": str(ws_uuid),
            "dataset_version": state.get("dataset_version") or DEFAULT_DATASET_VERSION,
            "top_k": top_k,
            "execution_mode": exec_mode,
            "started_at_monotonic": float(started_at) if started_at is not None else clock_fn(),
            "synthesis_retries": int(state.get("synthesis_retries", 0)),
            "llm_call_count": int(state.get("llm_call_count", 0)),
            "failure_signatures": list(state.get("failure_signatures") or []),
            "dead_ends": list(state.get("dead_ends") or []),
            "last_feedback": state.get("last_feedback"),
            "should_retry_synthesis": False,
            "step_events": [f"validate_input:ok:mode={exec_mode}"],
        }
        if exec_mode == "fixed_workflow":
            base_state["intent"] = "fixed_workflow_investigation"
            base_state["route"] = "both"
            base_state["analytics_focus"] = query
            base_state["feedback_query"] = query
        return base_state

    def route_execution_mode(state: InvestigationState) -> list[str]:
        mode = state.get("execution_mode")
        if mode == "single_agent":
            return ["single_agent_worker"]
        if mode == "fixed_workflow":
            return ["analytics_agent", "feedback_agent"]
        return ["supervisor"]

    def single_agent_worker(state: InvestigationState) -> InvestigationState:
        """Single-loop baseline executing the exact same governed analytics & Hybrid RAG tools."""
        ws_id = str(state["workspace_id"])
        ds_ver = str(state.get("dataset_version") or DEFAULT_DATASET_VERSION)
        top_k = int(state.get("top_k", 6))
        search_query = str(state["query"])

        churn_oct_res = run_monthly_churn_tool(
            db_url, ws_id, "2026-10", segment="enterprise", dataset_version=ds_ver
        )
        churn_nov_res = run_monthly_churn_tool(
            db_url, ws_id, "2026-11", segment="enterprise", dataset_version=ds_ver
        )
        mrr_nov_res = run_mrr_tool(
            db_url, ws_id, "2026-11", segment="enterprise", dataset_version=ds_ver
        )
        segment_res = run_segment_metrics_tool(
            db_url, ws_id, "2026-11", dataset_version=ds_ver
        )
        perf_count_res = run_feedback_counts_tool(
            db_url,
            ws_id,
            category="performance",
            segment="enterprise",
            dataset_version=ds_ver,
        )
        hits_res = run_hybrid_search_tool(
            db_url,
            workspace_id=ws_id,
            query=search_query,
            embedding_adapter=embedding_adapter,
            dataset_version=ds_ver,
            top_k=top_k,
        )

        traces = [
            _tool_result_to_trace(churn_oct_res),
            _tool_result_to_trace(churn_nov_res),
            _tool_result_to_trace(mrr_nov_res),
            _tool_result_to_trace(segment_res),
            _tool_result_to_trace(perf_count_res),
            _tool_result_to_trace(hits_res),
        ]

        sql_items: list[EvidenceItem] = []
        for single_res in (churn_oct_res, churn_nov_res, mrr_nov_res, perf_count_res):
            if single_res.data is not None:
                sql_items.append(single_res.data)
        if segment_res.data:
            sql_items.extend(segment_res.data)

        analytics_records = [_sql_evidence_to_record(item) for item in sql_items]
        hits = hits_res.data or []
        rag_records = [_rag_evidence_to_record(hit) for hit in hits]

        oct_val = churn_oct_res.data.value if churn_oct_res.data is not None else "N/A"
        nov_val = churn_nov_res.data.value if churn_nov_res.data is not None else "N/A"
        mrr_val = (
            f"${float(mrr_nov_res.data.value):,.2f}"
            if mrr_nov_res.data is not None
            else "N/A"
        )
        perf_val = perf_count_res.data.value if perf_count_res.data is not None else "N/A"

        return {
            "intent": "single_agent_investigation",
            "route": "both",
            "analytics_evidence": analytics_records,
            "analytics_summary": (
                f"Enterprise churn moved from {oct_val}% (2026-10) to {nov_val}% "
                f"(2026-11); active enterprise MRR in 2026-11 is {mrr_val} "
                f"(synthetic TaskFlow dataset)."
            ),
            "feedback_evidence": rag_records,
            "feedback_summary": (
                f"Retrieved {len(hits)} top support tickets via Hybrid RAG; governed count shows "
                f"{perf_val} enterprise performance tickets in the synthetic dataset."
            ),
            "merged_evidence": [*analytics_records, *rag_records],
            "agents_executed": ["single_agent"],
            "step_events": [f"single_agent:sql={len(analytics_records)},rag={len(rag_records)}"],
            "tool_traces": traces,
        }

    def supervisor(state: InvestigationState) -> InvestigationState:
        structured = model_adapter.get_structured_model(SupervisorPlan)
        plan: SupervisorPlan = structured.invoke(
            [
                SystemMessage(content=_SUPERVISOR_SYSTEM_PROMPT),
                HumanMessage(content=f"User question: {state['query']}"),
            ]
        )
        feedback_query = plan.feedback_query.strip() or state["query"]
        analytics_focus = plan.analytics_focus.strip() or state["query"]
        include_market = bool(plan.include_market or plan.route in {"market_only", "all"})
        return {
            "intent": plan.intent.strip() or "product_investigation",
            "route": plan.route,
            "analytics_focus": analytics_focus,
            "feedback_query": feedback_query,
            "include_market": include_market,
            "llm_call_count": int(state.get("llm_call_count", 0)) + 1,
            "agents_executed": ["supervisor"],
            "step_events": [f"supervisor:route={plan.route}:market={include_market}"],
            "llm_traces": [_extract_llm_trace(model_adapter)],
        }

    def route_specialists(state: InvestigationState) -> list[str]:
        route = state.get("route", "both")
        include_market = bool(state.get("include_market", False))
        if route == "market_only":
            return ["market_agent"]
        branches: list[str]
        if route == "analytics_only":
            branches = ["analytics_agent"]
        elif route == "feedback_only":
            branches = ["feedback_agent"]
        else:
            branches = ["analytics_agent", "feedback_agent"]
        if include_market or route == "all":
            branches.append("market_agent")
        return branches

    def analytics_agent(state: InvestigationState) -> InvestigationState:
        scope = extract_analytics_worker_scope(state)
        ws_id = scope["workspace_id"]
        ds_ver = scope["dataset_version"]
        input_hash = compute_node_input_hash(
            "analytics_agent",
            workspace_id=ws_id,
            query=scope["query"],
            dataset_version=ds_ver,
        )
        if _has_valid_frozen_record(state, node_name="analytics_agent", expected_hash=input_hash):
            return {
                "frozen_nodes_reused": ["analytics_agent"],
                "agents_executed": ["analytics_agent"],
                "step_events": ["analytics_agent:reused_frozen"],
            }

        churn_oct_res = run_monthly_churn_tool(
            db_url, ws_id, "2026-10", segment="enterprise", dataset_version=ds_ver
        )
        churn_nov_res = run_monthly_churn_tool(
            db_url, ws_id, "2026-11", segment="enterprise", dataset_version=ds_ver
        )
        mrr_nov_res = run_mrr_tool(
            db_url, ws_id, "2026-11", segment="enterprise", dataset_version=ds_ver
        )
        segment_res = run_segment_metrics_tool(
            db_url, ws_id, "2026-11", dataset_version=ds_ver
        )

        traces = [
            _tool_result_to_trace(churn_oct_res),
            _tool_result_to_trace(churn_nov_res),
            _tool_result_to_trace(mrr_nov_res),
            _tool_result_to_trace(segment_res),
        ]

        items: list[EvidenceItem] = []
        for single_res in (churn_oct_res, churn_nov_res, mrr_nov_res):
            if single_res.data is not None:
                items.append(single_res.data)
        if segment_res.data:
            items.extend(segment_res.data)

        records = [_sql_evidence_to_record(item) for item in items]
        oct_val = churn_oct_res.data.value if churn_oct_res.data is not None else "N/A"
        nov_val = churn_nov_res.data.value if churn_nov_res.data is not None else "N/A"
        mrr_val = (
            f"${float(mrr_nov_res.data.value):,.2f}"
            if mrr_nov_res.data is not None
            else "N/A"
        )
        summary = (
            f"Enterprise churn moved from {oct_val}% (2026-10) to {nov_val}% "
            f"(2026-11); active enterprise MRR in 2026-11 is {mrr_val} "
            f"(synthetic TaskFlow dataset)."
        )
        all_ok = all(
            r.status != "error" for r in (churn_oct_res, churn_nov_res, mrr_nov_res, segment_res)
        )
        frozen_update = (
            {"analytics_agent": _make_frozen_record("analytics_agent", input_hash)}
            if all_ok and len(records) > 0
            else {}
        )
        return {
            "analytics_evidence": records,
            "analytics_summary": summary,
            "merged_evidence": records,
            "frozen_nodes": frozen_update,
            "agents_executed": ["analytics_agent"],
            "step_events": [f"analytics_agent:items={len(records)}"],
            "tool_traces": traces,
        }

    def feedback_agent(state: InvestigationState) -> InvestigationState:
        scope = extract_feedback_worker_scope(state)
        ws_id = str(scope["workspace_id"])
        ds_ver = str(scope["dataset_version"])
        top_k = int(scope["top_k"])
        search_query = str(scope["feedback_query"])
        input_hash = compute_node_input_hash(
            "feedback_agent",
            workspace_id=ws_id,
            query=str(scope["query"]),
            dataset_version=ds_ver,
        )
        if _has_valid_frozen_record(state, node_name="feedback_agent", expected_hash=input_hash):
            return {
                "frozen_nodes_reused": ["feedback_agent"],
                "agents_executed": ["feedback_agent"],
                "step_events": ["feedback_agent:reused_frozen"],
            }

        perf_count_res = run_feedback_counts_tool(
            db_url,
            ws_id,
            category="performance",
            segment="enterprise",
            dataset_version=ds_ver,
        )
        hits_res = run_hybrid_search_tool(
            db_url,
            workspace_id=ws_id,
            query=search_query,
            embedding_adapter=embedding_adapter,
            dataset_version=ds_ver,
            top_k=top_k,
        )

        traces = [
            _tool_result_to_trace(perf_count_res),
            _tool_result_to_trace(hits_res),
        ]

        hits = hits_res.data or []
        rag_records = [_rag_evidence_to_record(hit) for hit in hits]
        merged_items: list[dict[str, Any]] = []
        if perf_count_res.data is not None:
            merged_items.append(_sql_evidence_to_record(perf_count_res.data))
        merged_items.extend(rag_records)

        perf_val = perf_count_res.data.value if perf_count_res.data is not None else "N/A"
        summary = (
            f"Retrieved {len(hits)} top support tickets via Hybrid RAG; governed count shows "
            f"{perf_val} enterprise performance tickets in the synthetic dataset."
        )
        all_ok = perf_count_res.status != "error" and hits_res.status != "error"
        frozen_update = (
            {"feedback_agent": _make_frozen_record("feedback_agent", input_hash)}
            if all_ok and len(merged_items) > 0
            else {}
        )
        return {
            "feedback_evidence": rag_records,
            "feedback_summary": summary,
            "merged_evidence": merged_items,
            "frozen_nodes": frozen_update,
            "agents_executed": ["feedback_agent"],
            "step_events": [f"feedback_agent:hits={len(hits)}"],
            "tool_traces": traces,
        }

    def market_agent(state: InvestigationState) -> InvestigationState:
        """Optional 3rd parallel specialist reading cached workspace competitor analyses."""
        ws_id = str(state["workspace_id"])
        ds_ver = str(state.get("dataset_version") or DEFAULT_DATASET_VERSION)
        input_hash = compute_node_input_hash(
            "market_agent",
            workspace_id=ws_id,
            query=str(state["query"]),
            dataset_version=ds_ver,
        )
        if _has_valid_frozen_record(state, node_name="market_agent", expected_hash=input_hash):
            return {
                "frozen_nodes_reused": ["market_agent"],
                "agents_executed": ["market_agent"],
                "step_events": ["market_agent:reused_frozen"],
            }

        t0 = time.perf_counter()
        active_store = competitor_store
        if active_store is None:
            from app.db.competitors import PostgresCompetitorStore

            active_store = PostgresCompetitorStore(db_url)

        try:
            records = active_store.list_cached_market_evidence(
                workspace_id=uuid.UUID(ws_id),
                limit=8,
            )
            tool_res: ToolResult[list[dict[str, Any]]] = (
                ToolResult(
                    tool_name="cached_market_intelligence",
                    status="ok",
                    data=records,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
                if records
                else ToolResult(
                    tool_name="cached_market_intelligence",
                    status="empty",
                    data=[],
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
            )
        except Exception:
            records = []
            tool_res = ToolResult(
                tool_name="cached_market_intelligence",
                status="error",
                error_code="MARKET_STORE_ERROR",
                error_message="Unable to load cached workspace competitor intelligence.",
                retryable=False,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        summary = (
            f"Loaded {len(records)} cached public competitor intelligence brief(s) with dated source URLs."
            if records
            else "No cached competitor intelligence analyses exist in this workspace yet."
        )
        frozen_update = (
            {"market_agent": _make_frozen_record("market_agent", input_hash)}
            if tool_res.status != "error" and len(records) > 0
            else {}
        )
        return {
            "market_evidence": records,
            "market_summary": summary,
            "merged_evidence": records,
            "frozen_nodes": frozen_update,
            "agents_executed": ["market_agent"],
            "step_events": [f"market_agent:items={len(records)}"],
            "tool_traces": [_tool_result_to_trace(tool_res)],
        }

    def merge_evidence(state: InvestigationState) -> InvestigationState:
        combined = merge_evidence_reducer(
            state.get("merged_evidence") or [],
            [
                *(state.get("analytics_evidence") or []),
                *(state.get("feedback_evidence") or []),
                *(state.get("market_evidence") or []),
            ],
        )
        return {
            "merged_evidence": combined,
            "step_events": [f"merge_evidence:total={len(combined)}"],
        }

    def synthesize_answer(state: InvestigationState) -> InvestigationState:
        evidence_bundle = state.get("merged_evidence") or []
        compact_bundle = [
            {
                "evidence_id": item.get("evidence_id"),
                "source_type": item.get("source_type"),
                "source_ref": item.get("source_ref"),
                "provenance": item.get("provenance"),
                "metric": item.get("metric"),
                "value": item.get("value"),
                "unit": item.get("unit"),
                "period": item.get("period"),
                "segment": item.get("segment"),
                "subject": item.get("subject"),
                "excerpt": item.get("excerpt"),
                "category": item.get("category"),
                "fetched_at": item.get("fetched_at"),
            }
            for item in evidence_bundle
        ]
        repair_section = ""
        last_fb = state.get("last_feedback")
        if last_fb:
            repair_section = (
                "\n\nREPAIR REQUIRED — PREVIOUS SYNTHESIS FAILED DETERMINISTIC VALIDATION:\n"
                f"FAILED: {last_fb.get('failed_check')}\n"
                f"EXPECTED: {last_fb.get('expected')}\n"
                f"SAW: {last_fb.get('saw')}\n"
                f"WHERE: {last_fb.get('where')}\n"
                f"FENCE: {last_fb.get('fence')}\n"
                f"DEAD_ENDS: {json.dumps(last_fb.get('dead_ends', []))}\n"
                "Fix the exact violation above without repeating any listed dead end."
            )

        user_prompt = (
            f"Question: {state['query']}\n"
            f"Supervisor Route: {state.get('route')}\n"
            f"Analytics Summary: {state.get('analytics_summary', 'Not executed')}\n"
            f"Feedback Summary: {state.get('feedback_summary', 'Not executed')}\n"
            f"Market Intelligence Summary: {state.get('market_summary', 'Not executed')}\n"
            f"Evidence Bundle (cite ONLY these evidence_id values):\n"
            f"{json.dumps(compact_bundle, indent=2)}"
            f"{repair_section}"
        )

        workspace_type: WorkspaceType = state.get("workspace_type", "synthetic")
        resolved_prov, _ = derive_investigation_provenance(workspace_type, evidence_bundle)
        system_prompt = _build_synthesis_system_prompt(workspace_type, resolved_prov)

        structured = model_adapter.get_structured_model(InvestigationSynthesis)
        synthesis: InvestigationSynthesis = structured.invoke(
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ]
        )
        return {
            "synthesis": synthesis.model_dump(),
            "llm_call_count": int(state.get("llm_call_count", 0)) + 1,
            "agents_executed": ["synthesize_answer"],
            "step_events": ["synthesize_answer:ok"],
            "llm_traces": [_extract_llm_trace(model_adapter)],
        }

    def validate_output(state: InvestigationState) -> InvestigationState:
        warnings: list[str] = []
        merged = state.get("merged_evidence") or []
        valid_ids = {str(item["evidence_id"]) for item in merged if item.get("evidence_id")}
        workspace_type: WorkspaceType = state.get("workspace_type", "synthetic")
        resolved_prov, base_limitations = derive_investigation_provenance(workspace_type, merged)

        provenance_bad_ids: list[str] = []
        for item in merged:
            prov = item.get("provenance")
            is_valid_market = (
                item.get("source_type") == "market_research"
                and prov == "public_web"
            )
            is_valid_internal = isinstance(prov, str) and prov in VALID_EVIDENCE_PROVENANCES
            if not is_valid_internal and not is_valid_market:
                ev_id = str(item.get("evidence_id", "unknown"))
                provenance_bad_ids.append(ev_id)
                warnings.append(
                    f"Evidence item '{ev_id}' has missing or invalid provenance '{prov}'."
                )

        synthesis_raw = dict(state.get("synthesis") or {})
        raw_cited = [str(cid) for cid in synthesis_raw.get("cited_evidence_ids", [])]
        verified_cited: list[str] = []
        seen_cited: set[str] = set()
        fabricated_ids: list[str] = []
        for cid in raw_cited:
            if cid not in valid_ids:
                fabricated_ids.append(cid)
                warnings.append(f"Dropped fabricated citation '{cid}' not found in merged_evidence.")
                continue
            if cid not in seen_cited:
                seen_cited.add(cid)
                verified_cited.append(cid)
        synthesis_raw["cited_evidence_ids"] = verified_cited

        exec_summary = str(synthesis_raw.get("executive_summary") or "")
        field_texts: list[tuple[str, str]] = [("synthesis.executive_summary", exec_summary)]
        for field_name in ("key_findings", "hypotheses", "recommended_actions"):
            vals = synthesis_raw.get(field_name) or []
            if vals:
                field_texts.append((f"synthesis.{field_name}", "\n".join(str(v) for v in vals)))

        causal_matches: list[str] = []
        causal_fields: list[str] = []
        for field_path, text in field_texts:
            for pattern in _PROHIBITED_CAUSAL_PATTERNS:
                for match in pattern.finditer(text):
                    matched_phrase = match.group(0).strip()
                    if matched_phrase and matched_phrase not in causal_matches:
                        causal_matches.append(matched_phrase)
                    if field_path not in causal_fields:
                        causal_fields.append(field_path)
                    warnings.append(
                        f"Prohibited causal or non-synthetic phrase '{matched_phrase}' "
                        f"detected in {field_path}."
                    )

        empty_summary = not exec_summary.strip()
        if empty_summary:
            warnings.append("Synthesis executive_summary is empty.")

        limitations: list[str] = list(base_limitations)
        for lim in synthesis_raw.get("limitations") or []:
            lim_str = str(lim).strip()
            if lim_str and lim_str not in limitations:
                limitations.append(lim_str)

        # Exit 1: All deterministic checks pass
        if not warnings:
            synthesis_raw["limitations"] = limitations
            return {
                "synthesis": synthesis_raw,
                "resolved_provenance": resolved_prov,
                "validation_passed": True,
                "validation_warnings": [],
                "limitations": limitations,
                "status": "COMPLETED",
                "outcome": "COMPLETED",
                "loop_exit_reason": "passed",
                "last_feedback": None,
                "should_retry_synthesis": False,
                "step_events": ["validate_output:exit=passed"],
            }

        # Build structured ValidationFeedback for the primary failure
        prior_dead_ends = list(state.get("dead_ends") or [])
        prior_signatures = list(state.get("failure_signatures") or [])

        if fabricated_ids:
            sorted_bad = sorted(set(fabricated_ids))
            failed_check = "INVALID_EVIDENCE_CITATION"
            expected = f"All cited_evidence_ids must belong to merged_evidence ({sorted(valid_ids)})."
            saw = f"Fabricated evidence IDs cited: {sorted_bad}"
            where = "synthesis.cited_evidence_ids"
            fence = "Modify only synthesis text and cited_evidence_ids using existing merged_evidence IDs."
            signature = f"INVALID_EVIDENCE_CITATION:{','.join(sorted_bad)}"
        elif causal_matches:
            failed_check = "PROHIBITED_CAUSAL_CLAIM"
            expected = (
                "Replace offending phrase(s) with strictly observational/correlational wording "
                "such as 'coincided with', 'occurred alongside', 'associated with', or "
                "'correlation does not imply causation'. Do not repeat or negate the offending phrase."
            )
            saw = f"Matched offending phrase(s): {causal_matches}"
            where = ", ".join(causal_fields) if causal_fields else "synthesis.executive_summary"
            fence = (
                "Remove every quoted offending phrase above and rewrite using observational "
                "wording without changing evidence IDs."
            )
            signature = "PROHIBITED_CAUSAL_CLAIM"
        elif empty_summary:
            failed_check = "EMPTY_SYNTHESIS"
            expected = "Non-empty executive_summary grounded in merged_evidence."
            saw = "executive_summary was empty or whitespace-only."
            where = "synthesis.executive_summary"
            fence = "Provide a concise grounded executive_summary citing existing merged_evidence IDs."
            signature = "EMPTY_SYNTHESIS"
        else:
            failed_check = "INVALID_EVIDENCE_PROVENANCE"
            expected = (
                "All evidence items must carry a valid provenance "
                "('synthetic', 'customer_uploaded', 'real_world', or 'public_web' for market_research)."
            )
            saw = f"Items with missing/invalid provenance: {sorted(provenance_bad_ids)}"
            where = "merged_evidence"
            fence = "Retrieved evidence metadata is immutable during synthesis; do not retry synthesis."
            signature = "INVALID_EVIDENCE_PROVENANCE"

        dead_end_entry = f"{signature} -> {saw}"
        updated_dead_ends = (
            [*prior_dead_ends, dead_end_entry]
            if dead_end_entry not in prior_dead_ends
            else prior_dead_ends
        )
        updated_signatures = [*prior_signatures, signature]

        feedback = ValidationFeedback(
            failed_check=failed_check,
            expected=expected,
            saw=saw,
            where=where,
            fence=fence,
            dead_ends=updated_dead_ends,
            failure_signature=signature,
        )

        # Evaluate deterministic 3-exit loop stop conditions
        current_retries = int(state.get("synthesis_retries", 0))
        current_llm_calls = int(state.get("llm_call_count", 0))
        started_at = float(state.get("started_at_monotonic", clock_fn()))
        elapsed_seconds = max(0.0, clock_fn() - started_at)

        terminal_outcome: InvestigationOutcome = "PARTIAL" if len(merged) > 0 else "FAILED"
        terminal_status = "COMPLETED_WITH_WARNINGS" if terminal_outcome == "PARTIAL" else "FAILED"

        exit_reason: LoopExitReason | None = None
        if failed_check == "INVALID_EVIDENCE_PROVENANCE":
            exit_reason = "immutable_evidence_failure"
            limitations.append(
                "Stopped without synthesis retry (immutable_evidence_failure): "
                "retrieved evidence provenance metadata cannot be modified by synthesis."
            )
        elif updated_signatures.count(signature) >= 2:
            exit_reason = "same_failure_twice"
            limitations.append(
                f"Stopped synthesis repair early (same_failure_twice): repeated validation failure '{signature}'."
            )
        elif elapsed_seconds >= active_budget.deadline_seconds:
            exit_reason = "deadline_exceeded"
            limitations.append(
                f"Stopped synthesis repair (deadline_exceeded): investigation exceeded {active_budget.deadline_seconds:.0f}s budget."
            )
        elif current_llm_calls >= active_budget.max_llm_calls:
            exit_reason = "llm_call_cap_reached"
            limitations.append(
                f"Stopped synthesis repair (llm_call_cap_reached): reached HLG-03 cap of {active_budget.max_llm_calls} LLM calls."
            )
        elif current_retries >= active_budget.max_synthesis_retries:
            exit_reason = "retry_cap_reached"
            limitations.append(
                f"Stopped synthesis repair (retry_cap_reached): reached HLG-03 cap of {active_budget.max_synthesis_retries} synthesis retries."
            )

        synthesis_raw["limitations"] = limitations

        if exit_reason is not None:
            return {
                "synthesis": synthesis_raw,
                "resolved_provenance": resolved_prov,
                "validation_passed": False,
                "validation_warnings": warnings,
                "limitations": limitations,
                "status": terminal_status,
                "outcome": terminal_outcome,
                "loop_exit_reason": exit_reason,
                "failure_signatures": updated_signatures,
                "dead_ends": updated_dead_ends,
                "last_feedback": feedback.model_dump(),
                "should_retry_synthesis": False,
                "step_events": [f"validate_output:exit={exit_reason}"],
            }

        # Bounded repair: route back to synthesize_answer without re-running specialists
        next_retry = current_retries + 1
        return {
            "synthesis": synthesis_raw,
            "validation_passed": False,
            "validation_warnings": warnings,
            "limitations": limitations,
            "synthesis_retries": next_retry,
            "failure_signatures": updated_signatures,
            "dead_ends": updated_dead_ends,
            "last_feedback": feedback.model_dump(),
            "should_retry_synthesis": True,
            "step_events": [f"validate_output:repair_retry={next_retry}:{signature}"],
        }

    def critic_agent(state: InvestigationState) -> InvestigationState:
        """Agent #6: Independent clean-context review after deterministic guardrails pass."""
        merged = state.get("merged_evidence") or []
        synthesis_raw = dict(state.get("synthesis") or {})
        draft_text = json.dumps(synthesis_raw, indent=2)
        review = review_draft_with_critic(
            draft_kind="investigation",
            draft_text=draft_text,
            evidence_items=merged,
            model_adapter=model_adapter,
        )
        next_llm_calls = int(state.get("llm_call_count", 0)) + 1

        if review.verdict == "pass":
            return {
                "critic_review": review.model_dump(),
                "llm_call_count": next_llm_calls,
                "agents_executed": ["critic_agent"],
                "llm_traces": [_extract_llm_trace(model_adapter)],
                "should_retry_synthesis": False,
                "status": "COMPLETED",
                "outcome": "COMPLETED",
                "loop_exit_reason": "passed",
                "step_events": ["critic_agent:verdict=pass"],
            }

        # Verdict is needs_revision -> enforce HLG-03 caps before targeted synthesis retry
        prior_dead_ends = list(state.get("dead_ends") or [])
        prior_signatures = list(state.get("failure_signatures") or [])
        issues = review.unsupported_claims + review.contradictions_found + review.missing_evidence
        issue_summary = "; ".join(issues[:3]) or review.revision_instructions or "Critic flagged draft."
        signature = f"CRITIC_NEEDS_REVISION:{issue_summary[:80]}"
        updated_signatures = [*prior_signatures, signature]
        dead_end_entry = f"{signature} -> {issue_summary}"
        updated_dead_ends = (
            [*prior_dead_ends, dead_end_entry]
            if dead_end_entry not in prior_dead_ends
            else prior_dead_ends
        )
        feedback = ValidationFeedback(
            failed_check="CRITIC_NEEDS_REVISION",
            expected=review.revision_instructions or "Resolve unsupported claims or contradictions.",
            saw=issue_summary,
            where="synthesis",
            fence="Revise synthesis text only using existing merged_evidence; do not fabricate citations.",
            dead_ends=updated_dead_ends,
            failure_signature=signature,
        )

        current_retries = int(state.get("synthesis_retries", 0))
        started_at = float(state.get("started_at_monotonic", clock_fn()))
        elapsed_seconds = max(0.0, clock_fn() - started_at)
        limitations = list(state.get("limitations") or MANDATORY_LIMITATIONS)

        exit_reason: LoopExitReason | None = None
        if updated_signatures.count(signature) >= 2:
            exit_reason = "same_failure_twice"
        elif elapsed_seconds >= active_budget.deadline_seconds:
            exit_reason = "deadline_exceeded"
        elif next_llm_calls >= active_budget.max_llm_calls:
            exit_reason = "llm_call_cap_reached"
        elif current_retries >= active_budget.max_synthesis_retries:
            exit_reason = "retry_cap_reached"

        if exit_reason is not None:
            limitations.append(
                f"Stopped critic-guided synthesis revision ({exit_reason}): {issue_summary}"
            )
            synthesis_raw["limitations"] = limitations
            return {
                "synthesis": synthesis_raw,
                "critic_review": review.model_dump(),
                "llm_call_count": next_llm_calls,
                "agents_executed": ["critic_agent"],
                "llm_traces": [_extract_llm_trace(model_adapter)],
                "limitations": limitations,
                "status": "COMPLETED_WITH_WARNINGS",
                "outcome": "PARTIAL",
                "loop_exit_reason": exit_reason,
                "failure_signatures": updated_signatures,
                "dead_ends": updated_dead_ends,
                "last_feedback": feedback.model_dump(),
                "should_retry_synthesis": False,
                "step_events": [f"critic_agent:exit={exit_reason}"],
            }

        next_retry = current_retries + 1
        return {
            "critic_review": review.model_dump(),
            "llm_call_count": next_llm_calls,
            "synthesis_retries": next_retry,
            "agents_executed": ["critic_agent"],
            "llm_traces": [_extract_llm_trace(model_adapter)],
            "failure_signatures": updated_signatures,
            "dead_ends": updated_dead_ends,
            "last_feedback": feedback.model_dump(),
            "should_retry_synthesis": True,
            "step_events": [f"critic_agent:repair_retry={next_retry}"],
        }

    def route_after_validation(state: InvestigationState) -> Literal["repair", "critic", "done"]:
        if state.get("should_retry_synthesis"):
            return "repair"
        if (
            enable_critic
            and state.get("execution_mode") == "multi_agent"
            and bool(state.get("validation_passed", False))
        ):
            return "critic"
        return "done"

    def route_after_critic(state: InvestigationState) -> Literal["repair", "done"]:
        return "repair" if state.get("should_retry_synthesis") else "done"

    builder = StateGraph(InvestigationState)
    builder.add_node("validate_input", validate_input)
    builder.add_node("single_agent_worker", single_agent_worker)
    builder.add_node("supervisor", supervisor)
    builder.add_node("analytics_agent", analytics_agent)
    builder.add_node("feedback_agent", feedback_agent)
    builder.add_node("market_agent", market_agent)
    builder.add_node("merge_evidence", merge_evidence)
    builder.add_node("synthesize_answer", synthesize_answer)
    builder.add_node("validate_output", validate_output)
    builder.add_node("critic_agent", critic_agent)

    builder.add_edge(START, "validate_input")
    builder.add_conditional_edges(
        "validate_input",
        route_execution_mode,
        ["single_agent_worker", "supervisor", "analytics_agent", "feedback_agent"],
    )
    builder.add_edge("single_agent_worker", "merge_evidence")
    builder.add_conditional_edges(
        "supervisor",
        route_specialists,
        ["analytics_agent", "feedback_agent", "market_agent"],
    )
    builder.add_edge("analytics_agent", "merge_evidence")
    builder.add_edge("feedback_agent", "merge_evidence")
    builder.add_edge("market_agent", "merge_evidence")
    builder.add_edge("merge_evidence", "synthesize_answer")
    builder.add_edge("synthesize_answer", "validate_output")
    builder.add_conditional_edges(
        "validate_output",
        route_after_validation,
        {"repair": "synthesize_answer", "critic": "critic_agent", "done": END},
    )
    builder.add_conditional_edges(
        "critic_agent",
        route_after_critic,
        {"repair": "synthesize_answer", "done": END},
    )

    return builder.compile(checkpointer=checkpointer)


def run_v0_investigation_graph(
    *,
    db_url: str,
    workspace_id: uuid.UUID | str,
    query: str,
    model_adapter: StructuredModelAdapter,
    embedding_adapter: EmbeddingAdapter,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    thread_id: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    top_k: int = 6,
    execution_mode: ExecutionMode = "multi_agent",
    workspace_type: WorkspaceType = "synthetic",
    budget: LoopBudgetConfig | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    competitor_store: CompetitorStore | None = None,
    enable_critic: bool = False,
) -> InvestigationState:
    """Compile and execute the POC-03 multi-agent or single-agent investigation StateGraph."""
    resolved_thread_id = thread_id or f"v0-inv-{uuid.uuid4()}"
    graph = build_investigation_graph(
        db_url=db_url,
        model_adapter=model_adapter,
        embedding_adapter=embedding_adapter,
        checkpointer=checkpointer,
        budget=budget,
        clock_fn=clock_fn,
        competitor_store=competitor_store,
        enable_critic=enable_critic,
    )
    config: RunnableConfig = {"configurable": {"thread_id": resolved_thread_id}}
    initial_state: InvestigationState = {
        "thread_id": resolved_thread_id,
        "workspace_id": str(workspace_id),
        "workspace_type": workspace_type,
        "dataset_version": dataset_version,
        "query": query,
        "top_k": top_k,
        "execution_mode": execution_mode,
        "started_at_monotonic": clock_fn(),
        "synthesis_retries": 0,
        "llm_call_count": 0,
        "failure_signatures": [],
        "dead_ends": [],
        "last_feedback": None,
        "should_retry_synthesis": False,
        "frozen_nodes_reused": [LIST_RESET_SENTINEL],
        "agents_executed": [],
        "step_events": [],
        "tool_traces": [],
        "llm_traces": [],
        "merged_evidence": [],
    }
    return graph.invoke(initial_state, config=config)
