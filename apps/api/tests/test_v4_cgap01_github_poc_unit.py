"""Red-first offline unit tests for CGAP-01 (FR-082) GitHub Issue Creation Sandbox POC.

Proves all 6 Tier-3 external-execution safety properties using `respx` (zero live token):
1. Non-allow-listed repo fails closed (`REPO_NOT_ALLOWED`) with zero HTTP calls.
2. Disabled flag (`EXECUTION_DISABLED`) or empty token (`TOKEN_MISSING`) fails closed with zero HTTP calls.
3. Valid approved payload returns 201 -> `status="executed"` with `issue_number`, `issue_url`, and embedded idempotency marker.
4. 401/403 returns `status="execution_failed"` and never leaks `GITHUB_EXECUTION_TOKEN`.
5. Timeout triggers GET reconciliation: recovers issue when marker exists (`reconciled=True`, 1 POST total) and returns `needs_reconciliation` when absent (still 1 POST total — zero blind retry POST).
6. Integration with `approval_graph.py`: pending/rejected/tampered/unauthorized never invoke executor; only authorized admin/pm approval with matching `payload_hash` executes exactly once.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
import respx
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from app.orchestration.approval_graph import resume_approval_graph, start_approval_graph
from app.services.governance import ApprovalPayloadMismatchError, compute_payload_hash
from app.tools.github_execution import (
    CreateGitHubIssuePayload,
    GitHubExecutionSettings,
    GitHubIssueExecutor,
    build_idempotency_marker,
    parse_allowed_repos,
)

SANDBOX_REPO = "owner/productpulse-sandbox"
FAKE_TOKEN = "github_pat_SUPER_SECRET_SHOULD_NEVER_LEAK_12345"


def _enabled_settings(allowed: str = SANDBOX_REPO) -> GitHubExecutionSettings:
    return GitHubExecutionSettings(
        github_execution_enabled=True,
        github_execution_token=SecretStr(FAKE_TOKEN),
        github_execution_allowed_repos=allowed,
    )


def test_parse_allowed_repos_and_non_allowlisted_repo_fails_closed_zero_http() -> None:
    parsed = parse_allowed_repos(" Owner/Sandbox-One , owner/sandbox-two , ")
    assert parsed == frozenset({"owner/sandbox-one", "owner/sandbox-two"})

    with respx.mock(assert_all_called=False) as router:
        executor = GitHubIssueExecutor(settings=_enabled_settings(SANDBOX_REPO))
        result = executor.execute(
            payload=CreateGitHubIssuePayload(
                target_repo="evil-org/prod-repo",
                title="Should never leave local process",
                body="Blocked by allow-list.",
            ),
            idempotency_key="ws1:gh:001",
        )
        assert result.status == "execution_failed"
        assert result.error_code == "REPO_NOT_ALLOWED"
        assert result.http_status == 403
        assert len(router.calls) == 0


def test_disabled_flag_and_missing_token_fail_closed_zero_http() -> None:
    payload = CreateGitHubIssuePayload(
        target_repo=SANDBOX_REPO,
        title="Disabled execution check",
        body="Should fail closed.",
    )

    with respx.mock(assert_all_called=False) as router:
        disabled_settings = GitHubExecutionSettings(
            github_execution_enabled=False,
            github_execution_token=SecretStr(FAKE_TOKEN),
            github_execution_allowed_repos=SANDBOX_REPO,
        )
        res_disabled = GitHubIssueExecutor(settings=disabled_settings).execute(
            payload=payload,
            idempotency_key="ws1:gh:disabled",
        )
        assert res_disabled.status == "execution_failed"
        assert res_disabled.error_code == "EXECUTION_DISABLED"

        no_token_settings = GitHubExecutionSettings(
            github_execution_enabled=True,
            github_execution_token=SecretStr(""),
            github_execution_allowed_repos=SANDBOX_REPO,
        )
        res_no_token = GitHubIssueExecutor(settings=no_token_settings).execute(
            payload=payload,
            idempotency_key="ws1:gh:notoken",
        )
        assert res_no_token.status == "execution_failed"
        assert res_no_token.error_code == "TOKEN_MISSING"
        assert len(router.calls) == 0


def test_valid_approved_payload_returns_201_executed_with_idempotency_marker() -> None:
    idem_key = f"ws1:gh:{uuid.uuid4()}"
    expected_marker = build_idempotency_marker(idem_key)

    with respx.mock() as router:
        post_route = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                201,
                json={
                    "number": 42,
                    "html_url": f"https://github.com/{SANDBOX_REPO}/issues/42",
                },
            )
        )

        executor = GitHubIssueExecutor(settings=_enabled_settings())
        result = executor.execute(
            payload=CreateGitHubIssuePayload(
                target_repo=SANDBOX_REPO,
                title="Fix enterprise CSV export timeout",
                body="Evidence-backed issue body.",
                labels=["enterprise", "p1"],
            ),
            idempotency_key=idem_key,
        )

        assert result.status == "executed"
        assert result.issue_number == 42
        assert result.issue_url == f"https://github.com/{SANDBOX_REPO}/issues/42"
        assert result.reconciled is False
        assert result.cost_of_undo_tier == "tier_3_irreversible"
        assert post_route.call_count == 1

        sent_body = json.loads(post_route.calls[0].request.content.decode("utf-8"))
        assert expected_marker in sent_body["body"]
        assert sent_body["labels"] == ["enterprise", "p1"]
        assert post_route.calls[0].request.headers["X-GitHub-Api-Version"] == "2022-11-28"


@pytest.mark.parametrize("status_code", [401, 403])
def test_401_403_returns_execution_failed_and_never_leaks_token(status_code: int) -> None:
    settings = _enabled_settings()
    assert FAKE_TOKEN not in repr(settings)

    with respx.mock() as router:
        router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                status_code,
                json={"message": f"Bad credentials for token {FAKE_TOKEN}"},
            )
        )
        executor = GitHubIssueExecutor(settings=settings)
        result = executor.execute(
            payload=CreateGitHubIssuePayload(
                target_repo=SANDBOX_REPO,
                title="Auth failure test",
                body="Check redaction.",
            ),
            idempotency_key="ws1:gh:authfail",
        )
        assert result.status == "execution_failed"
        assert result.http_status == status_code
        assert FAKE_TOKEN not in (result.error_message or "")
        assert FAKE_TOKEN not in json.dumps(result.model_dump())


def test_timeout_triggers_reconciliation_recovery_and_needs_reconciliation_without_duplicate_post() -> None:
    idem_recovered = "ws1:gh:timeout-recover"
    marker_recovered = build_idempotency_marker(idem_recovered)

    # Case A: POST times out, GET reconciliation finds existing issue -> status="executed", reconciled=True, 1 POST
    with respx.mock() as router:
        post_route = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            side_effect=httpx.ReadTimeout("Timed out waiting for GitHub response")
        )
        get_route = router.get(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "number": 99,
                        "html_url": f"https://github.com/{SANDBOX_REPO}/issues/99",
                        "body": f"Original body\n\n{marker_recovered}",
                    }
                ],
            )
        )

        executor = GitHubIssueExecutor(settings=_enabled_settings())
        recovered = executor.execute(
            payload=CreateGitHubIssuePayload(
                target_repo=SANDBOX_REPO,
                title="Timeout recovery check",
                body="Original body",
            ),
            idempotency_key=idem_recovered,
        )
        assert recovered.status == "executed"
        assert recovered.reconciled is True
        assert recovered.issue_number == 99
        assert recovered.issue_url == f"https://github.com/{SANDBOX_REPO}/issues/99"
        assert post_route.call_count == 1
        assert get_route.call_count == 1

    # Case B: POST times out, GET reconciliation finds NO matching marker -> status="needs_reconciliation", still 1 POST
    with respx.mock() as router:
        post_route_b = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            side_effect=httpx.ReadTimeout("Timed out")
        )
        get_route_b = router.get(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                200,
                json=[{"number": 100, "html_url": "https://github.com/x/y/issues/100", "body": "Other"}],
            )
        )

        executor_b = GitHubIssueExecutor(
            settings=_enabled_settings(),
            reconcile_backoff_seconds=(0.0, 0.0),
        )
        unresolved = executor_b.execute(
            payload=CreateGitHubIssuePayload(
                target_repo=SANDBOX_REPO,
                title="Timeout unresolved check",
                body="No match in GitHub",
            ),
            idempotency_key="ws1:gh:timeout-unresolved",
        )
        assert unresolved.status == "needs_reconciliation"
        assert unresolved.reconciled is False
        assert post_route_b.call_count == 1
        assert 1 <= get_route_b.call_count <= 3


def test_approval_graph_gate_enforces_hitl_before_github_execution() -> None:
    saver = MemorySaver()
    payload_dict: dict[str, Any] = {
        "target_repo": SANDBOX_REPO,
        "title": "Approved sandbox issue",
        "body": "Created only after explicit PM approval.",
        "labels": ["sandbox"],
    }
    payload_hash = compute_payload_hash(payload_dict)

    with respx.mock() as router:
        post_route = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(
                201,
                json={
                    "number": 7,
                    "html_url": f"https://github.com/{SANDBOX_REPO}/issues/7",
                },
            )
        )

        gh_executor = GitHubIssueExecutor(settings=_enabled_settings())
        adapter_fn = gh_executor.as_approval_executor()

        def _pause_new_thread(prefix: str) -> str:
            tid = f"{prefix}-{uuid.uuid4()}"
            state = start_approval_graph(
                checkpointer=saver,
                thread_id=tid,
                approval_id=str(uuid.uuid4()),
                workspace_id="00000000-0000-4000-8000-000000000001",
                action_type="create_github_issue_draft",
                title=payload_dict["title"],
                payload_json=payload_dict,
                payload_hash=payload_hash,
                idempotency_key=f"idem-{uuid.uuid4()}",
                executor=adapter_fn,
            )
            assert state["status"] == "WAITING_APPROVAL"
            return tid

        # 1. Pending (paused) never executes
        tid_approve = _pause_new_thread("gh-poc-approve")
        assert post_route.call_count == 0

        # 2. Tampered payload_hash blocked -> 0 HTTP calls
        tid_tamper = _pause_new_thread("gh-poc-tamper")
        with pytest.raises(ApprovalPayloadMismatchError):
            resume_approval_graph(
                checkpointer=saver,
                thread_id=tid_tamper,
                decision="approve",
                actor_user_id="00000000-0000-4000-8000-0000000000bb",
                actor_role="pm",
                expected_payload_hash="0" * 64,
                rationale="Tampered",
                executor=adapter_fn,
            )
        assert post_route.call_count == 0

        # 3. Unauthorized role (analyst) blocked -> 0 HTTP calls
        tid_unauth = _pause_new_thread("gh-poc-unauth")
        with pytest.raises(PermissionError):
            resume_approval_graph(
                checkpointer=saver,
                thread_id=tid_unauth,
                decision="approve",
                actor_user_id="00000000-0000-4000-8000-0000000000cc",
                actor_role="analyst",
                expected_payload_hash=payload_hash,
                rationale="Analyst cannot approve",
                executor=adapter_fn,
            )
        assert post_route.call_count == 0

        # 4. Rejected thread never executes -> 0 HTTP calls
        tid_reject = _pause_new_thread("gh-poc-reject")
        rejected = resume_approval_graph(
            checkpointer=saver,
            thread_id=tid_reject,
            decision="reject",
            actor_user_id="00000000-0000-4000-8000-0000000000aa",
            actor_role="admin",
            expected_payload_hash=payload_hash,
            rationale="Rejected in sandbox.",
            executor=adapter_fn,
        )
        assert rejected["status"] == "rejected"
        assert post_route.call_count == 0

        # 5. Authorized PM approval with matching payload_hash executes EXACTLY once
        approved = resume_approval_graph(
            checkpointer=saver,
            thread_id=tid_approve,
            decision="approve",
            actor_user_id="00000000-0000-4000-8000-0000000000bb",
            actor_role="pm",
            expected_payload_hash=payload_hash,
            rationale="Approved for sandbox POC.",
            executor=adapter_fn,
        )
        assert approved["status"] == "executed"
        assert approved["execution_result"]["status"] == "executed"
        assert approved["execution_result"]["issue_number"] == 7
        assert FAKE_TOKEN not in json.dumps(approved)
        assert post_route.call_count == 1


def test_reconcile_issue_retries_read_after_write_lag_with_zero_posts() -> None:
    idem_key = "ws1:gh:lag-recovery"
    marker = build_idempotency_marker(idem_key)

    with respx.mock(assert_all_called=False) as router:
        post_route = router.post(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            return_value=httpx.Response(500)
        )
        get_route = router.get(f"https://api.github.com/repos/{SANDBOX_REPO}/issues").mock(
            side_effect=[
                httpx.Response(200, json=[]),
                httpx.Response(
                    200,
                    json=[
                        {
                            "number": 1,
                            "html_url": f"https://github.com/{SANDBOX_REPO}/issues/1",
                            "body": f"Sandbox issue\n\n{marker}",
                        }
                    ],
                ),
            ]
        )

        executor = GitHubIssueExecutor(settings=_enabled_settings())
        recovered = executor.reconcile_issue(
            target_repo=SANDBOX_REPO,
            idempotency_key=idem_key,
            backoff_seconds=(0.0, 0.0),
        )
        assert recovered == (1, f"https://github.com/{SANDBOX_REPO}/issues/1")
        assert 1 < get_route.call_count <= 3
        assert post_route.call_count == 0
        assert get_route.calls[0].request.headers["Cache-Control"] == "no-cache"
        assert get_route.calls[0].request.headers["User-Agent"] == "ProductPulse-AI"
