"""Offline unit tests for V1 Module M01 (User & Workspace Management APIs)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient

from app.api.v1.routes import (
    get_database_url,
    get_workspace_store,
)
from app.core.auth import (
    AUTH_REQUIRED_CODE,
    WORKSPACE_ACCESS_DENIED_CODE,
    AuthenticatedUser,
    AuthenticationError,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.workspaces import (
    InMemoryWorkspaceStore,
    load_workspace_listing_rls_migration_sql,
)
from app.main import create_app


def _build_workspace_test_client(
    *,
    tokens: dict[str, AuthenticatedUser],
    store: InMemoryWorkspaceStore | None = None,
) -> tuple[TestClient, InMemoryWorkspaceStore]:
    app = create_app()
    ws_store = store or InMemoryWorkspaceStore()

    app.dependency_overrides[get_database_url] = lambda: "postgresql://u:p@localhost:5432/test"
    app.dependency_overrides[get_workspace_store] = lambda: ws_store

    def _verify(token: str) -> AuthenticatedUser:
        if token not in tokens:
            raise AuthenticationError("Invalid token")
        return tokens[token]

    def _lookup_role(
        _db_url: str,
        *,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> str | None:
        return ws_store.get_active_role(workspace_id=workspace_id, user_id=user_id)

    app.dependency_overrides[get_jwt_verifier] = lambda: _verify
    app.dependency_overrides[get_membership_lookup] = lambda: _lookup_role
    return TestClient(app), ws_store


class TestV1WorkspaceManagementM01:
    """Verify M01 Workspace CRUD, strict user/tenant isolation, RBAC, and RLS SQL."""

    def test_migration_0005_defines_fail_closed_user_scoped_select_policies(self) -> None:
        sql = load_workspace_listing_rls_migration_sql()
        assert "NULLIF(current_setting('app.current_user_id', true), '')::uuid" in sql
        assert "workspace_memberships_user_self_read" in sql
        assert "workspaces_member_read" in sql
        assert "TO productpulse_rls_poc" in sql

    def test_workspace_endpoints_require_valid_jwt(self) -> None:
        ws_id = uuid.uuid4()
        client, _ = _build_workspace_test_client(tokens={})

        for method, path, payload in (
            ("GET", "/api/v1/workspaces", None),
            ("POST", "/api/v1/workspaces", {"name": "Acme SaaS", "workspace_type": "real_world"}),
            ("GET", f"/api/v1/workspaces/{ws_id}", None),
        ):
            resp = client.request(method, path, json=payload)
            assert resp.status_code == 401
            assert resp.json()["detail"]["code"] == AUTH_REQUIRED_CODE

    def test_create_workspace_enrolls_creator_as_admin_and_isolates_listing(self) -> None:
        alice = AuthenticatedUser(user_id=uuid.uuid4(), email="alice@acme.test")
        bob = AuthenticatedUser(user_id=uuid.uuid4(), email="bob@other.test")
        client, _ = _build_workspace_test_client(
            tokens={"alice-jwt": alice, "bob-jwt": bob},
        )

        # Alice creates a real_world workspace and a synthetic workspace
        resp_rw = client.post(
            "/api/v1/workspaces",
            json={"name": "  PostHog OSS  ", "workspace_type": "real_world"},
            headers={"Authorization": "Bearer alice-jwt"},
        )
        assert resp_rw.status_code == 201
        ws_rw: dict[str, Any] = resp_rw.json()
        assert ws_rw["name"] == "PostHog OSS"
        assert ws_rw["workspace_type"] == "real_world"
        assert ws_rw["role"] == "admin"

        resp_syn = client.post(
            "/api/v1/workspaces",
            json={"name": "TaskFlow Sandbox", "workspace_type": "synthetic"},
            headers={"Authorization": "Bearer alice-jwt"},
        )
        assert resp_syn.status_code == 201
        ws_syn = resp_syn.json()
        assert ws_syn["workspace_type"] == "synthetic"
        assert ws_syn["role"] == "admin"

        # Bob creates his own workspace
        resp_bob = client.post(
            "/api/v1/workspaces",
            json={"name": "Bob Private Corp", "workspace_type": "real_world"},
            headers={"Authorization": "Bearer bob-jwt"},
        )
        assert resp_bob.status_code == 201
        ws_bob = resp_bob.json()

        # Alice lists ONLY her 2 workspaces (zero leakage of Bob's workspace)
        list_alice = client.get(
            "/api/v1/workspaces",
            headers={"Authorization": "Bearer alice-jwt"},
        )
        assert list_alice.status_code == 200
        alice_ids = {w["id"] for w in list_alice.json()["workspaces"]}
        assert alice_ids == {ws_rw["id"], ws_syn["id"]}
        assert ws_bob["id"] not in alice_ids

        # Bob lists ONLY his 1 workspace
        list_bob = client.get(
            "/api/v1/workspaces",
            headers={"Authorization": "Bearer bob-jwt"},
        )
        assert list_bob.status_code == 200
        assert [w["id"] for w in list_bob.json()["workspaces"]] == [ws_bob["id"]]

        # Alice can read her own workspace detail (200)
        detail_alice = client.get(
            f"/api/v1/workspaces/{ws_rw['id']}",
            headers={"Authorization": "Bearer alice-jwt"},
        )
        assert detail_alice.status_code == 200
        assert detail_alice.json()["id"] == ws_rw["id"]
        assert detail_alice.json()["role"] == "admin"

        # Alice is denied access to Bob's workspace AND random UUID with identical 403 code
        for forbidden_id in (ws_bob["id"], str(uuid.uuid4())):
            denied = client.get(
                f"/api/v1/workspaces/{forbidden_id}",
                headers={"Authorization": "Bearer alice-jwt"},
            )
            assert denied.status_code == 403
            assert denied.json()["detail"]["code"] == WORKSPACE_ACCESS_DENIED_CODE

    def test_viewer_can_read_workspace_detail_and_validation_rejects_bad_names(self) -> None:
        viewer = AuthenticatedUser(user_id=uuid.uuid4(), email="viewer@acme.test")
        client, store = _build_workspace_test_client(tokens={"viewer-jwt": viewer})

        ws_id = uuid.uuid4()
        store.seed_membership(
            workspace_id=ws_id,
            name="Read-Only Workspace",
            workspace_type="synthetic",
            user_id=viewer.user_id,
            role="viewer",
        )

        # Viewer can read workspace detail (200) with role == "viewer"
        resp_detail = client.get(
            f"/api/v1/workspaces/{ws_id}",
            headers={"Authorization": "Bearer viewer-jwt"},
        )
        assert resp_detail.status_code == 200
        assert resp_detail.json()["role"] == "viewer"

        # Invalid workspace name (too short / blank) rejected with 422
        resp_short = client.post(
            "/api/v1/workspaces",
            json={"name": "A", "workspace_type": "real_world"},
            headers={"Authorization": "Bearer viewer-jwt"},
        )
        assert resp_short.status_code == 422

        # Viewer attempting investigation on that workspace still gets 403 WORKSPACE_ACCESS_DENIED
        resp_inv = client.post(
            f"/api/v1/workspaces/{ws_id}/investigations/v0",
            json={"query": "Why has enterprise customer churn increased?"},
            headers={"Authorization": "Bearer viewer-jwt"},
        )
        assert resp_inv.status_code == 403
        assert resp_inv.json()["detail"]["code"] == WORKSPACE_ACCESS_DENIED_CODE
