"""M08: 100% Deterministic RICE Prioritization Engine ($0 LLM cost).

Enforces:
- reach >= 0 (when provided)
- 0 < impact <= 3.0 (approved scale: 0.25 Minimal, 0.5 Low, 1.0 Medium, 2.0 High, 3.0 Massive)
- 0.0 <= confidence <= 1.0 (when provided)
- effort > 0 person-months (when provided)
- Never fabricates missing Reach/Impact/Confidence/Effort: returns `rice_score = None`
  and `estimation_status = "needs_estimate"` whenever any input is None.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field

EstimationStatus = Literal["scored", "needs_estimate"]


class RiceValidationError(ValueError):
    """Raised when RICE inputs violate domain bounds (maps to HTTP 422)."""

    def __init__(self, message: str, *, field: str = "rice") -> None:
        super().__init__(message)
        self.field = field


class RiceInput(BaseModel):
    """Inputs for deterministic RICE calculation (optional values allow `needs_estimate`)."""

    reach: float | None = None
    reach_unit: str = Field(default="accounts", min_length=1, max_length=60)
    reach_period: str = Field(default="quarter", min_length=1, max_length=40)
    impact: float | None = None
    confidence: float | None = None
    effort: float | None = None
    assumptions: str = Field(default="", max_length=1000)


class RiceCalculationResult(BaseModel):
    """Deterministic RICE output with formula explanation and missing-input transparency."""

    reach: float | None = None
    reach_unit: str = "accounts"
    reach_period: str = "quarter"
    impact: float | None = None
    confidence: float | None = None
    effort: float | None = None
    rice_score: float | None = None
    estimation_status: EstimationStatus
    missing_inputs: list[str] = Field(default_factory=list)
    assumptions: str = ""
    explanation: str


def _validate_finite(value: float, field: str) -> None:
    if not math.isfinite(value):
        raise RiceValidationError(f"'{field}' must be a finite number.", field=field)


def calculate_rice(inputs: RiceInput) -> RiceCalculationResult:
    """Validate RICE bounds and compute `(reach * impact * confidence) / effort` deterministically."""
    if inputs.reach is not None:
        _validate_finite(inputs.reach, "reach")
        if inputs.reach < 0:
            raise RiceValidationError("Reach must be >= 0.", field="reach")

    if inputs.impact is not None:
        _validate_finite(inputs.impact, "impact")
        if inputs.impact <= 0 or inputs.impact > 3.0:
            raise RiceValidationError(
                "Impact must be in (0, 3.0] (e.g., 0.25 Minimal, 0.5 Low, 1.0 Medium, 2.0 High, 3.0 Massive).",
                field="impact",
            )

    if inputs.confidence is not None:
        _validate_finite(inputs.confidence, "confidence")
        if inputs.confidence < 0.0 or inputs.confidence > 1.0:
            raise RiceValidationError(
                "Confidence must be between 0.0 and 1.0 inclusive.",
                field="confidence",
            )

    if inputs.effort is not None:
        _validate_finite(inputs.effort, "effort")
        if inputs.effort <= 0:
            raise RiceValidationError(
                "Effort (person-months) must be strictly > 0.",
                field="effort",
            )

    missing: list[str] = []
    if inputs.reach is None:
        missing.append("reach")
    if inputs.impact is None:
        missing.append("impact")
    if inputs.confidence is None:
        missing.append("confidence")
    if inputs.effort is None:
        missing.append("effort")

    reach_unit = inputs.reach_unit.strip() or "accounts"
    reach_period = inputs.reach_period.strip() or "quarter"

    if missing:
        return RiceCalculationResult(
            reach=inputs.reach,
            reach_unit=reach_unit,
            reach_period=reach_period,
            impact=inputs.impact,
            confidence=inputs.confidence,
            effort=inputs.effort,
            rice_score=None,
            estimation_status="needs_estimate",
            missing_inputs=missing,
            assumptions=inputs.assumptions.strip(),
            explanation=(
                f"Needs estimate: missing {', '.join(missing)}. "
                "ProductPulse AI does not fabricate missing Reach/Effort inputs."
            ),
        )

    assert (
        inputs.reach is not None
        and inputs.impact is not None
        and inputs.confidence is not None
        and inputs.effort is not None
    )
    score = round((inputs.reach * inputs.impact * inputs.confidence) / inputs.effort, 2)
    explanation = (
        f"RICE = ({inputs.reach:g} {reach_unit}/{reach_period} × {inputs.impact:g} impact × "
        f"{inputs.confidence:g} confidence) / {inputs.effort:g} person-months = {score}"
    )
    return RiceCalculationResult(
        reach=inputs.reach,
        reach_unit=reach_unit,
        reach_period=reach_period,
        impact=inputs.impact,
        confidence=inputs.confidence,
        effort=inputs.effort,
        rice_score=score,
        estimation_status="scored",
        missing_inputs=[],
        assumptions=inputs.assumptions.strip(),
        explanation=explanation,
    )
