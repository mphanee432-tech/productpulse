"""M07: Opportunity Discovery Agent (scoped workspace evidence -> grounded opportunities).

Zero provider SDK imports: calls `model_adapter.get_structured_model(OpportunityDiscoveryOutput)`
and computes all initial RICE scores strictly via `app.services.rice.calculate_rice`.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.db.analytics import AnalyticsStore
from app.db.feedback import FeedbackStore
from app.db.opportunities import NewOpportunityPayload
from app.db.run_events import RunEventStore
from app.orchestration.investigation_graph import StructuredModelAdapter
from app.services.rice import RiceInput, RiceValidationError, calculate_rice

_DISCOVERY_SYSTEM_PROMPT = (
    "You are the Opportunity Discovery Agent for ProductPulse AI (V2 Decision Intelligence). "
    "Synthesize 2 to 4 distinct, evidence-backed product opportunities from the provided "
    "workspace evidence bundle.\n"
    "Strict rules:\n"
    "1. Cite ONLY exact evidence reference IDs present in `valid_evidence_refs`.\n"
    "2. Populate `supporting_evidence`, `contradictory_evidence` (or 'No contradictory evidence "
    "observed in current dataset'), `observed_facts`, `assumptions_and_hypotheses`, and "
    "`confidence_rationale` (never invent statistical probabilities).\n"
    "3. Use strictly observational/correlational wording; never claim correlation proves causation.\n"
    "4. NEVER fabricate Reach or Engineering Effort: if engineering effort or reach is unknown "
    "from the evidence, leave `suggested_effort = null` or `suggested_reach = null` so the "
    "deterministic RICE engine marks it `needs_estimate` until a PM enters an estimate.\n"
    "5. Return a valid OpportunityDiscoveryOutput JSON object."
)


class DiscoveredOpportunityDraft(BaseModel):
    """Structured LLM draft for a single discovered product opportunity."""

    title: str = Field(min_length=3, max_length=160)
    problem_statement: str = Field(min_length=10, max_length=1200)
    affected_segments: list[str] = Field(default_factory=list)
    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    observed_facts: list[str] = Field(default_factory=list)
    assumptions_and_hypotheses: list[str] = Field(default_factory=list)
    confidence_rationale: str = Field(min_length=5, max_length=600)
    suggested_reach: float | None = None
    suggested_impact: float | None = None
    suggested_confidence: float | None = None
    suggested_effort: float | None = None
    rice_assumptions: str = Field(default="", max_length=800)


class OpportunityDiscoveryOutput(BaseModel):
    """Structured output returned by the Opportunity Discovery Agent."""

    opportunities: list[DiscoveredOpportunityDraft] = Field(default_factory=list, max_length=6)


def _safe_initial_rice(draft: DiscoveredOpportunityDraft) -> Any:
    """Run deterministic RICE calculator; fall back to needs_estimate if agent bounds are invalid."""
    try:
        return calculate_rice(
            RiceInput(
                reach=draft.suggested_reach,
                impact=draft.suggested_impact,
                confidence=draft.suggested_confidence,
                effort=draft.suggested_effort,
                assumptions=draft.rice_assumptions,
            )
        )
    except RiceValidationError:
        return calculate_rice(
            RiceInput(
                reach=None,
                impact=None,
                confidence=None,
                effort=None,
                assumptions=(
                    f"{draft.rice_assumptions.strip()} "
                    "(Agent-suggested numeric bounds failed validation; PM estimate required.)"
                ).strip(),
            )
        )


def discover_workspace_opportunities(
    *,
    workspace_id: uuid.UUID,
    analytics_store: AnalyticsStore,
    feedback_store: FeedbackStore,
    run_event_store: RunEventStore,
    model_adapter: StructuredModelAdapter,
    focus_query: str | None = None,
    investigation_id: uuid.UUID | None = None,
) -> list[NewOpportunityPayload]:
    """Build scoped workspace evidence bundle, invoke structured LLM, and validate citations."""
    analytics = analytics_store.get_workspace_analytics(workspace_id=workspace_id)
    themes = feedback_store.get_themes(workspace_id=workspace_id)
    recent_feedback = feedback_store.list_feedback(
        workspace_id=workspace_id,
        q=focus_query,
        limit=12,
        offset=0,
    )
    if focus_query and not recent_feedback.items:
        recent_feedback = feedback_store.list_feedback(
            workspace_id=workspace_id,
            limit=12,
            offset=0,
        )

    valid_refs: set[str] = set()
    evidence_summary: dict[str, Any] = {
        "focus_query": focus_query,
        "has_business_metrics": analytics.has_business_metrics,
        "provenance": analytics.provenance if analytics.has_business_metrics else "real_world",
    }

    if analytics.has_business_metrics and analytics.selected_period:
        kpi_ref = f"analytics:kpis:{analytics.selected_period}"
        valid_refs.add(kpi_ref)
        evidence_summary["analytics_kpis"] = {
            "evidence_ref": kpi_ref,
            "period": analytics.selected_period,
            **analytics.kpis.model_dump(),
        }
        evidence_summary["segment_comparison"] = []
        for seg_row in analytics.segment_comparison:
            seg_ref = f"analytics:segment:{seg_row.segment}:{analytics.selected_period}"
            valid_refs.add(seg_ref)
            evidence_summary["segment_comparison"].append(
                {"evidence_ref": seg_ref, **seg_row.model_dump()}
            )

    evidence_summary["feedback_themes"] = {
        "total_records": themes.total_records,
        "distinct_customers": themes.distinct_customers,
        "records_without_customer_id": themes.records_without_customer_id,
        "by_category": [b.model_dump() for b in themes.by_category[:8]],
        "by_segment": [b.model_dump() for b in themes.by_segment[:6]],
    }
    if themes.total_records > 0:
        valid_refs.add("feedback:themes:summary")

    evidence_summary["feedback_records"] = []
    for item in recent_feedback.items:
        valid_refs.add(item.source_ref)
        evidence_summary["feedback_records"].append(
            {
                "evidence_ref": item.source_ref,
                "subject": item.subject,
                "excerpt": item.excerpt,
                "category": item.category,
                "segment": item.segment,
                "provenance": item.provenance,
            }
        )

    if investigation_id is not None:
        detail = run_event_store.get_run_detail(
            workspace_id=workspace_id,
            investigation_id=investigation_id,
        )
        if detail and detail.result_payload:
            inv_ref = f"investigation:{detail.id}"
            valid_refs.add(inv_ref)
            evidence_summary["prior_investigation"] = {
                "evidence_ref": inv_ref,
                "query": detail.query,
                "synthesis": detail.result_payload.get("synthesis"),
            }

    if not valid_refs:
        return []

    provenance = "synthetic"
    if recent_feedback.items:
        provs = {item.provenance for item in recent_feedback.items}
        if "real_world" in provs and "synthetic" not in provs:
            provenance = "real_world"
        elif "customer_uploaded" in provs and "synthetic" not in provs:
            provenance = "customer_uploaded"

    user_prompt = (
        f"Valid Evidence Reference IDs (cite ONLY from this exact list):\n"
        f"{json.dumps(sorted(valid_refs))}\n\n"
        f"Workspace Evidence Bundle:\n"
        f"{json.dumps(evidence_summary, indent=2, default=str)}"
    )

    structured = model_adapter.get_structured_model(OpportunityDiscoveryOutput)
    raw_output: OpportunityDiscoveryOutput = structured.invoke(
        [
            SystemMessage(content=_DISCOVERY_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]
    )

    payloads: list[NewOpportunityPayload] = []
    for draft in raw_output.opportunities[:4]:
        # Deterministically drop any hallucinated/unrecognized evidence refs
        verified_supporting = [
            ref for ref in draft.supporting_evidence if ref in valid_refs
        ]
        if not verified_supporting:
            continue
        contradictory = (
            [c.strip() for c in draft.contradictory_evidence if c.strip()]
            or ["No contradictory evidence observed in current dataset."]
        )
        limitations = [
            "Observational evidence only; correlation does not establish causation.",
            "RICE scores are computed deterministically; missing inputs remain marked 'needs_estimate' until sized by a PM.",
        ]
        if provenance == "synthetic":
            limitations.insert(
                0, "Derived from synthetic TaskFlow dataset; figures do not represent live revenue."
            )

        payloads.append(
            NewOpportunityPayload(
                investigation_id=investigation_id,
                title=draft.title.strip(),
                problem_statement=draft.problem_statement.strip(),
                affected_segments=[s.strip() for s in draft.affected_segments if s.strip()],
                supporting_evidence=verified_supporting,
                contradictory_evidence=contradictory,
                observed_facts=[f.strip() for f in draft.observed_facts if f.strip()],
                assumptions_and_hypotheses=[
                    a.strip() for a in draft.assumptions_and_hypotheses if a.strip()
                ],
                confidence_rationale=draft.confidence_rationale.strip(),
                limitations=limitations,
                provenance=provenance,
                initial_rice=_safe_initial_rice(draft),
            )
        )
    return payloads
