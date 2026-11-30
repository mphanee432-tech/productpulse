"""RLS-scoped persistence store for V2-S2 Competitive Intelligence & Market Research (M05)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import psycopg
from pydantic import BaseModel, Field

from app.agents.market_intelligence import (
    CompetitiveGapItem,
    CompetitorAnalysisOutput,
    FeatureComparisonCell,
)
from app.db.rls_poc import tenant_scoped_cursor
from app.integrations.market_research import MarketResearchSnapshot

REPO_ROOT = Path(__file__).resolve().parents[4]
COMPETITORS_MIGRATION_PATH = (
    REPO_ROOT / "supabase" / "migrations" / "0008_v2_competitive_intelligence.sql"
)


class CompetitorSourceRef(BaseModel):
    """Dated external source reference stored on a competitor analysis."""

    source_url: str
    fetched_at: str
    provider: str


class CompetitorProfileRecord(BaseModel):
    """Persisted competitor profile scoped to a workspace."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    website_url: str
    pricing_url: str | None = None
    docs_url: str | None = None
    notes: str = ""
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    last_fetched_at: datetime | None = None
    snapshot_count: int = 0
    has_analysis: bool = False


class CompetitorSnapshotRecord(BaseModel):
    """Persisted dated public research snapshot."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    competitor_id: uuid.UUID
    source_url: str
    provider: str
    title: str = ""
    extracted_text: str
    http_status: int | None = None
    fetched_at: datetime


class CompetitorAnalysisRecord(BaseModel):
    """Persisted structured competitor analysis."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    competitor_id: uuid.UUID
    pricing_summary: str
    feature_matrix: list[FeatureComparisonCell] = Field(default_factory=list)
    competitive_gaps: list[CompetitiveGapItem] = Field(default_factory=list)
    source_refs: list[CompetitorSourceRef] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    analyzed_at: datetime


class CompetitorDetailRecord(BaseModel):
    """Full competitor profile with dated snapshots and latest structured analysis."""

    profile: CompetitorProfileRecord
    snapshots: list[CompetitorSnapshotRecord] = Field(default_factory=list)
    latest_analysis: CompetitorAnalysisRecord | None = None


class CompetitorStore(Protocol):
    """Protocol implemented by PostgresCompetitorStore and InMemoryCompetitorStore."""

    def list_profiles(self, *, workspace_id: uuid.UUID) -> list[CompetitorProfileRecord]: ...

    def create_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID | None,
        name: str,
        website_url: str,
        pricing_url: str | None,
        docs_url: str | None,
        notes: str,
    ) -> CompetitorProfileRecord: ...

    def get_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> CompetitorDetailRecord | None: ...

    def add_snapshot(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        snapshot: MarketResearchSnapshot,
    ) -> CompetitorSnapshotRecord: ...

    def save_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        analysis: CompetitorAnalysisOutput,
        source_refs: list[dict[str, str]],
    ) -> CompetitorAnalysisRecord: ...

    def delete_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> bool: ...

    def list_cached_market_evidence(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 10,
    ) -> list[dict[str, Any]]: ...


def apply_v2_competitors_migration(database_url: str) -> None:
    """Apply `0008_v2_competitive_intelligence.sql` idempotently via `psycopg.ClientCursor`."""
    sql = COMPETITORS_MIGRATION_PATH.read_text(encoding="utf-8")
    with psycopg.connect(database_url, autocommit=True) as conn:
        with psycopg.ClientCursor(conn) as cur:
            cur.execute(sql)


def _as_json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    return []


def _row_to_profile(row: dict[str, Any]) -> CompetitorProfileRecord:
    return CompetitorProfileRecord(
        id=uuid.UUID(str(row["id"])),
        workspace_id=uuid.UUID(str(row["workspace_id"])),
        name=str(row["name"]),
        website_url=str(row["website_url"]),
        pricing_url=str(row["pricing_url"]) if row.get("pricing_url") else None,
        docs_url=str(row["docs_url"]) if row.get("docs_url") else None,
        notes=str(row.get("notes") or ""),
        created_by=uuid.UUID(str(row["created_by"])) if row.get("created_by") else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_fetched_at=row.get("last_fetched_at"),
        snapshot_count=int(row.get("snapshot_count") or 0),
        has_analysis=bool(row.get("has_analysis", False)),
    )


def _row_to_snapshot(row: dict[str, Any]) -> CompetitorSnapshotRecord:
    return CompetitorSnapshotRecord(
        id=uuid.UUID(str(row["id"])),
        workspace_id=uuid.UUID(str(row["workspace_id"])),
        competitor_id=uuid.UUID(str(row["competitor_id"])),
        source_url=str(row["source_url"]),
        provider=str(row["provider"]),
        title=str(row.get("title") or ""),
        extracted_text=str(row.get("extracted_text") or ""),
        http_status=int(row["http_status"]) if row.get("http_status") is not None else None,
        fetched_at=row["fetched_at"],
    )


def _row_to_analysis(row: dict[str, Any]) -> CompetitorAnalysisRecord:
    return CompetitorAnalysisRecord(
        id=uuid.UUID(str(row["id"])),
        workspace_id=uuid.UUID(str(row["workspace_id"])),
        competitor_id=uuid.UUID(str(row["competitor_id"])),
        pricing_summary=str(row.get("pricing_summary") or ""),
        feature_matrix=[
            FeatureComparisonCell.model_validate(item)
            for item in _as_json_list(row.get("feature_matrix"))
        ],
        competitive_gaps=[
            CompetitiveGapItem.model_validate(item)
            for item in _as_json_list(row.get("competitive_gaps"))
        ],
        source_refs=[
            CompetitorSourceRef.model_validate(item)
            for item in _as_json_list(row.get("source_refs"))
        ],
        limitations=[str(item) for item in _as_json_list(row.get("limitations"))],
        analyzed_at=row["analyzed_at"],
    )


class PostgresCompetitorStore:
    """RLS-enforced PostgreSQL store for M05 competitor profiles, snapshots, and analyses."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def list_profiles(self, *, workspace_id: uuid.UUID) -> list[CompetitorProfileRecord]:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT
                    p.id,
                    p.workspace_id,
                    p.name,
                    p.website_url,
                    p.pricing_url,
                    p.docs_url,
                    p.notes,
                    p.created_by,
                    p.created_at,
                    p.updated_at,
                    MAX(s.fetched_at) AS last_fetched_at,
                    COUNT(DISTINCT s.id) AS snapshot_count,
                    EXISTS (
                        SELECT 1 FROM public.competitor_analyses a
                        WHERE a.competitor_id = p.id AND a.workspace_id = p.workspace_id
                    ) AS has_analysis
                FROM public.competitor_profiles p
                LEFT JOIN public.competitor_snapshots s
                    ON s.competitor_id = p.id AND s.workspace_id = p.workspace_id
                WHERE p.workspace_id = %s::uuid
                GROUP BY p.id
                ORDER BY p.created_at DESC
                """,
                (ws_str,),
            )
            rows = cur.fetchall()
        return [_row_to_profile(dict(row)) for row in rows]

    def create_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID | None,
        name: str,
        website_url: str,
        pricing_url: str | None,
        docs_url: str | None,
        notes: str,
    ) -> CompetitorProfileRecord:
        ws_str = str(workspace_id)
        comp_id = uuid.uuid4()
        now = datetime.now(UTC)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                INSERT INTO public.competitor_profiles (
                    id, workspace_id, name, website_url, pricing_url, docs_url,
                    notes, created_by, created_at, updated_at
                )
                VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s::uuid, %s, %s)
                RETURNING id, workspace_id, name, website_url, pricing_url, docs_url,
                          notes, created_by, created_at, updated_at
                """,
                (
                    str(comp_id),
                    ws_str,
                    name.strip(),
                    website_url.strip(),
                    pricing_url.strip() if pricing_url else None,
                    docs_url.strip() if docs_url else None,
                    notes.strip(),
                    str(created_by) if created_by else None,
                    now,
                    now,
                ),
            )
            row = cur.fetchone()
        assert row is not None
        return _row_to_profile(dict(row))

    def get_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> CompetitorDetailRecord | None:
        ws_str = str(workspace_id)
        comp_str = str(competitor_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT id, workspace_id, name, website_url, pricing_url, docs_url,
                       notes, created_by, created_at, updated_at
                FROM public.competitor_profiles
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                """,
                (ws_str, comp_str),
            )
            prof_row = cur.fetchone()
            if prof_row is None:
                return None

            cur.execute(
                """
                SELECT id, workspace_id, competitor_id, source_url, provider,
                       title, extracted_text, http_status, fetched_at
                FROM public.competitor_snapshots
                WHERE workspace_id = %s::uuid AND competitor_id = %s::uuid
                ORDER BY fetched_at DESC
                LIMIT 20
                """,
                (ws_str, comp_str),
            )
            snap_rows = cur.fetchall()

            cur.execute(
                """
                SELECT id, workspace_id, competitor_id, pricing_summary,
                       feature_matrix, competitive_gaps, source_refs, limitations, analyzed_at
                FROM public.competitor_analyses
                WHERE workspace_id = %s::uuid AND competitor_id = %s::uuid
                ORDER BY analyzed_at DESC
                LIMIT 1
                """,
                (ws_str, comp_str),
            )
            analysis_row = cur.fetchone()

        snapshots = [_row_to_snapshot(dict(r)) for r in snap_rows]
        latest_analysis = _row_to_analysis(dict(analysis_row)) if analysis_row else None
        prof_dict = dict(prof_row)
        prof_dict["last_fetched_at"] = snapshots[0].fetched_at if snapshots else None
        prof_dict["snapshot_count"] = len(snapshots)
        prof_dict["has_analysis"] = latest_analysis is not None
        return CompetitorDetailRecord(
            profile=_row_to_profile(prof_dict),
            snapshots=snapshots,
            latest_analysis=latest_analysis,
        )

    def add_snapshot(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        snapshot: MarketResearchSnapshot,
    ) -> CompetitorSnapshotRecord:
        ws_str = str(workspace_id)
        snap_id = uuid.uuid4()
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                INSERT INTO public.competitor_snapshots (
                    id, workspace_id, competitor_id, source_url, provider,
                    title, extracted_text, http_status, fetched_at
                )
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s)
                RETURNING id, workspace_id, competitor_id, source_url, provider,
                          title, extracted_text, http_status, fetched_at
                """,
                (
                    str(snap_id),
                    ws_str,
                    str(competitor_id),
                    snapshot.source_url,
                    snapshot.provider,
                    snapshot.title,
                    snapshot.extracted_text,
                    snapshot.http_status,
                    snapshot.fetched_at,
                ),
            )
            row = cur.fetchone()
        assert row is not None
        return _row_to_snapshot(dict(row))

    def save_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        analysis: CompetitorAnalysisOutput,
        source_refs: list[dict[str, str]],
    ) -> CompetitorAnalysisRecord:
        ws_str = str(workspace_id)
        analysis_id = uuid.uuid4()
        now = datetime.now(UTC)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                INSERT INTO public.competitor_analyses (
                    id, workspace_id, competitor_id, pricing_summary,
                    feature_matrix, competitive_gaps, source_refs, limitations, analyzed_at
                )
                VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s)
                RETURNING id, workspace_id, competitor_id, pricing_summary,
                          feature_matrix, competitive_gaps, source_refs, limitations, analyzed_at
                """,
                (
                    str(analysis_id),
                    ws_str,
                    str(competitor_id),
                    analysis.pricing_summary,
                    json.dumps([c.model_dump() for c in analysis.feature_matrix]),
                    json.dumps([g.model_dump() for g in analysis.competitive_gaps]),
                    json.dumps(source_refs),
                    json.dumps(analysis.limitations),
                    now,
                ),
            )
            row = cur.fetchone()
            cur.execute(
                """
                UPDATE public.competitor_profiles
                SET updated_at = %s
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                """,
                (now, ws_str, str(competitor_id)),
            )
        assert row is not None
        return _row_to_analysis(dict(row))

    def delete_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> bool:
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute(
                """
                DELETE FROM public.competitor_profiles
                WHERE workspace_id = %s::uuid AND id = %s::uuid
                RETURNING id
                """,
                (ws_str, str(competitor_id)),
            )
            deleted = cur.fetchone()
        return deleted is not None

    def list_cached_market_evidence(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Read cached competitor analyses & snapshots for market_agent (zero live scraping)."""
        ws_str = str(workspace_id)
        with tenant_scoped_cursor(self._database_url, workspace_id=ws_str) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT DISTINCT ON (a.competitor_id)
                    p.id AS competitor_id,
                    p.name AS competitor_name,
                    p.website_url,
                    a.id AS analysis_id,
                    a.pricing_summary,
                    a.feature_matrix,
                    a.competitive_gaps,
                    a.source_refs,
                    a.analyzed_at
                FROM public.competitor_analyses a
                JOIN public.competitor_profiles p
                    ON p.id = a.competitor_id AND p.workspace_id = a.workspace_id
                WHERE a.workspace_id = %s::uuid
                ORDER BY a.competitor_id, a.analyzed_at DESC
                LIMIT %s
                """,
                (ws_str, limit),
            )
            rows = cur.fetchall()

        evidence_items: list[dict[str, Any]] = []
        for row in rows:
            refs = _as_json_list(row.get("source_refs"))
            first_ref = refs[0] if refs and isinstance(refs[0], dict) else {}
            src_url = str(first_ref.get("source_url") or row["website_url"])
            fetched_at = str(first_ref.get("fetched_at") or row["analyzed_at"].isoformat())
            gaps = _as_json_list(row.get("competitive_gaps"))
            gap_summary = "; ".join(
                str(g.get("gap_title") or "") for g in gaps[:3] if isinstance(g, dict)
            )
            excerpt = str(row.get("pricing_summary") or "")
            if gap_summary:
                excerpt = f"{excerpt} Key gaps: {gap_summary}"
            evidence_items.append(
                {
                    "evidence_id": f"ev_market_{str(row['competitor_id'])[:8]}",
                    "source_type": "market_research",
                    "source_ref": src_url,
                    "provenance": "public_web",
                    "kind": "market",
                    "subject": f"{row['competitor_name']} (fetched {fetched_at[:10]})",
                    "excerpt": excerpt[:600],
                    "fetched_at": fetched_at,
                }
            )
        return evidence_items


class InMemoryCompetitorStore:
    """In-memory workspace-scoped competitor store for deterministic offline tests."""

    def __init__(self) -> None:
        self._profiles: dict[tuple[uuid.UUID, uuid.UUID], CompetitorProfileRecord] = {}
        self._snapshots: dict[tuple[uuid.UUID, uuid.UUID], list[CompetitorSnapshotRecord]] = {}
        self._analyses: dict[tuple[uuid.UUID, uuid.UUID], list[CompetitorAnalysisRecord]] = {}

    def list_profiles(self, *, workspace_id: uuid.UUID) -> list[CompetitorProfileRecord]:
        results: list[CompetitorProfileRecord] = []
        for (ws_id, comp_id), prof in self._profiles.items():
            if ws_id != workspace_id:
                continue
            snaps = self._snapshots.get((ws_id, comp_id), [])
            analyses = self._analyses.get((ws_id, comp_id), [])
            results.append(
                prof.model_copy(
                    update={
                        "last_fetched_at": snaps[0].fetched_at if snaps else None,
                        "snapshot_count": len(snaps),
                        "has_analysis": len(analyses) > 0,
                    }
                )
            )
        results.sort(key=lambda item: item.created_at, reverse=True)
        return results

    def create_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID | None,
        name: str,
        website_url: str,
        pricing_url: str | None,
        docs_url: str | None,
        notes: str,
    ) -> CompetitorProfileRecord:
        now = datetime.now(UTC)
        record = CompetitorProfileRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            name=name.strip(),
            website_url=website_url.strip(),
            pricing_url=pricing_url.strip() if pricing_url else None,
            docs_url=docs_url.strip() if docs_url else None,
            notes=notes.strip(),
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        self._profiles[(workspace_id, record.id)] = record
        return record

    def get_detail(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> CompetitorDetailRecord | None:
        prof = self._profiles.get((workspace_id, competitor_id))
        if prof is None:
            return None
        snaps = list(self._snapshots.get((workspace_id, competitor_id), []))
        analyses = self._analyses.get((workspace_id, competitor_id), [])
        latest = analyses[0] if analyses else None
        enriched = prof.model_copy(
            update={
                "last_fetched_at": snaps[0].fetched_at if snaps else None,
                "snapshot_count": len(snaps),
                "has_analysis": latest is not None,
            }
        )
        return CompetitorDetailRecord(
            profile=enriched,
            snapshots=snaps,
            latest_analysis=latest,
        )

    def add_snapshot(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        snapshot: MarketResearchSnapshot,
    ) -> CompetitorSnapshotRecord:
        rec = CompetitorSnapshotRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            competitor_id=competitor_id,
            source_url=snapshot.source_url,
            provider=snapshot.provider,
            title=snapshot.title,
            extracted_text=snapshot.extracted_text,
            http_status=snapshot.http_status,
            fetched_at=snapshot.fetched_at,
        )
        bucket = self._snapshots.setdefault((workspace_id, competitor_id), [])
        bucket.insert(0, rec)
        return rec

    def save_analysis(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
        analysis: CompetitorAnalysisOutput,
        source_refs: list[dict[str, str]],
    ) -> CompetitorAnalysisRecord:
        now = datetime.now(UTC)
        rec = CompetitorAnalysisRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            competitor_id=competitor_id,
            pricing_summary=analysis.pricing_summary,
            feature_matrix=list(analysis.feature_matrix),
            competitive_gaps=list(analysis.competitive_gaps),
            source_refs=[CompetitorSourceRef.model_validate(r) for r in source_refs],
            limitations=list(analysis.limitations),
            analyzed_at=now,
        )
        bucket = self._analyses.setdefault((workspace_id, competitor_id), [])
        bucket.insert(0, rec)
        prof = self._profiles.get((workspace_id, competitor_id))
        if prof is not None:
            self._profiles[(workspace_id, competitor_id)] = prof.model_copy(
                update={"updated_at": now}
            )
        return rec

    def delete_profile(
        self,
        *,
        workspace_id: uuid.UUID,
        competitor_id: uuid.UUID,
    ) -> bool:
        key = (workspace_id, competitor_id)
        if key not in self._profiles:
            return False
        self._profiles.pop(key, None)
        self._snapshots.pop(key, None)
        self._analyses.pop(key, None)
        return True

    def list_cached_market_evidence(
        self,
        *,
        workspace_id: uuid.UUID,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for (ws_id, comp_id), prof in self._profiles.items():
            if ws_id != workspace_id:
                continue
            analyses = self._analyses.get((ws_id, comp_id), [])
            if not analyses:
                continue
            latest = analyses[0]
            first_ref = latest.source_refs[0] if latest.source_refs else None
            src_url = first_ref.source_url if first_ref else prof.website_url
            fetched_at = first_ref.fetched_at if first_ref else latest.analyzed_at.isoformat()
            gap_summary = "; ".join(g.gap_title for g in latest.competitive_gaps[:3])
            excerpt = latest.pricing_summary
            if gap_summary:
                excerpt = f"{excerpt} Key gaps: {gap_summary}"
            items.append(
                {
                    "evidence_id": f"ev_market_{str(comp_id)[:8]}",
                    "source_type": "market_research",
                    "source_ref": src_url,
                    "provenance": "public_web",
                    "kind": "market",
                    "subject": f"{prof.name} (fetched {fetched_at[:10]})",
                    "excerpt": excerpt[:600],
                    "fetched_at": fetched_at,
                }
            )
            if len(items) >= limit:
                break
        return items
