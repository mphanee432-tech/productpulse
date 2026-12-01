"""V1-S2 (M03): Read-only, RLS-safe Customer Intelligence & Feedback Explorer store.

All PostgreSQL queries execute strictly inside `tenant_scoped_cursor`
(`SET LOCAL ROLE productpulse_rls_poc`, `SET TRANSACTION READ ONLY`,
parameterized `%s` queries only — zero SQL string interpolation for values).
Computes deterministic SQL aggregates at $0 LLM cost.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor

EXCERPT_MAX_CHARS = 240
FEATURE_REQUEST_CATEGORIES: tuple[str, ...] = ("feature_request", "feature", "enhancement")

DEFAULT_COUNTING_RULES: list[str] = [
    "Record counts count all matching feedback rows in the workspace (`COUNT(*)`).",
    "Unique customers count distinct non-null customer IDs (`COUNT(DISTINCT customer_id)`).",
    "Public GitHub issues and CSV records without an account ID are tracked separately in `records_without_customer_id` and do not inflate `distinct_customers`.",
    "Top feature requests include records categorized as `feature_request`, `feature`, or `enhancement`, ordered newest first.",
]

DEFAULT_FEEDBACK_LIMITATIONS: list[str] = [
    "All totals and breakdowns come from validated database SQL aggregates, not RAG top-K samples.",
    "Feedback volume and sentiment breakdowns do not by themselves establish churn causation.",
    "Records without segment or sentiment metadata are explicitly labeled 'unavailable' or 'unclassified'.",
]


class FeedbackRecordItem(BaseModel):
    """Normalized, traceable feedback record returned by Customer Intelligence APIs."""

    id: str
    subject: str
    body: str
    excerpt: str
    category: str
    severity: str
    sentiment: str
    segment: str
    provenance: Literal["synthetic", "real_world", "customer_uploaded"]
    customer_id: str | None = None
    customer_name: str | None = None
    external_id: str | None = None
    source_url: str | None = None
    source_ref: str
    created_at: str


class FeedbackCountBucket(BaseModel):
    """Deterministic SQL aggregate bucket distinguishing record count vs. unique accounts."""

    label: str
    record_count: int
    distinct_customer_count: int


class FeedbackListResponse(BaseModel):
    """Paginated, filtered workspace feedback list."""

    workspace_id: str
    items: list[FeedbackRecordItem] = Field(default_factory=list)
    total_count: int
    limit: int
    offset: int
    has_more: bool
    applied_filters: dict[str, str | None] = Field(default_factory=dict)


class FeedbackThemesResponse(BaseModel):
    """Deterministic SQL feedback breakdown across categories, sentiment, segments, and provenance."""

    workspace_id: str
    total_records: int
    distinct_customers: int
    records_without_customer_id: int
    by_category: list[FeedbackCountBucket] = Field(default_factory=list)
    by_sentiment: list[FeedbackCountBucket] = Field(default_factory=list)
    by_segment: list[FeedbackCountBucket] = Field(default_factory=list)
    by_provenance: list[FeedbackCountBucket] = Field(default_factory=list)
    top_feature_requests: list[FeedbackRecordItem] = Field(default_factory=list)
    counting_rules: list[str] = Field(default_factory=lambda: list(DEFAULT_COUNTING_RULES))
    limitations: list[str] = Field(default_factory=lambda: list(DEFAULT_FEEDBACK_LIMITATIONS))


class FeedbackRecordSeed(BaseModel):
    """Helper seed model for offline `InMemoryFeedbackStore` unit testing."""

    id: uuid.UUID
    subject: str
    body: str
    category: str = "general"
    severity: str = "medium"
    sentiment: str | None = None
    segment: str | None = None
    provenance: Literal["synthetic", "real_world", "customer_uploaded"] = "synthetic"
    customer_id: uuid.UUID | None = None
    customer_name: str | None = None
    external_id: str | None = None
    source_url: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    embedding: list[float] | None = None


class FeedbackAnalysisRecord(BaseModel):
    """Workspace feedback record prepared for FR-019 clustering & FR-024 trend detection."""

    id: str
    subject: str
    body: str
    category: str
    sentiment: str
    segment: str
    created_at: datetime
    embedding: list[float] | None = None


class FeedbackStore(Protocol):
    """Read-only persistence contract for M03 Customer Intelligence."""

    def list_feedback(
        self,
        *,
        workspace_id: uuid.UUID,
        q: str | None = None,
        category: str | None = None,
        sentiment: str | None = None,
        segment: str | None = None,
        provenance: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> FeedbackListResponse: ...

    def get_themes(
        self,
        *,
        workspace_id: uuid.UUID,
    ) -> FeedbackThemesResponse: ...

    def list_records_for_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 300,
    ) -> list[FeedbackAnalysisRecord]: ...


def _make_excerpt(body: str, max_chars: int = EXCERPT_MAX_CHARS) -> str:
    cleaned = " ".join(body.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def _normalize_provenance(raw: str | None) -> Literal["synthetic", "real_world", "customer_uploaded"]:
    val = (raw or "").strip().lower()
    if val == "real_world":
        return "real_world"
    if val == "customer_uploaded":
        return "customer_uploaded"
    return "synthetic"


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


def _row_to_feedback_item(row: dict[str, Any]) -> FeedbackRecordItem:
    tid = str(row["id"])
    body = str(row["body"])
    return FeedbackRecordItem(
        id=tid,
        subject=str(row["subject"]),
        body=body,
        excerpt=_make_excerpt(body),
        category=str(row.get("category") or "general"),
        severity=str(row.get("severity") or "medium"),
        sentiment=str(row.get("sentiment") or "unclassified"),
        segment=str(row.get("segment") or "unavailable"),
        provenance=_normalize_provenance(str(row.get("provenance") or "synthetic")),
        customer_id=str(row["customer_id"]) if row.get("customer_id") is not None else None,
        customer_name=str(row["customer_name"]) if row.get("customer_name") is not None else None,
        external_id=str(row["external_id"]) if row.get("external_id") is not None else None,
        source_url=str(row["source_url"]) if row.get("source_url") is not None else None,
        source_ref=f"taskflow_support_tickets:{tid}",
        created_at=_iso(row["created_at"]),
    )


def _normalize_filter(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


class PostgresFeedbackStore:
    """RLS-enforced read-only PostgreSQL store for M03 Customer Intelligence."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_feedback(
        self,
        *,
        workspace_id: uuid.UUID,
        q: str | None = None,
        category: str | None = None,
        sentiment: str | None = None,
        segment: str | None = None,
        provenance: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> FeedbackListResponse:
        ws_str = str(workspace_id)
        q_clean = _normalize_filter(q)
        cat_clean = _normalize_filter(category)
        sent_clean = _normalize_filter(sentiment)
        seg_clean = _normalize_filter(segment)
        prov_clean = _normalize_filter(provenance)

        where_clauses: list[str] = ["t.workspace_id = %s::uuid"]
        params: list[Any] = [ws_str]

        if q_clean is not None:
            like_pattern = f"%{q_clean}%"
            where_clauses.append(
                "("
                "t.search_vector @@ plainto_tsquery('english', %s) "
                "OR t.subject ILIKE %s "
                "OR t.body ILIKE %s "
                "OR COALESCE(t.external_id, '') ILIKE %s"
                ")"
            )
            params.extend([q_clean, like_pattern, like_pattern, like_pattern])

        if cat_clean is not None:
            where_clauses.append("LOWER(t.category) = LOWER(%s)")
            params.append(cat_clean)

        if sent_clean is not None:
            where_clauses.append(
                "LOWER(COALESCE(NULLIF(t.sentiment, ''), 'unclassified')) = LOWER(%s)"
            )
            params.append(sent_clean)

        if seg_clean is not None:
            where_clauses.append(
                "LOWER(COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable')) = LOWER(%s)"
            )
            params.append(seg_clean)

        if prov_clean is not None:
            where_clauses.append(
                "LOWER(COALESCE(NULLIF(t.provenance, ''), 'synthetic')) = LOWER(%s)"
            )
            params.append(prov_clean)

        where_sql = " AND ".join(where_clauses)

        count_sql = f"""
            SELECT COUNT(*) AS total_count
            FROM public.taskflow_support_tickets t
            LEFT JOIN public.taskflow_customers c
              ON c.id = t.customer_id
             AND c.workspace_id = t.workspace_id
            WHERE {where_sql}
        """

        items_sql = f"""
            SELECT
                t.id,
                t.subject,
                t.body,
                t.category,
                t.severity,
                COALESCE(NULLIF(t.sentiment, ''), 'unclassified') AS sentiment,
                COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable') AS segment,
                COALESCE(NULLIF(t.provenance, ''), 'synthetic') AS provenance,
                t.customer_id,
                c.org_name AS customer_name,
                t.external_id,
                t.source_url,
                t.created_at
            FROM public.taskflow_support_tickets t
            LEFT JOIN public.taskflow_customers c
              ON c.id = t.customer_id
             AND c.workspace_id = t.workspace_id
            WHERE {where_sql}
            ORDER BY t.created_at DESC, t.id ASC
            LIMIT %s OFFSET %s
        """

        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(count_sql, tuple(params))
            count_row = cur.fetchone() or {"total_count": 0}
            total_count = int(count_row["total_count"] or 0)

            cur.execute(items_sql, (*params, limit, offset))
            rows = [dict(r) for r in cur.fetchall()]

        items = [_row_to_feedback_item(r) for r in rows]
        return FeedbackListResponse(
            workspace_id=ws_str,
            items=items,
            total_count=total_count,
            limit=limit,
            offset=offset,
            has_more=(offset + len(items)) < total_count,
            applied_filters={
                "q": q_clean,
                "category": cat_clean,
                "sentiment": sent_clean,
                "segment": seg_clean,
                "provenance": prov_clean,
            },
        )

    def get_themes(
        self,
        *,
        workspace_id: uuid.UUID,
    ) -> FeedbackThemesResponse:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")

            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_records,
                    COUNT(DISTINCT t.customer_id) AS distinct_customers,
                    COUNT(*) FILTER (WHERE t.customer_id IS NULL) AS records_without_customer_id
                FROM public.taskflow_support_tickets t
                WHERE t.workspace_id = %s::uuid
                """,
                (ws_str,),
            )
            totals = cur.fetchone() or {
                "total_records": 0,
                "distinct_customers": 0,
                "records_without_customer_id": 0,
            }

            cur.execute(
                """
                SELECT
                    LOWER(t.category) AS label,
                    COUNT(*) AS record_count,
                    COUNT(DISTINCT t.customer_id) AS distinct_customer_count
                FROM public.taskflow_support_tickets t
                WHERE t.workspace_id = %s::uuid
                GROUP BY LOWER(t.category)
                ORDER BY record_count DESC, label ASC
                """,
                (ws_str,),
            )
            by_category = [
                FeedbackCountBucket(
                    label=str(r["label"]),
                    record_count=int(r["record_count"]),
                    distinct_customer_count=int(r["distinct_customer_count"]),
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    LOWER(COALESCE(NULLIF(t.sentiment, ''), 'unclassified')) AS label,
                    COUNT(*) AS record_count,
                    COUNT(DISTINCT t.customer_id) AS distinct_customer_count
                FROM public.taskflow_support_tickets t
                WHERE t.workspace_id = %s::uuid
                GROUP BY LOWER(COALESCE(NULLIF(t.sentiment, ''), 'unclassified'))
                ORDER BY record_count DESC, label ASC
                """,
                (ws_str,),
            )
            by_sentiment = [
                FeedbackCountBucket(
                    label=str(r["label"]),
                    record_count=int(r["record_count"]),
                    distinct_customer_count=int(r["distinct_customer_count"]),
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    LOWER(COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable')) AS label,
                    COUNT(*) AS record_count,
                    COUNT(DISTINCT t.customer_id) AS distinct_customer_count
                FROM public.taskflow_support_tickets t
                LEFT JOIN public.taskflow_customers c
                  ON c.id = t.customer_id
                 AND c.workspace_id = t.workspace_id
                WHERE t.workspace_id = %s::uuid
                GROUP BY LOWER(COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable'))
                ORDER BY record_count DESC, label ASC
                """,
                (ws_str,),
            )
            by_segment = [
                FeedbackCountBucket(
                    label=str(r["label"]),
                    record_count=int(r["record_count"]),
                    distinct_customer_count=int(r["distinct_customer_count"]),
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    LOWER(COALESCE(NULLIF(t.provenance, ''), 'synthetic')) AS label,
                    COUNT(*) AS record_count,
                    COUNT(DISTINCT t.customer_id) AS distinct_customer_count
                FROM public.taskflow_support_tickets t
                WHERE t.workspace_id = %s::uuid
                GROUP BY LOWER(COALESCE(NULLIF(t.provenance, ''), 'synthetic'))
                ORDER BY record_count DESC, label ASC
                """,
                (ws_str,),
            )
            by_provenance = [
                FeedbackCountBucket(
                    label=str(r["label"]),
                    record_count=int(r["record_count"]),
                    distinct_customer_count=int(r["distinct_customer_count"]),
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                """
                SELECT
                    t.id,
                    t.subject,
                    t.body,
                    t.category,
                    t.severity,
                    COALESCE(NULLIF(t.sentiment, ''), 'unclassified') AS sentiment,
                    COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable') AS segment,
                    COALESCE(NULLIF(t.provenance, ''), 'synthetic') AS provenance,
                    t.customer_id,
                    c.org_name AS customer_name,
                    t.external_id,
                    t.source_url,
                    t.created_at
                FROM public.taskflow_support_tickets t
                LEFT JOIN public.taskflow_customers c
                  ON c.id = t.customer_id
                 AND c.workspace_id = t.workspace_id
                WHERE t.workspace_id = %s::uuid
                  AND LOWER(t.category) = ANY(%s)
                ORDER BY t.created_at DESC, t.id ASC
                LIMIT 10
                """,
                (ws_str, list(FEATURE_REQUEST_CATEGORIES)),
            )
            feature_rows = [dict(r) for r in cur.fetchall()]

        return FeedbackThemesResponse(
            workspace_id=ws_str,
            total_records=int(totals["total_records"] or 0),
            distinct_customers=int(totals["distinct_customers"] or 0),
            records_without_customer_id=int(totals["records_without_customer_id"] or 0),
            by_category=by_category,
            by_sentiment=by_sentiment,
            by_segment=by_segment,
            by_provenance=by_provenance,
            top_feature_requests=[_row_to_feedback_item(r) for r in feature_rows],
        )

    def list_records_for_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 300,
    ) -> list[FeedbackAnalysisRecord]:
        ws_str = str(workspace_id)
        safe_limit = max(1, min(500, limit))
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT
                    t.id,
                    t.subject,
                    t.body,
                    COALESCE(NULLIF(t.category, ''), 'general') AS category,
                    COALESCE(NULLIF(t.sentiment, ''), 'unclassified') AS sentiment,
                    COALESCE(NULLIF(t.customer_segment, ''), c.segment, 'unavailable') AS segment,
                    t.created_at,
                    CASE WHEN t.embedding IS NOT NULL THEN t.embedding::text ELSE NULL END AS embedding_text
                FROM public.taskflow_support_tickets t
                LEFT JOIN public.taskflow_customers c
                  ON c.id = t.customer_id
                 AND c.workspace_id = t.workspace_id
                WHERE t.workspace_id = %s::uuid
                ORDER BY t.created_at DESC, t.id ASC
                LIMIT %s
                """,
                (ws_str, safe_limit),
            )
            rows = [dict(r) for r in cur.fetchall()]

        results: list[FeedbackAnalysisRecord] = []
        for row in rows:
            emb = _parse_pgvector_text(row.get("embedding_text"))
            created = row["created_at"]
            created_dt = (
                created
                if isinstance(created, datetime)
                else datetime.fromisoformat(str(created))
            )
            results.append(
                FeedbackAnalysisRecord(
                    id=str(row["id"]),
                    subject=str(row["subject"]),
                    body=str(row["body"]),
                    category=str(row["category"]),
                    sentiment=str(row["sentiment"]),
                    segment=str(row["segment"]),
                    created_at=created_dt,
                    embedding=emb,
                )
            )
        return results


def _parse_pgvector_text(raw: Any) -> list[float] | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned:
        return None
    try:
        return [float(part) for part in cleaned.split(",")]
    except ValueError:
        return None


class InMemoryFeedbackStore:
    """Offline store for M03 unit testing with exact workspace isolation and SQL parity."""

    def __init__(self) -> None:
        self._records: dict[str, list[FeedbackRecordItem]] = defaultdict(list)
        self._embeddings: dict[tuple[str, str], list[float]] = {}

    def seed_records(
        self,
        workspace_id: uuid.UUID,
        seeds: Sequence[FeedbackRecordSeed],
    ) -> None:
        ws_str = str(workspace_id)
        for s in seeds:
            tid = str(s.id)
            if s.embedding is not None:
                self._embeddings[(ws_str, tid)] = list(s.embedding)
            self._records[ws_str].append(
                FeedbackRecordItem(
                    id=tid,
                    subject=s.subject,
                    body=s.body,
                    excerpt=_make_excerpt(s.body),
                    category=s.category.strip().lower() or "general",
                    severity=s.severity.strip().lower() or "medium",
                    sentiment=(s.sentiment.strip().lower() if s.sentiment else "") or "unclassified",
                    segment=(s.segment.strip().lower() if s.segment else "") or "unavailable",
                    provenance=_normalize_provenance(s.provenance),
                    customer_id=str(s.customer_id) if s.customer_id is not None else None,
                    customer_name=s.customer_name,
                    external_id=s.external_id,
                    source_url=s.source_url,
                    source_ref=f"taskflow_support_tickets:{tid}",
                    created_at=s.created_at.isoformat(),
                )
            )

    def list_feedback(
        self,
        *,
        workspace_id: uuid.UUID,
        q: str | None = None,
        category: str | None = None,
        sentiment: str | None = None,
        segment: str | None = None,
        provenance: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> FeedbackListResponse:
        ws_str = str(workspace_id)
        q_clean = _normalize_filter(q)
        cat_clean = _normalize_filter(category)
        sent_clean = _normalize_filter(sentiment)
        seg_clean = _normalize_filter(segment)
        prov_clean = _normalize_filter(provenance)

        items = list(self._records.get(ws_str, []))
        if q_clean is not None:
            q_lower = q_clean.lower()
            items = [
                it
                for it in items
                if q_lower in it.subject.lower()
                or q_lower in it.body.lower()
                or (it.external_id is not None and q_lower in it.external_id.lower())
            ]
        if cat_clean is not None:
            items = [it for it in items if it.category.lower() == cat_clean.lower()]
        if sent_clean is not None:
            items = [it for it in items if it.sentiment.lower() == sent_clean.lower()]
        if seg_clean is not None:
            items = [it for it in items if it.segment.lower() == seg_clean.lower()]
        if prov_clean is not None:
            items = [it for it in items if it.provenance.lower() == prov_clean.lower()]

        items.sort(key=lambda it: (it.created_at, it.id), reverse=True)
        total_count = len(items)
        page = items[offset : offset + limit]
        return FeedbackListResponse(
            workspace_id=ws_str,
            items=page,
            total_count=total_count,
            limit=limit,
            offset=offset,
            has_more=(offset + len(page)) < total_count,
            applied_filters={
                "q": q_clean,
                "category": cat_clean,
                "sentiment": sent_clean,
                "segment": seg_clean,
                "provenance": prov_clean,
            },
        )

    @staticmethod
    def _bucketize(
        items: Sequence[FeedbackRecordItem],
        attr: str,
    ) -> list[FeedbackCountBucket]:
        counts: dict[str, int] = defaultdict(int)
        customers: dict[str, set[str]] = defaultdict(set)
        for it in items:
            label = str(getattr(it, attr)).lower()
            counts[label] += 1
            if it.customer_id is not None:
                customers[label].add(it.customer_id)
        buckets = [
            FeedbackCountBucket(
                label=label,
                record_count=counts[label],
                distinct_customer_count=len(customers[label]),
            )
            for label in counts
        ]
        buckets.sort(key=lambda b: (-b.record_count, b.label))
        return buckets

    def get_themes(
        self,
        *,
        workspace_id: uuid.UUID,
    ) -> FeedbackThemesResponse:
        ws_str = str(workspace_id)
        items = list(self._records.get(ws_str, []))
        distinct_custs = {it.customer_id for it in items if it.customer_id is not None}
        no_cust_count = sum(1 for it in items if it.customer_id is None)
        feature_reqs = [
            it for it in items if it.category.lower() in FEATURE_REQUEST_CATEGORIES
        ]
        feature_reqs.sort(key=lambda it: (it.created_at, it.id), reverse=True)
        return FeedbackThemesResponse(
            workspace_id=ws_str,
            total_records=len(items),
            distinct_customers=len(distinct_custs),
            records_without_customer_id=no_cust_count,
            by_category=self._bucketize(items, "category"),
            by_sentiment=self._bucketize(items, "sentiment"),
            by_segment=self._bucketize(items, "segment"),
            by_provenance=self._bucketize(items, "provenance"),
            top_feature_requests=feature_reqs[:10],
        )

    def list_records_for_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 300,
    ) -> list[FeedbackAnalysisRecord]:
        ws_str = str(workspace_id)
        items = list(self._records.get(ws_str, []))
        items.sort(key=lambda it: (it.created_at, it.id), reverse=True)
        out: list[FeedbackAnalysisRecord] = []
        for it in items[: max(1, min(500, limit))]:
            out.append(
                FeedbackAnalysisRecord(
                    id=it.id,
                    subject=it.subject,
                    body=it.body,
                    category=it.category,
                    sentiment=it.sentiment,
                    segment=it.segment,
                    created_at=datetime.fromisoformat(it.created_at),
                    embedding=self._embeddings.get((ws_str, it.id)),
                )
            )
        return out
