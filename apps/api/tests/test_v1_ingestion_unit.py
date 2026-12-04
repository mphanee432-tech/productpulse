"""Red-first offline unit tests for V1-S1B (M02 — Data Ingestion & Management).

Covers:
- 0006_v1_data_ingestion.sql RLS enforcement (`ENABLE` + `FORCE ROW LEVEL SECURITY`)
- Bounded CSV feedback upload: valid import, embeddings, provenance, counts
- Malformed CSV rows, missing required columns, oversized payload (>1 MB), bad UTF-8
- Deduplication on (workspace_id, source_id, external_id) across repeat CSV & GitHub syncs
- Public GitHub issues import: strict owner/repo SSRF validation, PR filtering, provenance
- RBAC enforcement (viewer blocked on CSV & GitHub; non-admin blocked on GitHub)
- Cross-workspace isolation across sources, jobs, and Hybrid RAG retrieval
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import routes as v1_routes
from app.core.auth import AuthenticatedUser, get_jwt_verifier, get_membership_lookup
from app.db.governance import InMemoryGovernanceStore
from app.db.ingestion import InMemoryIngestionStore
from app.main import app
from app.retrieval.hybrid_rag import fuse_rrf_rankings

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_0006_PATH = REPO_ROOT / "supabase" / "migrations" / "0006_v1_data_ingestion.sql"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
WS_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
WS_B = uuid.UUID("22222222-2222-4222-8222-222222222222")


class _StubEmbeddingAdapter:
    """Deterministic offline embedding adapter (1536 dims) tracking call count."""

    def __init__(self, dims: int = 1536) -> None:
        self._dims = dims
        self.embedded_texts: list[str] = []

    @property
    def model_id(self) -> str:
        return "stub-embedding-2"

    @property
    def dimensions(self) -> int:
        return self._dims

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.embedded_texts.extend(texts)
        return [[0.01] * self._dims for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.01] * self._dims


class _StubGitHubClient:
    """Offline GitHub Issues client returning canned issues + PRs."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items
        self.calls: list[tuple[str, int]] = []

    def fetch_issues(self, *, repo: str, limit: int) -> list[dict[str, Any]]:
        self.calls.append((repo, limit))
        return list(self._items)


@pytest.fixture()
def client_with_ingestion() -> Any:
    store = InMemoryIngestionStore()
    governance_store = InMemoryGovernanceStore()
    embedder = _StubEmbeddingAdapter()
    github_items = [
        {
            "number": 101,
            "title": "Dashboard slows down on large cohorts",
            "body": "Filtering 50k users causes 8s latency on funnel charts.",
            "html_url": "https://github.com/PostHog/posthog/issues/101",
            "created_at": "2026-11-15T10:00:00Z",
            "labels": [{"name": "performance"}, {"name": "bug"}],
        },
        {
            "number": 102,
            "title": "PR: Fix typo in README",
            "body": "Pull request that must be filtered out.",
            "html_url": "https://github.com/PostHog/posthog/pull/102",
            "created_at": "2026-11-16T10:00:00Z",
            "pull_request": {"url": "https://api.github.com/repos/PostHog/posthog/pulls/102"},
        },
        {
            "number": 103,
            "title": "Feature request: CSV export for retention table",
            "body": "PMs need one-click CSV export from retention breakdown.",
            "html_url": "https://github.com/PostHog/posthog/issues/103",
            "created_at": "2026-11-17T12:30:00Z",
            "labels": [{"name": "feature"}],
        },
    ]
    gh_client = _StubGitHubClient(github_items)
    role_map: dict[tuple[uuid.UUID, uuid.UUID], str] = {
        (WS_A, USER_ID): "admin",
        (WS_B, USER_ID): "admin",
    }

    def _verify_jwt(_token: str) -> AuthenticatedUser:
        return AuthenticatedUser(user_id=USER_ID, email="pm@productpulse.ai")

    def _lookup_role(
        _db_url: str,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> str | None:
        return role_map.get((workspace_id, user_id))

    app.dependency_overrides[get_jwt_verifier] = lambda: _verify_jwt
    app.dependency_overrides[get_membership_lookup] = lambda: _lookup_role
    app.dependency_overrides[v1_routes.get_database_url] = lambda: "postgresql://stub/db"
    app.dependency_overrides[v1_routes.get_ingestion_store] = lambda: store
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: governance_store
    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: embedder
    app.dependency_overrides[v1_routes.get_github_issues_client] = lambda: gh_client

    try:
        yield TestClient(app), store, embedder, gh_client, role_map
    finally:
        app.dependency_overrides.clear()


def test_migration_0006_enforces_enable_and_force_rls() -> None:
    assert MIGRATION_0006_PATH.exists(), "0006_v1_data_ingestion.sql must exist."
    sql = MIGRATION_0006_PATH.read_text(encoding="utf-8")
    for table in ("public.data_sources", "public.ingestion_jobs"):
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql
    assert "uq_taskflow_support_tickets_ws_source_ext" in sql


def test_csv_upload_imports_valid_rows_and_deduplicates_on_repeat(
    client_with_ingestion: Any,
) -> None:
    client, store, embedder, _gh, _roles = client_with_ingestion
    csv_body = (
        b"external_id,title,body,category,customer_segment\n"
        b"csv-1,SSO login fails,Enterprise users see 403 on Okta callback,auth,enterprise\n"
        b"csv-2,Export timeout,Large board export times out after 30s,performance,enterprise\n"
    )

    resp1 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Q4 Support CSV"},
        files={"file": ("feedback.csv", csv_body, "text/csv")},
    )
    assert resp1.status_code == 201, resp1.text
    payload1 = resp1.json()
    assert payload1["source"]["source_type"] == "csv_upload"
    assert payload1["source"]["provenance"] == "customer_uploaded"
    assert payload1["job"]["status"] == "COMPLETED"
    assert payload1["job"]["imported_count"] == 2
    assert payload1["job"]["duplicate_count"] == 0
    assert payload1["job"]["rejected_count"] == 0
    assert len(embedder.embedded_texts) == 2

    # Repeat identical upload -> 0 new records, 2 duplicates, no extra embeddings
    resp2 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Q4 Support CSV"},
        files={"file": ("feedback.csv", csv_body, "text/csv")},
    )
    assert resp2.status_code == 201, resp2.text
    payload2 = resp2.json()
    assert payload2["job"]["imported_count"] == 0
    assert payload2["job"]["duplicate_count"] == 2
    assert len(embedder.embedded_texts) == 2

    # Verify stored feedback is searchable in workspace A and isolated from workspace B
    hits_a = store.search_feedback(workspace_id=WS_A, query="Okta SSO")
    hits_b = store.search_feedback(workspace_id=WS_B, query="Okta SSO")
    assert len(hits_a) == 1
    assert hits_a[0].provenance == "customer_uploaded"
    assert hits_b == []


def test_csv_upload_reports_row_errors_oversized_and_bad_encoding(
    client_with_ingestion: Any,
) -> None:
    client, _store, _embedder, _gh, _roles = client_with_ingestion

    # Partial CSV: 1 valid row, 1 row missing body
    partial_csv = (
        b"title,body,category\n"
        b"Valid feedback,Customers love the new timeline view,ux\n"
        b"Missing body row,,ux\n"
    )
    resp_partial = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Partial CSV"},
        files={"file": ("partial.csv", partial_csv, "text/csv")},
    )
    assert resp_partial.status_code == 201, resp_partial.text
    job = resp_partial.json()["job"]
    assert job["status"] == "PARTIAL"
    assert job["imported_count"] == 1
    assert job["rejected_count"] == 1
    assert len(job["errors"]) == 1
    assert job["errors"][0]["row_number"] == 3
    assert job["errors"][0]["field"] == "body"

    # Bad UTF-8 encoding -> 422
    resp_bad_enc = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Bad Encoding"},
        files={"file": ("bad.csv", b"\xff\xfe\x00\x01", "text/csv")},
    )
    assert resp_bad_enc.status_code == 422

    # Oversized (> 1 MB) -> 422
    oversized = b"title,body\n" + (b"a,b\n" * 300_000)
    resp_big = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Too Big"},
        files={"file": ("big.csv", oversized, "text/csv")},
    )
    assert resp_big.status_code == 422


def test_github_sync_validates_repo_filters_prs_and_deduplicates(
    client_with_ingestion: Any,
) -> None:
    client, store, embedder, _gh, _roles = client_with_ingestion

    # SSRF / arbitrary URL attempts must be rejected with 422
    for bad_repo in (
        "https://evil.internal/repos/a/b",
        "http://169.254.169.254/latest/meta-data",
        "owner/repo/extra",
        "../etc/passwd",
        "PostHog/posthog?foo=bar",
    ):
        resp_bad = client.post(
            f"/api/v1/workspaces/{WS_A}/sources/github",
            headers={"Authorization": "Bearer valid-token"},
            json={"repo": bad_repo, "limit": 25},
        )
        assert resp_bad.status_code == 422, f"Expected 422 for {bad_repo}"

    # Valid sync filters out PR #102 and imports issues #101 and #103
    resp1 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/github",
        headers={"Authorization": "Bearer valid-token"},
        json={"repo": "PostHog/posthog", "limit": 25},
    )
    assert resp1.status_code == 201, resp1.text
    payload1 = resp1.json()
    assert payload1["source"]["source_type"] == "github_issues"
    assert payload1["source"]["provenance"] == "real_world"
    assert payload1["job"]["status"] == "COMPLETED"
    assert payload1["job"]["imported_count"] == 2
    assert payload1["job"]["duplicate_count"] == 0
    assert len(embedder.embedded_texts) == 2

    # Repeat sync deduplicates both issues
    resp2 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/github",
        headers={"Authorization": "Bearer valid-token"},
        json={"repo": "PostHog/posthog", "limit": 25},
    )
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["job"]["imported_count"] == 0
    assert resp2.json()["job"]["duplicate_count"] == 2

    # Cross-workspace isolation on sources & ingestions endpoints
    sources_a = client.get(
        f"/api/v1/workspaces/{WS_A}/sources",
        headers={"Authorization": "Bearer valid-token"},
    )
    sources_b = client.get(
        f"/api/v1/workspaces/{WS_B}/sources",
        headers={"Authorization": "Bearer valid-token"},
    )
    assert sources_a.status_code == 200
    assert len(sources_a.json()["sources"]) == 1
    assert sources_b.status_code == 200
    assert len(sources_b.json()["sources"]) == 0

    # Verify stored GitHub issue metadata
    hits_a = store.search_feedback(workspace_id=WS_A, query="funnel charts")
    assert len(hits_a) == 1
    assert hits_a[0].external_id == "101"
    assert hits_a[0].source_url == "https://github.com/PostHog/posthog/issues/101"
    assert hits_a[0].provenance == "real_world"


def test_rbac_blocks_viewer_and_non_admin_github_sync(
    client_with_ingestion: Any,
) -> None:
    client, _store, _embedder, _gh, role_map = client_with_ingestion

    # Viewer blocked on both CSV and GitHub
    role_map[(WS_A, USER_ID)] = "viewer"
    csv_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Viewer CSV"},
        files={"file": ("v.csv", b"title,body\nT,B\n", "text/csv")},
    )
    assert csv_resp.status_code == 403
    assert csv_resp.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    gh_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/github",
        headers={"Authorization": "Bearer valid-token"},
        json={"repo": "PostHog/posthog", "limit": 10},
    )
    assert gh_resp.status_code == 403
    assert gh_resp.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    # Analyst can upload CSV, but cannot configure GitHub integration (admin-only per PRD §18.1)
    role_map[(WS_A, USER_ID)] = "analyst"
    csv_ok = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Analyst CSV"},
        files={"file": ("a.csv", b"title,body\nAnalyst note,Detailed body text\n", "text/csv")},
    )
    assert csv_ok.status_code == 201

    gh_denied = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/github",
        headers={"Authorization": "Bearer valid-token"},
        json={"repo": "PostHog/posthog", "limit": 10},
    )
    assert gh_denied.status_code == 403
    assert gh_denied.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"


def test_hybrid_rag_rrf_preserves_ingested_provenance_and_source_url() -> None:
    rows = [
        {
            "id": str(uuid.uuid4()),
            "subject": "Dashboard slows down on large cohorts",
            "body": "Filtering 50k users causes 8s latency.",
            "category": "performance",
            "severity": "high",
            "segment": "unknown",
            "provenance": "real_world",
            "source_url": "https://github.com/PostHog/posthog/issues/101",
            "external_id": "101",
            "dataset_version": "ingested_v1",
        }
    ]
    results = fuse_rrf_rankings(rows, rows, top_k=5)
    assert len(results) == 1
    assert results[0].provenance == "real_world"
    assert results[0].source_url == "https://github.com/PostHog/posthog/issues/101"
    assert results[0].external_id == "101"
    assert not any("Synthetic TaskFlow" in lim for lim in results[0].limitations)


def test_csv_upload_degrades_to_fts_and_workspace_backfill_is_idempotent_and_isolated(
    client_with_ingestion: Any,
) -> None:
    from app.integrations.embeddings.gemini_embedding import EmbeddingAdapterError

    client, store, embedder, _gh, role_map = client_with_ingestion

    class _FailingEmbeddingAdapter:
        @property
        def model_id(self) -> str:
            return "gemini-embedding-2"

        @property
        def dimensions(self) -> int:
            return 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingAdapterError(
                "Gemini embedding call failed for model 'gemini-embedding-2' "
                "[quota_exhausted, HTTP 429, RESOURCE_EXHAUSTED]: ClientError",
                error_category="quota_exhausted",
                http_status=429,
            )

        def embed_query(self, text: str) -> list[float]:
            raise EmbeddingAdapterError("unavailable")

    # 1. CSV upload fails embedding -> degrades cleanly to FTS with NULL embeddings + sanitized warning
    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = (
        lambda: _FailingEmbeddingAdapter()
    )
    csv_body = (
        b"external_id,title,body,category\n"
        b"bf-1,Timeout on export,Large CSV exports fail after 30s,performance\n"
        b"bf-2,SSO redirect loop,Okta SAML login loops back to sign-in,security\n"
    )
    upload_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Backfill CSV"},
        files={"file": ("backfill.csv", csv_body, "text/csv")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    job = upload_resp.json()["job"]
    assert job["status"] == "COMPLETED"
    assert job["imported_count"] == 2
    assert any(
        err["field"] == "embedding" and "quota_exhausted" in err["message"]
        for err in job["errors"]
    )

    # Restore working embedding adapter for backfill
    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: embedder

    # 2. Viewer is blocked from triggering backfill (RBAC)
    role_map[(WS_A, USER_ID)] = "viewer"
    viewer_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 100},
    )
    assert viewer_resp.status_code == 403
    assert viewer_resp.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"
    role_map[(WS_A, USER_ID)] = "admin"

    # 3. Cross-workspace isolation: WS_B backfill must NOT touch WS_A's NULL records
    ws_b_resp = client.post(
        f"/api/v1/workspaces/{WS_B}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 100},
    )
    assert ws_b_resp.status_code == 200, ws_b_resp.text
    assert ws_b_resp.json()["scanned"] == 0
    assert ws_b_resp.json()["updated"] == 0

    # 4. WS_A backfill updates the 2 NULL records in-place with official Gemini 2 title/text format
    bf1 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 100},
    )
    assert bf1.status_code == 200, bf1.text
    body1 = bf1.json()
    assert body1["scanned"] == 2
    assert body1["updated"] == 2
    assert body1["remaining_null"] == 0
    assert body1["warning"] is None
    assert any(
        t == "title: Timeout on export | text: Large CSV exports fail after 30s"
        for t in embedder.embedded_texts
    )
    # Zero duplicate rows created
    assert len(store._feedback) == 2

    # 5. Second backfill (default force_reembed=False) is an idempotent no-op
    bf2 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 100},
    )
    assert bf2.status_code == 200, bf2.text
    assert bf2.json()["scanned"] == 0
    assert bf2.json()["updated"] == 0
    assert bf2.json()["remaining_null"] == 0

    # 6. Explicit force_reembed=True regenerates existing non-NULL vectors in-place
    bf3 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 100, "force_reembed": True},
    )
    assert bf3.status_code == 200, bf3.text
    assert bf3.json()["scanned"] == 2
    assert bf3.json()["updated"] == 2
    assert bf3.json()["force_reembed"] is True
    assert len(store._feedback) == 2


def test_backfill_force_reembed_rbac_matrix_and_unauthorized_workspace(
    client_with_ingestion: Any,
) -> None:
    client, _store, embedder, _gh, role_map = client_with_ingestion
    csv_body = b"external_id,title,body\nrb-1,Export lag,Slow CSV export\n"
    up = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "RBAC CSV"},
        files={"file": ("rbac.csv", csv_body, "text/csv")},
    )
    assert up.status_code == 201
    embedder.embedded_texts.clear()

    # PM and analyst: allowed for NULL-only (force_reembed=False), blocked for force_reembed=True
    for role in ("pm", "analyst"):
        role_map[(WS_A, USER_ID)] = role
        ok_resp = client.post(
            f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
            headers={"Authorization": "Bearer valid-token"},
            json={"limit": 10, "force_reembed": False},
        )
        assert ok_resp.status_code == 200, ok_resp.text

        denied = client.post(
            f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
            headers={"Authorization": "Bearer valid-token"},
            json={"limit": 10, "force_reembed": True},
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["detail"]["code"] == "INSUFFICIENT_ROLE"
        assert embedder.embedded_texts == []

    # Viewer: blocked for both
    role_map[(WS_A, USER_ID)] = "viewer"
    for force in (False, True):
        v_resp = client.post(
            f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
            headers={"Authorization": "Bearer valid-token"},
            json={"limit": 10, "force_reembed": force},
        )
        assert v_resp.status_code == 403
        assert v_resp.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"

    # Unauthorized workspace (user is not a member of WS_C)
    ws_c = uuid.UUID("33333333-3333-4333-8333-333333333333")
    unauth = client.post(
        f"/api/v1/workspaces/{ws_c}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": False},
    )
    assert unauth.status_code == 403
    assert unauth.json()["detail"]["code"] == "WORKSPACE_ACCESS_DENIED"
    assert embedder.embedded_texts == []

    # Admin: allowed for force_reembed=True
    role_map[(WS_A, USER_ID)] = "admin"
    admin_ok = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert admin_ok.status_code == 200
    assert admin_ok.json()["updated"] == 1


def test_backfill_multi_batch_cursor_pagination_and_invalid_cursor(
    client_with_ingestion: Any,
) -> None:
    client, _store, embedder, _gh, _role_map = client_with_ingestion
    rows = [
        "external_id,title,body,created_at",
        "c-1,Alpha,Body 1,2026-11-01T00:00:00Z",
        "c-2,Beta,Body 2,2026-11-02T00:00:00Z",
        "c-3,Gamma,Body 3,2026-11-03T00:00:00Z",
        "c-4,Delta,Body 4,2026-11-04T00:00:00Z",
        "c-5,Epsilon,Body 5,2026-11-05T00:00:00Z",
    ]
    up = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Cursor CSV"},
        files={"file": ("cursor.csv", "\n".join(rows).encode("utf-8"), "text/csv")},
    )
    assert up.status_code == 201
    embedder.embedded_texts.clear()

    # Invalid cursor fails fast with 422 before any embedding call
    bad = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 2, "force_reembed": True, "cursor": "not-a-valid-cursor"},
    )
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "INVALID_BACKFILL_CURSOR"
    assert embedder.embedded_texts == []

    # Paginate 5 records across 3 batches of limit=2 with zero duplicates or skips
    cursor: str | None = None
    batches: list[int] = []
    for _ in range(5):
        payload: dict[str, Any] = {"limit": 2, "force_reembed": True}
        if cursor is not None:
            payload["cursor"] = cursor
        resp = client.post(
            f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
            headers={"Authorization": "Bearer valid-token"},
            json=payload,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        batches.append(data["updated"])
        cursor = data["next_cursor"]
        if cursor is None:
            break

    assert batches == [2, 2, 1]
    assert cursor is None
    assert embedder.embedded_texts == [
        "title: Alpha | text: Body 1",
        "title: Beta | text: Body 2",
        "title: Gamma | text: Body 3",
        "title: Delta | text: Body 4",
        "title: Epsilon | text: Body 5",
    ]


def test_backfill_enforces_workspace_budget_and_preserves_existing_vectors_on_failure(
    client_with_ingestion: Any,
) -> None:
    from app.integrations.embeddings.gemini_embedding import EmbeddingAdapterError

    client, store, embedder, _gh, _role_map = client_with_ingestion
    gov_store = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov_store

    # Seed 1 record with a known distinct existing vector
    csv_body = b"external_id,title,body\nvec-1,Keep me,Existing valid vector\n"
    up = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Vector Preserve CSV"},
        files={"file": ("preserve.csv", csv_body, "text/csv")},
    )
    assert up.status_code == 201
    original_key = next(iter(store._feedback))
    original_vector = [0.25] * 1536
    store._feedback[original_key] = store._feedback[original_key].model_copy(
        update={"embedding": list(original_vector)}
    )
    embedder.embedded_texts.clear()

    # 1. Exhausted workspace budget -> 429 BUDGET_EXCEEDED with zero embedding calls
    gov_store.upsert_budget(
        workspace_id=WS_A,
        updated_by=USER_ID,
        monthly_run_limit=0,
    )
    blocked = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["detail"]["code"] == "BUDGET_EXCEEDED"
    assert embedder.embedded_texts == []
    assert store._feedback[original_key].embedding == original_vector

    # 2. Restore budget, inject failing embedder -> existing valid vector preserved & budget released
    gov_store.upsert_budget(
        workspace_id=WS_A,
        updated_by=USER_ID,
        monthly_run_limit=10,
    )

    class _BoomEmbedder:
        @property
        def model_id(self) -> str:
            return "gemini-embedding-2"

        @property
        def dimensions(self) -> int:
            return 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingAdapterError(
                "Gemini embedding call failed for model 'gemini-embedding-2' "
                "[service_error, HTTP 503, UNAVAILABLE]: ServerError",
                error_category="service_error",
                http_status=503,
            )

        def embed_query(self, text: str) -> list[float]:
            raise EmbeddingAdapterError("unavailable")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: _BoomEmbedder()
    failed = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert failed.status_code == 200
    assert failed.json()["updated"] == 0
    assert "service_error" in (failed.json()["warning"] or "")
    # Existing valid vector MUST remain intact
    assert store._feedback[original_key].embedding == original_vector
    # Provider request reached Gemini (HTTP 503) -> conservative usage reconciled, not zeroed
    status_after_fail = gov_store.get_budget_status(workspace_id=WS_A)
    assert status_after_fail.usage.runs_used == 1
    assert status_after_fail.usage.runs_reserved == 0
    assert status_after_fail.usage.tokens_used >= 1


def test_backfill_blocks_concurrent_workspace_execution_with_409(
    client_with_ingestion: Any,
) -> None:
    import threading

    client, _store, _embedder, _gh, _role_map = client_with_ingestion
    csv_body = b"external_id,title,body\nconc-1,Race check,Prevent duplicate external calls\n"
    up = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Concurrency CSV"},
        files={"file": ("conc.csv", csv_body, "text/csv")},
    )
    assert up.status_code == 201

    entered = threading.Event()
    release = threading.Event()
    call_count = {"count": 0}

    class _SlowEmbedder:
        @property
        def model_id(self) -> str:
            return "gemini-embedding-2"

        @property
        def dimensions(self) -> int:
            return 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            call_count["count"] += 1
            entered.set()
            release.wait(timeout=5.0)
            return [[0.02] * 1536 for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [0.02] * 1536

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: _SlowEmbedder()

    first_result: dict[str, Any] = {}

    def _run_first() -> None:
        resp = client.post(
            f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
            headers={"Authorization": "Bearer valid-token"},
            json={"limit": 10, "force_reembed": True},
        )
        first_result["status_code"] = resp.status_code
        first_result["body"] = resp.json()

    worker = threading.Thread(target=_run_first)
    worker.start()
    assert entered.wait(timeout=5.0), "First backfill did not reach embed_documents"

    # Second concurrent request on the same workspace MUST fail fast with 409
    second_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    release.set()
    worker.join(timeout=5.0)

    assert first_result["status_code"] == 200
    assert first_result["body"]["updated"] == 1
    assert second_resp.status_code == 409, second_resp.text
    assert second_resp.json()["detail"]["code"] == "BACKFILL_IN_PROGRESS"
    # External embedding API called ONLY ONCE across both concurrent requests
    assert call_count["count"] == 1


def test_backfill_partial_batch_budget_accounting_all_five_scenarios(
    client_with_ingestion: Any,
) -> None:
    """Verify conservative budget accounting across pre-API, first-call, partial-batch, retry, and success."""
    from app.integrations.embeddings.gemini_embedding import (
        DEFAULT_GEMINI_EMBEDDING_DIMS,
        EmbeddingConfigError,
        EmbeddingSettings,
        GeminiEmbeddingAdapter,
    )

    client, store, _embedder, _gh, _role_map = client_with_ingestion
    rows = [
        "external_id,title,body",
        "pb-1,Batch 1 Row 1,Enterprise export timeout on dashboard rollup",
        "pb-2,Batch 1 Row 2,Slow analytics query on large workspace",
        "pb-3,Batch 2 Row 1,Intermittent 504 on bulk task sync",
        "pb-4,Batch 2 Row 2,Search filter hangs on 10k tasks",
    ]
    up = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Partial Batch CSV"},
        files={"file": ("pb.csv", "\n".join(rows).encode("utf-8"), "text/csv")},
    )
    assert up.status_code == 201
    saved_vectors = {k: list(v.embedding or []) for k, v in store._feedback.items()}
    settings = EmbeddingSettings(_env_file=None)  # type: ignore[call-arg]

    class _FakeEmbeddingItem:
        def __init__(self, values: list[float]) -> None:
            self.values = values

    class _FakeResponse:
        def __init__(self, count: int) -> None:
            base = [1.0] + [0.0] * (DEFAULT_GEMINI_EMBEDDING_DIMS - 1)
            self.embeddings = [_FakeEmbeddingItem(base) for _ in range(count)]

    # 1. Failure BEFORE any API request (EmbeddingConfigError) -> reservation released (0 usage)
    gov1 = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov1

    class _PreApiConfigFail:
        @property
        def model_id(self) -> str:
            return "gemini-embedding-2"

        @property
        def dimensions(self) -> int:
            return 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingConfigError("Missing local config before API call")

        def embed_query(self, text: str) -> list[float]:
            raise EmbeddingConfigError("Missing local config")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: _PreApiConfigFail()
    r1 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert r1.status_code == 200
    assert r1.json()["updated"] == 0
    assert r1.json()["api_attempts"] == 0
    assert gov1.get_budget_status(workspace_id=WS_A).usage.runs_used == 0
    assert gov1.get_budget_status(workspace_id=WS_A).usage.tokens_used == 0
    assert {k: v.embedding for k, v in store._feedback.items()} == saved_vectors

    # 2. First API request failure (HTTP 400) -> 1 attempt reconciled, existing vectors preserved
    gov2 = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov2

    class _Err400(RuntimeError):
        code = 400
        status = "INVALID_ARGUMENT"

    class _FirstFailClient:
        class models:
            @staticmethod
            def embed_content(*, model: str, contents: list[Any], config: Any) -> Any:
                raise _Err400("400 INVALID_ARGUMENT")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: (
        GeminiEmbeddingAdapter(
            settings=settings,
            client=_FirstFailClient(),
            batch_size=2,
            max_rate_limit_retries=0,
        )
    )
    r2 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["updated"] == 0
    assert b2["api_batches_executed"] == 0
    assert b2["api_attempts"] == 1
    assert b2["retries_executed"] == 0
    assert b2["estimated_tokens"] >= 1
    u2 = gov2.get_budget_status(workspace_id=WS_A).usage
    assert u2.runs_used == 1
    assert u2.tokens_used == b2["estimated_tokens"]
    assert {k: v.embedding for k, v in store._feedback.items()} == saved_vectors

    # 3. Successful Batch 1 (2 items) followed by failed Batch 2 (HTTP 503) -> accounts for both batches, preserves vectors
    gov3 = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov3
    b3_calls = {"n": 0}

    class _Err503(RuntimeError):
        code = 503
        status = "UNAVAILABLE"

    class _PartialFailClient:
        class models:
            @staticmethod
            def embed_content(*, model: str, contents: list[Any], config: Any) -> Any:
                b3_calls["n"] += 1
                if b3_calls["n"] == 1:
                    return _FakeResponse(len(contents))
                raise _Err503("503 UNAVAILABLE")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: (
        GeminiEmbeddingAdapter(
            settings=settings,
            client=_PartialFailClient(),
            batch_size=2,
            max_rate_limit_retries=0,
        )
    )
    r3 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["updated"] == 0
    assert b3["api_batches_executed"] == 1
    assert b3["api_attempts"] == 2
    assert b3["retries_executed"] == 0
    assert b3["estimated_tokens"] > b2["estimated_tokens"]
    u3 = gov3.get_budget_status(workspace_id=WS_A).usage
    assert u3.runs_used == 1
    assert u3.tokens_used == b3["estimated_tokens"]
    assert {k: v.embedding for k, v in store._feedback.items()} == saved_vectors

    # 4. Retry consumption (429 twice exhausting 1 retry) -> accounts for both attempts + 1 retry
    gov4 = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov4

    class _Err429(RuntimeError):
        code = 429
        status = "RESOURCE_EXHAUSTED"

    class _RetryFailClient:
        class models:
            @staticmethod
            def embed_content(*, model: str, contents: list[Any], config: Any) -> Any:
                raise _Err429("429 RESOURCE_EXHAUSTED")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: (
        GeminiEmbeddingAdapter(
            settings=settings,
            client=_RetryFailClient(),
            batch_size=2,
            max_rate_limit_retries=1,
            sleep_fn=lambda _s: None,
        )
    )
    r4 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert r4.status_code == 200
    b4 = r4.json()
    assert b4["updated"] == 0
    assert b4["api_attempts"] == 2
    assert b4["retries_executed"] == 1
    assert b4["estimated_tokens"] > b2["estimated_tokens"]
    assert gov4.get_budget_status(workspace_id=WS_A).usage.tokens_used == b4["estimated_tokens"]

    # 5. Successful complete execution (2 batches with 1 transient 429 retry) -> all 4 updated + full accounting
    gov5 = InMemoryGovernanceStore()
    app.dependency_overrides[v1_routes.get_governance_store] = lambda: gov5
    b5_calls = {"n": 0}

    class _TransientRetrySuccessClient:
        class models:
            @staticmethod
            def embed_content(*, model: str, contents: list[Any], config: Any) -> Any:
                b5_calls["n"] += 1
                if b5_calls["n"] == 2:
                    raise _Err429("429 RESOURCE_EXHAUSTED")
                return _FakeResponse(len(contents))

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = lambda: (
        GeminiEmbeddingAdapter(
            settings=settings,
            client=_TransientRetrySuccessClient(),
            batch_size=2,
            max_rate_limit_retries=1,
            sleep_fn=lambda _s: None,
        )
    )
    r5 = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert r5.status_code == 200
    b5 = r5.json()
    assert b5["updated"] == 4
    assert b5["api_batches_executed"] == 2
    assert b5["api_attempts"] == 3
    assert b5["retries_executed"] == 1
    assert gov5.get_budget_status(workspace_id=WS_A).usage.runs_used == 1
    assert gov5.get_budget_status(workspace_id=WS_A).usage.tokens_used == b5["estimated_tokens"]


def test_csv_upload_does_not_block_event_loop_health_check(
    client_with_ingestion: Any,
) -> None:
    """Reproduce Render health-check starvation and verify /health stays responsive during CSV upload."""
    import asyncio
    import threading

    import httpx

    _client, _store, _embedder, _gh, _role_map = client_with_ingestion

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class _SlowBlockingEmbeddingAdapter:
        @property
        def model_id(self) -> str:
            return "gemini-embedding-2"

        @property
        def dimensions(self) -> int:
            return 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            entered.set()
            # Simulates blocking synchronous network/DB work; bounded timeout avoids hangs if loop blocks
            release.wait(timeout=1.0)
            finished.set()
            return [[0.01] * 1536 for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [0.01] * 1536

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = (
        lambda: _SlowBlockingEmbeddingAdapter()
    )

    csv_body = b"external_id,title,body\nel-1,Slow upload,Event loop responsiveness check\n"

    async def _run_concurrent_upload_and_health() -> tuple[int, int, bool]:
        health_while_ingesting = False
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            upload_task = asyncio.create_task(
                ac.post(
                    f"/api/v1/workspaces/{WS_A}/sources/csv",
                    headers={"Authorization": "Bearer valid-token"},
                    data={"source_name": "Event Loop Test CSV"},
                    files={"file": ("loop.csv", csv_body, "text/csv")},
                )
            )
            # Yield so upload_task reaches embed_documents
            for _ in range(50):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)

            health_resp = await ac.get("/api/v1/health")
            health_while_ingesting = entered.is_set() and not finished.is_set()
            release.set()
            upload_resp = await upload_task
        return (upload_resp.status_code, health_resp.status_code, health_while_ingesting)

    upload_status, health_status, health_while_ingesting = asyncio.run(
        _run_concurrent_upload_and_health()
    )
    assert upload_status == 201
    assert health_status == 200
    assert health_while_ingesting is True, (
        "GET /api/v1/health was blocked until synchronous CSV ingestion finished."
    )


def test_csv_upload_120_rows_imports_and_deduplicates_deterministically(
    client_with_ingestion: Any,
) -> None:
    """Verify 120-row CSV ingestion imports cleanly with mocked 1536d embeddings and deduplicates on repeat."""
    client, _store, embedder, _gh, _role_map = client_with_ingestion
    header = "external_id,title,body,category,severity,customer_segment"
    rows = [header] + [
        f"row-{i:03d},Feedback title {i},Detailed customer report number {i} on workflow latency,performance,high,enterprise"
        for i in range(1, 121)
    ]
    csv_bytes = ("\n".join(rows) + "\n").encode("utf-8")

    resp1 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Synthetic 120-Row CSV"},
        files={"file": ("feedback_120.csv", csv_bytes, "text/csv")},
    )
    assert resp1.status_code == 201, resp1.text
    job1 = resp1.json()["job"]
    assert job1["status"] == "COMPLETED"
    assert job1["total_records"] == 120
    assert job1["imported_count"] == 120
    assert job1["duplicate_count"] == 0
    assert job1["rejected_count"] == 0
    assert job1["errors"] == []
    assert len(embedder.embedded_texts) == 120

    # Repeat upload must deduplicate all 120 rows with zero additional embedding calls
    resp2 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Synthetic 120-Row CSV"},
        files={"file": ("feedback_120.csv", csv_bytes, "text/csv")},
    )
    assert resp2.status_code == 201, resp2.text
    job2 = resp2.json()["job"]
    assert job2["status"] == "COMPLETED"
    assert job2["total_records"] == 120
    assert job2["imported_count"] == 0
    assert job2["duplicate_count"] == 120
    assert job2["rejected_count"] == 0
    assert len(embedder.embedded_texts) == 120


def test_migration_0013_adds_source_metadata_jsonb_idempotently() -> None:
    migration_0013 = REPO_ROOT / "supabase" / "migrations" / "0013_v1_feedback_source_metadata.sql"
    assert migration_0013.exists(), "0013_v1_feedback_source_metadata.sql must exist."
    sql = migration_0013.read_text(encoding="utf-8")
    assert "ALTER TABLE public.taskflow_support_tickets" in sql
    assert "ADD COLUMN IF NOT EXISTS source_metadata JSONB NOT NULL DEFAULT '{}'::jsonb;" in sql


def test_github_csv_minimal_export_title_only_metadata_and_placeholder_excluded_from_embeddings(
    client_with_ingestion: Any,
) -> None:
    client, store, embedder, _gh, _role_map = client_with_ingestion
    csv_body = (
        b"Number,Title,State,Author,Labels,Created\n"
        b'42,"Dashboard timeout on large cohorts",open,alice,"performance, high-priority",2026-11-10T09:30:00Z\n'
        b'43,"Add CSV export to retention chart",closed,bob,"enhancement; ux",2026-11-11T14:00:00Z\n'
    )

    resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={
            "source_name": "GitHub Export Minimal",
            "csv_format": "github_issues",
            "repository": "acme/taskflow-web",
        },
        files={"file": ("gh_minimal.csv", csv_body, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    job = resp.json()["job"]
    assert job["status"] == "COMPLETED"
    assert job["imported_count"] == 2
    assert job["duplicate_count"] == 0
    assert job["rejected_count"] == 0
    assert job["errors"] == []

    records = list(store._feedback.values())
    assert len(records) == 2
    by_ext = {r.external_id: r for r in records}
    assert "gh:acme/taskflow-web#42" in by_ext
    assert "gh:acme/taskflow-web#43" in by_ext

    r42 = by_ext["gh:acme/taskflow-web#42"]
    assert r42.category == "performance"
    assert r42.severity == "unspecified"
    assert r42.sentiment is None
    assert r42.customer_segment is None
    assert r42.source_metadata["format"] == "github_issues"
    assert r42.source_metadata["repository"] == "acme/taskflow-web"
    assert r42.source_metadata["issue_number"] == 42
    assert r42.source_metadata["state"] == "open"
    assert r42.source_metadata["labels"] == ["performance", "high-priority"]
    assert r42.source_metadata["author"] == "alice"
    assert r42.source_metadata["title_only"] is True
    assert "created_at_missing" not in r42.source_metadata
    assert r42.created_at.isoformat() == "2026-11-10T09:30:00+00:00"
    assert r42.source_metadata["updated_at"] is None
    assert r42.source_metadata["closed_at"] is None
    # Generated placeholder MUST NOT be embedded and MUST NOT contain metadata blocks
    assert "No issue description provided" in r42.body
    assert "alice" not in r42.body
    assert embedder.embedded_texts[0] == "title: none | text: Dashboard timeout on large cohorts"
    assert "No issue description provided" not in embedder.embedded_texts[0]

    r43 = by_ext["gh:acme/taskflow-web#43"]
    assert r43.category == "feature_request"
    assert r43.source_metadata["state"] == "closed"
    assert r43.source_metadata["labels"] == ["enhancement", "ux"]


def test_github_csv_full_export_case_insensitive_repo_scoped_dedup_and_clean_body(
    client_with_ingestion: Any,
) -> None:
    client, store, embedder, _gh, _role_map = client_with_ingestion
    # Same issue number #42 across two different repositories MUST NOT collide
    csv_body = (
        b"number,TITLE,Description,state,labels,author,CreatedAt,UpdatedAt,ClosedAt,HTML_URL,Repository\n"
        b'42,"Memory leak in worker","Worker RSS grows past 2GB during export.",open,bug,carol,2026-11-01T10:00:00Z,2026-11-02T12:00:00Z,,https://github.com/org-a/api/issues/42,org-a/api\n'
        b'42,"Broken sidebar link","",closed,ux,dave,2026-11-03T10:00:00Z,2026-11-04T12:00:00Z,2026-11-05T15:00:00Z,https://github.com/org-b/web/issues/42,org-b/web\n'
    )

    resp1 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Multi-Repo GitHub Export", "csv_format": "github_issues"},
        files={"file": ("gh_full.csv", csv_body, "text/csv")},
    )
    assert resp1.status_code == 201, resp1.text
    job1 = resp1.json()["job"]
    assert job1["status"] == "COMPLETED"
    assert job1["imported_count"] == 2
    assert job1["duplicate_count"] == 0

    by_ext = {r.external_id: r for r in store._feedback.values()}
    rec_a = by_ext["gh:org-a/api#42"]
    rec_b = by_ext["gh:org-b/web#42"]
    # Clean description without metadata pollution
    assert rec_a.body == "Worker RSS grows past 2GB during export."
    assert rec_a.source_url == "https://github.com/org-a/api/issues/42"
    assert rec_a.source_metadata["title_only"] is False
    assert rec_a.source_metadata["updated_at"] == "2026-11-02T12:00:00+00:00"
    assert rec_a.source_metadata["closed_at"] is None
    assert (
        embedder.embedded_texts[0]
        == "title: Memory leak in worker | text: Worker RSS grows past 2GB during export."
    )

    assert rec_b.source_metadata["title_only"] is True
    assert rec_b.source_metadata["closed_at"] == "2026-11-05T15:00:00+00:00"
    assert rec_b.source_url == "https://github.com/org-b/web/issues/42"

    # Repeat upload deduplicates both rows with zero extra embedding calls
    resp2 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Multi-Repo GitHub Export", "csv_format": "github_issues"},
        files={"file": ("gh_full.csv", csv_body, "text/csv")},
    )
    assert resp2.status_code == 201
    assert resp2.json()["job"]["imported_count"] == 0
    assert resp2.json()["job"]["duplicate_count"] == 2
    assert len(embedder.embedded_texts) == 2


def test_github_csv_rejects_missing_conflicting_repo_and_invalid_rows_and_preserves_fts_fallback(
    client_with_ingestion: Any,
) -> None:
    from app.integrations.embeddings.gemini_embedding import EmbeddingAdapterError

    client, store, _embedder, _gh, _role_map = client_with_ingestion

    # 1. Invalid repository form value -> 422 INVALID_CSV
    bad_repo_resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={
            "source_name": "Bad Repo",
            "csv_format": "github_issues",
            "repository": "https://evil.example/not-owner-repo",
        },
        files={"file": ("gh.csv", b"Number,Title\n1,Test\n", "text/csv")},
    )
    assert bad_repo_resp.status_code == 422
    assert bad_repo_resp.json()["detail"]["code"] == "INVALID_CSV"

    # 2. Row-level errors: missing repo identity, conflicting repo vs URL, bad number, bad date
    mixed_csv = (
        b"Number,Title,URL,Repository,Created\n"
        b'10,"Missing repo row",,,2026-11-01T00:00:00Z\n'
        b'11,"Conflicting repo row",https://github.com/org-a/repo1/issues/11,org-b/repo2,2026-11-01T00:00:00Z\n'
        b'abc,"Bad issue number",https://github.com/org-a/repo1/issues/12,org-a/repo1,2026-11-01T00:00:00Z\n'
        b'13,"Bad date row",https://github.com/org-a/repo1/issues/13,org-a/repo1,not-a-date\n'
        b'14,"Valid issue from URL only",https://github.com/org-a/repo1/issues/14,,2026-11-01T00:00:00Z\n'
    )

    class _FailingEmbedder:
        model_id = "gemini-embedding-2"
        dimensions = 1536

        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingAdapterError(
                "Gemini embedding call failed [quota_exhausted, HTTP 429]",
                error_category="quota_exhausted",
                http_status=429,
            )

        def embed_query(self, text: str) -> list[float]:
            raise EmbeddingAdapterError("unavailable")

    app.dependency_overrides[v1_routes.get_optional_embedding_adapter] = (
        lambda: _FailingEmbedder()
    )

    resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Mixed Validation GitHub CSV", "csv_format": "github_issues"},
        files={"file": ("mixed.csv", mixed_csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    job = resp.json()["job"]
    assert job["status"] == "PARTIAL"
    assert job["imported_count"] == 1
    assert job["rejected_count"] == 4
    err_fields = {e["field"] for e in job["errors"]}
    assert {"repository", "number", "created_at", "embedding"}.issubset(err_fields)
    # Valid record retained with NULL embedding for FTS search
    retained = list(store._feedback.values())
    assert len(retained) == 1
    assert retained[0].external_id == "gh:org-a/repo1#14"
    assert retained[0].embedding is None


def test_github_csv_flexible_aliases_whitespace_conflicts_and_url_derivation(
    client_with_ingestion: Any,
) -> None:
    client, store, _embedder, _gh, _role_map = client_with_ingestion

    # 1. All approved aliases + header whitespace + URL-derived repo & issue_number
    alias_csv = (
        b"  issue_number ,  subject  , description , status , tags , author , created_at , updated_at , closed_at , html_url , repo \n"
        b'77,"SSO SAML failure","403 during Okta callback",OPEN,"bug, auth",erin,2026-11-01T10:00:00Z,2026-11-02T10:00:00Z,,https://github.com/Acme/Portal/issues/77,Acme/Portal\n'
    )
    resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Alias GitHub CSV", "csv_format": "github_issues"},
        files={"file": ("alias.csv", alias_csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["job"]["status"] == "COMPLETED"
    assert resp.json()["job"]["imported_count"] == 1
    rec = next(iter(store._feedback.values()))
    assert rec.external_id == "gh:acme/portal#77"
    assert rec.title == "SSO SAML failure"
    assert rec.body == "403 during Okta callback"
    assert rec.source_metadata["repository"] == "acme/portal"
    assert rec.source_metadata["state"] == "open"
    assert rec.source_metadata["labels"] == ["bug", "auth"]
    assert rec.source_metadata["author"] == "erin"
    assert rec.source_metadata["updated_at"] == "2026-11-02T10:00:00+00:00"
    assert rec.source_metadata["closed_at"] is None

    # 2. Derive BOTH issue_number AND repository from valid GitHub issue URL (no Number/Repository columns)
    url_only_csv = (
        b"Title,URL,Created\n"
        b'"Derived from URL only",https://github.com/Org-X/App/issues/99,2026-11-05T08:00:00Z\n'
    )
    resp_url = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "URL Derived GitHub CSV", "csv_format": "github_issues"},
        files={"file": ("url_only.csv", url_only_csv, "text/csv")},
    )
    assert resp_url.status_code == 201, resp_url.text
    assert resp_url.json()["job"]["status"] == "COMPLETED"
    assert resp_url.json()["job"]["imported_count"] == 1
    by_ext = {r.external_id: r for r in store._feedback.values()}
    assert "gh:org-x/app#99" in by_ext
    rec_99 = by_ext["gh:org-x/app#99"]
    assert rec_99.source_metadata["repository"] == "org-x/app"
    assert rec_99.source_metadata["issue_number"] == 99
    # Absent Labels column -> None (unknown), distinct from known empty []
    assert rec_99.source_metadata["labels"] is None

    # 3. Conflict between URL repo and form repository when row Repository column is absent
    conflict_url_csv = (
        b"Number,Title,URL,Created\n"
        b'100,"Conflict URL vs form repo",https://github.com/org-a/repo-one/issues/100,2026-11-05T08:00:00Z\n'
    )
    resp_conflict = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={
            "source_name": "Conflict URL Form Repo",
            "csv_format": "github_issues",
            "repository": "org-b/repo-two",
        },
        files={"file": ("conflict.csv", conflict_url_csv, "text/csv")},
    )
    assert resp_conflict.status_code == 201, resp_conflict.text
    assert resp_conflict.json()["job"]["status"] == "FAILED"
    assert resp_conflict.json()["job"]["rejected_count"] == 1
    assert resp_conflict.json()["job"]["errors"][0]["field"] == "repository"

    # 4. Conflicting aliases in header row (Title + subject) -> FAILED header error
    conflicting_headers_csv = b"Number,Title,subject\n1,First,Second\n"
    resp_hdr = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={
            "source_name": "Conflicting Headers",
            "csv_format": "github_issues",
            "repository": "acme/web",
        },
        files={"file": ("bad_hdr.csv", conflicting_headers_csv, "text/csv")},
    )
    assert resp_hdr.status_code == 201, resp_hdr.text
    hdr_job = resp_hdr.json()["job"]
    assert hdr_job["status"] == "FAILED"
    assert hdr_job["imported_count"] == 0
    assert hdr_job["errors"][0]["field"] == "headers"
    assert "Conflicting" in hdr_job["errors"][0]["message"]


def test_standard_csv_regression_never_auto_switches_to_github_mode(
    client_with_ingestion: Any,
) -> None:
    client, store, _embedder, _gh, _role_map = client_with_ingestion

    # 1. Omitting csv_format on a GitHub-style title-only CSV MUST fail standard validation
    gh_csv = b"Number,Title,State,Author,Labels,Created\n1,Title only issue,open,alice,bug,2026-11-01T00:00:00Z\n"
    resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Default Standard Format"},
        files={"file": ("gh_as_std.csv", gh_csv, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    job = resp.json()["job"]
    assert job["status"] == "FAILED"
    assert job["imported_count"] == 0
    assert job["errors"][0]["field"] == "headers"
    assert "body (or description)" in job["errors"][0]["message"]
    assert len(store._feedback) == 0

    # 2. Standard CSV missing title or missing body on rows remains invalid
    std_invalid_rows = (
        b"title,body\n"
        b',Missing title body\n'
        b'Missing body title,\n'
        b'Valid title,Valid body\n'
    )
    resp2 = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Standard Validation Check"},
        files={"file": ("std.csv", std_invalid_rows, "text/csv")},
    )
    assert resp2.status_code == 201, resp2.text
    job2 = resp2.json()["job"]
    assert job2["status"] == "PARTIAL"
    assert job2["imported_count"] == 1
    assert job2["rejected_count"] == 2
    assert {e["field"] for e in job2["errors"]} == {"title", "body"}


def test_github_csv_metadata_empty_vs_unknown_backfill_fts_exclusion_and_cross_source_scope(
    client_with_ingestion: Any,
) -> None:
    from unittest.mock import MagicMock, patch

    from app.db.ingestion import IngestedFeedbackRecord, PostgresIngestionStore
    from app.services.ingestion_service import TITLE_ONLY_GITHUB_BODY_PLACEHOLDER

    client, store, embedder, _gh, _role_map = client_with_ingestion

    # 1. Present empty Labels cell -> [] (known empty), in-file duplicate embeds only once
    csv_body = (
        b"Number,Title,Labels,Repository,Created\n"
        b'50,"Title only empty labels","",Acme/Web,2026-11-10T00:00:00Z\n'
        b'50,"Title only empty labels","",acme/web,2026-11-10T00:00:00Z\n'
    )
    resp = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Source Alpha", "csv_format": "github_issues"},
        files={"file": ("gh_dedup.csv", csv_body, "text/csv")},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["job"]["imported_count"] == 1
    assert resp.json()["job"]["duplicate_count"] == 1
    assert len(embedder.embedded_texts) == 1
    assert embedder.embedded_texts[0] == "title: none | text: Title only empty labels"
    rec = next(iter(store._feedback.values()))
    assert rec.source_metadata["labels"] == []
    assert rec.source_metadata["repository"] == "acme/web"

    # 2. Embedding backfill ALSO excludes generated title-only placeholder
    embedder.embedded_texts.clear()
    bf = client.post(
        f"/api/v1/workspaces/{WS_A}/embeddings/backfill",
        headers={"Authorization": "Bearer valid-token"},
        json={"limit": 10, "force_reembed": True},
    )
    assert bf.status_code == 200, bf.text
    assert bf.json()["updated"] == 1
    assert embedder.embedded_texts == ["title: none | text: Title only empty labels"]
    assert "No issue description provided" not in embedder.embedded_texts[0]

    # 3. Importing the same issue under a DIFFERENT source_name creates a separate source_id
    #    (existing uniqueness scope is (workspace_id, source_id, external_id))
    resp_other_src = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Source Beta", "csv_format": "github_issues"},
        files={"file": ("gh_dedup.csv", csv_body, "text/csv")},
    )
    assert resp_other_src.status_code == 201, resp_other_src.text
    assert resp_other_src.json()["job"]["imported_count"] == 1
    assert len(store._feedback) == 2

    # 4. PostgresIngestionStore.insert_feedback_records SQL contract excludes placeholder from FTS
    pg_store = PostgresIngestionStore("postgresql://user:pass@localhost:5432/db")
    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = {"id": str(uuid.uuid4())}
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_cur
    fake_ctx.__exit__.return_value = False
    with patch("app.db.ingestion.tenant_scoped_cursor", return_value=fake_ctx):
        pg_store.insert_feedback_records(
            workspace_id=WS_A,
            source_id=uuid.uuid4(),
            dataset_version="ingested_v1",
            records=[
                IngestedFeedbackRecord(
                    external_id="gh:acme/web#50",
                    title="Title only FTS check",
                    body=TITLE_ONLY_GITHUB_BODY_PLACEHOLDER,
                    severity="unspecified",
                    source_metadata={"title_only": True, "repository": "acme/web"},
                )
            ],
        )
    executed_sql, executed_params = fake_cur.execute.call_args[0]
    assert "source_metadata" in executed_sql
    assert "to_tsvector('english'" in executed_sql
    # Params index 8 = title for FTS, index 9 = fts_body (MUST be empty string, NOT placeholder)
    assert executed_params[8] == "Title only FTS check"
    assert executed_params[9] == ""


def test_github_csv_option_a_rejects_missing_or_invalid_created_timestamp_never_fabricates(
    client_with_ingestion: Any,
) -> None:
    client, store, _embedder, _gh, _role_map = client_with_ingestion

    # 1. Missing Created/CreatedAt/created_at header -> FAILED header error
    no_created_header_csv = b"Number,Title,Repository\n1,No created column,acme/web\n"
    resp_hdr = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Missing Created Col", "csv_format": "github_issues"},
        files={"file": ("no_created.csv", no_created_header_csv, "text/csv")},
    )
    assert resp_hdr.status_code == 201, resp_hdr.text
    hdr_job = resp_hdr.json()["job"]
    assert hdr_job["status"] == "FAILED"
    assert hdr_job["imported_count"] == 0
    assert hdr_job["errors"][0]["field"] == "headers"
    assert "Created" in hdr_job["errors"][0]["message"]
    assert len(store._feedback) == 0

    # 2. Row with blank Created or invalid date -> rejected with field="created_at"; valid row imported
    mixed_dates_csv = (
        b"Number,Title,Repository,Created\n"
        b'10,"Blank created date",acme/web,\n'
        b'11,"Invalid created date",acme/web,not-a-timestamp\n'
        b'12,"Valid source timestamp",acme/web,2026-10-15T12:30:00Z\n'
    )
    resp_rows = client.post(
        f"/api/v1/workspaces/{WS_A}/sources/csv",
        headers={"Authorization": "Bearer valid-token"},
        data={"source_name": "Mixed Dates CSV", "csv_format": "github_issues"},
        files={"file": ("mixed_dates.csv", mixed_dates_csv, "text/csv")},
    )
    assert resp_rows.status_code == 201, resp_rows.text
    job = resp_rows.json()["job"]
    assert job["status"] == "PARTIAL"
    assert job["imported_count"] == 1
    assert job["rejected_count"] == 2
    assert [e["field"] for e in job["errors"]] == ["created_at", "created_at"]
    assert [e["row_number"] for e in job["errors"]] == [2, 3]
    records = list(store._feedback.values())
    assert len(records) == 1
    assert records[0].external_id == "gh:acme/web#12"
    assert records[0].created_at.isoformat() == "2026-10-15T12:30:00+00:00"
    assert "created_at_missing" not in records[0].source_metadata


