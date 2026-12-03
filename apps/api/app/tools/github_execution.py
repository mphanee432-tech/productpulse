"""CGAP-01 / FR-082: Tier-3 GitHub Issue Creation Sandbox POC Tool.

Enforces three strict external-execution safety invariants before V4-S1:
1. Least-privilege write-scope allow-list (`GITHUB_EXECUTION_ALLOWED_REPOS`; fail-closed
   `REPO_NOT_ALLOWED` / `EXECUTION_DISABLED` / `TOKEN_MISSING` before any network call).
2. Duplicate protection & timeout reconciliation (`SD` Part 13.4) via embedded HTML comment
   `<!-- productpulse-idempotency-key: {key} -->` scanned via `GET /repos/{owner}/{repo}/issues`.
3. Secret hygiene (`NFR-23`): `GITHUB_EXECUTION_TOKEN` is stored as `SecretStr`, read strictly
   from server-side environment variables, never placed in LangGraph state or DB rows, and
   redacted from all error messages and `repr()` outputs.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.tools.contracts import CostOfUndoTier

logger = logging.getLogger(__name__)

GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_HTTP_TIMEOUT_SECONDS = 15.0
DEFAULT_RECONCILE_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0)
_REPO_REGEX = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

GitHubExecutionStatus = Literal["executed", "execution_failed", "needs_reconciliation"]


def parse_allowed_repos(raw: str) -> frozenset[str]:
    """Parse a comma-separated allow-list into normalized lowercase `owner/repo` entries."""
    repos: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip().lower()
        if cleaned and _REPO_REGEX.match(cleaned):
            repos.add(cleaned)
    return frozenset(repos)


def build_idempotency_marker(idempotency_key: str) -> str:
    """Build the canonical hidden HTML comment marker embedded in GitHub issue bodies."""
    return f"<!-- productpulse-idempotency-key: {idempotency_key.strip()} -->"


class CreateGitHubIssuePayload(BaseModel):
    """Validated Tier-3 GitHub issue creation payload."""

    target_repo: str = Field(min_length=3, max_length=200)
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)
    labels: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("target_repo")
    @classmethod
    def _validate_target_repo(cls, value: str) -> str:
        cleaned = value.strip()
        if not _REPO_REGEX.match(cleaned):
            raise ValueError("target_repo must match 'owner/repo' (letters, digits, '.', '_', '-').")
        return cleaned

    @field_validator("labels")
    @classmethod
    def _clean_labels(cls, values: list[str]) -> list[str]:
        return [v.strip() for v in values if v and v.strip()][:10]


class GitHubExecutionSettings(BaseSettings):
    """Server-side environment settings for CGAP-01 Tier-3 GitHub execution."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    github_execution_enabled: bool = False
    github_execution_token: SecretStr = Field(default_factory=lambda: SecretStr(""))
    github_execution_allowed_repos: str = ""

    @property
    def allowed_repos(self) -> frozenset[str]:
        return parse_allowed_repos(self.github_execution_allowed_repos)

    def __repr__(self) -> str:
        has_token = bool(self.github_execution_token.get_secret_value().strip())
        return (
            "GitHubExecutionSettings("
            f"github_execution_enabled={self.github_execution_enabled!r}, "
            f"has_token={has_token!r}, "
            f"allowed_repos_count={len(self.allowed_repos)})"
        )


class GitHubExecutionResult(BaseModel):
    """Secret-free structured outcome of a Tier-3 GitHub issue creation attempt."""

    status: GitHubExecutionStatus
    target_repo: str
    idempotency_key: str
    issue_number: int | None = None
    issue_url: str | None = None
    reconciled: bool = False
    http_status: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    cost_of_undo_tier: CostOfUndoTier = "tier_3_irreversible"
    executed_at_utc: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class GitHubIssueExecutor:
    """Allow-listed, idempotent Tier-3 GitHub Issue executor with timeout reconciliation."""

    def __init__(
        self,
        *,
        settings: GitHubExecutionSettings | None = None,
        timeout_seconds: float = GITHUB_HTTP_TIMEOUT_SECONDS,
        api_base_url: str = GITHUB_API_BASE_URL,
        reconcile_backoff_seconds: Sequence[float] = DEFAULT_RECONCILE_BACKOFF_SECONDS,
    ) -> None:
        self._settings = settings or GitHubExecutionSettings()
        self._timeout_seconds = timeout_seconds
        self._api_base_url = api_base_url.rstrip("/")
        self._reconcile_backoff_seconds = tuple(reconcile_backoff_seconds)

    @property
    def settings(self) -> GitHubExecutionSettings:
        """Expose read-only server-side execution settings (token remains SecretStr)."""
        return self._settings

    def _redact(self, text: str) -> str:
        token = self._settings.github_execution_token.get_secret_value().strip()
        if token and token in text:
            return text.replace(token, "[REDACTED]")
        return text

    def _headers(self, *, no_cache: bool = False) -> dict[str, str]:
        token = self._settings.github_execution_token.get_secret_value().strip()
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "ProductPulse-AI",
        }
        if no_cache:
            headers["Cache-Control"] = "no-cache"
        return headers

    def _preflight_error(
        self,
        *,
        target_repo: str,
        idempotency_key: str,
    ) -> GitHubExecutionResult | None:
        if not self._settings.github_execution_enabled:
            return GitHubExecutionResult(
                status="execution_failed",
                target_repo=target_repo,
                idempotency_key=idempotency_key,
                http_status=403,
                error_code="EXECUTION_DISABLED",
                error_message="GitHub external execution is disabled (GITHUB_EXECUTION_ENABLED=false).",
            )
        token = self._settings.github_execution_token.get_secret_value().strip()
        if not token:
            return GitHubExecutionResult(
                status="execution_failed",
                target_repo=target_repo,
                idempotency_key=idempotency_key,
                http_status=503,
                error_code="TOKEN_MISSING",
                error_message="GITHUB_EXECUTION_TOKEN is not configured on the server.",
            )
        if target_repo.lower() not in self._settings.allowed_repos:
            return GitHubExecutionResult(
                status="execution_failed",
                target_repo=target_repo,
                idempotency_key=idempotency_key,
                http_status=403,
                error_code="REPO_NOT_ALLOWED",
                error_message=(
                    f"Target repository '{target_repo}' is not in GITHUB_EXECUTION_ALLOWED_REPOS."
                ),
            )
        return None

    def reconcile_issue(
        self,
        *,
        target_repo: str,
        idempotency_key: str,
        backoff_seconds: Sequence[float] | None = None,
    ) -> tuple[int, str] | None:
        """Scan recent issues in `target_repo` for the exact embedded idempotency marker.

        Uses bounded read-only GET retries with `Cache-Control: no-cache` to tolerate
        GitHub REST API read-after-write propagation lag. Never issues any POST request.
        """
        marker = build_idempotency_marker(idempotency_key)
        url = f"{self._api_base_url}/repos/{target_repo}/issues"
        params = {
            "state": "all",
            "per_page": "30",
            "sort": "created",
            "direction": "desc",
        }
        delays = (
            tuple(backoff_seconds)
            if backoff_seconds is not None
            else self._reconcile_backoff_seconds
        )
        max_attempts = 1 + len(delays)

        with httpx.Client(timeout=self._timeout_seconds) as client:
            for attempt in range(max_attempts):
                try:
                    resp = client.get(
                        url,
                        headers=self._headers(no_cache=True),
                        params=params,
                    )
                except httpx.HTTPError as exc:
                    logger.warning(
                        "GitHub reconciliation GET failed for %s (attempt %d/%d): %s",
                        target_repo,
                        attempt + 1,
                        max_attempts,
                        type(exc).__name__,
                    )
                    resp = None

                if resp is not None:
                    if resp.status_code != 200:
                        logger.warning(
                            "GitHub reconciliation GET returned HTTP %d for %s (attempt %d/%d)",
                            resp.status_code,
                            target_repo,
                            attempt + 1,
                            max_attempts,
                        )
                    else:
                        try:
                            issues = resp.json()
                        except ValueError:
                            issues = None
                        if isinstance(issues, list):
                            for issue in issues:
                                if not isinstance(issue, dict):
                                    continue
                                body_text = str(issue.get("body") or "")
                                if marker in body_text:
                                    number = issue.get("number")
                                    html_url = issue.get("html_url")
                                    if isinstance(number, int) and isinstance(html_url, str):
                                        return (number, html_url)

                if attempt < len(delays) and delays[attempt] > 0:
                    time.sleep(delays[attempt])
        return None

    def execute(
        self,
        *,
        payload: CreateGitHubIssuePayload,
        idempotency_key: str,
    ) -> GitHubExecutionResult:
        """Execute a single allow-listed GitHub Issue creation with timeout reconciliation."""
        preflight = self._preflight_error(
            target_repo=payload.target_repo,
            idempotency_key=idempotency_key,
        )
        if preflight is not None:
            return preflight

        marker = build_idempotency_marker(idempotency_key)
        full_body = f"{payload.body.rstrip()}\n\n{marker}"
        url = f"{self._api_base_url}/repos/{payload.target_repo}/issues"
        body_json: dict[str, Any] = {
            "title": payload.title,
            "body": full_body,
        }
        if payload.labels:
            body_json["labels"] = payload.labels

        try:
            with httpx.Client(timeout=self._timeout_seconds) as client:
                response = client.post(url, headers=self._headers(), json=body_json)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            recovered = self.reconcile_issue(
                target_repo=payload.target_repo,
                idempotency_key=idempotency_key,
            )
            if recovered is not None:
                return GitHubExecutionResult(
                    status="executed",
                    target_repo=payload.target_repo,
                    idempotency_key=idempotency_key,
                    issue_number=recovered[0],
                    issue_url=recovered[1],
                    reconciled=True,
                )
            return GitHubExecutionResult(
                status="needs_reconciliation",
                target_repo=payload.target_repo,
                idempotency_key=idempotency_key,
                reconciled=False,
                error_code="AMBIGUOUS_NETWORK_OUTCOME",
                error_message=self._redact(
                    f"Network/timeout error ({type(exc).__name__}); reconciliation did not find issue."
                ),
            )

        if response.status_code == 201:
            data = response.json()
            return GitHubExecutionResult(
                status="executed",
                target_repo=payload.target_repo,
                idempotency_key=idempotency_key,
                issue_number=int(data["number"]),
                issue_url=str(data["html_url"]),
                reconciled=False,
                http_status=201,
            )

        if response.status_code >= 500:
            recovered = self.reconcile_issue(
                target_repo=payload.target_repo,
                idempotency_key=idempotency_key,
            )
            if recovered is not None:
                return GitHubExecutionResult(
                    status="executed",
                    target_repo=payload.target_repo,
                    idempotency_key=idempotency_key,
                    issue_number=recovered[0],
                    issue_url=recovered[1],
                    reconciled=True,
                    http_status=response.status_code,
                )
            return GitHubExecutionResult(
                status="needs_reconciliation",
                target_repo=payload.target_repo,
                idempotency_key=idempotency_key,
                reconciled=False,
                http_status=response.status_code,
                error_code="GITHUB_SERVER_ERROR",
                error_message=f"GitHub API returned HTTP {response.status_code}; manual reconciliation required.",
            )

        # Definite client-side failure (401/403/404/422 etc.) — safe redacted message
        raw_msg = ""
        try:
            err_json = response.json()
            if isinstance(err_json, dict) and err_json.get("message"):
                raw_msg = str(err_json["message"])
        except ValueError:
            raw_msg = ""

        safe_msg = self._redact(raw_msg) if raw_msg else f"GitHub API returned HTTP {response.status_code}."
        return GitHubExecutionResult(
            status="execution_failed",
            target_repo=payload.target_repo,
            idempotency_key=idempotency_key,
            http_status=response.status_code,
            error_code=f"GITHUB_HTTP_{response.status_code}",
            error_message=safe_msg[:300],
        )

    def as_approval_executor(self) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """Adapt `GitHubIssueExecutor` to `approval_graph.py`'s `ActionExecutorFn` signature."""

        def _run(proposal: dict[str, Any]) -> dict[str, Any]:
            validated = CreateGitHubIssuePayload.model_validate(proposal["payload_json"])
            result = self.execute(
                payload=validated,
                idempotency_key=str(proposal["idempotency_key"]),
            )
            return result.model_dump()

        return _run
