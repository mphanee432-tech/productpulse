"""M05: Market Intelligence Agent extracting dated features, pricing, and competitive gaps.

Zero provider SDK imports: all LLM calls pass through `StructuredModelAdapter`
(`FallbackModelAdapter`). Receives ONLY public competitor profiles and dated public
snapshots—never confidential workspace customer names, tickets, or private metrics.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.integrations.market_research import MarketResearchSnapshot
from app.orchestration.investigation_graph import StructuredModelAdapter

FeatureStatus = Literal["confirmed", "unavailable", "uncertain", "unsupported"]

_MARKET_AGENT_SYSTEM_PROMPT = (
    "You are the Market Intelligence Agent for ProductPulse AI (Module M05).\n"
    "Analyze ONLY the provided dated public competitor web snapshots and produce a structured "
    "competitive intelligence brief.\n"
    "Strict rules:\n"
    "1. Cite ONLY exact `source_url` and `fetched_at` timestamps from the provided snapshots.\n"
    "2. In `pricing_summary`, include the retrieval date and plan context, or state "
    "'Unavailable in fetched public sources' if pricing is absent.\n"
    "3. In `feature_matrix`, classify each feature strictly as:\n"
    "   - 'confirmed': explicitly documented as supported in the fetched public text\n"
    "   - 'unsupported': explicitly documented as NOT supported / excluded\n"
    "   - 'uncertain': partially mentioned or ambiguous in the fetched text\n"
    "   - 'unavailable': not mentioned in the fetched public sources\n"
    "4. In `competitive_gaps`, list actionable competitive gaps or differentiators grounded in "
    "an exact snapshot `source_url` as `evidence_ref`.\n"
    "5. Always include explicit freshness and public-source coverage disclaimers in `limitations`.\n"
    "6. Return a valid CompetitorAnalysisOutput JSON object."
)


class FeatureComparisonCell(BaseModel):
    """Single feature comparison cell (FR-040)."""

    feature_name: str = Field(min_length=1, max_length=160)
    status: FeatureStatus
    notes: str = Field(default="", max_length=500)
    source_url: str = Field(min_length=1)
    fetched_at: str = Field(min_length=1)


class CompetitiveGapItem(BaseModel):
    """Competitive gap or opportunity grounded in public competitor evidence (FR-041)."""

    gap_title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=600)
    evidence_ref: str = Field(min_length=1)
    confidence_note: str = Field(default="", max_length=300)


class CompetitorAnalysisOutput(BaseModel):
    """Structured M05 Market Intelligence analysis output."""

    pricing_summary: str = Field(
        default="Unavailable in fetched public sources.",
        max_length=1500,
    )
    feature_matrix: list[FeatureComparisonCell] = Field(default_factory=list)
    competitive_gaps: list[CompetitiveGapItem] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def analyze_competitor_snapshots(
    *,
    competitor_name: str,
    website_url: str,
    snapshots: list[MarketResearchSnapshot],
    model_adapter: StructuredModelAdapter,
    product_category: str | None = None,
) -> CompetitorAnalysisOutput:
    """Run M05 structured analysis strictly on dated public competitor snapshots."""
    if not snapshots:
        return CompetitorAnalysisOutput(
            pricing_summary="Unavailable in fetched public sources (no snapshots fetched).",
            feature_matrix=[],
            competitive_gaps=[],
            limitations=[
                "No public snapshots were available for analysis. Run research against approved public HTTPS URLs."
            ],
        )

    valid_urls: dict[str, str] = {
        snap.source_url: snap.fetched_at.isoformat() for snap in snapshots
    }
    primary_url = snapshots[0].source_url
    primary_fetched_at = snapshots[0].fetched_at.isoformat()

    compact_snapshots: list[dict[str, Any]] = [
        {
            "source_url": snap.source_url,
            "provider": snap.provider,
            "title": snap.title,
            "fetched_at": snap.fetched_at.isoformat(),
            "extracted_text": snap.extracted_text[:6000],
        }
        for snap in snapshots
    ]

    category_line = (
        f"High-Level Product Category: {product_category.strip()}\n"
        if product_category and product_category.strip()
        else ""
    )
    user_prompt = (
        f"Competitor Name: {competitor_name}\n"
        f"Approved Website URL: {website_url}\n"
        f"{category_line}"
        f"Dated Public Snapshots (cite ONLY these source_url and fetched_at values):\n"
        f"{json.dumps(compact_snapshots, indent=2)}"
    )

    structured = model_adapter.get_structured_model(CompetitorAnalysisOutput)
    raw_output: CompetitorAnalysisOutput = structured.invoke(
        [
            SystemMessage(content=_MARKET_AGENT_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]
    )

    # Grounding & freshness post-validation: ensure every cell/gap cites a real fetched snapshot
    grounded_matrix: list[FeatureComparisonCell] = []
    for cell in raw_output.feature_matrix:
        resolved_url = cell.source_url if cell.source_url in valid_urls else primary_url
        resolved_ts = valid_urls[resolved_url]
        grounded_matrix.append(
            FeatureComparisonCell(
                feature_name=cell.feature_name.strip(),
                status=cell.status,
                notes=cell.notes.strip(),
                source_url=resolved_url,
                fetched_at=resolved_ts,
            )
        )

    grounded_gaps: list[CompetitiveGapItem] = []
    for gap in raw_output.competitive_gaps:
        resolved_ref = gap.evidence_ref if gap.evidence_ref in valid_urls else primary_url
        grounded_gaps.append(
            CompetitiveGapItem(
                gap_title=gap.gap_title.strip(),
                description=gap.description.strip(),
                evidence_ref=resolved_ref,
                confidence_note=gap.confidence_note.strip(),
            )
        )

    limitations = [lim.strip() for lim in raw_output.limitations if lim.strip()]
    freshness_notice = (
        f"Public web evidence only; pricing and feature details reflect snapshots fetched on "
        f"{primary_fetched_at[:10]} and may change without notice."
    )
    if not any("snapshot" in lim.lower() or "public" in lim.lower() for lim in limitations):
        limitations.append(freshness_notice)

    pricing_summary = (
        raw_output.pricing_summary.strip() or "Unavailable in fetched public sources."
    )

    return CompetitorAnalysisOutput(
        pricing_summary=pricing_summary,
        feature_matrix=grounded_matrix,
        competitive_gaps=grounded_gaps,
        limitations=limitations,
    )
