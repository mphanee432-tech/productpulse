"""POC-05 helper: restricted-role + Row Level Security (RLS) tenant-scoped execution."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

RLS_POC_ROLE = "productpulse_rls_poc"
REPO_ROOT = Path(__file__).resolve().parents[4]
RLS_POC_MIGRATION_PATH = REPO_ROOT / "supabase" / "migrations" / "0001_v0_rls_poc.sql"


def load_rls_poc_migration_sql() -> str:
    """Read the version-controlled idempotent V0 RLS POC SQL migration."""
    return RLS_POC_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_rls_poc_migration(database_url: str) -> None:
    """Apply the idempotent V0 RLS POC migration against the target PostgreSQL database.

    Uses `psycopg.ClientCursor` (simple query protocol) so multi-statement DDL
    scripts including `DO $$ ... END $$;` blocks execute without prepared-statement errors.
    """
    migration_sql = load_rls_poc_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


@contextmanager
def tenant_scoped_cursor(
    database_url: str,
    *,
    workspace_id: UUID | str | None,
) -> Iterator[psycopg.Cursor[dict[str, Any]]]:
    """Open a transaction scoped to `productpulse_rls_poc` and `app.current_workspace_id`.

    Uses `SET LOCAL ROLE` and parameterized `set_config('app.current_workspace_id', %s, true)`
    so tenant context is strictly transaction-scoped and zero SQL string interpolation occurs.
    When `workspace_id` is None, sets an empty string so RLS fails closed.
    """
    ws_value = str(workspace_id) if workspace_id is not None else ""
    with psycopg.connect(
        database_url,
        autocommit=False,
        prepare_threshold=0,
        row_factory=dict_row,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(f"SET LOCAL ROLE {RLS_POC_ROLE}")
            cur.execute("SET LOCAL search_path = public, extensions")
            cur.execute(
                "SELECT set_config('app.current_workspace_id', %s, true)",
                (ws_value,),
            )
            yield cur
        conn.commit()


def insert_tenant_record(
    database_url: str,
    *,
    acting_workspace_id: UUID | str | None,
    row_workspace_id: UUID | str,
    label: str,
) -> dict[str, Any]:
    """Insert a synthetic record under the restricted RLS role for `acting_workspace_id`."""
    with tenant_scoped_cursor(database_url, workspace_id=acting_workspace_id) as cur:
        cur.execute(
            """
            INSERT INTO public.poc_tenant_records (workspace_id, label)
            VALUES (%s::uuid, %s)
            RETURNING id, workspace_id, label, created_at
            """,
            (str(row_workspace_id), label),
        )
        row = cur.fetchone()
        assert row is not None
        return dict(row)


def list_tenant_records(
    database_url: str,
    *,
    acting_workspace_id: UUID | str | None,
) -> list[dict[str, Any]]:
    """List visible records under the restricted RLS role for `acting_workspace_id`."""
    with tenant_scoped_cursor(database_url, workspace_id=acting_workspace_id) as cur:
        cur.execute(
            """
            SELECT id, workspace_id, label, created_at
            FROM public.poc_tenant_records
            ORDER BY created_at ASC
            """
        )
        return [dict(r) for r in cur.fetchall()]


def get_tenant_record_by_id(
    database_url: str,
    *,
    acting_workspace_id: UUID | str | None,
    record_id: UUID | str,
) -> dict[str, Any] | None:
    """Attempt a direct ID lookup under the restricted RLS role (must fail closed cross-tenant)."""
    with tenant_scoped_cursor(database_url, workspace_id=acting_workspace_id) as cur:
        cur.execute(
            """
            SELECT id, workspace_id, label, created_at
            FROM public.poc_tenant_records
            WHERE id = %s::uuid
            """,
            (str(record_id),),
        )
        row = cur.fetchone()
        return dict(row) if row is not None else None


def delete_tenant_records_by_ids(
    database_url: str,
    *,
    acting_workspace_id: UUID | str,
    record_ids: list[UUID | str],
) -> int:
    """Clean up synthetic test rows for a specific workspace under the restricted RLS role."""
    if not record_ids:
        return 0
    with tenant_scoped_cursor(database_url, workspace_id=acting_workspace_id) as cur:
        cur.execute(
            """
            DELETE FROM public.poc_tenant_records
            WHERE id = ANY(%s::uuid[])
            """,
            ([str(rid) for rid in record_ids],),
        )
        return cur.rowcount
