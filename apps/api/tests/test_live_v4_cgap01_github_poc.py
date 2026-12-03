"""Opt-in live sandbox POC test for CGAP-01 (FR-082 GitHub Issue Creation).

Skipped unless `RUN_LIVE_GITHUB_POC=1` is explicitly set in the shell alongside:
- `GITHUB_EXECUTION_ENABLED=true`
- `GITHUB_EXECUTION_TOKEN=<fine-grained single-repo PAT with Issues: Read & Write>`
- `GITHUB_EXECUTION_ALLOWED_REPOS=<owner/sandbox-repo>`
"""

from __future__ import annotations

import os
import uuid

import pytest

from app.tools.github_execution import (
    CreateGitHubIssuePayload,
    GitHubExecutionSettings,
    GitHubIssueExecutor,
)


@pytest.mark.live_github
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_GITHUB_POC") != "1",
    reason="Opt-in live GitHub sandbox POC; set RUN_LIVE_GITHUB_POC=1 to execute.",
)
def test_live_cgap01_github_sandbox_allowlist_create_and_reconcile() -> None:
    settings = GitHubExecutionSettings()
    assert settings.github_execution_enabled is True, "Set GITHUB_EXECUTION_ENABLED=true"
    assert settings.allowed_repos, "Set GITHUB_EXECUTION_ALLOWED_REPOS=<owner/sandbox-repo>"

    sandbox_repo = sorted(settings.allowed_repos)[0]
    executor = GitHubIssueExecutor(settings=settings)

    # (a) Non-allow-listed repo fails closed locally with zero API calls
    blocked = executor.execute(
        payload=CreateGitHubIssuePayload(
            target_repo="octocat/hello-world",
            title="CGAP-01 allow-list fail-closed check",
            body="Must fail closed locally.",
        ),
        idempotency_key=f"cgap01-blocked-{uuid.uuid4()}",
    )
    assert blocked.status == "execution_failed"
    assert blocked.error_code == "REPO_NOT_ALLOWED"
    assert blocked.http_status == 403

    # (b) Approved payload creates 1 real GitHub Issue with embedded idempotency marker
    idem_key = f"cgap01-sandbox-{uuid.uuid4()}"
    created = executor.execute(
        payload=CreateGitHubIssuePayload(
            target_repo=sandbox_repo,
            title=f"[CGAP-01 POC] Verified Idempotent Issue ({idem_key[:16]})",
            body=(
                "Automated CGAP-01 (FR-082) Sandbox POC verification issue.\n\n"
                "- Least-privilege single-repo allow-list verified.\n"
                "- Embedded idempotency marker verified for timeout reconciliation."
            ),
        ),
        idempotency_key=idem_key,
    )
    assert created.status == "executed", f"Live GitHub create failed: {created}"
    assert created.issue_number is not None
    assert created.issue_url is not None

    # (c) reconcile_issue() recovers the exact live issue by idempotency_key
    recovered = executor.reconcile_issue(
        target_repo=sandbox_repo,
        idempotency_key=idem_key,
    )
    assert recovered is not None
    assert recovered[0] == created.issue_number
    assert recovered[1] == created.issue_url
