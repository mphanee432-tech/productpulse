"""POC-10: Persisted investigation runs, ordered SSE event store, and wire formatting."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor

REPO_ROOT = Path(__file__).resolve().parents[4]
INVESTIGATION_EVENTS_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0004_v0_investigation_events.sql"
)


class RunEventRecord(BaseModel):
    """Single ordered event persisted for an investigation run."""

    sequence: int = Field(ge=1)
    event_type: str
    event_payload: dict[str, Any]
    created_at: str


class RunEventsSnapshot(BaseModel):
    """Replay snapshot returned by GET /investigations/{investigation_id}/events."""

    investigation_id: str
    workspace_id: str
    status: str
    events: list[RunEventRecord] = Field(default_factory=list)
    result_payload: dict[str, Any] | None = None


class RunEventStore(Protocol):
    """Persistence contract for investigation runs and ordered SSE events."""

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None: ...

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord: ...

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None: ...

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None: ...


def load_investigation_events_migration_sql() -> str:
    """Read the idempotent V0 POC-10 investigation_runs & run_events SQL migration."""
    return INVESTIGATION_EVENTS_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_investigation_events_migration(database_url: str) -> None:
    """Apply `0004_v0_investigation_events.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_investigation_events_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def format_sse_frame(sequence: int, event_type: str, payload: dict[str, Any]) -> str:
    """Serialize a typed Server-Sent Events frame (`id`, `event`, `data`)."""
    encoded = json.dumps(payload, separators=(", ", ": "), default=str)
    return f"id: {sequence}\nevent: {event_type}\ndata: {encoded}\n\n"


class PostgresRunEventStore:
    """RLS-scoped PostgreSQL store for `investigation_runs` and `run_events`."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.investigation_runs
                    (id, workspace_id, created_by, query, execution_mode, status)
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    str(investigation_id),
                    str(workspace_id),
                    str(created_by),
                    query,
                    execution_mode,
                    status,
                ),
            )

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord:
        now_iso = datetime.now(UTC).isoformat()
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                INSERT INTO public.run_events
                    (investigation_id, workspace_id, sequence, event_type, event_payload)
                VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb)
                ON CONFLICT (investigation_id, sequence) DO NOTHING
                """,
                (
                    str(investigation_id),
                    str(workspace_id),
                    sequence,
                    event_type,
                    json.dumps(event_payload, default=str),
                ),
            )
        return RunEventRecord(
            sequence=sequence,
            event_type=event_type,
            event_payload=event_payload,
            created_at=now_iso,
        )

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                UPDATE public.investigation_runs
                SET status = %s,
                    result_payload = %s::jsonb,
                    completed_at = now()
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (
                    status,
                    json.dumps(result_payload, default=str) if result_payload is not None else None,
                    str(investigation_id),
                    str(workspace_id),
                ),
            )

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, status, result_payload
                FROM public.investigation_runs
                WHERE id = %s::uuid AND workspace_id = %s::uuid
                """,
                (str(investigation_id), str(workspace_id)),
            )
            run_row = cur.fetchone()
            if run_row is None:
                return None

            cur.execute(
                """
                SELECT sequence, event_type, event_payload, created_at
                FROM public.run_events
                WHERE investigation_id = %s::uuid
                  AND workspace_id = %s::uuid
                  AND sequence > %s
                ORDER BY sequence ASC
                """,
                (str(investigation_id), str(workspace_id), after_sequence),
            )
            event_rows = cur.fetchall()

        events = [
            RunEventRecord(
                sequence=int(r["sequence"]),
                event_type=str(r["event_type"]),
                event_payload=dict(r["event_payload"]),
                created_at=r["created_at"].isoformat()
                if hasattr(r["created_at"], "isoformat")
                else str(r["created_at"]),
            )
            for r in event_rows
        ]
        raw_result = run_row.get("result_payload")
        return RunEventsSnapshot(
            investigation_id=str(run_row["id"]),
            workspace_id=str(run_row["workspace_id"]),
            status=str(run_row["status"]),
            events=events,
            result_payload=dict(raw_result) if isinstance(raw_result, dict) else None,
        )


class InMemoryRunEventStore:
    """In-memory tenant-scoped event store for fast offline unit tests."""

    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], dict[str, Any]] = {}
        self._events: dict[tuple[str, str], list[RunEventRecord]] = {}

    def create_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        query: str,
        execution_mode: str,
        status: str = "RUNNING",
    ) -> None:
        key = (str(workspace_id), str(investigation_id))
        self._runs[key] = {
            "id": str(investigation_id),
            "workspace_id": str(workspace_id),
            "created_by": str(created_by),
            "query": query,
            "execution_mode": execution_mode,
            "status": status,
            "result_payload": None,
        }
        self._events.setdefault(key, [])

    def append_event(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        sequence: int,
        event_type: str,
        event_payload: dict[str, Any],
    ) -> RunEventRecord:
        key = (str(workspace_id), str(investigation_id))
        record = RunEventRecord(
            sequence=sequence,
            event_type=event_type,
            event_payload=dict(event_payload),
            created_at=datetime.now(UTC).isoformat(),
        )
        bucket = self._events.setdefault(key, [])
        if not any(ev.sequence == sequence for ev in bucket):
            bucket.append(record)
            bucket.sort(key=lambda ev: ev.sequence)
        return record

    def complete_run(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status: str,
        result_payload: dict[str, Any] | None = None,
    ) -> None:
        key = (str(workspace_id), str(investigation_id))
        if key in self._runs:
            self._runs[key]["status"] = status
            self._runs[key]["result_payload"] = (
                dict(result_payload) if result_payload is not None else None
            )

    def get_events_after(
        self,
        *,
        investigation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        after_sequence: int = 0,
    ) -> RunEventsSnapshot | None:
        key = (str(workspace_id), str(investigation_id))
        run = self._runs.get(key)
        if run is None:
            return None
        events = [ev for ev in self._events.get(key, []) if ev.sequence > after_sequence]
        return RunEventsSnapshot(
            investigation_id=run["id"],
            workspace_id=run["workspace_id"],
            status=run["status"],
            events=events,
            result_payload=run["result_payload"],
        )
