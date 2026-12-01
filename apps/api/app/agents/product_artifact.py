"""Agent #7 — Product Artifact Agent (Module M09: FR-076..FR-081).

Generates evidence-grounded draft PRDs, User Stories, Experiment Plans, and Backlog Items
from a persisted workspace Opportunity via `FallbackModelAdapter` (zero provider SDK imports),
filters hallucinated evidence references, renders deterministic Markdown, and runs an
independent clean-context Critic review.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.critic import CriticModelAdapter, CriticReviewOutput, review_draft_with_critic
from app.db.opportunities import OpportunityDetailRecord

ArtifactType = Literal["prd", "user_stories", "experiment_plan", "backlog_items"]

_ARTIFACT_SYSTEM_PROMPT = (
    "You are Agent #7 (Product Artifact Agent) for ProductPulse AI.\n"
    "Generate a crisp, executive-ready product artifact grounded strictly in the provided "
    "Opportunity and its validated evidence.\n"
    "Strict governance rules:\n"
    "1. Cite ONLY exact `evidence_refs` present in the provided Opportunity's valid evidence list.\n"
    "2. Explicitly distinguish OBSERVED evidence/facts from PROPOSED target metrics and "
    "ASSUMPTIONS—never present proposed targets as observed historical outcomes.\n"
    "3. Never claim correlation proves causation and never present synthetic TaskFlow metrics "
    "as live customer revenue.\n"
    "4. Return a valid JSON object matching the requested schema."
)


class PrdArtifactContent(BaseModel):
    """Typed PRD draft structure (FR-076)."""

    title: str = Field(min_length=3, max_length=200)
    problem_statement: str = Field(min_length=5, max_length=2000)
    business_objectives: list[str] = Field(default_factory=list)
    target_users_and_segments: list[str] = Field(default_factory=list)
    functional_requirements: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    proposed_success_metrics: list[str] = Field(default_factory=list)
    risks_and_assumptions: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class UserStoryItem(BaseModel):
    """Single testable user story (FR-077)."""

    persona: str = Field(min_length=2, max_length=120)
    capability: str = Field(min_length=3, max_length=400)
    business_value: str = Field(min_length=3, max_length=400)
    acceptance_criteria: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class UserStoriesArtifactContent(BaseModel):
    """Typed User Stories draft structure (FR-077)."""

    title: str = Field(min_length=3, max_length=200)
    stories: list[UserStoryItem] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class ExperimentPlanArtifactContent(BaseModel):
    """Typed Experiment Plan draft structure (FR-078)."""

    title: str = Field(min_length=3, max_length=200)
    hypothesis: str = Field(min_length=5, max_length=1500)
    target_population: str = Field(min_length=3, max_length=600)
    primary_metrics: list[str] = Field(default_factory=list)
    guardrail_metrics: list[str] = Field(default_factory=list)
    variant_design: str = Field(min_length=5, max_length=1500)
    success_criteria: str = Field(min_length=5, max_length=1000)
    assumptions_and_limitations: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class BacklogItemSpec(BaseModel):
    """Single prioritized engineering backlog item (FR-079)."""

    title: str = Field(min_length=3, max_length=200)
    implementation_context: str = Field(min_length=3, max_length=1000)
    dependencies: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    effort_notes: str = Field(default="", max_length=300)


class BacklogItemsArtifactContent(BaseModel):
    """Typed Backlog Items draft structure (FR-079)."""

    title: str = Field(min_length=3, max_length=200)
    items: list[BacklogItemSpec] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class GeneratedProductArtifact(BaseModel):
    """Validated artifact draft + deterministic Markdown + independent Critic review."""

    artifact_type: ArtifactType
    title: str
    content_json: dict[str, Any]
    content_markdown: str
    evidence_refs: list[str]
    assumptions: list[str]
    critic_review: CriticReviewOutput


def _filter_valid_refs(
    raw_refs: list[str],
    *,
    valid_refs: set[str],
    fallback_refs: list[str],
) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for ref in raw_refs:
        r = str(ref).strip()
        if r and r in valid_refs and r not in seen:
            seen.add(r)
            cleaned.append(r)
    if not cleaned:
        for ref in fallback_refs:
            r = str(ref).strip()
            if r and r not in seen:
                seen.add(r)
                cleaned.append(r)
    return cleaned


def _render_bullets(items: list[str], empty_msg: str = "_None specified._") -> list[str]:
    if not items:
        return [empty_msg]
    return [f"- {item}" for item in items]


def _render_prd_markdown(
    content: PrdArtifactContent,
    observed_facts: list[str],
    evidence_refs: list[str],
) -> str:
    lines = [
        f"# {content.title}",
        "",
        "## Problem Statement",
        content.problem_statement,
        "",
        "## Observed Evidence & Baseline Facts",
        *_render_bullets(observed_facts),
        "",
        "## Business Objectives",
        *_render_bullets(content.business_objectives),
        "",
        "## Target Users & Segments",
        *_render_bullets(content.target_users_and_segments),
        "",
        "## Functional Requirements",
        *_render_bullets(content.functional_requirements),
        "",
        "## Non-Goals & Scope Boundaries",
        *_render_bullets(content.non_goals),
        "",
        "## Proposed Success Metrics (Targets — Not Observed Results)",
        *_render_bullets(content.proposed_success_metrics),
        "",
        "## Risks & Assumptions",
        *_render_bullets(content.risks_and_assumptions),
        "",
        "## Linked Evidence References",
        *_render_bullets([f"`{r}`" for r in evidence_refs]),
    ]
    return "\n".join(lines).strip()


def _render_user_stories_markdown(
    content: UserStoriesArtifactContent,
    observed_facts: list[str],
    evidence_refs: list[str],
) -> str:
    lines = [
        f"# {content.title}",
        "",
        "## Observed Evidence & Context",
        *_render_bullets(observed_facts),
        "",
        "## User Stories",
    ]
    for idx, story in enumerate(content.stories, start=1):
        lines.extend(
            [
                "",
                f"### Story {idx}: {story.persona}",
                f"**As a** {story.persona}, **I want to** {story.capability}, **so that** {story.business_value}.",
                "",
                "**Acceptance Criteria:**",
                *_render_bullets(story.acceptance_criteria),
            ]
        )
    lines.extend(
        [
            "",
            "## Assumptions",
            *_render_bullets(content.assumptions),
            "",
            "## Linked Evidence References",
            *_render_bullets([f"`{r}`" for r in evidence_refs]),
        ]
    )
    return "\n".join(lines).strip()


def _render_experiment_plan_markdown(
    content: ExperimentPlanArtifactContent,
    observed_facts: list[str],
    evidence_refs: list[str],
) -> str:
    lines = [
        f"# {content.title}",
        "",
        "## Hypothesis",
        content.hypothesis,
        "",
        "## Observed Baseline Evidence",
        *_render_bullets(observed_facts),
        "",
        "## Target Population",
        content.target_population,
        "",
        "## Proposed Primary Metrics (Targets)",
        *_render_bullets(content.primary_metrics),
        "",
        "## Guardrail Metrics",
        *_render_bullets(content.guardrail_metrics),
        "",
        "## Variant Design",
        content.variant_design,
        "",
        "## Success Criteria",
        content.success_criteria,
        "",
        "## Assumptions & Limitations",
        *_render_bullets(content.assumptions_and_limitations),
        "",
        "## Linked Evidence References",
        *_render_bullets([f"`{r}`" for r in evidence_refs]),
    ]
    return "\n".join(lines).strip()


def _render_backlog_items_markdown(
    content: BacklogItemsArtifactContent,
    observed_facts: list[str],
    evidence_refs: list[str],
) -> str:
    lines = [
        f"# {content.title}",
        "",
        "## Observed Evidence & Rationale",
        *_render_bullets(observed_facts),
        "",
        "## Prioritized Engineering Backlog Items",
    ]
    for idx, item in enumerate(content.items, start=1):
        lines.extend(
            [
                "",
                f"### {idx}. {item.title}",
                f"**Context:** {item.implementation_context}",
                f"**Effort Notes:** {item.effort_notes or 'Needs engineering sizing'}",
                "**Dependencies:**",
                *_render_bullets(item.dependencies, "_None listed._"),
                "**Acceptance Criteria:**",
                *_render_bullets(item.acceptance_criteria),
            ]
        )
    lines.extend(
        [
            "",
            "## Assumptions",
            *_render_bullets(content.assumptions),
            "",
            "## Linked Evidence References",
            *_render_bullets([f"`{r}`" for r in evidence_refs]),
        ]
    )
    return "\n".join(lines).strip()


def generate_product_artifact(
    *,
    opportunity: OpportunityDetailRecord,
    artifact_type: ArtifactType,
    model_adapter: CriticModelAdapter,
    additional_instructions: str | None = None,
) -> GeneratedProductArtifact:
    """Generate a grounded, critic-reviewed product artifact draft from an Opportunity."""
    valid_refs = set(opportunity.supporting_evidence) | set(opportunity.contradictory_evidence)
    fallback_refs = list(opportunity.supporting_evidence) or list(opportunity.contradictory_evidence)

    opp_context = {
        "opportunity_id": opportunity.id,
        "title": opportunity.title,
        "problem_statement": opportunity.problem_statement,
        "affected_segments": opportunity.affected_segments,
        "observed_facts": opportunity.observed_facts,
        "assumptions_and_hypotheses": opportunity.assumptions_and_hypotheses,
        "supporting_evidence": opportunity.supporting_evidence,
        "contradictory_evidence": opportunity.contradictory_evidence,
        "confidence_rationale": opportunity.confidence_rationale,
        "limitations": opportunity.limitations,
        "provenance": opportunity.provenance,
        "latest_rice": opportunity.latest_score.model_dump() if opportunity.latest_score else None,
    }
    extra = (
        f"\nAdditional PM Instructions: {additional_instructions.strip()}"
        if additional_instructions and additional_instructions.strip()
        else ""
    )
    user_prompt = (
        f"Requested Artifact Type: {artifact_type}{extra}\n\n"
        f"Source Opportunity Context:\n{json.dumps(opp_context, indent=2)}"
    )

    if artifact_type == "prd":
        prd_out: PrdArtifactContent = model_adapter.get_structured_model(PrdArtifactContent).invoke(
            [SystemMessage(content=_ARTIFACT_SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
        )
        refs = _filter_valid_refs(
            prd_out.evidence_refs, valid_refs=valid_refs, fallback_refs=fallback_refs
        )
        prd_clean = prd_out.model_copy(update={"evidence_refs": refs})
        title = prd_clean.title.strip()
        assumptions = list(prd_clean.risks_and_assumptions)
        content_json = prd_clean.model_dump()
        markdown = _render_prd_markdown(prd_clean, opportunity.observed_facts, refs)
    elif artifact_type == "user_stories":
        us_out: UserStoriesArtifactContent = model_adapter.get_structured_model(
            UserStoriesArtifactContent
        ).invoke([SystemMessage(content=_ARTIFACT_SYSTEM_PROMPT), HumanMessage(content=user_prompt)])
        cleaned_stories: list[UserStoryItem] = []
        all_story_refs: list[str] = []
        for story in us_out.stories:
            s_refs = _filter_valid_refs(
                story.evidence_refs, valid_refs=valid_refs, fallback_refs=fallback_refs
            )
            cleaned_stories.append(story.model_copy(update={"evidence_refs": s_refs}))
            all_story_refs.extend(s_refs)
        refs = _filter_valid_refs(
            all_story_refs, valid_refs=valid_refs, fallback_refs=fallback_refs
        )
        us_clean = us_out.model_copy(update={"stories": cleaned_stories})
        title = us_clean.title.strip()
        assumptions = list(us_clean.assumptions)
        content_json = us_clean.model_dump()
        markdown = _render_user_stories_markdown(us_clean, opportunity.observed_facts, refs)
    elif artifact_type == "experiment_plan":
        exp_out: ExperimentPlanArtifactContent = model_adapter.get_structured_model(
            ExperimentPlanArtifactContent
        ).invoke([SystemMessage(content=_ARTIFACT_SYSTEM_PROMPT), HumanMessage(content=user_prompt)])
        refs = _filter_valid_refs(
            exp_out.evidence_refs, valid_refs=valid_refs, fallback_refs=fallback_refs
        )
        exp_clean = exp_out.model_copy(update={"evidence_refs": refs})
        title = exp_clean.title.strip()
        assumptions = list(exp_clean.assumptions_and_limitations)
        content_json = exp_clean.model_dump()
        markdown = _render_experiment_plan_markdown(exp_clean, opportunity.observed_facts, refs)
    else:
        bl_out: BacklogItemsArtifactContent = model_adapter.get_structured_model(
            BacklogItemsArtifactContent
        ).invoke([SystemMessage(content=_ARTIFACT_SYSTEM_PROMPT), HumanMessage(content=user_prompt)])
        refs = _filter_valid_refs(
            bl_out.evidence_refs, valid_refs=valid_refs, fallback_refs=fallback_refs
        )
        bl_clean = bl_out.model_copy(update={"evidence_refs": refs})
        title = bl_clean.title.strip()
        assumptions = list(bl_clean.assumptions)
        content_json = bl_clean.model_dump()
        markdown = _render_backlog_items_markdown(bl_clean, opportunity.observed_facts, refs)

    # Independent clean-context Critic review on the generated artifact
    critic_evidence: list[dict[str, Any]] = [
        {"evidence_id": ref, "provenance": opportunity.provenance} for ref in refs
    ]
    for idx, fact in enumerate(opportunity.observed_facts, start=1):
        critic_evidence.append(
            {"evidence_id": f"observed_fact_{idx}", "fact": fact, "provenance": opportunity.provenance}
        )

    critic_review = review_draft_with_critic(
        draft_kind="artifact",
        draft_text=markdown,
        evidence_items=critic_evidence,
        model_adapter=model_adapter,
    )

    return GeneratedProductArtifact(
        artifact_type=artifact_type,
        title=title,
        content_json=content_json,
        content_markdown=markdown,
        evidence_refs=refs,
        assumptions=assumptions,
        critic_review=critic_review,
    )
