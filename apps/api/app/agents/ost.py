"""FR-066 / FR-067: Solution Hypotheses & Opportunity Solution Tree (OST) Agent.

Zero provider SDK imports: calls `model_adapter.get_structured_model(OpportunitySolutionTreeOutput)`
to generate >= 2 feasible solution hypotheses and linked validation experiments for a
persisted workspace Opportunity.
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.db.opportunities import OpportunityRecord
from app.orchestration.investigation_graph import StructuredModelAdapter

_OST_SYSTEM_PROMPT = (
    "You are the Product Discovery Solution & OST Agent for ProductPulse AI. "
    "Given a validated workspace product opportunity, build an Opportunity Solution Tree (OST): "
    "Desired Outcome -> Opportunity -> Solution Hypotheses -> Proposed Experiments.\n"
    "Strict rules:\n"
    "1. Propose at least 2 distinct, feasible `solution_hypotheses` with unique short IDs "
    "(e.g., 'sol-1', 'sol-2'), clear `expected_benefits`, `risks`, and `assumptions`.\n"
    "2. Propose concrete `proposed_experiments` linked via `solution_id` to the solution IDs.\n"
    "3. Clearly label hypotheses as testable assumptions; never claim unproven causal outcomes.\n"
    "4. Return a valid OpportunitySolutionTreeOutput JSON object."
)


class SolutionHypothesis(BaseModel):
    """Single feasible solution hypothesis for an opportunity (FR-066)."""

    id: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=3, max_length=160)
    description: str = Field(min_length=5, max_length=800)
    expected_benefits: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class ExperimentProposal(BaseModel):
    """Validation experiment linked to a specific solution hypothesis (FR-067)."""

    id: str = Field(min_length=1, max_length=40)
    solution_id: str = Field(min_length=1, max_length=40)
    hypothesis: str = Field(min_length=5, max_length=600)
    method: str = Field(min_length=3, max_length=400)
    success_metric: str = Field(min_length=3, max_length=240)


_DEFAULT_OST_LIMITATIONS: list[str] = [
    "Solution hypotheses and experiments are AI-generated proposals that require PM review and customer validation before commitment."
]


class OpportunitySolutionTreeOutput(BaseModel):
    """Structured Outcome -> Opportunity -> Solutions -> Experiments tree."""

    desired_outcome: str = Field(min_length=5, max_length=400)
    opportunity_summary: str = Field(min_length=5, max_length=800)
    solution_hypotheses: list[SolutionHypothesis] = Field(default_factory=list, max_length=6)
    proposed_experiments: list[ExperimentProposal] = Field(default_factory=list, max_length=8)
    limitations: list[str] = Field(default_factory=lambda: list(_DEFAULT_OST_LIMITATIONS))


def generate_opportunity_solution_tree(
    *,
    opportunity: OpportunityRecord,
    model_adapter: StructuredModelAdapter,
    desired_outcome_hint: str | None = None,
) -> OpportunitySolutionTreeOutput:
    """Generate a structured Opportunity Solution Tree for a persisted opportunity."""
    payload: dict[str, Any] = {
        "opportunity_id": opportunity.id,
        "title": opportunity.title,
        "problem_statement": opportunity.problem_statement,
        "affected_segments": opportunity.affected_segments,
        "observed_facts": opportunity.observed_facts,
        "supporting_evidence": opportunity.supporting_evidence,
        "assumptions_and_hypotheses": opportunity.assumptions_and_hypotheses,
        "desired_outcome_hint": desired_outcome_hint,
    }

    structured_model = model_adapter.get_structured_model(OpportunitySolutionTreeOutput)
    raw = structured_model.invoke(
        [
            SystemMessage(content=_OST_SYSTEM_PROMPT),
            HumanMessage(content=json.dumps(payload, ensure_ascii=True)),
        ]
    )
    parsed = (
        raw
        if isinstance(raw, OpportunitySolutionTreeOutput)
        else OpportunitySolutionTreeOutput.model_validate(raw)
    )

    valid_solution_ids = {s.id for s in parsed.solution_hypotheses}
    linked_experiments = [
        exp for exp in parsed.proposed_experiments if exp.solution_id in valid_solution_ids
    ]

    return OpportunitySolutionTreeOutput(
        desired_outcome=parsed.desired_outcome,
        opportunity_summary=parsed.opportunity_summary,
        solution_hypotheses=parsed.solution_hypotheses,
        proposed_experiments=linked_experiments,
        limitations=parsed.limitations or list(_DEFAULT_OST_LIMITATIONS),
    )
