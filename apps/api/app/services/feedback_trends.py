"""FR-024: Deterministic Period-over-Period Feedback Trend Detection ($0 LLM cost).

Compares the current rolling `window_days` window against the immediately preceding
`window_days` window across total volume, category counts, and negative sentiment share,
with zero-baseline division-by-zero safety.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

TrendDirection = Literal["up", "down", "flat"]


class FeedbackTrendInput(BaseModel):
    """Minimal feedback record required for deterministic trend calculation."""

    id: str
    category: str = "general"
    sentiment: str = "unclassified"
    created_at: datetime


class CategoryTrendDelta(BaseModel):
    """Period-over-period delta for a single feedback category."""

    category: str
    current_count: int
    previous_count: int
    delta: int
    pct_change: float | None = None
    direction: TrendDirection


class FeedbackTrendsResult(BaseModel):
    """Deterministic period-over-period feedback volume and sentiment trends."""

    window_days: int
    current_window_start: str
    current_window_end: str
    previous_window_start: str
    previous_window_end: str
    current_window_count: int
    previous_window_count: int
    volume_delta: int
    volume_pct_change: float | None = None
    volume_direction: TrendDirection
    negative_count_current: int
    negative_count_previous: int
    negative_share_current: float | None = None
    negative_share_previous: float | None = None
    negative_share_delta: float | None = None
    category_trends: list[CategoryTrendDelta] = Field(default_factory=list)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Percentage change is reported as null when the previous period baseline is 0 to avoid division-by-zero distortion.",
            "Volume and sentiment trends are observational and do not by themselves prove causal business impact.",
        ]
    )


def _direction(delta: int) -> TrendDirection:
    if delta > 0:
        return "up"
    if delta < 0:
        return "down"
    return "flat"


def _safe_pct_change(current: int, previous: int) -> float | None:
    if previous == 0:
        return None
    return round(((current - previous) / previous) * 100.0, 2)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_feedback_trends(
    records: Sequence[FeedbackTrendInput],
    *,
    window_days: int = 30,
    reference_time: datetime | None = None,
) -> FeedbackTrendsResult:
    """Compute deterministic period-over-period volume, category, and negative sentiment deltas."""
    safe_days = max(1, min(365, window_days))
    end_dt = _ensure_utc(reference_time or datetime.now(UTC))
    current_start = end_dt - timedelta(days=safe_days)
    previous_start = current_start - timedelta(days=safe_days)

    current_items: list[FeedbackTrendInput] = []
    previous_items: list[FeedbackTrendInput] = []

    for rec in records:
        ts = _ensure_utc(rec.created_at)
        if current_start <= ts <= end_dt:
            current_items.append(rec)
        elif previous_start <= ts < current_start:
            previous_items.append(rec)

    curr_count = len(current_items)
    prev_count = len(previous_items)
    vol_delta = curr_count - prev_count

    neg_curr = sum(1 for r in current_items if r.sentiment.strip().lower() == "negative")
    neg_prev = sum(1 for r in previous_items if r.sentiment.strip().lower() == "negative")
    neg_share_curr = round(neg_curr / curr_count, 4) if curr_count > 0 else None
    neg_share_prev = round(neg_prev / prev_count, 4) if prev_count > 0 else None
    neg_share_delta = (
        round(neg_share_curr - neg_share_prev, 4)
        if neg_share_curr is not None and neg_share_prev is not None
        else None
    )

    curr_cats = Counter(r.category.strip().lower() or "general" for r in current_items)
    prev_cats = Counter(r.category.strip().lower() or "general" for r in previous_items)
    all_cats = sorted(set(curr_cats.keys()) | set(prev_cats.keys()))

    category_trends: list[CategoryTrendDelta] = []
    for cat in all_cats:
        c_val = curr_cats.get(cat, 0)
        p_val = prev_cats.get(cat, 0)
        d_val = c_val - p_val
        category_trends.append(
            CategoryTrendDelta(
                category=cat,
                current_count=c_val,
                previous_count=p_val,
                delta=d_val,
                pct_change=_safe_pct_change(c_val, p_val),
                direction=_direction(d_val),
            )
        )
    category_trends.sort(key=lambda item: (-abs(item.delta), -item.current_count, item.category))

    return FeedbackTrendsResult(
        window_days=safe_days,
        current_window_start=current_start.isoformat(),
        current_window_end=end_dt.isoformat(),
        previous_window_start=previous_start.isoformat(),
        previous_window_end=current_start.isoformat(),
        current_window_count=curr_count,
        previous_window_count=prev_count,
        volume_delta=vol_delta,
        volume_pct_change=_safe_pct_change(curr_count, prev_count),
        volume_direction=_direction(vol_delta),
        negative_count_current=neg_curr,
        negative_count_previous=neg_prev,
        negative_share_current=neg_share_curr,
        negative_share_previous=neg_share_prev,
        negative_share_delta=neg_share_delta,
        category_trends=category_trends,
    )
