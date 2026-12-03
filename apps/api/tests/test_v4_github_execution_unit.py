"""Red-first unit tests for V4-S1 Approved GitHub Issue Creation (FR-082).

100% clean-env CI-hermetic (zero apps/api/.env dependency): injects MemorySaver,
InMemoryGovernanceStore, and respx-backed GitHubIssueExecutor via FastAPI overrides.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import respx
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from app.api.v1.routes import (
    get_approval_checkpointer_factory,
    get_database_url,
    get_github_issue_executor,
    get_governance_store,
    require_workspace_member,
)
from app.core.auth import (
    AuthenticatedUser,
    WorkspaceAuthContext,
    WorkspaceRole,
    get_jwt_verifier,
    get_membership_lookup,
)
from app.db.governance import InMemoryGovernanceStore
from app.main import create_app
from app.tools.github_execution import (
    DEFAULT_RECONCILE_BACKOFF_SECONDS,
    GitHubExecutionSettings,
    GitHubIssueExecutor,
    build_idempotency_marker,
)

WS_A = uuid.UUID("00000000-0000-4000-8000-000000000001")
WS_B = uuid.UUID("00000000-0000-4000-8000-000000000002")
USER_ADMIN = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
USER_PM = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
USER_ANALYST = uuid.UUID("00000000-0000-4000-8000-0000000000cc")
USER_VIEWER = uuid.UUID("00000000-0000-4000-8000-0000000000dd")

SANDBOX_REPO = "mphanee432-tech/productpulse-v4-sandbox"
FAKE_TOKEN = "github_pat_V4_S1_NEVER_LEAK_99999"


def _make_executor(*, enabled: bool = True, allowed: str = SANDBOX_REPO) -> GitHubIssueExecutor:
    return GitHubIssueExecutor(
        settings=GitHubExecutionSettings(
            github_execution_enabled=enabled,
            github_execution_token=SecretStr(FAKE_TOKEN),
            github_execution_allowed_repos=allowed,
        ),
        reconcile_backoff_seconds=(0.0, 0.0, 0.0),
    )


def _build_client(
    *,
    role: WorkspaceRole,
    workspace_id: uuid.UUID,
    gov_store: InMemoryGovernanceStore,
    saver: MemorySaver,
    executor: GitHubIssueExecutor,
) -> TestClient:
    app = create_app()
    uid_map = {
        "admin": USER_ADMIN,
        "pm": USER_PM,
        "analyst": USER_ANALYST,
        "viewer": USER_VIEWER,
    }

    def _override_member() -> WorkspaceAuthContext:
        return WorkspaceAuthContext(
            user=AuthenticatedUser(user_id=uid_map[role], email=f"{role}@productpulse.local"),
            workspace_id=workspace_id,
            role=role,
        )

    @contextlib.contextmanager
    def _mem_cp() -> Iterator[MemorySaver]:
        yield saver

    app.dependency_overrides[require_workspace_member] = _override_member
    app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    app.dependency_overrides[get_governance_store] = lambda: gov_store
    app.dependency_overrides[get_approval_checkpointer_factory] = lambda: _mem_cp
    app.dependency_overrides[get_github_issue_executor] = lambda: executor
    return TestClient(app)


def test_default_reconcile_backoff_matches_empirical_github_lag() -> None:
    assert DEFAULT_RECONCILE_BACKOFF_SECONDS == (1.0, 2.0, 4.0)


def test_create_github_issue_validation_allowlist_and_edit_guards() -> None:
    gov_store = InMemoryGovernanceStore()
    saver = MemorySaver()

    # Disabled execution -> 403 EXECUTION_DISABLED
    disabled_client = _build_client(
        role="pm",
        workspace_id=WS_A,
        gov_store=gov_store,
        saver=saver,
        executor=_make_executor(enabled=False),
    )
    r_disabled = disabled_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue",
            "title": "Valid title",
            "payload_json": {
                "target_repo": SANDBOX_REPO,
                "title": "Issue title",
                "body": "Issue body",
            },
        },
    )
    assert r_disabled.status_code == 403
    assert r_disabled.json()["detail"]["code"] == "EXECUTION_DISABLED"

    pm_client = _build_client(
        role="pm",
        workspace_id=WS_A,
        gov_store=gov_store,
        saver=saver,
        executor=_make_executor(enabled=True),
    )

    # Invalid payload (bad repo format) -> 422
    r_bad_payload = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue",
            "title": "Bad repo format",
            "payload_json": {
                "target_repo": "not-a-valid-repo",
                "title": "Issue title",
                "body": "Issue body",
            },
        },
    )
    assert r_bad_payload.status_code == 422

    # Non-allow-listed repo on propose -> 403 REPO_NOT_ALLOWED
    r_disallowed = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue",
            "title": "Disallowed repo",
            "payload_json": {
                "target_repo": "octocat/hello-world",
                "title": "Issue title",
                "body": "Issue body",
            },
        },
    )
    assert r_disallowed.status_code == 403
    assert r_disallowed.json()["detail"]["code"] == "REPO_NOT_ALLOWED"

    # Valid proposal succeeds -> 201 pending
    r_ok = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals",
        json={
            "action_type": "create_github_issue",
            "title": "Sandbox Issue v1",
            "payload_json": {
                "target_repo": SANDBOX_REPO,
                "title": "Sandbox Issue v1",
                "body": "Grounded summary.",
                "labels": ["v4-s1"],
            },
        },
    )
    assert r_ok.status_code == 201
    v1_id = r_ok.json()["id"]

    # Non-allow-listed repo on /edit -> 403 REPO_NOT_ALLOWED
    r_edit_disallowed = pm_client.post(
        f"/api/v1/workspaces/{WS_A}/approvals/{v1_id}/edit",
        json={
            "payload_json": {
                "target_repo": "evil/prod-repo",
                "title": "Hijacked repo",
                "body": "Should fail closed on edit.",
            },
            "rationale": "Attempt repo swap",
        },
    )
    assert r_edit_disallowed.status_code == 403
    assert r_edit_disallowed.json()["detail"]["code"] == "REPO_NOT_ALLOWED"


def test_approve_create_github_issue_atomic_execute_replay_tamper_rbac_and_v3_dry_run() -> None:
    gov_store = InMemoryGovernanceStore()
    saver = MemorySaver()
    executor = _make_executor(enabled=True)

    # Unauthenticated -> 401
    assert TestClient(create_app()).get(f"/api/v1/workspaces/{WS_A}/approvals").status_code == 401

    # Non-member -> 403
    nm_app = create_app()
    nm_app.dependency_overrides[get_jwt_verifier] = lambda: (
        lambda _t: AuthenticatedUser(user_id=USER_ADMIN, email="outsider@productpulse.local")
    )
    nm_app.dependency_overrides[get_database_url] = lambda: "postgresql://unit-test-unused"
    nm_app.dependency_overrides[get_membership_lookup] = lambda: (lambda *_a, **_kw: None)
    assert (
        TestClient(nm_app, headers={"Authorization": "Bearer valid"})
        .get(f"/api/v1/workspaces/{WS_A}/approvals")
        .status_code
        == 403
    )

    pm_client = _build_client(
        role="pm", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    analyst_client = _build_client(
        role="analyst", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    ws_b_admin = _build_client(
        role="admin", workspace_id=WS_B, gov_store=gov_store, saver=saver, executor=executor
    )

    with respx.mock(assert_all_called=False) as router:
        post_route = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                201,
                json={
                    "number": 12,
                    "html_url": f"https://github.com/{SANDBOX_REPO}/issues/12",
                },
            )
        )

        # Propose Tier-3 GitHub issue
        prop = pm_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals",
            json={
                "action_type": "create_github_issue",
                "title": "Ship async export worker",
                "payload_json": {
                    "target_repo": SANDBOX_REPO,
                    "title": "Ship async export worker",
                    "body": "Backed by 36 enterprise tickets.",
                    "labels": ["enterprise"],
                },
            },
        )
        assert prop.status_code == 201
        app_rec = prop.json()
        app_id = app_rec["id"]
        assert post_route.call_count == 0

        # Analyst -> 403 INSUFFICIENT_ROLE; Cross-workspace -> 404
        assert (
            analyst_client.post(
                f"/api/v1/workspaces/{WS_A}/approvals/{app_id}/decision",
                json={"decision": "approve", "payload_hash": app_rec["payload_hash"]},
            ).status_code
            == 403
        )
        assert (
            ws_b_admin.post(
                f"/api/v1/workspaces/{WS_B}/approvals/{app_id}/decision",
                json={"decision": "approve", "payload_hash": app_rec["payload_hash"]},
            ).status_code
            == 404
        )

        # Tampered hash -> 409 APPROVAL_PAYLOAD_MISMATCH, 0 GitHub calls
        tamper = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{app_id}/decision",
            json={"decision": "approve", "payload_hash": "0" * 64},
        )
        assert tamper.status_code == 409
        assert tamper.json()["detail"]["code"] == "APPROVAL_PAYLOAD_MISMATCH"
        assert post_route.call_count == 0

        # Admin approves -> atomic reservation -> executes once -> persists external URL & ID
        approved = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{app_id}/decision",
            json={
                "decision": "approve",
                "payload_hash": app_rec["payload_hash"],
                "rationale": "Approved for sandbox.",
            },
        )
        assert approved.status_code == 200
        decided = approved.json()
        assert decided["status"] == "executed"
        assert decided["external_resource_id"] == "12"
        assert decided["external_resource_url"] == f"https://github.com/{SANDBOX_REPO}/issues/12"
        assert decided["execution_error"] is None
        assert post_route.call_count == 1
        assert FAKE_TOKEN not in json.dumps(decided)

        # Replay returns 409 with 0 extra GitHub calls
        replay = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{app_id}/decision",
            json={"decision": "approve", "payload_hash": app_rec["payload_hash"]},
        )
        assert replay.status_code == 409
        assert post_route.call_count == 1

        # Existing V3 dry-run action type still returns dry_run: True with 0 GitHub calls
        draft_prop = pm_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals",
            json={
                "action_type": "create_github_issue_draft",
                "title": "V3 dry-run draft",
                "payload_json": {"summary": "Dry run only"},
            },
        ).json()
        draft_dec = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{draft_prop['id']}/decision",
            json={"decision": "approve", "payload_hash": draft_prop["payload_hash"]},
        )
        assert draft_dec.status_code == 200
        assert draft_dec.json()["execution_result_json"]["dry_run"] is True
        assert post_route.call_count == 1


def test_timeout_reconciliation_and_401_redacted_execution_failed_outcomes() -> None:
    gov_store = InMemoryGovernanceStore()
    saver = MemorySaver()
    executor = _make_executor(enabled=True)
    pm_client = _build_client(
        role="pm", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )

    def _propose(title: str) -> dict[str, Any]:
        r = pm_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals",
            json={
                "action_type": "create_github_issue",
                "title": title,
                "payload_json": {
                    "target_repo": SANDBOX_REPO,
                    "title": title,
                    "body": "Body text",
                },
            },
        )
        assert r.status_code == 201
        return r.json()

    # Case 1: Timeout + marker found -> executed (reconciled=True)
    p1 = _propose("Timeout recover")
    marker1 = build_idempotency_marker(p1["idempotency_key"])
    with respx.mock() as router:
        post1 = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            side_effect=httpx.ReadTimeout("timeout")
        )
        router.get(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "number": 55,
                        "html_url": f"https://github.com/{SANDBOX_REPO}/issues/55",
                        "body": f"Body\n\n{marker1}",
                    }
                ],
            )
        )
        d1 = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{p1['id']}/decision",
            json={"decision": "approve", "payload_hash": p1["payload_hash"]},
        )
        assert d1.status_code == 200
        b1 = d1.json()
        assert b1["status"] == "executed"
        assert b1["external_resource_id"] == "55"
        assert b1["execution_result_json"]["reconciled"] is True
        assert post1.call_count == 1

    # Case 2: Timeout + marker absent -> needs_reconciliation (still 1 POST only)
    p2 = _propose("Timeout unresolved")
    with respx.mock() as router:
        post2 = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            side_effect=httpx.ReadTimeout("timeout")
        )
        router.get(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(200, json=[])
        )
        d2 = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{p2['id']}/decision",
            json={"decision": "approve", "payload_hash": p2["payload_hash"]},
        )
        assert d2.status_code == 200
        b2 = d2.json()
        assert b2["status"] == "needs_reconciliation"
        assert b2["external_resource_id"] is None
        assert post2.call_count == 1

    # Case 3: 401 -> execution_failed with token-redacted execution_error
    p3 = _propose("Auth error redaction")
    with respx.mock() as router:
        router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(401, json={"message": f"Bad token {FAKE_TOKEN}"})
        )
        d3 = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{p3['id']}/decision",
            json={"decision": "approve", "payload_hash": p3["payload_hash"]},
        )
        assert d3.status_code == 200
        b3 = d3.json()
        assert b3["status"] == "execution_failed"
        assert b3["execution_error"] is not None
        assert FAKE_TOKEN not in b3["execution_error"]
        assert FAKE_TOKEN not in json.dumps(b3)


def test_list_approvals_sql_selects_external_columns_and_legacy_row_fallback() -> None:
    import inspect

    from app.db.governance import PostgresGovernanceStore, _row_to_approval

    # 1. PostgresGovernanceStore.list_approvals MUST select external_resource_id/url & execution_error
    list_src = inspect.getsource(PostgresGovernanceStore.list_approvals)
    assert "external_resource_id" in list_src
    assert "external_resource_url" in list_src
    assert "execution_error" in list_src

    # 2. Legacy/already-executed row with null external_resource_* but execution_result_json resolves cleanly
    legacy_row: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "workspace_id": str(WS_A),
        "investigation_id": None,
        "thread_id": "approval-legacy-5",
        "action_type": "create_github_issue",
        "action_version": 1,
        "title": "Legacy Issue #5",
        "payload_json": {"target_repo": SANDBOX_REPO, "title": "Legacy", "body": "Body"},
        "payload_hash": "a" * 64,
        "status": "executed",
        "idempotency_key": "ws:gh:legacy-5",
        "requested_by": str(USER_PM),
        "decided_by": str(USER_ADMIN),
        "decision_rationale": "Approved",
        "execution_result_json": {
            "status": "executed",
            "issue_number": 5,
            "issue_url": f"https://github.com/{SANDBOX_REPO}/issues/5",
        },
        "external_resource_id": None,
        "external_resource_url": None,
        "execution_error": None,
        "decided_at": "2026-12-03T00:00:00+00:00",
        "executed_at": "2026-12-03T00:00:01+00:00",
        "created_at": "2026-12-03T00:00:00+00:00",
    }
    rec = _row_to_approval(legacy_row)
    assert rec.external_resource_id == "5"
    assert rec.external_resource_url == f"https://github.com/{SANDBOX_REPO}/issues/5"

    # 3. End-to-end API: POST /decision AND subsequent GET /approvals both return external_resource_*
    gov_store = InMemoryGovernanceStore()
    saver = MemorySaver()
    executor = _make_executor(enabled=True)
    pm_client = _build_client(
        role="pm", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    admin_client = _build_client(
        role="admin", workspace_id=WS_A, gov_store=gov_store, saver=saver, executor=executor
    )
    with respx.mock() as router:
        router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                201,
                json={"number": 5, "html_url": f"https://github.com/{SANDBOX_REPO}/issues/5"},
            )
        )
        prop = pm_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals",
            json={
                "action_type": "create_github_issue",
                "title": "Smoke Issue #5",
                "payload_json": {
                    "target_repo": SANDBOX_REPO,
                    "title": "Smoke Issue #5",
                    "body": "Live smoke test",
                },
            },
        ).json()
        dec = admin_client.post(
            f"/api/v1/workspaces/{WS_A}/approvals/{prop['id']}/decision",
            json={"decision": "approve", "payload_hash": prop["payload_hash"]},
        )
        assert dec.status_code == 200
        assert dec.json()["external_resource_id"] == "5"
        assert dec.json()["external_resource_url"] == f"https://github.com/{SANDBOX_REPO}/issues/5"

        listed = admin_client.get(f"/api/v1/workspaces/{WS_A}/approvals")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["external_resource_id"] == "5"
        assert items[0]["external_resource_url"] == f"https://github.com/{SANDBOX_REPO}/issues/5"
