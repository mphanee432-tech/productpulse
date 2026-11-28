"""Minimal V0 POC LangGraph StateGraph consuming the multi-provider ModelAdapter.

Strict adapter boundary: zero provider SDK imports (no langchain_mistralai,
langchain_google_genai, langchain_openai, or openai) and zero credentials or
model clients stored inside graph state.
"""

from __future__ import annotations

import json
from typing import Any, Literal, TypedDict

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.integrations.llm.fallback_adapter import FallbackModelAdapter
from app.tools.synthetic_analytics import get_synthetic_monthly_churn


class FeedbackThemesInput(BaseModel):
    """Typed input for synthetic customer feedback theme lookup."""

    customer_segment: Literal["enterprise", "smb"] = Field(
        description="Customer segment to inspect ('enterprise' or 'smb')."
    )


@tool("get_synthetic_feedback_themes", args_schema=FeedbackThemesInput)
def get_synthetic_feedback_themes(
    customer_segment: Literal["enterprise", "smb"],
) -> dict[str, object]:
    """Retrieve synthetic TaskFlow customer complaint themes for a segment."""
    if customer_segment == "enterprise":
        return {
            "evidence_id": "EV-SYN-FB-ENT-001",
            "provenance": "synthetic",
            "segment": "enterprise",
            "top_themes": ["slow_performance (620)", "missing_integrations (480)"],
        }
    return {
        "evidence_id": "EV-SYN-FB-SMB-002",
        "provenance": "synthetic",
        "segment": "smb",
        "top_themes": ["complex_onboarding (360)", "reporting_limitations (280)"],
    }


class InvestigationSynthesis(BaseModel):
    """Validated structured output produced by the LangGraph synthesis node."""

    segment: Literal["enterprise", "smb"]
    current_churn_pct: float
    previous_churn_pct: float
    key_findings: list[str] = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)
    limitations: list[str] = Field(min_length=1)


class FallbackPocState(TypedDict, total=False):
    """Typed LangGraph state containing serializable data only (no keys or clients)."""

    query: str
    segment: Literal["enterprise", "smb"]
    tool_results: list[dict[str, Any]]
    analysis_summary: str
    synthesis: dict[str, Any]
    providers_used: list[str]
    fallback_occurred: bool


def build_fallback_poc_graph(adapter: FallbackModelAdapter):
    """Compile a minimal 2-node V0 LangGraph StateGraph using FallbackModelAdapter."""
    tools = [get_synthetic_monthly_churn, get_synthetic_feedback_themes]
    tool_map = {t.name: t for t in tools}

    async def gather_evidence_node(state: FallbackPocState) -> FallbackPocState:
        query = state["query"]
        ai_msg = await adapter.ainvoke_with_tools(
            query,
            tools=tools,
            system_prompt=(
                "You are ProductPulse's investigation node. Call the synthetic analytics "
                "and feedback tools to gather evidence before summarizing."
            ),
        )

        executed: list[dict[str, Any]] = []
        messages: list[Any] = [HumanMessage(content=query), ai_msg]

        for call in getattr(ai_msg, "tool_calls", None) or []:
            name = call["name"]
            args = call.get("args", {})
            call_id = call.get("id", f"call_{len(executed) + 1}")
            result = (
                tool_map[name].invoke(args)
                if name in tool_map
                else {"error": f"Unknown tool: {name}"}
            )
            executed.append({"tool_name": name, "arguments": args, "result": result})
            messages.append(ToolMessage(content=json.dumps(result), tool_call_id=call_id))

        if executed:
            summary_msg = await adapter.ainvoke_text(
                messages,
                system_prompt="Summarize the synthetic tool results concisely with evidence IDs.",
            )
            summary_text = str(summary_msg.content)
        else:
            summary_text = str(ai_msg.content)

        return {
            "tool_results": executed,
            "analysis_summary": summary_text,
        }

    async def synthesize_node(state: FallbackPocState) -> FallbackPocState:
        prompt = (
            f"Query: {state['query']}\n"
            f"Tool results: {json.dumps(state.get('tool_results', []))}\n"
            f"Summary: {state.get('analysis_summary', '')}\n"
            "Return an InvestigationSynthesis grounded strictly in the synthetic tool results."
        )
        structured = await adapter.ainvoke_structured(
            prompt,
            schema=InvestigationSynthesis,
            system_prompt="You are ProductPulse's synthesis node. Do not invent metrics.",
        )
        history = adapter.execution_history
        return {
            "synthesis": structured.model_dump(),
            "providers_used": [h.provider for h in history],
            "fallback_occurred": any(h.fallback_occurred for h in history),
        }

    builder = StateGraph(FallbackPocState)
    builder.add_node("gather_evidence", gather_evidence_node)
    builder.add_node("synthesize", synthesize_node)

    builder.add_edge(START, "gather_evidence")
    builder.add_edge("gather_evidence", "synthesize")
    builder.add_edge("synthesize", END)

    return builder.compile()
