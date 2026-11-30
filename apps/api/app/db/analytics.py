"""V1-S3 (M04): Governed, read-only, RLS-safe Product Analytics store & Metric Dictionary.

All PostgreSQL queries execute strictly inside `tenant_scoped_cursor`
(`SET LOCAL ROLE productpulse_rls_poc`, `SET TRANSACTION READ ONLY`,
parameterized `%s` queries only — zero SQL string interpolation for values).
Computes deterministic business metrics at $0 LLM cost with strict zero-denominator safety.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor

POSITIVE_USAGE_EVENTS: frozenset[str] = frozenset(
    {"dashboard_loaded", "workflow_created", "report_exported", "api_query_executed"}
)
POWER_WORKFLOW_EVENTS: frozenset[str] = frozenset({"workflow_created", "api_query_executed"})
REPORTING_EXPORT_EVENTS: frozenset[str] = frozenset({"report_exported"})

EVENT_DISPLAY_NAMES: dict[str, str] = {
    "dashboard_loaded": "Dashboard Loaded",
    "workflow_created": "Workflow Created",
    "report_exported": "Report Exported",
    "api_query_executed": "API Query Executed",
    "export_timeout_error": "Export Timeout Error (Friction)",
}


class MetricDefinition(BaseModel):
    """Versioned Governed Metric Dictionary entry (PRD §17)."""

    metric_id: str
    display_name: str
    business_purpose: str
    formula: str
    numerator: str
    denominator: str
    grain: str
    version: str = "1.0"
    missing_data_behaviour: str


METRIC_DEFINITIONS_V1: list[MetricDefinition] = [
    MetricDefinition(
        metric_id="mrr",
        display_name="Monthly Recurring Revenue (MRR)",
        business_purpose="Tracks recurring monthly subscription revenue from active accounts.",
        formula="SUM(monthly_mrr) WHERE status = 'active' AND period_month = selected_period",
        numerator="Sum of active monthly_mrr in USD",
        denominator="N/A (additive currency total)",
        grain="workspace_month (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null when workspace has no subscription data; MoM delta returns null when prior month MRR is 0 or absent.",
    ),
    MetricDefinition(
        metric_id="arr",
        display_name="Annual Recurring Revenue (ARR)",
        business_purpose="Annualized run-rate of active recurring subscription revenue.",
        formula="MRR * 12",
        numerator="Active MRR * 12",
        denominator="N/A (annualized currency total)",
        grain="workspace_month (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null when MRR is unavailable.",
    ),
    MetricDefinition(
        metric_id="logo_churn",
        display_name="Monthly Logo Churn Rate",
        business_purpose="Measures the share of eligible opening accounts that churned in the month.",
        formula="(churned_accounts / eligible_opening_accounts) * 100",
        numerator="COUNT(*) WHERE status = 'churned' in selected period",
        denominator="COUNT(*) of all subscription rows (active + churned) in selected period",
        grain="workspace_month (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null (never 0.0) when denominator is 0, with an explicit limitation note.",
    ),
    MetricDefinition(
        metric_id="customer_retention",
        display_name="Monthly Customer Retention Rate",
        business_purpose="Measures the share of eligible opening accounts retained during the month.",
        formula="100 - logo_churn_pct",
        numerator="Retained (active) accounts in selected period",
        denominator="All eligible subscription accounts in selected period",
        grain="workspace_month (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null whenever logo_churn_pct is null (zero eligible accounts).",
    ),
    MetricDefinition(
        metric_id="feature_adoption",
        display_name="Feature Adoption Rate",
        business_purpose="Measures the share of eligible customer accounts using each tracked product event.",
        formula="(distinct_customers_with_event / eligible_customers) * 100",
        numerator="COUNT(DISTINCT customer_id) for event_name in taskflow_usage_events",
        denominator="COUNT(DISTINCT id) in taskflow_customers matching segment filter",
        grain="workspace_event (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null when eligible_customers is 0; error events (e.g. export_timeout_error) are flagged separately as friction.",
    ),
    MetricDefinition(
        metric_id="funnel_conversion",
        display_name="Onboarding & Usage Funnel Conversion",
        business_purpose="Tracks customer progression from account provisioning through active usage and export adoption.",
        formula="(stage_customer_count / start_stage_customer_count) * 100",
        numerator="Distinct customer accounts reaching the funnel stage",
        denominator="Opening population (stage 1) for overall conversion, or prior stage count for step conversion",
        grain="workspace_stage (optional segment filter)",
        version="1.0",
        missing_data_behaviour="Returns null for conversion rates whenever the opening or previous stage count is 0.",
    ),
]


class AnalyticsKpiSummary(BaseModel):
    """Headline KPIs for the selected period and optional segment filter."""

    active_accounts: int | None = None
    churned_accounts: int | None = None
    eligible_accounts: int | None = None
    mrr: float | None = None
    arr: float | None = None
    logo_churn_pct: float | None = None
    customer_retention_pct: float | None = None
    mrr_delta_pct: float | None = None


class MonthlyAnalyticsPoint(BaseModel):
    """Monthly time-series point for MRR, ARR, churn, and retention charts."""

    period_month: str
    mrr: float
    arr: float
    active_accounts: int
    churned_accounts: int
    overall_churn_pct: float | None = None
    overall_retention_pct: float | None = None
    enterprise_churn_pct: float | None = None


class SegmentAnalyticsRow(BaseModel):
    """Side-by-side segment business metrics comparison."""

    segment: str
    active_accounts: int
    churned_accounts: int
    eligible_accounts: int
    mrr: float
    arr: float
    logo_churn_pct: float | None = None
    customer_retention_pct: float | None = None


class FeatureAdoptionRow(BaseModel):
    """Distinct-account adoption rate for an observed product usage event."""

    event_name: str
    display_name: str
    is_error_event: bool = False
    event_count: int
    distinct_customers: int
    eligible_customers: int
    adoption_pct: float | None = None


class FunnelStageRow(BaseModel):
    """Deterministic onboarding/usage funnel stage."""

    stage_id: str
    stage_name: str
    description: str
    customer_count: int
    conversion_from_start_pct: float | None = None
    step_conversion_pct: float | None = None


class WorkspaceAnalyticsResponse(BaseModel):
    """Full M04 Product Analytics payload for `/api/v1/workspaces/{id}/analytics`."""

    workspace_id: str
    has_business_metrics: bool
    provenance: Literal["synthetic", "real_world", "unavailable"] = "synthetic"
    selected_period: str | None = None
    selected_segment: str | None = None
    available_periods: list[str] = Field(default_factory=list)
    available_segments: list[str] = Field(default_factory=list)
    kpis: AnalyticsKpiSummary = Field(default_factory=AnalyticsKpiSummary)
    monthly_trends: list[MonthlyAnalyticsPoint] = Field(default_factory=list)
    segment_comparison: list[SegmentAnalyticsRow] = Field(default_factory=list)
    feature_adoption: list[FeatureAdoptionRow] = Field(default_factory=list)
    funnel_stages: list[FunnelStageRow] = Field(default_factory=list)
    metric_definitions: list[MetricDefinition] = Field(
        default_factory=lambda: list(METRIC_DEFINITIONS_V1)
    )
    limitations: list[str] = Field(default_factory=list)


class AnalyticsCustomerSeed(BaseModel):
    """Seed helper for offline `InMemoryAnalyticsStore` unit testing."""

    id: uuid.UUID
    segment: str


class AnalyticsSubscriptionSeed(BaseModel):
    """Seed helper for offline `InMemoryAnalyticsStore` unit testing."""

    customer_id: uuid.UUID
    period_month: str
    monthly_mrr: Decimal
    status: Literal["active", "churned"]


class AnalyticsUsageEventSeed(BaseModel):
    """Seed helper for offline `InMemoryAnalyticsStore` unit testing."""

    customer_id: uuid.UUID
    event_name: str


class AnalyticsStore(Protocol):
    """Read-only persistence contract for M04 Product Analytics."""

    def get_workspace_analytics(
        self,
        *,
        workspace_id: uuid.UUID,
        period_month: str | None = None,
        segment: str | None = None,
    ) -> WorkspaceAnalyticsResponse: ...


def _safe_pct(numerator: int | float, denominator: int | float) -> float | None:
    if denominator <= 0:
        return None
    return round((float(numerator) * 100.0) / float(denominator), 2)


def _humanize_event(event_name: str) -> str:
    if event_name in EVENT_DISPLAY_NAMES:
        return EVENT_DISPLAY_NAMES[event_name]
    return " ".join(p.capitalize() for p in event_name.split("_") if p)


def _compute_workspace_analytics(
    *,
    workspace_id: str,
    customers: Sequence[tuple[str, str]],
    subscriptions: Sequence[tuple[str, str, str, float, str]],
    usage_events: Sequence[tuple[str, str, str]],
    requested_period: str | None,
    requested_segment: str | None,
) -> WorkspaceAnalyticsResponse:
    """Pure deterministic computation shared by PostgresAnalyticsStore and InMemoryAnalyticsStore.

    Tuple formats:
    - customers: (customer_id, segment)
    - subscriptions: (customer_id, segment, period_month, monthly_mrr, status)
    - usage_events: (customer_id, segment, event_name)
    """
    seg_filter = requested_segment.strip().lower() if requested_segment and requested_segment.strip() else None

    if not customers and not subscriptions:
        return WorkspaceAnalyticsResponse(
            workspace_id=workspace_id,
            has_business_metrics=False,
            provenance="unavailable",
            selected_period=requested_period,
            selected_segment=seg_filter,
            limitations=[
                "Private business metrics (MRR, ARR, churn, retention, and usage funnels) are not available for this workspace.",
                "ProductPulse AI never fabricates subscription or revenue numbers for public or feedback-only workspaces.",
            ],
        )

    available_periods = sorted({s[2] for s in subscriptions})
    available_segments = sorted({c[1] for c in customers} | {s[1] for s in subscriptions})

    selected_period = (
        requested_period.strip()
        if requested_period and requested_period.strip()
        else (available_periods[-1] if available_periods else None)
    )

    filtered_customers = [c for c in customers if seg_filter is None or c[1] == seg_filter]
    filtered_subs = [s for s in subscriptions if seg_filter is None or s[1] == seg_filter]
    filtered_events = [e for e in usage_events if seg_filter is None or e[1] == seg_filter]

    limitations: list[str] = [
        "All metrics are computed deterministically from read-only database aggregates at $0 LLM cost.",
        "Correlation in observational product metrics does not establish causal proof.",
        "Funnel stages map directly to observed customer accounts, active subscriptions, and usage events (dashboard_loaded, workflow_created, api_query_executed, report_exported).",
    ]

    # Headline KPIs for selected_period
    period_subs = [s for s in filtered_subs if selected_period is not None and s[2] == selected_period]
    eligible_accounts = len(period_subs)
    active_subs = [s for s in period_subs if s[4] == "active"]
    churned_subs = [s for s in period_subs if s[4] == "churned"]
    active_accounts = len(active_subs)
    churned_accounts = len(churned_subs)

    if eligible_accounts == 0:
        mrr: float | None = None
        arr: float | None = None
        logo_churn_pct: float | None = None
        retention_pct: float | None = None
        mrr_delta_pct: float | None = None
        limitations.append(
            "Zero eligible subscription accounts matched the selected period/segment; percentage rates are returned as null."
        )
    else:
        mrr = round(sum(s[3] for s in active_subs), 2)
        arr = round(mrr * 12.0, 2)
        logo_churn_pct = _safe_pct(churned_accounts, eligible_accounts)
        retention_pct = round(100.0 - logo_churn_pct, 2) if logo_churn_pct is not None else None

        # Previous month MRR delta
        mrr_delta_pct = None
        if selected_period in available_periods:
            idx = available_periods.index(selected_period)
            if idx > 0:
                prev_period = available_periods[idx - 1]
                prev_mrr = round(
                    sum(s[3] for s in filtered_subs if s[2] == prev_period and s[4] == "active"),
                    2,
                )
                if prev_mrr > 0:
                    mrr_delta_pct = round(((mrr - prev_mrr) * 100.0) / prev_mrr, 2)

    kpis = AnalyticsKpiSummary(
        active_accounts=active_accounts if eligible_accounts > 0 else 0,
        churned_accounts=churned_accounts if eligible_accounts > 0 else 0,
        eligible_accounts=eligible_accounts,
        mrr=mrr,
        arr=arr,
        logo_churn_pct=logo_churn_pct,
        customer_retention_pct=retention_pct,
        mrr_delta_pct=mrr_delta_pct,
    )

    # Monthly Trends across all available periods
    monthly_trends: list[MonthlyAnalyticsPoint] = []
    for period in available_periods:
        p_subs = [s for s in filtered_subs if s[2] == period]
        p_active = [s for s in p_subs if s[4] == "active"]
        p_churned = [s for s in p_subs if s[4] == "churned"]
        p_mrr = round(sum(s[3] for s in p_active), 2)
        p_churn_pct = _safe_pct(len(p_churned), len(p_subs))
        p_ret_pct = round(100.0 - p_churn_pct, 2) if p_churn_pct is not None else None

        ent_subs = [s for s in subscriptions if s[2] == period and s[1] == "enterprise"]
        ent_churned = [s for s in ent_subs if s[4] == "churned"]
        ent_churn_pct = _safe_pct(len(ent_churned), len(ent_subs))

        monthly_trends.append(
            MonthlyAnalyticsPoint(
                period_month=period,
                mrr=p_mrr,
                arr=round(p_mrr * 12.0, 2),
                active_accounts=len(p_active),
                churned_accounts=len(p_churned),
                overall_churn_pct=p_churn_pct,
                overall_retention_pct=p_ret_pct,
                enterprise_churn_pct=ent_churn_pct,
            )
        )

    # Segment Comparison for selected_period (always shows all segments for side-by-side comparison)
    segment_comparison: list[SegmentAnalyticsRow] = []
    if selected_period is not None:
        for seg in available_segments:
            s_subs = [s for s in subscriptions if s[2] == selected_period and s[1] == seg]
            if not s_subs:
                continue
            s_active = [s for s in s_subs if s[4] == "active"]
            s_churned = [s for s in s_subs if s[4] == "churned"]
            s_mrr = round(sum(s[3] for s in s_active), 2)
            s_churn_pct = _safe_pct(len(s_churned), len(s_subs))
            s_ret_pct = round(100.0 - s_churn_pct, 2) if s_churn_pct is not None else None
            segment_comparison.append(
                SegmentAnalyticsRow(
                    segment=seg,
                    active_accounts=len(s_active),
                    churned_accounts=len(s_churned),
                    eligible_accounts=len(s_subs),
                    mrr=s_mrr,
                    arr=round(s_mrr * 12.0, 2),
                    logo_churn_pct=s_churn_pct,
                    customer_retention_pct=s_ret_pct,
                )
            )
        segment_comparison.sort(key=lambda r: (-r.mrr, r.segment))

    # Feature Adoption (FR-028)
    eligible_cust_ids = {c[0] for c in filtered_customers}
    eligible_cust_count = len(eligible_cust_ids)
    event_counts: dict[str, int] = defaultdict(int)
    event_customers: dict[str, set[str]] = defaultdict(set)
    for cid, _seg, ename in filtered_events:
        event_counts[ename] += 1
        event_customers[ename].add(cid)

    feature_adoption: list[FeatureAdoptionRow] = []
    for ename, count in event_counts.items():
        distinct_c = len(event_customers[ename])
        is_err = "error" in ename.lower() or "timeout" in ename.lower()
        feature_adoption.append(
            FeatureAdoptionRow(
                event_name=ename,
                display_name=_humanize_event(ename),
                is_error_event=is_err,
                event_count=count,
                distinct_customers=distinct_c,
                eligible_customers=eligible_cust_count,
                adoption_pct=_safe_pct(distinct_c, eligible_cust_count),
            )
        )
    feature_adoption.sort(key=lambda r: (r.is_error_event, -r.distinct_customers, r.event_name))

    # Onboarding / Usage Funnel (FR-029)
    active_sub_cust_ids = {s[0] for s in active_subs}
    core_engaged_ids = {cid for cid, _seg, ename in filtered_events if ename in POSITIVE_USAGE_EVENTS}
    power_workflow_ids = {cid for cid, _seg, ename in filtered_events if ename in POWER_WORKFLOW_EVENTS}
    export_adopted_ids = {cid for cid, _seg, ename in filtered_events if ename in REPORTING_EXPORT_EVENTS}

    raw_stages: list[tuple[str, str, str, int]] = [
        (
            "accounts_provisioned",
            "1. Accounts Provisioned",
            "Total customer accounts in workspace (opening population).",
            eligible_cust_count,
        ),
        (
            "active_subscription",
            "2. Active Subscription",
            f"Accounts with an active subscription in {selected_period or 'selected period'}.",
            len(active_sub_cust_ids),
        ),
        (
            "core_product_engaged",
            "3. Core Product Engaged",
            "Accounts with >= 1 positive usage event (dashboard, workflow, API, or report).",
            len(core_engaged_ids),
        ),
        (
            "power_workflow_adopted",
            "4. Workflow / API Adopted",
            "Accounts executing automated workflows or API queries.",
            len(power_workflow_ids),
        ),
        (
            "reporting_export_adopted",
            "5. Reporting Export Adopted",
            "Accounts completing report_exported milestones.",
            len(export_adopted_ids),
        ),
    ]

    funnel_stages: list[FunnelStageRow] = []
    start_count = raw_stages[0][3]
    prev_count = start_count
    for idx, (sid, sname, sdesc, cnt) in enumerate(raw_stages):
        conv_start = _safe_pct(cnt, start_count)
        step_conv = _safe_pct(cnt, prev_count) if idx > 0 else _safe_pct(cnt, start_count)
        funnel_stages.append(
            FunnelStageRow(
                stage_id=sid,
                stage_name=sname,
                description=sdesc,
                customer_count=cnt,
                conversion_from_start_pct=conv_start,
                step_conversion_pct=step_conv,
            )
        )
        prev_count = cnt

    return WorkspaceAnalyticsResponse(
        workspace_id=workspace_id,
        has_business_metrics=True,
        provenance="synthetic",
        selected_period=selected_period,
        selected_segment=seg_filter,
        available_periods=available_periods,
        available_segments=available_segments,
        kpis=kpis,
        monthly_trends=monthly_trends,
        segment_comparison=segment_comparison,
        feature_adoption=feature_adoption,
        funnel_stages=funnel_stages,
        limitations=limitations,
    )


class PostgresAnalyticsStore:
    """RLS-enforced read-only PostgreSQL store for M04 Product Analytics."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def get_workspace_analytics(
        self,
        *,
        workspace_id: uuid.UUID,
        period_month: str | None = None,
        segment: str | None = None,
    ) -> WorkspaceAnalyticsResponse:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")

            cur.execute(
                """
                SELECT id, LOWER(segment) AS segment
                FROM public.taskflow_customers
                WHERE workspace_id = %s::uuid
                """,
                (ws_str,),
            )
            customers = [(str(r["id"]), str(r["segment"])) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    s.customer_id,
                    LOWER(c.segment) AS segment,
                    s.period_month,
                    s.monthly_mrr,
                    LOWER(s.status) AS status
                FROM public.taskflow_subscriptions s
                JOIN public.taskflow_customers c
                  ON c.id = s.customer_id
                 AND c.workspace_id = s.workspace_id
                WHERE s.workspace_id = %s::uuid
                """,
                (ws_str,),
            )
            subscriptions = [
                (
                    str(r["customer_id"]),
                    str(r["segment"]),
                    str(r["period_month"]),
                    float(r["monthly_mrr"]),
                    str(r["status"]),
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    e.customer_id,
                    LOWER(c.segment) AS segment,
                    e.event_name
                FROM public.taskflow_usage_events e
                JOIN public.taskflow_customers c
                  ON c.id = e.customer_id
                 AND c.workspace_id = e.workspace_id
                WHERE e.workspace_id = %s::uuid
                """,
                (ws_str,),
            )
            usage_events = [
                (str(r["customer_id"]), str(r["segment"]), str(r["event_name"]))
                for r in cur.fetchall()
            ]

        return _compute_workspace_analytics(
            workspace_id=ws_str,
            customers=customers,
            subscriptions=subscriptions,
            usage_events=usage_events,
            requested_period=period_month,
            requested_segment=segment,
        )


class InMemoryAnalyticsStore:
    """Offline store for M04 unit testing sharing identical computation logic."""

    def __init__(self) -> None:
        self._customers: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self._subscriptions: dict[str, list[tuple[str, str, str, float, str]]] = defaultdict(list)
        self._usage_events: dict[str, list[tuple[str, str, str]]] = defaultdict(list)

    def seed_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        customers: Sequence[AnalyticsCustomerSeed],
        subscriptions: Sequence[AnalyticsSubscriptionSeed],
        usage_events: Sequence[AnalyticsUsageEventSeed],
    ) -> None:
        ws_str = str(workspace_id)
        seg_by_cust = {str(c.id): c.segment.strip().lower() for c in customers}
        self._customers[ws_str] = [(str(c.id), c.segment.strip().lower()) for c in customers]
        self._subscriptions[ws_str] = [
            (
                str(s.customer_id),
                seg_by_cust.get(str(s.customer_id), "unknown"),
                s.period_month,
                float(s.monthly_mrr),
                s.status,
            )
            for s in subscriptions
        ]
        self._usage_events[ws_str] = [
            (
                str(e.customer_id),
                seg_by_cust.get(str(e.customer_id), "unknown"),
                e.event_name,
            )
            for e in usage_events
        ]

    def get_workspace_analytics(
        self,
        *,
        workspace_id: uuid.UUID,
        period_month: str | None = None,
        segment: str | None = None,
    ) -> WorkspaceAnalyticsResponse:
        ws_str = str(workspace_id)
        return _compute_workspace_analytics(
            workspace_id=ws_str,
            customers=self._customers.get(ws_str, []),
            subscriptions=self._subscriptions.get(ws_str, []),
            usage_events=self._usage_events.get(ws_str, []),
            requested_period=period_month,
            requested_segment=segment,
        )
