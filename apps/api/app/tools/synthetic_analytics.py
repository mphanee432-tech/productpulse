"""Synthetic read-only ProductPulse analytics tool (TaskFlow demo dataset)."""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, Field

SYNTHETIC_CHURN_DATA: dict[str, dict[str, object]] = {
    "enterprise": {
        "evidence_id": "EV-SYN-CHURN-ENT-001",
        "provenance": "synthetic",
        "dataset_version": "taskflow_synthetic_v1",
        "segment": "enterprise",
        "period": "2026-06 to 2026-11",
        "previous_monthly_churn_pct": 3.8,
        "current_monthly_churn_pct": 6.2,
        "delta_percentage_points": 2.4,
        "top_complaint_theme": "slow_performance",
        "complaint_count": 620,
        "limitation": "Synthetic observational dataset; does not establish causality.",
    },
    "smb": {
        "evidence_id": "EV-SYN-CHURN-SMB-002",
        "provenance": "synthetic",
        "dataset_version": "taskflow_synthetic_v1",
        "segment": "smb",
        "period": "2026-06 to 2026-11",
        "previous_monthly_churn_pct": 4.1,
        "current_monthly_churn_pct": 4.9,
        "delta_percentage_points": 0.8,
        "top_complaint_theme": "complex_onboarding",
        "complaint_count": 360,
        "limitation": "Synthetic observational dataset; does not establish causality.",
    },
}


class MonthlyChurnInput(BaseModel):
    """Typed input contract for synthetic monthly churn lookup."""

    customer_segment: Literal["enterprise", "smb"] = Field(
        description="Customer segment to inspect ('enterprise' or 'smb')."
    )


@tool("get_synthetic_monthly_churn", args_schema=MonthlyChurnInput)
def get_synthetic_monthly_churn(customer_segment: Literal["enterprise", "smb"]) -> dict[str, object]:
    """Retrieve synthetic TaskFlow monthly logo churn metrics for a customer segment."""
    return dict(SYNTHETIC_CHURN_DATA[customer_segment])
