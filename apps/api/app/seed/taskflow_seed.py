"""Deterministic V0 TaskFlow synthetic dataset generator & RLS-safe Supabase seeder.

Implements Scenario S01 (Enterprise monthly logo churn rising from 3.8% in 2026-10
to 6.2% in 2026-11 alongside enterprise performance/latency/timeout support tickets)
with reproducible seed=42 and idempotent workspace seeding/cleanup.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from app.db.rls_poc import tenant_scoped_cursor
from app.integrations.embeddings.gemini_embedding import (
    EmbeddingAdapter,
    format_document_for_embedding,
)

DEFAULT_DATASET_VERSION = "taskflow_v1"
DEFAULT_SEED = 42
REPO_ROOT = Path(__file__).resolve().parents[4]
TASKFLOW_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0002_v0_taskflow_analytics_rag.sql"
)
_UUID_NAMESPACE = uuid.UUID("7f3b8c9e-4d21-4e6a-9a1b-2c3d4e5f6a70")

PERIOD_MONTHS: tuple[str, ...] = ("2026-08", "2026-09", "2026-10", "2026-11")

SEGMENT_PLAN_CONFIG: dict[str, tuple[str, Decimal]] = {
    "enterprise": ("enterprise_annual", Decimal("2500.00")),
    "mid_market": ("growth_pro", Decimal("800.00")),
    "smb": ("starter_team", Decimal("200.00")),
}

# Cohort plan per segment: (initial_active_aug, {month: (new_additions, churn_count)})
_COHORT_PLAN: dict[str, tuple[int, dict[str, tuple[int, int]]]] = {
    "enterprise": (
        79,
        {
            "2026-08": (0, 2),  # 2 / 79 = 2.53%
            "2026-09": (2, 3),  # 3 / 79 = 3.80%
            "2026-10": (3, 3),  # 3 / 79 = 3.80% (rounds to 3.8%)
            "2026-11": (5, 5),  # 5 / 81 = 6.17% (rounds to 6.2%)
        },
    ),
    "mid_market": (
        30,
        {
            "2026-08": (0, 1),  # 1 / 30 = 3.33%
            "2026-09": (1, 1),  # 1 / 30 = 3.33%
            "2026-10": (1, 1),  # 1 / 30 = 3.33%
            "2026-11": (2, 1),  # 1 / 31 = 3.23%
        },
    ),
    "smb": (
        24,
        {
            "2026-08": (0, 1),  # 1 / 24 = 4.17%
            "2026-09": (1, 1),  # 1 / 24 = 4.17%
            "2026-10": (1, 1),  # 1 / 24 = 4.17%
            "2026-11": (1, 1),  # 1 / 24 = 4.17%
        },
    ),
}

_TICKET_DISTRIBUTION: dict[str, dict[str, int]] = {
    "performance": {"enterprise": 36, "mid_market": 4, "smb": 2},
    "onboarding": {"enterprise": 2, "mid_market": 4, "smb": 4},
    "billing": {"enterprise": 2, "mid_market": 3, "smb": 3},
    "integrations": {"enterprise": 4, "mid_market": 3, "smb": 2},
    "security": {"enterprise": 4, "mid_market": 2, "smb": 2},
    "feature_request": {"enterprise": 3, "mid_market": 3, "smb": 2},
}

_TICKET_TEMPLATES: dict[str, list[tuple[str, str, str]]] = {
    "performance": [
        (
            "Enterprise analytics dashboard query timeout after 30 seconds",
            "Our enterprise workspace reporting queries are timing out during peak hours. "
            "Large project rollups stall for over 30 seconds before returning a gateway timeout error, "
            "blocking weekly executive reviews.",
            "critical",
        ),
        (
            "Slow CSV and PDF export latency on multi-team TaskFlow boards",
            "Exporting quarterly task metrics to CSV or PDF takes 45+ seconds and frequently fails "
            "with a timeout. Performance degraded noticeably in October and November.",
            "high",
        ),
        (
            "High API latency and intermittent 504 timeouts on bulk task sync",
            "Automated portfolio sync calls to the TaskFlow REST API are experiencing severe latency "
            "spikes and 504 timeout responses across enterprise workspaces.",
            "critical",
        ),
        (
            "Workspace search and filter queries hang on large backlogs",
            "Filtering more than 10,000 tasks causes browser freeze and slow backend query execution. "
            "Team leads report repeated timeouts when loading sprint dashboards.",
            "high",
        ),
    ],
    "onboarding": [
        (
            "Need guided template for migrating Jira projects into TaskFlow",
            "Our operations team wants a clearer checklist and field-mapping wizard during initial "
            "workspace onboarding so new teams ramp up faster.",
            "medium",
        ),
        (
            "Role setup confusion during initial workspace provisioning",
            "New workspace administrators were unsure how to assign project-level editor permissions "
            "during our first week of rollout.",
            "low",
        ),
    ],
    "billing": [
        (
            "Annual invoice PO number update for procurement",
            "Please add our updated purchase order reference to next month's invoice PDF so finance "
            "can reconcile the subscription automatically.",
            "low",
        ),
        (
            "Seat proration question after adding five new collaborators",
            "We added mid-cycle seats and would like a breakdown of the prorated line items on the "
            "current billing statement.",
            "medium",
        ),
    ],
    "integrations": [
        (
            "Slack notification webhook occasionally drops thread updates",
            "Project status updates posted to our Slack channel miss threaded comments when multiple "
            "tasks transition simultaneously.",
            "medium",
        ),
        (
            "GitHub PR status badge sync delay on private repositories",
            "Pull request links appear in TaskFlow cards after a 5-minute delay instead of updating "
            "immediately on merge.",
            "medium",
        ),
    ],
    "security": [
        (
            "Requesting SOC 2 Type II bridge letter and audit log export format",
            "Our security review team needs the latest compliance attestation and JSON schema "
            "documentation for workspace audit logs.",
            "medium",
        ),
        (
            "SAML SSO group-to-role mapping verification",
            "We are validating Okta SCIM provisioning rules to ensure deprovisioned users lose "
            "workspace access immediately.",
            "high",
        ),
    ],
    "feature_request": [
        (
            "Custom portfolio milestone Gantt view for quarterly planning",
            "Product managers would appreciate a read-only roadmap timeline view that groups "
            "cross-team milestones by quarter.",
            "low",
        ),
        (
            "Recurring task templates with dynamic due-date offsets",
            "Allowing compliance checklists to auto-schedule relative to month-end would save "
            "several hours per sprint.",
            "low",
        ),
    ],
}


@dataclass(frozen=True)
class TaskFlowCustomer:
    id: uuid.UUID
    workspace_id: uuid.UUID
    dataset_version: str
    org_name: str
    segment: str
    created_at: datetime


@dataclass(frozen=True)
class TaskFlowSubscription:
    id: uuid.UUID
    workspace_id: uuid.UUID
    dataset_version: str
    customer_id: uuid.UUID
    plan_tier: str
    monthly_mrr: Decimal
    status: str
    period_month: str
    churned_at: datetime | None


@dataclass(frozen=True)
class TaskFlowUsageEvent:
    id: uuid.UUID
    workspace_id: uuid.UUID
    dataset_version: str
    customer_id: uuid.UUID
    event_name: str
    occurred_at: datetime


@dataclass(frozen=True)
class TaskFlowSupportTicket:
    id: uuid.UUID
    workspace_id: uuid.UUID
    dataset_version: str
    customer_id: uuid.UUID
    subject: str
    body: str
    category: str
    severity: str
    created_at: datetime


@dataclass(frozen=True)
class TaskFlowDataset:
    workspace_id: uuid.UUID
    dataset_version: str
    seed: int
    customers: list[TaskFlowCustomer]
    subscriptions: list[TaskFlowSubscription]
    usage_events: list[TaskFlowUsageEvent]
    support_tickets: list[TaskFlowSupportTicket]


@dataclass(frozen=True)
class SeedSummary:
    workspace_id: str
    dataset_version: str
    customers_inserted: int
    subscriptions_inserted: int
    usage_events_inserted: int
    support_tickets_inserted: int
    embeddings_populated: bool


def _deterministic_uuid(
    workspace_id: uuid.UUID,
    dataset_version: str,
    entity_kind: str,
    key: str,
) -> uuid.UUID:
    return uuid.uuid5(
        _UUID_NAMESPACE,
        f"{workspace_id}:{dataset_version}:{entity_kind}:{key}",
    )


def _month_start(period_month: str) -> datetime:
    year_s, month_s = period_month.split("-")
    return datetime(int(year_s), int(month_s), 1, 9, 0, 0, tzinfo=UTC)


def format_pgvector(values: Sequence[float]) -> str:
    """Format a float vector as a pgvector literal string '[v1,v2,...]'."""
    return "[" + ",".join(f"{float(v):.8f}" for v in values) + "]"


def load_taskflow_migration_sql() -> str:
    """Read the version-controlled idempotent V0 TaskFlow migration SQL."""
    return TASKFLOW_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_taskflow_migration(database_url: str) -> None:
    """Apply `0002_v0_taskflow_analytics_rag.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_taskflow_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def generate_taskflow_dataset(
    workspace_id: uuid.UUID | str,
    *,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    seed: int = DEFAULT_SEED,
) -> TaskFlowDataset:
    """Deterministically generate the V0 TaskFlow dataset with Scenario S01 embedded."""
    ws_uuid = workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(workspace_id)
    rng = random.Random(seed)

    customers: list[TaskFlowCustomer] = []
    subscriptions: list[TaskFlowSubscription] = []
    usage_events: list[TaskFlowUsageEvent] = []
    support_tickets: list[TaskFlowSupportTicket] = []

    segment_customers: dict[str, list[TaskFlowCustomer]] = {
        "enterprise": [],
        "mid_market": [],
        "smb": [],
    }
    org_prefixes = (
        "Apex",
        "Beacon",
        "Crest",
        "Delta",
        "Evergreen",
        "Frontier",
        "Harbor",
        "Kinetic",
        "Lumen",
        "Meridian",
        "Northstar",
        "Orbit",
        "Pinnacle",
        "Quantum",
        "Summit",
        "Vanguard",
    )
    org_suffixes = ("Systems", "Labs", "Cloud", "Works", "Group", "Tech", "Analytics", "Digital")

    for segment, (initial_count, monthly_plan) in _COHORT_PLAN.items():
        plan_tier, monthly_mrr = SEGMENT_PLAN_CONFIG[segment]
        active_cohort: list[TaskFlowCustomer] = []
        seg_counter = 0

        def _make_customer(joined_month: str, seg: str) -> TaskFlowCustomer:
            nonlocal seg_counter
            seg_counter += 1
            cid = _deterministic_uuid(ws_uuid, dataset_version, "customer", f"{seg}-{seg_counter}")
            prefix = org_prefixes[(seg_counter + len(seg)) % len(org_prefixes)]
            suffix = org_suffixes[(seg_counter * 3) % len(org_suffixes)]
            org_name = f"{prefix} {suffix} {seg[:3].upper()}-{seg_counter:03d}"
            created_at = _month_start(joined_month) - timedelta(days=rng.randint(1, 20))
            cust = TaskFlowCustomer(
                id=cid,
                workspace_id=ws_uuid,
                dataset_version=dataset_version,
                org_name=org_name,
                segment=seg,
                created_at=created_at,
            )
            customers.append(cust)
            segment_customers[seg].append(cust)
            return cust

        for _ in range(initial_count):
            active_cohort.append(_make_customer("2026-08", segment))

        for period_month in PERIOD_MONTHS:
            new_count, churn_count = monthly_plan[period_month]
            for _ in range(new_count):
                active_cohort.append(_make_customer(period_month, segment))

            # Deterministic churn selection from the tail of the active cohort
            churned_this_month = active_cohort[-churn_count:] if churn_count > 0 else []
            churned_ids = {c.id for c in churned_this_month}
            month_dt = _month_start(period_month)

            for cust in active_cohort:
                is_churned = cust.id in churned_ids
                sub_id = _deterministic_uuid(
                    ws_uuid,
                    dataset_version,
                    "subscription",
                    f"{cust.id}:{period_month}",
                )
                churned_at = (
                    month_dt + timedelta(days=rng.randint(15, 27), hours=rng.randint(0, 12))
                    if is_churned
                    else None
                )
                subscriptions.append(
                    TaskFlowSubscription(
                        id=sub_id,
                        workspace_id=ws_uuid,
                        dataset_version=dataset_version,
                        customer_id=cust.id,
                        plan_tier=plan_tier,
                        monthly_mrr=monthly_mrr,
                        status="churned" if is_churned else "active",
                        period_month=period_month,
                        churned_at=churned_at,
                    )
                )

            # Remove churned customers before the next month's cohort
            active_cohort = [c for c in active_cohort if c.id not in churned_ids]

    # Deterministic usage events (~240 events across the 4 months)
    event_counter = 0
    for period_month in PERIOD_MONTHS:
        month_dt = _month_start(period_month)
        for segment in ("enterprise", "mid_market", "smb"):
            pool = segment_customers[segment]
            for idx in range(20):
                event_counter += 1
                cust = pool[idx % len(pool)]
                if segment == "enterprise" and period_month in {"2026-10", "2026-11"} and idx % 3 == 0:
                    event_name = "export_timeout_error"
                else:
                    event_name = rng.choice(
                        ("dashboard_loaded", "report_exported", "api_query_executed", "workflow_created")
                    )
                usage_events.append(
                    TaskFlowUsageEvent(
                        id=_deterministic_uuid(
                            ws_uuid,
                            dataset_version,
                            "usage_event",
                            f"{period_month}:{segment}:{event_counter}",
                        ),
                        workspace_id=ws_uuid,
                        dataset_version=dataset_version,
                        customer_id=cust.id,
                        event_name=event_name,
                        occurred_at=month_dt + timedelta(days=rng.randint(0, 26), hours=rng.randint(0, 23)),
                    )
                )

    # Deterministic support tickets (135 total; enterprise performance spikes in 2026-10 & 2026-11)
    ticket_counter = 0
    for category, seg_counts in _TICKET_DISTRIBUTION.items():
        templates = _TICKET_TEMPLATES[category]
        for segment, count in seg_counts.items():
            pool = segment_customers[segment]
            for idx in range(count):
                ticket_counter += 1
                cust = pool[(idx * 5 + ticket_counter) % len(pool)]
                subj_base, body_base, severity = templates[idx % len(templates)]
                if category == "performance" and segment == "enterprise":
                    month_choice = "2026-11" if idx % 3 != 0 else "2026-10"
                else:
                    month_choice = PERIOD_MONTHS[idx % len(PERIOD_MONTHS)]
                created_at = _month_start(month_choice) + timedelta(
                    days=rng.randint(0, 25),
                    hours=rng.randint(1, 22),
                )
                subject = f"{subj_base} [{cust.org_name}]"
                body = (
                    f"{body_base} Affected account: {cust.org_name} ({segment} segment, "
                    f"reported in {month_choice})."
                )
                support_tickets.append(
                    TaskFlowSupportTicket(
                        id=_deterministic_uuid(
                            ws_uuid,
                            dataset_version,
                            "support_ticket",
                            f"{category}:{segment}:{ticket_counter}",
                        ),
                        workspace_id=ws_uuid,
                        dataset_version=dataset_version,
                        customer_id=cust.id,
                        subject=subject,
                        body=body,
                        category=category,
                        severity=severity,
                        created_at=created_at,
                    )
                )

    return TaskFlowDataset(
        workspace_id=ws_uuid,
        dataset_version=dataset_version,
        seed=seed,
        customers=customers,
        subscriptions=subscriptions,
        usage_events=usage_events,
        support_tickets=support_tickets,
    )


def cleanup_taskflow_workspace(
    database_url: str,
    *,
    workspace_id: uuid.UUID | str,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> dict[str, int]:
    """Delete all TaskFlow rows for `(workspace_id, dataset_version)` under RLS scope."""
    ws_str = str(workspace_id)
    deleted: dict[str, int] = {}
    with tenant_scoped_cursor(database_url, workspace_id=ws_str) as cur:
        for table in (
            "taskflow_support_tickets",
            "taskflow_usage_events",
            "taskflow_subscriptions",
            "taskflow_customers",
        ):
            cur.execute(
                f"DELETE FROM public.{table} WHERE workspace_id = %s::uuid AND dataset_version = %s",
                (ws_str, dataset_version),
            )
            deleted[table] = cur.rowcount
    return deleted


def seed_taskflow_workspace(
    database_url: str,
    *,
    workspace_id: uuid.UUID | str,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    seed: int = DEFAULT_SEED,
    embedding_adapter: EmbeddingAdapter | None = None,
) -> SeedSummary:
    """Idempotently seed a workspace with the deterministic V0 TaskFlow dataset under RLS."""
    dataset = generate_taskflow_dataset(
        workspace_id,
        dataset_version=dataset_version,
        seed=seed,
    )
    ws_str = str(dataset.workspace_id)

    embeddings: list[str | None]
    if embedding_adapter is not None:
        ticket_texts = [
            format_document_for_embedding(t.body, title=t.subject)
            for t in dataset.support_tickets
        ]
        raw_vectors = embedding_adapter.embed_documents(ticket_texts)
        embeddings = [format_pgvector(vec) for vec in raw_vectors]
        embeddings_populated = True
    else:
        embeddings = [None] * len(dataset.support_tickets)
        embeddings_populated = False

    with tenant_scoped_cursor(database_url, workspace_id=ws_str) as cur:
        # Idempotent reset for this workspace + dataset_version
        for table in (
            "taskflow_support_tickets",
            "taskflow_usage_events",
            "taskflow_subscriptions",
            "taskflow_customers",
        ):
            cur.execute(
                f"DELETE FROM public.{table} WHERE workspace_id = %s::uuid AND dataset_version = %s",
                (ws_str, dataset_version),
            )

        cur.executemany(
            """
            INSERT INTO public.taskflow_customers
                (id, workspace_id, dataset_version, org_name, segment, created_at)
            VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)
            """,
            [
                (
                    str(c.id),
                    str(c.workspace_id),
                    c.dataset_version,
                    c.org_name,
                    c.segment,
                    c.created_at,
                )
                for c in dataset.customers
            ],
        )

        cur.executemany(
            """
            INSERT INTO public.taskflow_subscriptions
                (id, workspace_id, dataset_version, customer_id, plan_tier, monthly_mrr,
                 status, period_month, churned_at)
            VALUES (%s::uuid, %s::uuid, %s, %s::uuid, %s, %s, %s, %s, %s)
            """,
            [
                (
                    str(s.id),
                    str(s.workspace_id),
                    s.dataset_version,
                    str(s.customer_id),
                    s.plan_tier,
                    s.monthly_mrr,
                    s.status,
                    s.period_month,
                    s.churned_at,
                )
                for s in dataset.subscriptions
            ],
        )

        cur.executemany(
            """
            INSERT INTO public.taskflow_usage_events
                (id, workspace_id, dataset_version, customer_id, event_name, occurred_at)
            VALUES (%s::uuid, %s::uuid, %s, %s::uuid, %s, %s)
            """,
            [
                (
                    str(e.id),
                    str(e.workspace_id),
                    e.dataset_version,
                    str(e.customer_id),
                    e.event_name,
                    e.occurred_at,
                )
                for e in dataset.usage_events
            ],
        )

        ticket_rows: list[tuple[Any, ...]] = [
            (
                str(t.id),
                str(t.workspace_id),
                t.dataset_version,
                str(t.customer_id),
                t.subject,
                t.body,
                t.category,
                t.severity,
                t.created_at,
                f"{t.subject} {t.body}",
                vec_str,
            )
            for t, vec_str in zip(dataset.support_tickets, embeddings, strict=True)
        ]
        cur.executemany(
            """
            INSERT INTO public.taskflow_support_tickets
                (id, workspace_id, dataset_version, customer_id, subject, body,
                 category, severity, created_at, search_vector, embedding)
            VALUES (
                %s::uuid, %s::uuid, %s, %s::uuid, %s, %s,
                %s, %s, %s, to_tsvector('english', %s), %s::vector
            )
            """,
            ticket_rows,
        )

    return SeedSummary(
        workspace_id=ws_str,
        dataset_version=dataset_version,
        customers_inserted=len(dataset.customers),
        subscriptions_inserted=len(dataset.subscriptions),
        usage_events_inserted=len(dataset.usage_events),
        support_tickets_inserted=len(dataset.support_tickets),
        embeddings_populated=embeddings_populated,
    )
