"""V1 M01: RLS-safe Workspace & Membership persistence store."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.core.auth import WorkspaceRole
from app.db.rls_poc import RLS_POC_ROLE, tenant_scoped_cursor

WorkspaceType = Literal["synthetic", "real_world"]

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKSPACE_LISTING_RLS_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0005_v1_workspace_listing_rls.sql"
)


class WorkspaceRecord(BaseModel):
    """Workspace metadata paired with the authenticated user's active RBAC role."""

    id: str
    name: str
    workspace_type: WorkspaceType
    role: WorkspaceRole
    created_at: str


class WorkspaceStore(Protocol):
    """Persistence contract for V1 M01 workspace listing, creation, and detail lookup."""

    def list_for_user(self, *, user_id: uuid.UUID) -> list[WorkspaceRecord]: ...

    def create_workspace(
        self,
        *,
        creator_user_id: uuid.UUID,
        name: str,
        workspace_type: WorkspaceType,
    ) -> WorkspaceRecord: ...

    def get_workspace(
        self,
        *,
        workspace_id: uuid.UUID,
        role: WorkspaceRole,
    ) -> WorkspaceRecord | None: ...


def load_workspace_listing_rls_migration_sql() -> str:
    """Read the idempotent V1 M01 user-scoped workspace listing RLS migration."""
    return WORKSPACE_LISTING_RLS_MIGRATION_PATH.read_text(encoding="utf-8")


def apply_workspace_listing_rls_migration(database_url: str) -> None:
    """Apply `0005_v1_workspace_listing_rls.sql` using `psycopg.ClientCursor`."""
    migration_sql = load_workspace_listing_rls_migration_sql()
    with psycopg.connect(
        database_url,
        autocommit=True,
        cursor_factory=psycopg.ClientCursor,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(migration_sql)


def _normalize_workspace_type(raw: str) -> WorkspaceType:
    return "real_world" if raw == "real_world" else "synthetic"


class PostgresWorkspaceStore:
    """RLS-enforced PostgreSQL store for workspaces and memberships under `productpulse_rls_poc`."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_for_user(self, *, user_id: uuid.UUID) -> list[WorkspaceRecord]:
        """List all workspaces where `user_id` has active membership under fail-closed RLS.

        Sets `SET LOCAL ROLE productpulse_rls_poc`, `SET TRANSACTION READ ONLY`, and
        parameterized `set_config('app.current_user_id', %s, true)` so PostgreSQL RLS
        policies (`workspace_memberships_user_self_read` & `workspaces_member_read`)
        enforce zero cross-user leakage at the database layer.
        """
        user_str = str(user_id)
        with psycopg.connect(
            self._database_url,
            autocommit=False,
            prepare_threshold=0,
            row_factory=dict_row,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL ROLE {RLS_POC_ROLE}")
                cur.execute("SET LOCAL search_path = public, extensions")
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(
                    "SELECT set_config('app.current_user_id', %s, true)",
                    (user_str,),
                )
                cur.execute(
                    """
                    SELECT w.id, w.name, w.workspace_type, m.role, w.created_at
                    FROM public.workspaces w
                    JOIN public.workspace_memberships m
                      ON m.workspace_id = w.id
                    WHERE m.user_id = %s::uuid
                      AND m.status = 'active'
                    ORDER BY w.created_at ASC
                    """,
                    (user_str,),
                )
                rows = cur.fetchall()
            conn.commit()

        return [
            WorkspaceRecord(
                id=str(row["id"]),
                name=str(row["name"]),
                workspace_type=_normalize_workspace_type(str(row["workspace_type"])),
                role=row["role"],
                created_at=row["created_at"].isoformat()
                if hasattr(row["created_at"], "isoformat")
                else str(row["created_at"]),
            )
            for row in rows
        ]

    def create_workspace(
        self,
        *,
        creator_user_id: uuid.UUID,
        name: str,
        workspace_type: WorkspaceType,
    ) -> WorkspaceRecord:
        """Atomically create a workspace and enroll creator as `admin` inside `tenant_scoped_cursor`."""
        ws_id = uuid.uuid4()
        ws_str = str(ws_id)
        user_str = str(creator_user_id)

        with tenant_scoped_cursor(self._database_url, workspace_id=ws_id) as cur:
            cur.execute(
                """
                INSERT INTO public.workspaces (id, name, workspace_type)
                VALUES (%s::uuid, %s, %s)
                RETURNING id, name, workspace_type, created_at
                """,
                (ws_str, name, workspace_type),
            )
            row = cur.fetchone()
            assert row is not None
            cur.execute(
                """
                INSERT INTO public.workspace_memberships (workspace_id, user_id, role, status)
                VALUES (%s::uuid, %s::uuid, 'admin', 'active')
                """,
                (ws_str, user_str),
            )

        return WorkspaceRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            workspace_type=_normalize_workspace_type(str(row["workspace_type"])),
            role="admin",
            created_at=row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat")
            else str(row["created_at"]),
        )

    def get_workspace(
        self,
        *,
        workspace_id: uuid.UUID,
        role: WorkspaceRole,
    ) -> WorkspaceRecord | None:
        """Fetch workspace details inside `tenant_scoped_cursor` after membership verification."""
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, name, workspace_type, created_at
                FROM public.workspaces
                WHERE id = %s::uuid
                """,
                (str(workspace_id),),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return WorkspaceRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            workspace_type=_normalize_workspace_type(str(row["workspace_type"])),
            role=role,
            created_at=row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat")
            else str(row["created_at"]),
        )


class InMemoryWorkspaceStore:
    """In-memory workspace + membership store for fast offline unit tests."""

    def __init__(self) -> None:
        self._workspaces: dict[str, dict[str, str]] = {}
        self._memberships: dict[tuple[str, str], WorkspaceRole] = {}

    def seed_membership(
        self,
        *,
        workspace_id: uuid.UUID,
        name: str,
        workspace_type: WorkspaceType,
        user_id: uuid.UUID,
        role: WorkspaceRole,
    ) -> WorkspaceRecord:
        ws_str = str(workspace_id)
        now_iso = datetime.now(UTC).isoformat()
        self._workspaces.setdefault(
            ws_str,
            {
                "id": ws_str,
                "name": name,
                "workspace_type": workspace_type,
                "created_at": now_iso,
            },
        )
        self._memberships[(ws_str, str(user_id))] = role
        ws = self._workspaces[ws_str]
        return WorkspaceRecord(
            id=ws["id"],
            name=ws["name"],
            workspace_type=_normalize_workspace_type(ws["workspace_type"]),
            role=role,
            created_at=ws["created_at"],
        )

    def get_active_role(
        self,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> WorkspaceRole | None:
        return self._memberships.get((str(workspace_id), str(user_id)))

    def list_for_user(self, *, user_id: uuid.UUID) -> list[WorkspaceRecord]:
        user_str = str(user_id)
        records: list[WorkspaceRecord] = []
        for (ws_str, mem_user), role in self._memberships.items():
            if mem_user != user_str:
                continue
            ws = self._workspaces.get(ws_str)
            if ws is not None:
                records.append(
                    WorkspaceRecord(
                        id=ws["id"],
                        name=ws["name"],
                        workspace_type=_normalize_workspace_type(ws["workspace_type"]),
                        role=role,
                        created_at=ws["created_at"],
                    )
                )
        return records

    def create_workspace(
        self,
        *,
        creator_user_id: uuid.UUID,
        name: str,
        workspace_type: WorkspaceType,
    ) -> WorkspaceRecord:
        return self.seed_membership(
            workspace_id=uuid.uuid4(),
            name=name,
            workspace_type=workspace_type,
            user_id=creator_user_id,
            role="admin",
        )

    def get_workspace(
        self,
        *,
        workspace_id: uuid.UUID,
        role: WorkspaceRole,
    ) -> WorkspaceRecord | None:
        ws = self._workspaces.get(str(workspace_id))
        if ws is None:
            return None
        return WorkspaceRecord(
            id=ws["id"],
            name=ws["name"],
            workspace_type=_normalize_workspace_type(ws["workspace_type"]),
            role=role,
            created_at=ws["created_at"],
        )
