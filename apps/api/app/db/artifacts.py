"""V3-S1 (Module M09): RLS-enforced persistence store for versioned Product Artifacts."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.agents.critic import CriticReviewOutput
from app.agents.product_artifact import ArtifactType, GeneratedProductArtifact
from app.db.rls_poc import tenant_scoped_cursor

ArtifactStatus = Literal["draft", "approved", "archived"]

REPO_ROOT = Path(__file__).resolve().parents[4]
V3_ARTIFACTS_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0009_v3_product_artifacts.sql"
)


class ProductArtifactRecord(BaseModel):
    """Persisted, versioned product artifact scoped to a workspace & opportunity."""

    id: str
    workspace_id: str
    opportunity_id: str
    opportunity_title: str | None = None
    artifact_type: ArtifactType
    version: int = Field(ge=1)
    title: str
    content_json: dict[str, Any] = Field(default_factory=dict)
    content_markdown: str
    evidence_refs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    critic_review: CriticReviewOutput | None = None
    status: ArtifactStatus = "draft"
    created_by: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    created_at: str
    updated_at: str


class ArtifactStore(Protocol):
    """Persistence contract for M09 Product Artifacts."""

    def list_artifacts(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID | None = None,
        artifact_type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
    ) -> list[ProductArtifactRecord]: ...

    def create_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        opportunity_title: str | None,
        created_by: uuid.UUID,
        draft: GeneratedProductArtifact,
    ) -> ProductArtifactRecord: ...

    def get_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> ProductArtifactRecord | None: ...

    def update_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        title: str | None = None,
        content_markdown: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> ProductArtifactRecord | None: ...


def apply_v3_artifacts_migration(database_url: str) -> None:
    """Apply `0009_v3_product_artifacts.sql` idempotently via `psycopg.ClientCursor`."""
    sql = V3_ARTIFACTS_MIGRATION_PATH.read_text(encoding="utf-8")
    with psycopg.connect(database_url, autocommit=True) as conn:
        with psycopg.ClientCursor(conn) as cur:
            cur.execute(sql)


def _iso(val: Any) -> str:
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _iso_opt(val: Any) -> str | None:
    return _iso(val) if val is not None else None


def _as_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        parsed = json.loads(val)
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val]
    if isinstance(val, str):
        parsed = json.loads(val)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    return []


def _row_to_record(row: dict[str, Any]) -> ProductArtifactRecord:
    raw_critic = row.get("critic_review")
    critic_dict = _as_dict(raw_critic) if raw_critic is not None else None
    critic = CriticReviewOutput.model_validate(critic_dict) if critic_dict else None
    return ProductArtifactRecord(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        opportunity_id=str(row["opportunity_id"]),
        opportunity_title=str(row["opportunity_title"]) if row.get("opportunity_title") else None,
        artifact_type=row["artifact_type"],
        version=int(row["version"]),
        title=str(row["title"]),
        content_json=_as_dict(row.get("content_json")),
        content_markdown=str(row.get("content_markdown") or ""),
        evidence_refs=_as_str_list(row.get("evidence_refs")),
        assumptions=_as_str_list(row.get("assumptions")),
        critic_review=critic,
        status=row["status"],
        created_by=str(row["created_by"]) if row.get("created_by") else None,
        approved_by=str(row["approved_by"]) if row.get("approved_by") else None,
        approved_at=_iso_opt(row.get("approved_at")),
        created_at=_iso(row["created_at"]),
        updated_at=_iso(row["updated_at"]),
    )


class PostgresArtifactStore:
    """RLS-enforced PostgreSQL store for versioned M09 Product Artifacts."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_artifacts(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID | None = None,
        artifact_type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
    ) -> list[ProductArtifactRecord]:
        ws_str = str(workspace_id)
        where = ["a.workspace_id = %s::uuid"]
        params: list[Any] = [ws_str]
        if opportunity_id is not None:
            where.append("a.opportunity_id = %s::uuid")
            params.append(str(opportunity_id))
        if artifact_type is not None:
            where.append("a.artifact_type = %s")
            params.append(artifact_type)
        if status is not None:
            where.append("a.status = %s")
            params.append(status)

        sql = f"""
            SELECT
                a.id, a.workspace_id, a.opportunity_id, o.title AS opportunity_title,
                a.artifact_type, a.version, a.title, a.content_json, a.content_markdown,
                a.evidence_refs, a.assumptions, a.critic_review, a.status,
                a.created_by, a.approved_by, a.approved_at, a.created_at, a.updated_at
            FROM public.product_artifacts a
            LEFT JOIN public.opportunities o
                ON o.id = a.opportunity_id AND o.workspace_id = a.workspace_id
            WHERE {' AND '.join(where)}
            ORDER BY a.created_at DESC, a.version DESC
            LIMIT 100
        """
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        return [_row_to_record(dict(r)) for r in rows]

    def create_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        opportunity_title: str | None,
        created_by: uuid.UUID,
        draft: GeneratedProductArtifact,
    ) -> ProductArtifactRecord:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        art_id = uuid.uuid4()
        now = datetime.now(UTC)

        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(
                """
                SELECT COALESCE(MAX(version), 0) + 1 AS next_version
                FROM public.product_artifacts
                WHERE workspace_id = %s::uuid
                  AND opportunity_id = %s::uuid
                  AND artifact_type = %s
                """,
                (ws_str, opp_str, draft.artifact_type),
            )
            ver_row = cur.fetchone() or {"next_version": 1}
            next_version = int(ver_row["next_version"] or 1)

            cur.execute(
                """
                INSERT INTO public.product_artifacts (
                    id, workspace_id, opportunity_id, artifact_type, version, title,
                    content_json, content_markdown, evidence_refs, assumptions,
                    critic_review, status, created_by, created_at, updated_at
                )
                VALUES (
                    %s::uuid, %s::uuid, %s::uuid, %s, %s, %s,
                    %s::jsonb, %s, %s::jsonb, %s::jsonb,
                    %s::jsonb, 'draft', %s::uuid, %s, %s
                )
                RETURNING id, workspace_id, opportunity_id, artifact_type, version, title,
                          content_json, content_markdown, evidence_refs, assumptions,
                          critic_review, status, created_by, approved_by, approved_at,
                          created_at, updated_at
                """,
                (
                    str(art_id),
                    ws_str,
                    opp_str,
                    draft.artifact_type,
                    next_version,
                    draft.title,
                    json.dumps(draft.content_json),
                    draft.content_markdown,
                    json.dumps(draft.evidence_refs),
                    json.dumps(draft.assumptions),
                    json.dumps(draft.critic_review.model_dump()),
                    str(created_by),
                    now,
                    now,
                ),
            )
            row = cur.fetchone()
        assert row is not None
        row_dict = dict(row)
        row_dict["opportunity_title"] = opportunity_title
        return _row_to_record(row_dict)

    def get_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> ProductArtifactRecord | None:
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT
                    a.id, a.workspace_id, a.opportunity_id, o.title AS opportunity_title,
                    a.artifact_type, a.version, a.title, a.content_json, a.content_markdown,
                    a.evidence_refs, a.assumptions, a.critic_review, a.status,
                    a.created_by, a.approved_by, a.approved_at, a.created_at, a.updated_at
                FROM public.product_artifacts a
                LEFT JOIN public.opportunities o
                    ON o.id = a.opportunity_id AND o.workspace_id = a.workspace_id
                WHERE a.workspace_id = %s::uuid AND a.id = %s::uuid
                """,
                (str(workspace_id), str(artifact_id)),
            )
            row = cur.fetchone()
        return _row_to_record(dict(row)) if row is not None else None

    def update_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        title: str | None = None,
        content_markdown: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> ProductArtifactRecord | None:
        now = datetime.now(UTC)
        set_clauses = ["updated_at = %s"]
        params: list[Any] = [now]
        if title is not None:
            set_clauses.append("title = %s")
            params.append(title.strip())
        if content_markdown is not None:
            set_clauses.append("content_markdown = %s")
            params.append(content_markdown)
        if status is not None:
            set_clauses.append("status = %s")
            params.append(status)
            if status == "approved":
                set_clauses.append("approved_by = %s::uuid")
                params.append(str(actor_user_id))
                set_clauses.append("approved_at = %s")
                params.append(now)

        params.extend([str(workspace_id), str(artifact_id)])
        sql = f"""
            UPDATE public.product_artifacts
            SET {', '.join(set_clauses)}
            WHERE workspace_id = %s::uuid AND id = %s::uuid
            RETURNING id, workspace_id, opportunity_id, artifact_type, version, title,
                      content_json, content_markdown, evidence_refs, assumptions,
                      critic_review, status, created_by, approved_by, approved_at,
                      created_at, updated_at
        """
        with tenant_scoped_cursor(self._database_url, workspace_id=workspace_id) as cur:
            cur.execute(sql, tuple(params))
            row = cur.fetchone()
        if row is None:
            return None
        return self.get_artifact(workspace_id=workspace_id, artifact_id=artifact_id)


class InMemoryArtifactStore:
    """Workspace-scoped in-memory artifact store for deterministic offline unit tests."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], ProductArtifactRecord] = {}

    def list_artifacts(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID | None = None,
        artifact_type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
    ) -> list[ProductArtifactRecord]:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id) if opportunity_id is not None else None
        matched = [
            rec
            for (r_ws, _id), rec in self._items.items()
            if r_ws == ws_str
            and (opp_str is None or rec.opportunity_id == opp_str)
            and (artifact_type is None or rec.artifact_type == artifact_type)
            and (status is None or rec.status == status)
        ]
        matched.sort(key=lambda r: (r.created_at, r.version), reverse=True)
        return matched

    def create_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        opportunity_id: uuid.UUID,
        opportunity_title: str | None,
        created_by: uuid.UUID,
        draft: GeneratedProductArtifact,
    ) -> ProductArtifactRecord:
        ws_str = str(workspace_id)
        opp_str = str(opportunity_id)
        existing_versions = [
            rec.version
            for (r_ws, _id), rec in self._items.items()
            if r_ws == ws_str
            and rec.opportunity_id == opp_str
            and rec.artifact_type == draft.artifact_type
        ]
        next_version = (max(existing_versions) + 1) if existing_versions else 1
        now_iso = datetime.now(UTC).isoformat()
        art_id = str(uuid.uuid4())
        record = ProductArtifactRecord(
            id=art_id,
            workspace_id=ws_str,
            opportunity_id=opp_str,
            opportunity_title=opportunity_title,
            artifact_type=draft.artifact_type,
            version=next_version,
            title=draft.title,
            content_json=dict(draft.content_json),
            content_markdown=draft.content_markdown,
            evidence_refs=list(draft.evidence_refs),
            assumptions=list(draft.assumptions),
            critic_review=draft.critic_review,
            status="draft",
            created_by=str(created_by),
            approved_by=None,
            approved_at=None,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._items[(ws_str, art_id)] = record
        return record

    def get_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> ProductArtifactRecord | None:
        return self._items.get((str(workspace_id), str(artifact_id)))

    def update_artifact(
        self,
        *,
        workspace_id: uuid.UUID,
        artifact_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        title: str | None = None,
        content_markdown: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> ProductArtifactRecord | None:
        key = (str(workspace_id), str(artifact_id))
        existing = self._items.get(key)
        if existing is None:
            return None
        now_iso = datetime.now(UTC).isoformat()
        updates: dict[str, Any] = {"updated_at": now_iso}
        if title is not None:
            updates["title"] = title.strip()
        if content_markdown is not None:
            updates["content_markdown"] = content_markdown
        if status is not None:
            updates["status"] = status
            if status == "approved":
                updates["approved_by"] = str(actor_user_id)
                updates["approved_at"] = now_iso
        updated = existing.model_copy(update=updates)
        self._items[key] = updated
        return updated
