"""FR-073: Deterministic ICE & Weighted Scoring Prioritization Engines ($0 LLM cost).

Complements `app.services.rice` without altering any existing RICE calculation logic.
Rules:
- ICE: `impact`, `confidence`, `ease` each in `[1.0, 10.0]` when provided; `ice_score = impact * confidence * ease`.
  Returns `ice_score = None` and `estimation_status = "needs_estimate"` when any input is `None`.
- Weighted Scoring: Each criterion has `weight > 0` and optional `score` in `[0.0, 10.0]`.
  Weights are normalized deterministically to sum to 100%; returns `weighted_score = None`
  and `estimation_status = "needs_estimate"` if criteria are empty or any criterion score is `None`.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field

from app.services.rice import EstimationStatus

ScoringFramework = Literal["rice", "ice", "weighted"]
RoadmapQuarter = Literal["Q1", "Q2", "Q3", "Q4"]


class PrioritizationValidationError(ValueError):
    """Raised when ICE or Weighted Scoring inputs violate domain bounds (maps to HTTP 422)."""

    def __init__(self, message: str, *, field: str = "prioritization") -> None:
        super().__init__(message)
        self.field = field


class IceInput(BaseModel):
    """Inputs for deterministic ICE scoring (1..10 scale per dimension)."""

    impact: float | None = None
    confidence: float | None = None
    ease: float | None = None
    assumptions: str = Field(default="", max_length=1000)


class IceCalculationResult(BaseModel):
    """Deterministic ICE output with transparent missing-input handling."""

    impact: float | None = None
    confidence: float | None = None
    ease: float | None = None
    ice_score: float | None = None
    estimation_status: EstimationStatus
    missing_inputs: list[str] = Field(default_factory=list)
    assumptions: str = ""
    explanation: str


class WeightedCriterionInput(BaseModel):
    """Single weighted scoring criterion with positive weight and 0..10 score."""

    name: str = Field(min_length=1, max_length=80)
    weight: float
    score: float | None = None


class WeightedScoreInput(BaseModel):
    """Inputs for deterministic normalized weighted scoring."""

    criteria: list[WeightedCriterionInput] = Field(default_factory=list, max_length=12)
    assumptions: str = Field(default="", max_length=1000)


class WeightedCriterionBreakdown(BaseModel):
    """Normalized criterion contribution in weighted scoring."""

    name: str
    raw_weight: float
    normalized_weight_pct: float
    score: float | None = None
    weighted_contribution: float | None = None


class WeightedCalculationResult(BaseModel):
    """Deterministic weighted score result normalized to 100% weight."""

    criteria: list[WeightedCriterionBreakdown] = Field(default_factory=list)
    weighted_score: float | None = None
    estimation_status: EstimationStatus
    missing_inputs: list[str] = Field(default_factory=list)
    assumptions: str = ""
    explanation: str


def _validate_finite(value: float, field: str) -> None:
    if not math.isfinite(value):
        raise PrioritizationValidationError(f"'{field}' must be a finite number.", field=field)


def calculate_ice(inputs: IceInput) -> IceCalculationResult:
    """Validate ICE bounds (1..10) and compute `impact * confidence * ease` deterministically."""
    for name, val in [
        ("impact", inputs.impact),
        ("confidence", inputs.confidence),
        ("ease", inputs.ease),
    ]:
        if val is not None:
            _validate_finite(val, name)
            if val < 1.0 or val > 10.0:
                raise PrioritizationValidationError(
                    f"ICE '{name}' must be between 1.0 and 10.0 inclusive.",
                    field=name,
                )

    missing = [
        name
        for name, val in [
            ("impact", inputs.impact),
            ("confidence", inputs.confidence),
            ("ease", inputs.ease),
        ]
        if val is None
    ]
    assumptions = inputs.assumptions.strip()
    if missing:
        return IceCalculationResult(
            impact=inputs.impact,
            confidence=inputs.confidence,
            ease=inputs.ease,
            ice_score=None,
            estimation_status="needs_estimate",
            missing_inputs=missing,
            assumptions=assumptions,
            explanation=f"Needs estimate: missing ICE input(s) {', '.join(missing)}.",
        )

    assert inputs.impact is not None
    assert inputs.confidence is not None
    assert inputs.ease is not None
    score = round(inputs.impact * inputs.confidence * inputs.ease, 4)
    return IceCalculationResult(
        impact=inputs.impact,
        confidence=inputs.confidence,
        ease=inputs.ease,
        ice_score=score,
        estimation_status="scored",
        missing_inputs=[],
        assumptions=assumptions,
        explanation=(
            f"ICE = Impact ({inputs.impact}) * Confidence ({inputs.confidence}) "
            f"* Ease ({inputs.ease}) = {score}"
        ),
    )


def calculate_weighted_score(inputs: WeightedScoreInput) -> WeightedCalculationResult:
    """Validate weighted criteria, normalize weights to 100%, and compute deterministic score."""
    assumptions = inputs.assumptions.strip()
    if not inputs.criteria:
        return WeightedCalculationResult(
            criteria=[],
            weighted_score=None,
            estimation_status="needs_estimate",
            missing_inputs=["criteria"],
            assumptions=assumptions,
            explanation="Needs estimate: add at least one weighted criterion to compute score.",
        )

    total_weight = 0.0
    for crit in inputs.criteria:
        _validate_finite(crit.weight, f"criteria.{crit.name}.weight")
        if crit.weight <= 0.0:
            raise PrioritizationValidationError(
                f"Criterion '{crit.name}' weight must be strictly > 0.",
                field="weight",
            )
        total_weight += crit.weight
        if crit.score is not None:
            _validate_finite(crit.score, f"criteria.{crit.name}.score")
            if crit.score < 0.0 or crit.score > 10.0:
                raise PrioritizationValidationError(
                    f"Criterion '{crit.name}' score must be between 0.0 and 10.0 inclusive.",
                    field="score",
                )

    breakdowns: list[WeightedCriterionBreakdown] = []
    missing: list[str] = []
    running_total = 0.0

    for crit in inputs.criteria:
        norm_fraction = crit.weight / total_weight
        norm_pct = round(norm_fraction * 100.0, 2)
        if crit.score is None:
            missing.append(crit.name)
            contrib: float | None = None
        else:
            contrib = round(norm_fraction * crit.score, 4)
            running_total += norm_fraction * crit.score
        breakdowns.append(
            WeightedCriterionBreakdown(
                name=crit.name.strip(),
                raw_weight=crit.weight,
                normalized_weight_pct=norm_pct,
                score=crit.score,
                weighted_contribution=contrib,
            )
        )

    if missing:
        return WeightedCalculationResult(
            criteria=breakdowns,
            weighted_score=None,
            estimation_status="needs_estimate",
            missing_inputs=missing,
            assumptions=assumptions,
            explanation=f"Needs estimate: missing score(s) for {', '.join(missing)}.",
        )

    final_score = round(running_total, 4)
    return WeightedCalculationResult(
        criteria=breakdowns,
        weighted_score=final_score,
        estimation_status="scored",
        missing_inputs=[],
        assumptions=assumptions,
        explanation=(
            f"Normalized weighted score across {len(breakdowns)} criteria = {final_score} / 10.0"
        ),
    )
