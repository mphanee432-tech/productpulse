"""FR-025: Bounded Jobs-to-be-Done (JTBD) & Problem Statement Synthesis Agent.

Zero provider SDK imports: calls `model_adapter.get_structured_model(JtbdInsightOutput)`
and filters `observed_evidence_refs` strictly against real workspace feedback records.
Clearly separates Observed Evidence from AI Interpretations and Assumptions/Hypotheses.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.db.feedback import FeedbackStore
from app.orchestration.investigation_graph import StructuredModelAdapter

_JTBD_SYSTEM_PROMPT = (
    "You are the Customer Intelligence JTBD Agent for ProductPulse AI. "
    "Synthesize 2 to 4 concise Jobs-to-be-Done (JTBD) and Problem Statements grounded "
    "strictly in the provided workspace customer feedback.\n"
    "Strict rules:\n"
    "1. Format each `job_statement` as: 'When [situation], [segment] wants to [motivation], so they can [expected outcome].'\n"
    "2. Cite ONLY exact `source_ref` IDs present in `valid_evidence_refs` inside `observed_evidence_refs`.\n"
    "3. Separate observed facts (`observed_evidence_refs`) from `ai_interpretations` and `assumptions_and_hypotheses`.\n"
    "4. Use strictly observational wording; never claim correlation proves causation.\n"
    "5. Return a valid JtbdInsightOutput JSON object."
)


class JtbdInsightItem(BaseModel):
    """Single evidence-grounded JTBD & problem statement insight."""

    job_statement: str = Field(min_length=10, max_length=600)
    problem_statement: str = Field(min_length=10, max_length=1000)
    affected_segment: str = Field(default="all", min_length=1, max_length=80)
    observed_evidence_refs: list[str] = Field(default_factory=list)
    ai_interpretations: list[str] = Field(default_factory=list)
    assumptions_and_hypotheses: list[str] = Field(default_factory=list)


class JtbdInsightOutput(BaseModel):
    """Structured output returned by the JTBD synthesis agent."""

    insights: list[JtbdInsightItem] = Field(default_factory=list, max_length=6)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "JTBD statements and AI interpretations are hypotheses synthesized from workspace feedback and require PM/customer validation.",
            "Observed evidence references are strictly filtered to existing workspace feedback records.",
        ]
    )


def generate_jtbd_insights(
    *,
    workspace_id: uuid.UUID,
    feedback_store: FeedbackStore,
    model_adapter: StructuredModelAdapter,
    focus_query: str | None = None,
    limit: int = 20,
) -> JtbdInsightOutput:
    """Synthesize evidence-grounded JTBD & Problem Statements for a workspace."""
    feedback_page = feedback_store.list_feedback(
        workspace_id=workspace_id,
        q=focus_query,
        limit=max(1, min(40, limit)),
        offset=0,
    )
    if focus_query and not feedback_page.items:
        feedback_page = feedback_store.list_feedback(
            workspace_id=workspace_id,
            limit=max(1, min(40, limit)),
            offset=0,
        )

    if not feedback_page.items:
        return JtbdInsightOutput(
            insights=[],
            limitations=[
                "No workspace feedback records were found to synthesize JTBD insights."
            ],
        )

    valid_refs: set[str] = set()
    records_payload: list[dict[str, Any]] = []
    for item in feedback_page.items:
        valid_refs.add(item.source_ref)
        records_payload.append(
            {
                "source_ref": item.source_ref,
                "subject": item.subject,
                "excerpt": item.excerpt,
                "category": item.category,
                "sentiment": item.sentiment,
                "segment": item.segment,
            }
        )

    prompt_payload = {
        "focus_query": focus_query,
        "valid_evidence_refs": sorted(valid_refs),
        "feedback_records": records_payload,
    }

    structured_model = model_adapter.get_structured_model(JtbdInsightOutput)
    raw = structured_model.invoke(
        [
            SystemMessage(content=_JTBD_SYSTEM_PROMPT),
            HumanMessage(content=json.dumps(prompt_payload, ensure_ascii=True)),
        ]
    )
    parsed = (
        raw
        if isinstance(raw, JtbdInsightOutput)
        else JtbdInsightOutput.model_validate(raw)
    )

    cleaned_insights: list[JtbdInsightItem] = []
    for insight in parsed.insights:
        filtered_refs = [ref for ref in insight.observed_evidence_refs if ref in valid_refs]
        cleaned_insights.append(
            insight.model_copy(update={"observed_evidence_refs": filtered_refs})
        )

    return JtbdInsightOutput(
        insights=cleaned_insights,
        limitations=parsed.limitations or JtbdInsightOutput().limitations,
    )
