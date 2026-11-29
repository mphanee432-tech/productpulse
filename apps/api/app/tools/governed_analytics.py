"""POC-06: Governed, read-only, tenant-scoped SQL analytics tools for TaskFlow.

All functions execute parameterized read-only SQL inside `tenant_scoped_cursor`
(`SET LOCAL ROLE productpulse_rls_poc` + `set_config('app.current_workspace_id', %s, true)`
+ `SET TRANSACTION READ ONLY`) and return standardized `EvidenceItem` records.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION
from app.tools.contracts import ToolResult, ToolStatus

ALLOWED_SEGMENTS: frozenset[str] = frozenset({"enterprise", "mid_market", "smb"})
ALLOWED_CATEGORIES: frozenset[str] = frozenset(
    {"performance", "onboarding", "billing", "integrations", "security", "feature_request"}
)
_PERIOD_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DATASET_VERSION_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")
_SQL_MUTATION_RE = re.compile(
    r"(;|--|\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|GRANT|REVOKE|UNION)\b)",
    re.IGNORECASE,
)

DEFAULT_SYNTHETIC_LIMITATIONS: tuple[str, ...] = (
    "Synthetic V0 TaskFlow dataset; figures do not represent live customer revenue.",
    "Correlation in observational metrics does not establish causal proof.",
)


class EvidenceItem(BaseModel):
    """Standardized evidence record returned by governed analytics tools."""

    evidence_id: str
    source_type: Literal["governed_sql"] = "governed_sql"
    source_ref: str
    dataset_version: str
    provenance: Literal["synthetic"] = "synthetic"
    metric: str
    value: float | int
    unit: str
    period: str | None = None
    segment: str | None = None
    sample_size: int | None = None
    limitations: list[str] = Field(default_factory=lambda: list(DEFAULT_SYNTHETIC_LIMITATIONS))


def _reject_sql_injection_or_mutation(value: str, field_name: str) -> None:
    if _SQL_MUTATION_RE.search(value):
        raise ValueError(
            f"Invalid {field_name}: raw SQL or mutation statements are strictly prohibited."
        )


def _validate_period_month(period_month: str) -> str:
    cleaned = period_month.strip()
    _reject_sql_injection_or_mutation(cleaned, "period_month")
    if not _PERIOD_MONTH_RE.match(cleaned):
        raise ValueError(f"Invalid period_month '{period_month}'; expected YYYY-MM format.")
    return cleaned


def _validate_segment(segment: str | None) -> str | None:
    if segment is None:
        return None
    cleaned = segment.strip().lower()
    _reject_sql_injection_or_mutation(cleaned, "segment")
    if cleaned not in ALLOWED_SEGMENTS:
        raise ValueError(
            f"Unsupported segment '{segment}'. Allowed: {', '.join(sorted(ALLOWED_SEGMENTS))}."
        )
    return cleaned


def _validate_category(category: str | None) -> str | None:
    if category is None:
        return None
    cleaned = category.strip().lower()
    _reject_sql_injection_or_mutation(cleaned, "category")
    if cleaned not in ALLOWED_CATEGORIES:
        raise ValueError(
            f"Unsupported category '{category}'. Allowed: {', '.join(sorted(ALLOWED_CATEGORIES))}."
        )
    return cleaned


def _validate_dataset_version(dataset_version: str) -> str:
    cleaned = dataset_version.strip()
    _reject_sql_injection_or_mutation(cleaned, "dataset_version")
    if not _DATASET_VERSION_RE.match(cleaned):
        raise ValueError(f"Invalid dataset_version '{dataset_version}'.")
    return cleaned


def _validate_workspace_id(workspace_id: uuid.UUID | str) -> str:
    ws_uuid = workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(str(workspace_id))
    return str(ws_uuid)


def _make_evidence_id(metric: str, workspace_id: str, suffix: str) -> str:
    return f"ev_{metric}_{workspace_id[:8]}_{suffix}"


def get_monthly_churn(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> EvidenceItem:
    """Compute monthly logo churn rate (%) for a workspace under RLS."""
    ws_str = _validate_workspace_id(workspace_id)
    period = _validate_period_month(period_month)
    seg = _validate_segment(segment)
    ds_ver = _validate_dataset_version(dataset_version)

    sql = """
        SELECT
            COUNT(*) AS total_accounts,
            COUNT(*) FILTER (WHERE s.status = 'churned') AS churned_accounts
        FROM public.taskflow_subscriptions s
        JOIN public.taskflow_customers c
          ON c.id = s.customer_id
         AND c.workspace_id = s.workspace_id
        WHERE s.workspace_id = %s::uuid
          AND s.dataset_version = %s
          AND s.period_month = %s
    """
    params: list[Any] = [ws_str, ds_ver, period]
    if seg is not None:
        sql += " AND c.segment = %s"
        params.append(seg)

    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(sql, tuple(params))
        row = cur.fetchone() or {"total_accounts": 0, "churned_accounts": 0}

    total = int(row["total_accounts"] or 0)
    churned = int(row["churned_accounts"] or 0)
    churn_pct = round((churned * 100.0 / total), 2) if total > 0 else 0.0

    limitations = list(DEFAULT_SYNTHETIC_LIMITATIONS)
    if total == 0:
        limitations.append("No matching subscription rows found for this workspace/period filter.")

    seg_label = seg or "all"
    return EvidenceItem(
        evidence_id=_make_evidence_id("monthly_churn", ws_str, f"{period}_{seg_label}"),
        source_ref=f"taskflow_subscriptions:period={period}:segment={seg_label}",
        dataset_version=ds_ver,
        metric="monthly_logo_churn_pct",
        value=churn_pct,
        unit="percent",
        period=period,
        segment=seg,
        sample_size=total,
        limitations=limitations,
    )


def get_mrr(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> EvidenceItem:
    """Compute active Monthly Recurring Revenue (USD) for a workspace under RLS."""
    ws_str = _validate_workspace_id(workspace_id)
    period = _validate_period_month(period_month)
    seg = _validate_segment(segment)
    ds_ver = _validate_dataset_version(dataset_version)

    sql = """
        SELECT
            COUNT(*) AS active_accounts,
            COALESCE(SUM(s.monthly_mrr), 0)::numeric(12,2) AS active_mrr
        FROM public.taskflow_subscriptions s
        JOIN public.taskflow_customers c
          ON c.id = s.customer_id
         AND c.workspace_id = s.workspace_id
        WHERE s.workspace_id = %s::uuid
          AND s.dataset_version = %s
          AND s.period_month = %s
          AND s.status = 'active'
    """
    params: list[Any] = [ws_str, ds_ver, period]
    if seg is not None:
        sql += " AND c.segment = %s"
        params.append(seg)

    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(sql, tuple(params))
        row = cur.fetchone() or {"active_accounts": 0, "active_mrr": 0}

    active_accounts = int(row["active_accounts"] or 0)
    active_mrr = round(float(row["active_mrr"] or 0.0), 2)

    limitations = list(DEFAULT_SYNTHETIC_LIMITATIONS)
    if active_accounts == 0:
        limitations.append("No active subscriptions found for this workspace/period filter.")

    seg_label = seg or "all"
    return EvidenceItem(
        evidence_id=_make_evidence_id("active_mrr", ws_str, f"{period}_{seg_label}"),
        source_ref=f"taskflow_subscriptions:period={period}:segment={seg_label}:status=active",
        dataset_version=ds_ver,
        metric="active_mrr_usd",
        value=active_mrr,
        unit="usd",
        period=period,
        segment=seg,
        sample_size=active_accounts,
        limitations=limitations,
    )


def get_segment_metrics(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> list[EvidenceItem]:
    """Compute per-segment churn (%) and active MRR (USD) for a period under RLS."""
    ws_str = _validate_workspace_id(workspace_id)
    period = _validate_period_month(period_month)
    ds_ver = _validate_dataset_version(dataset_version)

    sql = """
        SELECT
            c.segment AS segment,
            COUNT(*) AS total_accounts,
            COUNT(*) FILTER (WHERE s.status = 'churned') AS churned_accounts,
            COUNT(*) FILTER (WHERE s.status = 'active') AS active_accounts,
            COALESCE(SUM(s.monthly_mrr) FILTER (WHERE s.status = 'active'), 0)::numeric(12,2)
                AS active_mrr
        FROM public.taskflow_subscriptions s
        JOIN public.taskflow_customers c
          ON c.id = s.customer_id
         AND c.workspace_id = s.workspace_id
        WHERE s.workspace_id = %s::uuid
          AND s.dataset_version = %s
          AND s.period_month = %s
        GROUP BY c.segment
        ORDER BY c.segment ASC
    """

    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(sql, (ws_str, ds_ver, period))
        rows = cur.fetchall()

    items: list[EvidenceItem] = []
    for row in rows:
        seg = str(row["segment"])
        total = int(row["total_accounts"] or 0)
        churned = int(row["churned_accounts"] or 0)
        active_accounts = int(row["active_accounts"] or 0)
        active_mrr = round(float(row["active_mrr"] or 0.0), 2)
        churn_pct = round((churned * 100.0 / total), 2) if total > 0 else 0.0

        items.append(
            EvidenceItem(
                evidence_id=_make_evidence_id("segment_churn", ws_str, f"{period}_{seg}"),
                source_ref=f"taskflow_subscriptions:period={period}:segment={seg}",
                dataset_version=ds_ver,
                metric="monthly_logo_churn_pct",
                value=churn_pct,
                unit="percent",
                period=period,
                segment=seg,
                sample_size=total,
            )
        )
        items.append(
            EvidenceItem(
                evidence_id=_make_evidence_id("segment_mrr", ws_str, f"{period}_{seg}"),
                source_ref=f"taskflow_subscriptions:period={period}:segment={seg}:status=active",
                dataset_version=ds_ver,
                metric="active_mrr_usd",
                value=active_mrr,
                unit="usd",
                period=period,
                segment=seg,
                sample_size=active_accounts,
            )
        )
    return items


def get_feedback_counts(
    db_url: str,
    workspace_id: uuid.UUID | str,
    category: str | None = None,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> EvidenceItem:
    """Count support tickets matching optional category and segment filters under RLS."""
    ws_str = _validate_workspace_id(workspace_id)
    cat = _validate_category(category)
    seg = _validate_segment(segment)
    ds_ver = _validate_dataset_version(dataset_version)

    sql = """
        SELECT COUNT(*) AS ticket_count
        FROM public.taskflow_support_tickets t
        JOIN public.taskflow_customers c
          ON c.id = t.customer_id
         AND c.workspace_id = t.workspace_id
        WHERE t.workspace_id = %s::uuid
          AND t.dataset_version = %s
    """
    params: list[Any] = [ws_str, ds_ver]
    if cat is not None:
        sql += " AND t.category = %s"
        params.append(cat)
    if seg is not None:
        sql += " AND c.segment = %s"
        params.append(seg)

    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(sql, tuple(params))
        row = cur.fetchone() or {"ticket_count": 0}

    ticket_count = int(row["ticket_count"] or 0)
    cat_label = cat or "all"
    seg_label = seg or "all"

    limitations = list(DEFAULT_SYNTHETIC_LIMITATIONS)
    if ticket_count == 0:
        limitations.append("No matching support tickets found for this workspace/filter.")

    return EvidenceItem(
        evidence_id=_make_evidence_id("feedback_count", ws_str, f"{cat_label}_{seg_label}"),
        source_ref=f"taskflow_support_tickets:category={cat_label}:segment={seg_label}",
        dataset_version=ds_ver,
        metric="support_ticket_count",
        value=ticket_count,
        unit="count",
        period=None,
        segment=seg,
        sample_size=ticket_count,
        limitations=limitations,
    )


def _execute_analytics_tool[T](
    tool_name: str,
    fn: Callable[[], T],
    *,
    is_empty: Callable[[T], bool],
) -> ToolResult[T]:
    """Run a read-only analytics tool and return an explicit typed ToolResult."""
    start = time.perf_counter()
    try:
        result = fn()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        status: ToolStatus = "empty" if is_empty(result) else "ok"
        return ToolResult(
            tool_name=tool_name,
            status=status,
            data=result,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except ValueError as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="INVALID_PARAMETER",
            error_message=str(exc),
            retryable=False,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except TimeoutError:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="DATABASE_TIMEOUT",
            error_message="Database query timed out.",
            retryable=True,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except psycopg.Error as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="DATABASE_ERROR",
            error_message=f"Database execution failed ({type(exc).__name__}).",
            retryable=isinstance(exc, psycopg.OperationalError),
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )


def run_monthly_churn_tool(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> ToolResult[EvidenceItem]:
    """Typed ToolResult wrapper for `get_monthly_churn`."""
    return _execute_analytics_tool(
        "get_monthly_churn",
        lambda: get_monthly_churn(
            db_url,
            workspace_id,
            period_month,
            segment=segment,
            dataset_version=dataset_version,
        ),
        is_empty=lambda item: (item.sample_size or 0) == 0,
    )


def run_mrr_tool(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> ToolResult[EvidenceItem]:
    """Typed ToolResult wrapper for `get_mrr`."""
    return _execute_analytics_tool(
        "get_mrr",
        lambda: get_mrr(
            db_url,
            workspace_id,
            period_month,
            segment=segment,
            dataset_version=dataset_version,
        ),
        is_empty=lambda item: (item.sample_size or 0) == 0,
    )


def run_segment_metrics_tool(
    db_url: str,
    workspace_id: uuid.UUID | str,
    period_month: str,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> ToolResult[list[EvidenceItem]]:
    """Typed ToolResult wrapper for `get_segment_metrics`."""
    return _execute_analytics_tool(
        "get_segment_metrics",
        lambda: get_segment_metrics(
            db_url,
            workspace_id,
            period_month,
            dataset_version=dataset_version,
        ),
        is_empty=lambda items: len(items) == 0,
    )


def run_feedback_counts_tool(
    db_url: str,
    workspace_id: uuid.UUID | str,
    category: str | None = None,
    segment: str | None = None,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> ToolResult[EvidenceItem]:
    """Typed ToolResult wrapper for `get_feedback_counts`."""
    return _execute_analytics_tool(
        "get_feedback_counts",
        lambda: get_feedback_counts(
            db_url,
            workspace_id,
            category=category,
            segment=segment,
            dataset_version=dataset_version,
        ),
        is_empty=lambda item: (item.sample_size or 0) == 0,
    )
