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
