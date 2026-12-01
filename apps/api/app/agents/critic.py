"""Agent #6 — Independent Critic & Evaluation Agent (HLG-02 clean-context baseline).

Zero provider SDK imports: invokes the configured `FallbackModelAdapter` in a strictly
isolated context receiving ONLY the draft output, validated workspace evidence bundle,
and review rubric—never the producer agent's system prompt or conversation history.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Protocol, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

T = TypeVar("T", bound=BaseModel)


class CriticModelAdapter(Protocol):
    """Protocol satisfied by `FallbackModelAdapter` for structured Critic calls."""

    def get_structured_model(self, pydantic_schema: type[T]) -> Any: ...


_CRITIC_SYSTEM_PROMPT = (
    "You are an independent, skeptical Evidence Critic for ProductPulse AI.\n"
    "You receive ONLY a draft conclusion or draft product artifact and the validated workspace "
    "evidence bundle. You have NO access to the author's reasoning or chat history.\n"
    "Review rubric:\n"
    "1. Check whether every factual claim and metric in the draft is supported by the evidence.\n"
    "2. Flag any unsupported claims, causal overclaims, or contradictions against the evidence.\n"
    "3. Note any important missing evidence or caveats the author omitted.\n"
    "4. Set `verdict='needs_revision'` ONLY if there is a concrete unsupported claim, "
    "contradiction, or missing critical caveat; otherwise set `verdict='pass'`.\n"
    "5. Provide concise, actionable `revision_instructions` when `verdict='needs_revision'`.\n"
    "Return a valid CriticReviewOutput JSON object."
)


class CriticReviewOutput(BaseModel):
    """Structured independent-context review emitted by Agent #6 (Critic Agent)."""

    verdict: Literal["pass", "needs_revision"]
    evidence_coverage: str = Field(default="", max_length=600)
    unsupported_claims: list[str] = Field(default_factory=list)
    contradictions_found: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    revision_instructions: str = Field(default="", max_length=1000)


def review_draft_with_critic(
    *,
    draft_kind: Literal["investigation", "artifact"],
    draft_text: str,
    evidence_items: list[dict[str, Any]],
    model_adapter: CriticModelAdapter,
) -> CriticReviewOutput:
    """Evaluate a draft in a strictly separate, clean context against validated evidence."""
    compact_evidence = [
        {
            k: v
            for k, v in item.items()
            if k
            in {
                "evidence_id",
                "source_type",
                "source_ref",
                "provenance",
                "metric",
                "value",
                "unit",
                "period",
                "segment",
                "subject",
                "excerpt",
                "fact",
            }
            and v is not None
        }
        for item in evidence_items[:20]
    ]

    user_prompt = (
        f"Draft Type: {draft_kind}\n\n"
        f"--- DRAFT CONTENT ---\n{draft_text[:8000]}\n\n"
        f"--- VALIDATED WORKSPACE EVIDENCE ---\n"
        f"{json.dumps(compact_evidence, indent=2)}"
    )

    structured = model_adapter.get_structured_model(CriticReviewOutput)
    review: CriticReviewOutput = structured.invoke(
        [
            SystemMessage(content=_CRITIC_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]
    )
    return CriticReviewOutput(
        verdict=review.verdict,
        evidence_coverage=review.evidence_coverage.strip(),
        unsupported_claims=[c.strip() for c in review.unsupported_claims if c.strip()],
        contradictions_found=[c.strip() for c in review.contradictions_found if c.strip()],
        missing_evidence=[c.strip() for c in review.missing_evidence if c.strip()],
        revision_instructions=review.revision_instructions.strip(),
    )
