"""V1-S1B (M02): RLS-safe Data Sources, Ingestion Jobs, and Feedback persistence store."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor
from app.seed.taskflow_seed import format_pgvector

SourceType = Literal["csv_upload", "github_issues", "synthetic_seed"]
ProvenanceType = Literal["synthetic", "real_world", "customer_uploaded"]
JobStatus = Literal["RUNNING", "COMPLETED", "PARTIAL", "FAILED"]

INGESTED_DATASET_VERSION = "ingested_v1"

REPO_ROOT = Path(__file__).resolve().parents[4]
DATA_INGESTION_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0006_v1_data_ingestion.sql"
)
FEEDBACK_SOURCE_METADATA_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0013_v1_feedback_source_metadata.sql"
)


class IngestionErrorItem(BaseModel):
    """Structured row-level or job-level validation/ingestion error."""

    row_number: int | None = None
    field: str
    message: str


class IngestionJobRecord(BaseModel):
    """Persisted bounded ingestion job summary."""

    id: str
    workspace_id: str
    source_id: str
    triggered_by: str
    status: JobStatus
    total_records: int
    imported_count: int
    duplicate_count: int
    rejected_count: int
    errors: list[IngestionErrorItem] = Field(default_factory=list)
    started_at: str
    completed_at: str | None = None


class DataSourceRecord(BaseModel):
    """Persisted workspace data source with optional latest ingestion job."""

    id: str
    workspace_id: str
    source_type: SourceType
    name: str
    config: dict[str, Any] = Field(default_factory=dict)
    provenance: ProvenanceType
    status: str = "active"
    created_by: str
    created_at: str
    last_synced_at: str | None = None
    latest_job: IngestionJobRecord | None = None


class IngestedFeedbackRecord(BaseModel):
    """Normalized feedback record ready for deduplicated Hybrid RAG storage."""

    external_id: str
    title: str
    body: str
    category: str = "general"
    severity: str = "medium"
    sentiment: str | None = None
    customer_segment: str | None = None
    source_url: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    provenance: ProvenanceType = "customer_uploaded"
    embedding: list[float] | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)


class BackfillCursorError(ValueError):
    """Raised when an embedding backfill pagination cursor is malformed."""


class BackfillInProgressError(RuntimeError):
    """Raised when another embedding backfill is already active for the same workspace."""


def format_backfill_cursor(created_at: datetime, ticket_id: str) -> str:
    """Encode a deterministic `(created_at, id)` keyset pagination cursor."""
    ts = created_at.astimezone(UTC) if created_at.tzinfo is not None else created_at.replace(tzinfo=UTC)
    return f"{ts.isoformat()}|{ticket_id}"


def parse_backfill_cursor(cursor: str) -> tuple[datetime, str]:
    """Decode and validate a keyset pagination cursor `(created_at, ticket_id)`."""
    raw = cursor.strip()
    parts = raw.split("|")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise BackfillCursorError("Invalid backfill cursor format.")
    ts_str, id_str = parts
    try:
        parsed_ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if parsed_ts.tzinfo is None:
            parsed_ts = parsed_ts.replace(tzinfo=UTC)
        parsed_id = str(uuid.UUID(id_str))
    except ValueError as exc:
        raise BackfillCursorError("Invalid backfill cursor timestamp or record ID.") from exc
    return (parsed_ts, parsed_id)


def _backfill_lock_key(workspace_id: uuid.UUID) -> int:
    """Derive a dedicated 64-bit PostgreSQL advisory lock key for workspace embedding backfill."""
    digest = hashlib.sha256(f"embedding_backfill:{workspace_id}".encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


class EmbeddingBackfillCandidate(BaseModel):
    """Workspace-scoped feedback ticket selected for embedding backfill or regeneration."""

    id: str
    title: str
    body: str
    created_at: datetime
    source_metadata: dict[str, Any] = Field(default_factory=dict)


class IngestionStore(Protocol):
    """Persistence contract for M02 data sources, ingestion jobs, and feedback records."""

    def list_sources(self, *, workspace_id: uuid.UUID) -> list[DataSourceRecord]: ...

    def get_or_create_source(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: SourceType,
        name: str,
        config: dict[str, Any],
        provenance: ProvenanceType,
        created_by: uuid.UUID,
    ) -> DataSourceRecord: ...

    def create_job(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        triggered_by: uuid.UUID,
        total_records: int,
    ) -> IngestionJobRecord: ...

    def get_existing_external_ids(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        external_ids: Sequence[str],
    ) -> set[str]: ...

    def insert_feedback_records(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        dataset_version: str,
        records: Sequence[IngestedFeedbackRecord],
    ) -> tuple[int, int]: ...

    def complete_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        source_id: uuid.UUID,
        status: JobStatus,
        total_records: int,
        imported_count: int,
        duplicate_count: int,
        rejected_count: int,
        errors: Sequence[IngestionErrorItem],
    ) -> IngestionJobRecord: ...

    def list_jobs(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 50,
    ) -> list[IngestionJobRecord]: ...

    def get_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJobRecord | None: ...

    def list_tickets_for_embedding_backfill(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 100,
        force_reembed: bool = False,
        after_cursor: tuple[datetime, str] | None = None,
    ) -> tuple[list[EmbeddingBackfillCandidate], int, str | None]: ...

    def update_ticket_embeddings(
        self,
        *,
        workspace_id: uuid.UUID,
        updates: Sequence[tuple[str, list[float]]],
    ) -> int: ...

    @contextmanager
    def workspace_backfill_lock(self, *, workspace_id: uuid.UUID) -> Iterator[None]: ...


def load_data_ingestion_migration_sql() -> str:
    """Read the idempotent V1-S1B M02 data ingestion SQL migration."""
    return DATA_INGESTION_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_data_ingestion_migration(database_url: str) -> None:
    """Apply `0006_v1_data_ingestion.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_data_ingestion_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def load_feedback_source_metadata_migration_sql() -> str:
    """Read the idempotent `0013_v1_feedback_source_metadata.sql` additive JSONB migration."""
    return FEEDBACK_SOURCE_METADATA_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_feedback_source_metadata_migration(database_url: str) -> None:
    """Apply `0013_v1_feedback_source_metadata.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_feedback_source_metadata_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


def _iso_opt(val: Any) -> str | None:
    if val is None:
        return None
    return _iso(val)


def _parse_errors(raw: Any) -> list[IngestionErrorItem]:
    if not raw:
        return []
    items = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(items, list):
        return []
    return [IngestionErrorItem.model_validate(item) for item in items]


def _row_to_job(row: dict[str, Any]) -> IngestionJobRecord:
    return IngestionJobRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        source_id=str(row["source_id"]),
        triggered_by=str(row["triggered_by"]),
        status=row["status"],
        total_records=int(row["total_records"]),
        imported_count=int(row["imported_count"]),
        duplicate_count=int(row["duplicate_count"]),
        rejected_count=int(row["rejected_count"]),
        errors=_parse_errors(row.get("errors")),
        started_at=_iso(row["started_at"]),
        completed_at=_iso_opt(row.get("completed_at")),
    )


def _row_to_source(
    row: dict[str, Any],
    latest_job: IngestionJobRecord | None = None,
) -> DataSourceRecord:
    raw_cfg = row.get("config") or {}
    cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else dict(raw_cfg)
    return DataSourceRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        source_type=row["source_type"],
        name=str(row["name"]),
        config=cfg,
        provenance=row["provenance"],
        status=str(row.get("status") or "active"),
        created_by=str(row["created_by"]),
        created_at=_iso(row["created_at"]),
        last_synced_at=_iso_opt(row.get("last_synced_at")),
        latest_job=latest_job,
    )


class PostgresIngestionStore:
    """RLS-enforced PostgreSQL store for M02 ingestion under `productpulse_rls_poc`."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_sources(self, *, workspace_id: uuid.UUID) -> list[DataSourceRecord]:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, source_type, name, config, provenance,
                       status, created_by, created_at, last_synced_at
                FROM public.data_sources
                WHERE workspace_id = %s::uuid
                ORDER BY created_at DESC
                """,
                (ws_str,),
            )
            source_rows = [dict(r) for r in cur.fetchall()]
            if not source_rows:
                return []

            cur.execute(
                """
                SELECT DISTINCT ON (source_id)
                       id, workspace_id, source_id, triggered_by, status,
                       total_records, imported_count, duplicate_count, rejected_count,
                       errors, started_at, completed_at
                FROM public.ingestion_jobs
                WHERE workspace_id = %s::uuid
                ORDER BY source_id, started_at DESC
                """,
                (ws_str,),
            )
            latest_by_source = {
                str(r["source_id"]): _row_to_job(dict(r)) for r in cur.fetchall()
            }

        return [
            _row_to_source(row, latest_job=latest_by_source.get(str(row["id"])))
            for row in source_rows
        ]

    def get_or_create_source(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: SourceType,
        name: str,
        config: dict[str, Any],
        provenance: ProvenanceType,
        created_by: uuid.UUID,
    ) -> DataSourceRecord:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                SELECT id, workspace_id, source_type, name, config, provenance,
                       status, created_by, created_at, last_synced_at
                FROM public.data_sources
                WHERE workspace_id = %s::uuid
                  AND source_type = %s
                  AND name = %s
                LIMIT 1
                """,
                (ws_str, source_type, name),
            )
            existing = cur.fetchone()
            if existing is not None:
                return _row_to_source(dict(existing))

            source_id = uuid.uuid4()
            cur.execute(
                """
                INSERT INTO public.data_sources (
                    id, workspace_id, source_type, name, config, provenance,
                    status, created_by
                )
                VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb, %s, 'active', %s::uuid)
                RETURNING id, workspace_id, source_type, name, config, provenance,
                          status, created_by, created_at, last_synced_at
                """,
                (
                    str(source_id),
                    ws_str,
                    source_type,
                    name,
                    json.dumps(config),
                    provenance,
                    str(created_by),
                ),
            )
            created = cur.fetchone()
            assert created is not None
            return _row_to_source(dict(created))

    def create_job(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        triggered_by: uuid.UUID,
        total_records: int,
    ) -> IngestionJobRecord:
        ws_str = str(workspace_id)
        job_id = uuid.uuid4()
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                INSERT INTO public.ingestion_jobs (
                    id, workspace_id, source_id, triggered_by, status, total_records
                )
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s::uuid, 'RUNNING', %s)
                RETURNING id, workspace_id, source_id, triggered_by, status,
                          total_records, imported_count, duplicate_count, rejected_count,
                          errors, started_at, completed_at
                """,
                (str(job_id), ws_str, str(source_id), str(triggered_by), total_records),
            )
            row = cur.fetchone()
            assert row is not None
            return _row_to_job(dict(row))

    def get_existing_external_ids(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        external_ids: Sequence[str],
    ) -> set[str]:
        if not external_ids:
            return set()
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT external_id
                FROM public.taskflow_support_tickets
                WHERE workspace_id = %s::uuid
                  AND source_id = %s::uuid
                  AND external_id = ANY(%s)
                """,
                (ws_str, str(source_id), list(external_ids)),
            )
            return {str(r["external_id"]) for r in cur.fetchall() if r.get("external_id")}

    def insert_feedback_records(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        dataset_version: str,
        records: Sequence[IngestedFeedbackRecord],
    ) -> tuple[int, int]:
        if not records:
            return (0, 0)
        ws_str = str(workspace_id)
        src_str = str(source_id)
        imported = 0
        duplicates = 0
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            for rec in records:
                vec_literal = format_pgvector(rec.embedding) if rec.embedding is not None else None
                is_title_only = bool(rec.source_metadata.get("title_only")) or (
                    rec.body.strip() == "[No issue description provided — title-only GitHub issue]"
                )
                fts_body = "" if is_title_only else rec.body
                metadata_json = json.dumps(rec.source_metadata or {})
                cur.execute(
                    """
                    INSERT INTO public.taskflow_support_tickets (
                        id, workspace_id, dataset_version, customer_id,
                        subject, body, category, severity, created_at,
                        search_vector, embedding,
                        source_id, external_id, source_url, provenance,
                        customer_segment, sentiment, source_metadata
                    )
                    VALUES (
                        %s::uuid, %s::uuid, %s, NULL,
                        %s, %s, %s, %s, %s,
                        to_tsvector('english', coalesce(%s, '') || ' ' || coalesce(%s, '')),
                        %s::vector,
                        %s::uuid, %s, %s, %s,
                        %s, %s, %s::jsonb
                    )
                    ON CONFLICT (workspace_id, source_id, external_id)
                    WHERE external_id IS NOT NULL
                    DO NOTHING
                    RETURNING id
                    """,
                    (
                        str(uuid.uuid4()),
                        ws_str,
                        dataset_version,
                        rec.title,
                        rec.body,
                        rec.category,
                        rec.severity,
                        rec.created_at,
                        rec.title,
                        fts_body,
                        vec_literal,
                        src_str,
                        rec.external_id,
                        rec.source_url,
                        rec.provenance,
                        rec.customer_segment,
                        rec.sentiment,
                        metadata_json,
                    ),
                )
                if cur.fetchone() is not None:
                    imported += 1
                else:
                    duplicates += 1
        return (imported, duplicates)

    def complete_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        source_id: uuid.UUID,
        status: JobStatus,
        total_records: int,
        imported_count: int,
        duplicate_count: int,
        rejected_count: int,
        errors: Sequence[IngestionErrorItem],
    ) -> IngestionJobRecord:
        ws_str = str(workspace_id)
        errors_json = json.dumps([e.model_dump() for e in errors])
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                UPDATE public.ingestion_jobs
                SET status = %s,
                    total_records = %s,
                    imported_count = %s,
                    duplicate_count = %s,
                    rejected_count = %s,
                    errors = %s::jsonb,
                    completed_at = now()
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id, workspace_id, source_id, triggered_by, status,
                          total_records, imported_count, duplicate_count, rejected_count,
                          errors, started_at, completed_at
                """,
                (
                    status,
                    total_records,
                    imported_count,
                    duplicate_count,
                    rejected_count,
                    errors_json,
                    ws_str,
                    str(job_id),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            cur.execute(
                """
                UPDATE public.data_sources
                SET last_synced_at = now()
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                """,
                (ws_str, str(source_id)),
            )
            return _row_to_job(dict(row))

    def list_jobs(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 50,
    ) -> list[IngestionJobRecord]:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, source_id, triggered_by, status,
                       total_records, imported_count, duplicate_count, rejected_count,
                       errors, started_at, completed_at
                FROM public.ingestion_jobs
                WHERE workspace_id = %s::uuid
                ORDER BY started_at DESC
                LIMIT %s
                """,
                (ws_str, limit),
            )
            return [_row_to_job(dict(r)) for r in cur.fetchall()]

    def get_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJobRecord | None:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, source_id, triggered_by, status,
                       total_records, imported_count, duplicate_count, rejected_count,
                       errors, started_at, completed_at
                FROM public.ingestion_jobs
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                """,
                (ws_str, str(job_id)),
            )
            row = cur.fetchone()
            return _row_to_job(dict(row)) if row is not None else None

    def list_tickets_for_embedding_backfill(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 100,
        force_reembed: bool = False,
        after_cursor: tuple[datetime, str] | None = None,
    ) -> tuple[list[EmbeddingBackfillCandidate], int, str | None]:
        ws_str = str(workspace_id)
        bounded_limit = max(1, min(limit, 500))
        fetch_limit = bounded_limit + 1
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            if force_reembed:
                cur.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM public.taskflow_support_tickets
                    WHERE workspace_id = %s::uuid
                    """,
                    (ws_str,),
                )
                count_row = cur.fetchone()
                total_matching = int(count_row["cnt"]) if count_row is not None else 0
                if after_cursor is not None:
                    cur.execute(
                        """
                        SELECT id, subject, body, created_at,
                               COALESCE(source_metadata, '{}'::jsonb) AS source_metadata
                        FROM public.taskflow_support_tickets
                        WHERE workspace_id = %s::uuid
                          AND (created_at, id) > (%s::timestamptz, %s::uuid)
                        ORDER BY created_at ASC, id ASC
                        LIMIT %s
                        """,
                        (ws_str, after_cursor[0], after_cursor[1], fetch_limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, subject, body, created_at,
                               COALESCE(source_metadata, '{}'::jsonb) AS source_metadata
                        FROM public.taskflow_support_tickets
                        WHERE workspace_id = %s::uuid
                        ORDER BY created_at ASC, id ASC
                        LIMIT %s
                        """,
                        (ws_str, fetch_limit),
                    )
            else:
                cur.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM public.taskflow_support_tickets
                    WHERE workspace_id = %s::uuid
                      AND embedding IS NULL
                    """,
                    (ws_str,),
                )
                count_row = cur.fetchone()
                total_matching = int(count_row["cnt"]) if count_row is not None else 0
                if after_cursor is not None:
                    cur.execute(
                        """
                        SELECT id, subject, body, created_at,
                               COALESCE(source_metadata, '{}'::jsonb) AS source_metadata
                        FROM public.taskflow_support_tickets
                        WHERE workspace_id = %s::uuid
                          AND embedding IS NULL
                          AND (created_at, id) > (%s::timestamptz, %s::uuid)
                        ORDER BY created_at ASC, id ASC
                        LIMIT %s
                        """,
                        (ws_str, after_cursor[0], after_cursor[1], fetch_limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, subject, body, created_at,
                               COALESCE(source_metadata, '{}'::jsonb) AS source_metadata
                        FROM public.taskflow_support_tickets
                        WHERE workspace_id = %s::uuid
                          AND embedding IS NULL
                        ORDER BY created_at ASC, id ASC
                        LIMIT %s
                        """,
                        (ws_str, fetch_limit),
                    )
            rows = cur.fetchall()
        has_more = len(rows) > bounded_limit
        page_rows = rows[:bounded_limit]
        candidates = [
            EmbeddingBackfillCandidate(
                id=str(r["id"]),
                title=str(r["subject"] or ""),
                body=str(r["body"] or ""),
                created_at=(
                    r["created_at"]
                    if isinstance(r["created_at"], datetime)
                    else datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
                ),
                source_metadata=(
                    json.loads(r["source_metadata"])
                    if isinstance(r.get("source_metadata"), str)
                    else dict(r.get("source_metadata") or {})
                ),
            )
            for r in page_rows
        ]
        next_cursor = (
            format_backfill_cursor(candidates[-1].created_at, candidates[-1].id)
            if has_more and candidates
            else None
        )
        return (candidates, total_matching, next_cursor)

    def update_ticket_embeddings(
        self,
        *,
        workspace_id: uuid.UUID,
        updates: Sequence[tuple[str, list[float]]],
    ) -> int:
        if not updates:
            return 0
        ws_str = str(workspace_id)
        updated = 0
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            for ticket_id, vec in updates:
                vec_literal = format_pgvector(vec)
                cur.execute(
                    """
                    UPDATE public.taskflow_support_tickets
                    SET embedding = %s::vector
                    WHERE workspace_id = %s::uuid
                      AND id = %s::uuid
                    """,
                    (vec_literal, ws_str, ticket_id),
                )
                updated += cur.rowcount
        return updated

    @contextmanager
    def workspace_backfill_lock(self, *, workspace_id: uuid.UUID) -> Iterator[None]:
        """Acquire a non-blocking session-level PostgreSQL advisory lock (zero open txn).

        Coordinates across multiple backend instances without holding a long-running
        database transaction open while external Gemini embedding HTTP requests run.
        """
        lock_key = _backfill_lock_key(workspace_id)
        with psycopg.connect(self._database_url, autocommit=True, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(%s)", (lock_key,))
                row = cur.fetchone()
                acquired = bool(row[0]) if row is not None else False
            if not acquired:
                raise BackfillInProgressError(
                    "An embedding backfill is already in progress for this workspace."
                )
            try:
                yield
            finally:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))


class InMemoryIngestionStore:
    """Thread-safe offline store for M02 unit testing with exact workspace isolation."""

    def __init__(self) -> None:
        self._sources: dict[str, DataSourceRecord] = {}
        self._jobs: dict[str, IngestionJobRecord] = {}
        self._feedback: dict[tuple[str, str, str], IngestedFeedbackRecord] = {}
        self._feedback_ids: dict[tuple[str, str, str], str] = {}
        self._backfill_locks_guard = threading.Lock()
        self._backfill_locks: dict[str, threading.Lock] = {}

    def list_sources(self, *, workspace_id: uuid.UUID) -> list[DataSourceRecord]:
        ws_str = str(workspace_id)
        sources = [s for s in self._sources.values() if s.workspace_id == ws_str]
        sources.sort(key=lambda s: s.created_at, reverse=True)
        jobs = self.list_jobs(workspace_id=workspace_id, limit=200)
        latest_by_source: dict[str, IngestionJobRecord] = {}
        for job in jobs:
            latest_by_source.setdefault(job.source_id, job)
        return [
            s.model_copy(update={"latest_job": latest_by_source.get(s.id)})
            for s in sources
        ]

    def get_or_create_source(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: SourceType,
        name: str,
        config: dict[str, Any],
        provenance: ProvenanceType,
        created_by: uuid.UUID,
    ) -> DataSourceRecord:
        ws_str = str(workspace_id)
        for existing in self._sources.values():
            if (
                existing.workspace_id == ws_str
                and existing.source_type == source_type
                and existing.name == name
            ):
                return existing
        now_iso = datetime.now(UTC).isoformat()
        rec = DataSourceRecord(
            id=str(uuid.uuid4()),
            workspace_id=ws_str,
            source_type=source_type,
            name=name,
            config=dict(config),
            provenance=provenance,
            status="active",
            created_by=str(created_by),
            created_at=now_iso,
            last_synced_at=None,
        )
        self._sources[rec.id] = rec
        return rec

    def create_job(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        triggered_by: uuid.UUID,
        total_records: int,
    ) -> IngestionJobRecord:
        now_iso = datetime.now(UTC).isoformat()
        job = IngestionJobRecord(
            id=str(uuid.uuid4()),
            workspace_id=str(workspace_id),
            source_id=str(source_id),
            triggered_by=str(triggered_by),
            status="RUNNING",
            total_records=total_records,
            imported_count=0,
            duplicate_count=0,
            rejected_count=0,
            errors=[],
            started_at=now_iso,
            completed_at=None,
        )
        self._jobs[job.id] = job
        return job

    def get_existing_external_ids(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        external_ids: Sequence[str],
    ) -> set[str]:
        ws_str = str(workspace_id)
        src_str = str(source_id)
        return {
            ext_id
            for ext_id in external_ids
            if (ws_str, src_str, ext_id) in self._feedback
        }

    def insert_feedback_records(
        self,
        *,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        dataset_version: str,
        records: Sequence[IngestedFeedbackRecord],
    ) -> tuple[int, int]:
        del dataset_version
        ws_str = str(workspace_id)
        src_str = str(source_id)
        imported = 0
        duplicates = 0
        for rec in records:
            key = (ws_str, src_str, rec.external_id)
            if key in self._feedback:
                duplicates += 1
            else:
                self._feedback[key] = rec
                self._feedback_ids[key] = str(uuid.uuid4())
                imported += 1
        return (imported, duplicates)

    def complete_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        source_id: uuid.UUID,
        status: JobStatus,
        total_records: int,
        imported_count: int,
        duplicate_count: int,
        rejected_count: int,
        errors: Sequence[IngestionErrorItem],
    ) -> IngestionJobRecord:
        now_iso = datetime.now(UTC).isoformat()
        existing = self._jobs[str(job_id)]
        assert existing.workspace_id == str(workspace_id)
        updated = existing.model_copy(
            update={
                "status": status,
                "total_records": total_records,
                "imported_count": imported_count,
                "duplicate_count": duplicate_count,
                "rejected_count": rejected_count,
                "errors": list(errors),
                "completed_at": now_iso,
            }
        )
        self._jobs[updated.id] = updated
        src = self._sources.get(str(source_id))
        if src is not None:
            self._sources[src.id] = src.model_copy(update={"last_synced_at": now_iso})
        return updated

    def list_jobs(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 50,
    ) -> list[IngestionJobRecord]:
        ws_str = str(workspace_id)
        jobs = [j for j in self._jobs.values() if j.workspace_id == ws_str]
        jobs.sort(key=lambda j: j.started_at, reverse=True)
        return jobs[:limit]

    def get_job(
        self,
        *,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> IngestionJobRecord | None:
        job = self._jobs.get(str(job_id))
        if job is None or job.workspace_id != str(workspace_id):
            return None
        return job

    def search_feedback(
        self,
        *,
        workspace_id: uuid.UUID,
        query: str,
        top_k: int = 10,
    ) -> list[IngestedFeedbackRecord]:
        """Simple offline workspace-scoped lexical helper for unit tests."""
        ws_str = str(workspace_id)
        tokens = [t.lower() for t in query.split() if t.strip()]
        hits: list[IngestedFeedbackRecord] = []
        for (rec_ws, _src, _ext), rec in self._feedback.items():
            if rec_ws != ws_str:
                continue
            haystack = f"{rec.title} {rec.body}".lower()
            if all(tok in haystack for tok in tokens):
                hits.append(rec)
        return hits[:top_k]

    def list_tickets_for_embedding_backfill(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 100,
        force_reembed: bool = False,
        after_cursor: tuple[datetime, str] | None = None,
    ) -> tuple[list[EmbeddingBackfillCandidate], int, str | None]:
        ws_str = str(workspace_id)
        bounded_limit = max(1, min(limit, 500))
        all_matching: list[EmbeddingBackfillCandidate] = []
        for key, rec in self._feedback.items():
            rec_ws, _src, _ext = key
            if rec_ws != ws_str:
                continue
            if not force_reembed and rec.embedding is not None:
                continue
            ticket_id = self._feedback_ids.setdefault(key, str(uuid.uuid4()))
            ts = (
                rec.created_at.astimezone(UTC)
                if rec.created_at.tzinfo is not None
                else rec.created_at.replace(tzinfo=UTC)
            )
            all_matching.append(
                EmbeddingBackfillCandidate(
                    id=ticket_id,
                    title=rec.title,
                    body=rec.body,
                    created_at=ts,
                    source_metadata=dict(rec.source_metadata or {}),
                )
            )
        all_matching.sort(key=lambda c: (c.created_at, c.id))
        total_matching = len(all_matching)
        if after_cursor is not None:
            cursor_ts, cursor_id = after_cursor
            filtered = [
                c for c in all_matching if (c.created_at, c.id) > (cursor_ts, cursor_id)
            ]
        else:
            filtered = all_matching
        has_more = len(filtered) > bounded_limit
        page = filtered[:bounded_limit]
        next_cursor = (
            format_backfill_cursor(page[-1].created_at, page[-1].id)
            if has_more and page
            else None
        )
        return (page, total_matching, next_cursor)

    def update_ticket_embeddings(
        self,
        *,
        workspace_id: uuid.UUID,
        updates: Sequence[tuple[str, list[float]]],
    ) -> int:
        ws_str = str(workspace_id)
        id_to_key = {
            tid: key
            for key, tid in self._feedback_ids.items()
            if key[0] == ws_str
        }
        updated = 0
        for ticket_id, vec in updates:
            key = id_to_key.get(ticket_id)
            if key is None or key not in self._feedback:
                continue
            self._feedback[key] = self._feedback[key].model_copy(update={"embedding": list(vec)})
            updated += 1
        return updated

    @contextmanager
    def workspace_backfill_lock(self, *, workspace_id: uuid.UUID) -> Iterator[None]:
        ws_str = str(workspace_id)
        with self._backfill_locks_guard:
            lock = self._backfill_locks.setdefault(ws_str, threading.Lock())
        if not lock.acquire(blocking=False):
            raise BackfillInProgressError(
                "An embedding backfill is already in progress for this workspace."
            )
        try:
            yield
        finally:
            lock.release()
