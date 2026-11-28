"""Minimal LangGraph StateGraph POC using ProductPulse's shared ModelAdapter."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.integrations.llm.adapter import ModelAdapter
from app.tools.synthetic_analytics import get_synthetic_monthly_churn


class ChurnAssessment(BaseModel):
    """Structured Pydantic output produced by the synthesis node."""

    segment: Literal["enterprise", "smb"] = Field(description="Analyzed customer segment.")
    current_churn_pct: float = Field(description="Current monthly churn percentage from tool evidence.")
    previous_churn_pct: float = Field(description="Previous monthly churn percentage from tool evidence.")
    primary_hypothesis: str = Field(description="Concise, evidence-backed hypothesis.")
    evidence_ids: list[str] = Field(min_length=1, description="Referenced evidence IDs.")
    limitations: list[str] = Field(min_length=1, description="Explicit analytical limitations.")


class InvestigationPocState(TypedDict, total=False):
    """Typed shared state for the minimal ProductPulse LangGraph POC."""

    query: str
    segment: Literal["enterprise", "smb"]
    analytics_summary: str
    tool_calls_executed: list[dict[str, Any]]
    structured_assessment: dict[str, Any]
    structured_strategy: str
    validation_passed: bool
    validation_errors: list[str]
    usage_summary: dict[str, Any]


def build_poc_graph(adapter: ModelAdapter):
    """Compile a minimal LangGraph StateGraph backed by the shared ModelAdapter."""

    def analytics_node(state: InvestigationPocState) -> InvestigationPocState:
        query = state["query"]
        result = adapter.invoke_with_tools(
            query,
            tools=[get_synthetic_monthly_churn],
            system_prompt=(
                "You are ProductPulse's Product Analytics agent. "
                "Always call get_synthetic_monthly_churn to retrieve synthetic metrics "
                "before answering. Include the exact evidence_id and numbers returned."
            ),
            max_tool_rounds=2,
            operation="langgraph_analytics_node",
        )
        return {
            "analytics_summary": result.content,
            "tool_calls_executed": [tc.model_dump() for tc in result.tool_calls],
        }

    def synthesis_node(state: InvestigationPocState) -> InvestigationPocState:
        tool_calls = state.get("tool_calls_executed", [])
        analytics_summary = state.get("analytics_summary", "")
        prompt = (
            f"User query: {state['query']}\n"
            f"Tool results: {tool_calls}\n"
            f"Analytics summary: {analytics_summary}\n\n"
            "Produce a structured ChurnAssessment strictly grounded in the tool results above. "
            "Do not invent metrics or claim proven causality."
        )
        structured = adapter.invoke_structured(
            prompt,
            schema=ChurnAssessment,
            system_prompt="You are ProductPulse's Opportunity Synthesis agent.",
            operation="langgraph_synthesis_node",
        )
        return {
            "structured_assessment": structured.data.model_dump(),
            "structured_strategy": structured.strategy_used,
        }

    def validate_node(state: InvestigationPocState) -> InvestigationPocState:
        errors: list[str] = []
        assessment = state.get("structured_assessment") or {}
        if not state.get("tool_calls_executed"):
            errors.append("No analytics tool call was executed.")
        if not assessment.get("evidence_ids"):
            errors.append("Missing evidence_ids in structured assessment.")
        if not assessment.get("limitations"):
            errors.append("Missing limitations in structured assessment.")

        return {
            "validation_passed": len(errors) == 0,
            "validation_errors": errors,
            "usage_summary": adapter.usage_recorder.summary(),
        }

    builder = StateGraph(InvestigationPocState)
    builder.add_node("analytics", analytics_node)
    builder.add_node("synthesis", synthesis_node)
    builder.add_node("validate", validate_node)

    builder.add_edge(START, "analytics")
    builder.add_edge("analytics", "synthesis")
    builder.add_edge("synthesis", "validate")
    builder.add_edge("validate", END)

    return builder.compile()


def run_poc_investigation(
    adapter: ModelAdapter,
    *,
    query: str,
    segment: Literal["enterprise", "smb"] = "enterprise",
) -> InvestigationPocState:
    """Execute the compiled LangGraph StateGraph for a synthetic investigation."""
    graph = build_poc_graph(adapter)
    return graph.invoke({"query": query, "segment": segment})
