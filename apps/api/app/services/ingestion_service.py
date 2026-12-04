"""V1-S1B (M02): Bounded CSV Feedback & Public GitHub Issues Ingestion Service.

Enforces:
- CSV bounds (<= 1 MB, <= 500 rows, strict UTF-8, row-level validation errors)
- GitHub repo SSRF validation (`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`), PR filtering, <= 50 issues
- Deterministic deduplication on `(workspace_id, source_id, external_id)`
- Embedding generation via injectable `EmbeddingAdapter` (degrades gracefully to FTS-only
  with explicit warning in `job.errors` if embeddings are unconfigured or unavailable)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel

from app.db.governance import GovernanceStore
from app.db.ingestion import (
    INGESTED_DATASET_VERSION,
    DataSourceRecord,
    IngestedFeedbackRecord,
    IngestionErrorItem,
    IngestionJobRecord,
    IngestionStore,
    JobStatus,
    parse_backfill_cursor,
)
from app.integrations.embeddings.gemini_embedding import (
    DEFAULT_EMBED_BATCH_SIZE,
    EmbeddingAdapter,
    EmbeddingAdapterError,
    EmbeddingConfigError,
    format_document_for_embedding,
)

MAX_CSV_BYTES = 1_048_576  # 1 MB
MAX_CSV_ROWS = 500
MAX_GITHUB_ISSUES = 50
DEFAULT_GITHUB_ISSUES = 25
MAX_TITLE_CHARS = 300
MAX_BODY_CHARS = 4_000

GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_ISSUE_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)

CsvFormatType = Literal["standard", "github_issues"]
TITLE_ONLY_GITHUB_BODY_PLACEHOLDER = "[No issue description provided — title-only GitHub issue]"


class CsvPayloadError(ValueError):
    """Raised when a CSV upload violates hard payload bounds or encoding."""

    def __init__(self, message: str, *, field: str = "file") -> None:
        super().__init__(message)
        self.field = field


class GitHubRepoValidationError(ValueError):
    """Raised when a GitHub repository identifier fails strict `owner/repo` validation."""


class GitHubFetchError(RuntimeError):
    """Raised when fetching issues from the public GitHub REST API fails."""


class GitHubIssuesClient(Protocol):
    """Injectable client protocol for fetching public GitHub issues."""

    def fetch_issues(self, *, repo: str, limit: int) -> list[dict[str, Any]]: ...


def validate_github_repo(repo: str) -> str:
    """Strictly validate `owner/repo` to prevent SSRF or arbitrary URL injection."""
    cleaned = repo.strip()
    if not cleaned or ".." in cleaned or not GITHUB_REPO_RE.fullmatch(cleaned):
        raise GitHubRepoValidationError(
            "Repository must be a valid GitHub 'owner/repo' identifier (e.g., 'PostHog/posthog')."
        )
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise GitHubRepoValidationError("Invalid GitHub repository owner or name.")
    return f"{owner}/{name}"


class HttpxGitHubIssuesClient:
    """Bounded public GitHub REST API issues client with 15s timeout and SSRF guard."""

    def __init__(self, *, timeout_seconds: float = 15.0) -> None:
        self._timeout_seconds = timeout_seconds

    def fetch_issues(self, *, repo: str, limit: int) -> list[dict[str, Any]]:
        safe_repo = validate_github_repo(repo)
        bounded_limit = max(1, min(limit, MAX_GITHUB_ISSUES))
        # Request slightly more to account for PRs mixed into GitHub's /issues endpoint
        per_page = min(100, bounded_limit * 2)
        url = f"https://api.github.com/repos/{safe_repo}/issues"
        headers: dict[str, str] = {
            "User-Agent": "ProductPulse-AI",
            "Accept": "application/vnd.github+json",
        }
        token = os.getenv("GITHUB_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            response = httpx.get(
                url,
                params={"state": "all", "per_page": per_page, "sort": "updated"},
                headers=headers,
                timeout=self._timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise GitHubFetchError(f"GitHub API request failed: {exc}") from exc

        if response.status_code == 404:
            raise GitHubFetchError(f"GitHub repository '{safe_repo}' was not found or is private.")
        if response.status_code == 403:
            raise GitHubFetchError(
                "GitHub API rate limit exceeded. Configure GITHUB_TOKEN or retry later."
            )
        if response.status_code != 200:
            raise GitHubFetchError(
                f"GitHub API returned unexpected HTTP {response.status_code}."
            )

        payload = response.json()
        if not isinstance(payload, list):
            raise GitHubFetchError("GitHub API returned an unexpected non-list payload.")
        return [item for item in payload if isinstance(item, dict)]


def _truncate(text: str, max_chars: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def _parse_optional_timestamp(raw: str | None) -> datetime:
    if not raw or not raw.strip():
        return datetime.now(UTC)
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC)


def _deterministic_csv_external_id(title: str, body: str) -> str:
    canonical = f"{' '.join(title.lower().split())}\n{' '.join(body.lower().split())}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return f"csv:{digest}"


def _normalize_csv_header(raw: str) -> str:
    """Normalize CSV header names case-insensitively, ignoring spaces, hyphens, and underscores."""
    return re.sub(r"[\s_\-]+", "", raw.strip().lower())


def _parse_strict_optional_timestamp(raw: str | None) -> tuple[datetime | None, bool]:
    """Parse an optional ISO-8601/YYYY-MM-DD timestamp. Returns (dt_or_none, is_valid)."""
    if not raw or not raw.strip():
        return (None, True)
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        return (dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC), True)
    except ValueError:
        return (None, False)


def _parse_github_labels(raw: str | None) -> list[str]:
    """Deterministically parse GitHub CSV labels (comma/semicolon/pipe separated or JSON list)."""
    if not raw or not raw.strip():
        return []
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    parts = re.split(r"[,;|]", cleaned)
    seen: set[str] = set()
    labels: list[str] = []
    for part in parts:
        lbl = part.strip()
        if lbl and lbl.lower() not in seen:
            seen.add(lbl.lower())
            labels.append(lbl)
    return labels


def _format_record_embedding_text(
    *,
    title: str,
    body: str,
    source_metadata: dict[str, Any] | None = None,
) -> str:
    """Format record text for Gemini Embedding 2, excluding generated title-only placeholders."""
    is_title_only = bool((source_metadata or {}).get("title_only")) or (
        body.strip() == TITLE_ONLY_GITHUB_BODY_PLACEHOLDER
    )
    if is_title_only:
        return format_document_for_embedding(title)
    return format_document_for_embedding(body, title=title)


_GITHUB_CSV_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "number": ("number", "issuenumber"),
    "title": ("title", "subject"),
    "body": ("body", "description"),
    "state": ("state", "status"),
    "labels": ("labels", "label", "tags", "tag"),
    "author": ("author", "user"),
    "created": ("created", "createdat"),
    "updated": ("updated", "updatedat"),
    "closed": ("closed", "closedat"),
    "url": ("url", "htmlurl"),
    "repository": ("repository", "repo"),
}


def _resolve_github_csv_headers(
    fieldnames: list[str],
) -> tuple[dict[str, str | None], list[IngestionErrorItem]]:
    """Map normalized GitHub CSV headers to canonical fields and reject conflicting aliases."""
    alias_to_canonical = {
        alias: canonical
        for canonical, aliases in _GITHUB_CSV_HEADER_ALIASES.items()
        for alias in aliases
    }
    seen_normalized: dict[str, list[str]] = {}
    canonical_matches: dict[str, list[str]] = {}

    for raw_header in fieldnames:
        if not raw_header or not raw_header.strip():
            continue
        norm = _normalize_csv_header(raw_header)
        seen_normalized.setdefault(norm, []).append(raw_header.strip())
        canonical = alias_to_canonical.get(norm)
        if canonical is not None:
            canonical_matches.setdefault(canonical, []).append(raw_header.strip())

    errors: list[IngestionErrorItem] = []
    for norm, cols in seen_normalized.items():
        if len(cols) > 1 and norm in alias_to_canonical:
            errors.append(
                IngestionErrorItem(
                    row_number=1,
                    field="headers",
                    message=(
                        f"Conflicting duplicate CSV header columns for '{alias_to_canonical[norm]}': "
                        f"{', '.join(cols)}."
                    ),
                )
            )
    for canonical, cols in canonical_matches.items():
        unique_cols = list(dict.fromkeys(cols))
        if len(unique_cols) > 1:
            errors.append(
                IngestionErrorItem(
                    row_number=1,
                    field="headers",
                    message=(
                        f"Conflicting alias columns mapped to '{canonical}': "
                        f"{', '.join(unique_cols)}."
                    ),
                )
            )
    if errors:
        return ({}, errors)

    resolved: dict[str, str | None] = {canonical: None for canonical in _GITHUB_CSV_HEADER_ALIASES}
    for raw_header in fieldnames:
        if not raw_header or not raw_header.strip():
            continue
        canonical = alias_to_canonical.get(_normalize_csv_header(raw_header))
        if canonical is not None and resolved[canonical] is None:
            resolved[canonical] = raw_header
    return (resolved, [])


def parse_github_issues_csv(
    raw_bytes: bytes,
    *,
    default_repository: str | None = None,
) -> tuple[list[IngestedFeedbackRecord], list[IngestionErrorItem], int]:
    """Deterministically validate and normalize a GitHub Issues CSV export."""
    if not raw_bytes:
        raise CsvPayloadError("Uploaded CSV file is empty.")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise CsvPayloadError(
            f"CSV payload exceeds the {MAX_CSV_BYTES // 1024} KB free-tier safety limit."
        )
    validated_default_repo: str | None = None
    if default_repository is not None and default_repository.strip():
        try:
            validated_default_repo = validate_github_repo(default_repository).lower()
        except GitHubRepoValidationError as exc:
            raise CsvPayloadError(str(exc), field="repository") from exc

    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvPayloadError("CSV file must be valid UTF-8 encoded text.") from exc

    reader = csv.DictReader(io.StringIO(decoded))
    if not reader.fieldnames:
        return (
            [],
            [IngestionErrorItem(row_number=1, field="headers", message="CSV header row is missing.")],
            0,
        )

    resolved_headers, header_errors = _resolve_github_csv_headers(list(reader.fieldnames))
    if header_errors:
        return ([], header_errors, 0)

    number_col = resolved_headers["number"]
    title_col = resolved_headers["title"]
    url_col = resolved_headers["url"]
    created_col = resolved_headers["created"]
    if title_col is None or created_col is None or (number_col is None and url_col is None):
        missing = []
        if title_col is None:
            missing.append("Title (or subject)")
        if created_col is None:
            missing.append("Created (or CreatedAt / created_at)")
        if number_col is None and url_col is None:
            missing.append("Number (or issue_number / GitHub URL)")
        return (
            [],
            [
                IngestionErrorItem(
                    row_number=1,
                    field="headers",
                    message=(
                        f"Missing required GitHub Issues CSV column(s): {', '.join(missing)}."
                    ),
                )
            ],
            0,
        )

    body_col = resolved_headers["body"]
    state_col = resolved_headers["state"]
    labels_col = resolved_headers["labels"]
    author_col = resolved_headers["author"]
    updated_col = resolved_headers["updated"]
    closed_col = resolved_headers["closed"]
    repo_col = resolved_headers["repository"]

    valid_records: list[IngestedFeedbackRecord] = []
    errors: list[IngestionErrorItem] = []
    total_rows = 0

    for row_idx, row in enumerate(reader, start=2):
        total_rows += 1
        if total_rows > MAX_CSV_ROWS:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="file",
                    message=f"Row limit exceeded: maximum {MAX_CSV_ROWS} rows per upload.",
                )
            )
            break

        raw_title = (row.get(title_col) or "").strip()
        if not raw_title:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="title",
                    message="Row is missing required 'Title' value.",
                )
            )
            continue

        raw_url = ((row.get(url_col) or "").strip() if url_col else "") or None
        url_repo: str | None = None
        url_issue_num: int | None = None
        if raw_url is not None:
            if not raw_url.startswith(("http://", "https://")):
                errors.append(
                    IngestionErrorItem(
                        row_number=row_idx,
                        field="url",
                        message="Issue URL must start with http:// or https://.",
                    )
                )
                continue
            url_match = GITHUB_ISSUE_URL_RE.match(raw_url)
            if url_match:
                try:
                    url_repo = validate_github_repo(url_match.group(1)).lower()
                    url_issue_num = int(url_match.group(2))
                except GitHubRepoValidationError:
                    url_repo = None

        raw_number = ((row.get(number_col) or "").strip().lstrip("#") if number_col else "")
        issue_number: int | None = None
        if raw_number:
            if not raw_number.isdigit() or int(raw_number) < 1:
                errors.append(
                    IngestionErrorItem(
                        row_number=row_idx,
                        field="number",
                        message="Row is missing a valid positive integer GitHub issue 'Number'.",
                    )
                )
                continue
            issue_number = int(raw_number)
        elif url_issue_num is not None and url_issue_num >= 1:
            issue_number = url_issue_num
        else:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="number",
                    message=(
                        "Row is missing a valid positive integer GitHub issue 'Number' "
                        "(or a valid GitHub issue URL)."
                    ),
                )
            )
            continue

        if url_issue_num is not None and url_issue_num != issue_number:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="number",
                    message=(
                        f"Issue Number #{issue_number} conflicts with URL issue #{url_issue_num}."
                    ),
                )
            )
            continue

        raw_row_repo = ((row.get(repo_col) or "").strip() if repo_col else "") or None
        row_repo: str | None = None
        if raw_row_repo is not None:
            try:
                row_repo = validate_github_repo(raw_row_repo).lower()
            except GitHubRepoValidationError as exc:
                errors.append(
                    IngestionErrorItem(
                        row_number=row_idx,
                        field="repository",
                        message=str(exc),
                    )
                )
                continue

        # Reconcile canonical repository identity across Row column, URL, and optional form default
        candidates_repo = [
            r for r in (row_repo, url_repo, validated_default_repo) if r is not None
        ]
        unique_repos = list(dict.fromkeys(candidates_repo))
        if not unique_repos:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="repository",
                    message=(
                        "Missing repository identity ('owner/repo'); include a 'Repository' column, "
                        "a GitHub issue URL, or supply the repository field."
                    ),
                )
            )
            continue
        if len(unique_repos) > 1:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="repository",
                    message=(
                        "Conflicting repository identifiers found across row Repository, URL, "
                        "and/or repository form field."
                    ),
                )
            )
            continue
        resolved_repo = unique_repos[0]

        created_dt, created_ok = _parse_strict_optional_timestamp(row.get(created_col))
        if not created_ok or created_dt is None:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="created_at",
                    message=(
                        "Row is missing a valid ISO-8601 'Created' timestamp "
                        "(source creation timestamps are required and are not fabricated)."
                    ),
                )
            )
            continue
        final_created_at = created_dt

        updated_dt, updated_ok = _parse_strict_optional_timestamp(
            row.get(updated_col) if updated_col else None
        )
        if not updated_ok:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="updated_at",
                    message="Invalid 'UpdatedAt' timestamp format; expected ISO-8601 date or datetime.",
                )
            )
            continue

        closed_dt, closed_ok = _parse_strict_optional_timestamp(
            row.get(closed_col) if closed_col else None
        )
        if not closed_ok:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="closed_at",
                    message="Invalid 'ClosedAt' timestamp format; expected ISO-8601 date or datetime.",
                )
            )
            continue

        raw_body = ((row.get(body_col) or "").strip() if body_col else "")
        title_only = not raw_body
        final_body = (
            TITLE_ONLY_GITHUB_BODY_PLACEHOLDER
            if title_only
            else _truncate(raw_body, MAX_BODY_CHARS)
        )

        # Preserve distinction between absent Labels column (None = unknown) and empty cell ([] = known empty)
        parsed_labels: list[str] | None = (
            _parse_github_labels(row.get(labels_col)) if labels_col is not None else None
        )
        category = _infer_github_category([{"name": lbl} for lbl in (parsed_labels or [])])
        state = ((row.get(state_col) or "").strip().lower() if state_col else "") or None
        author = ((row.get(author_col) or "").strip() if author_col else "") or None

        external_id = f"gh:{resolved_repo}#{issue_number}"
        source_metadata: dict[str, Any] = {
            "format": "github_issues",
            "repository": resolved_repo,
            "issue_number": issue_number,
            "state": state,
            "labels": parsed_labels,
            "author": author,
            "updated_at": updated_dt.isoformat() if updated_dt is not None else None,
            "closed_at": closed_dt.isoformat() if closed_dt is not None else None,
            "title_only": title_only,
        }

        valid_records.append(
            IngestedFeedbackRecord(
                external_id=external_id,
                title=_truncate(raw_title, MAX_TITLE_CHARS),
                body=final_body,
                category=category,
                severity="unspecified",
                sentiment=None,
                customer_segment=None,
                source_url=raw_url,
                created_at=final_created_at,
                provenance="customer_uploaded",
                source_metadata=source_metadata,
            )
        )

    return (valid_records, errors, total_rows)


def parse_csv_feedback(
    raw_bytes: bytes,
) -> tuple[list[IngestedFeedbackRecord], list[IngestionErrorItem], int]:
    """Validate and normalize CSV bytes into feedback records + row-level errors."""
    if not raw_bytes:
        raise CsvPayloadError("Uploaded CSV file is empty.")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise CsvPayloadError(
            f"CSV payload exceeds the {MAX_CSV_BYTES // 1024} KB free-tier safety limit."
        )
    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvPayloadError("CSV file must be valid UTF-8 encoded text.") from exc

    reader = csv.DictReader(io.StringIO(decoded))
    if not reader.fieldnames:
        return (
            [],
            [IngestionErrorItem(row_number=1, field="headers", message="CSV header row is missing.")],
            0,
        )

    header_map = {h.strip().lower(): h for h in reader.fieldnames if h and h.strip()}
    title_col = header_map.get("title")
    body_col = header_map.get("body") or header_map.get("description")
    if title_col is None or body_col is None:
        missing = []
        if title_col is None:
            missing.append("title")
        if body_col is None:
            missing.append("body (or description)")
        return (
            [],
            [
                IngestionErrorItem(
                    row_number=1,
                    field="headers",
                    message=f"Missing required CSV column(s): {', '.join(missing)}.",
                )
            ],
            0,
        )

    valid_records: list[IngestedFeedbackRecord] = []
    errors: list[IngestionErrorItem] = []
    total_rows = 0

    for row_idx, row in enumerate(reader, start=2):
        total_rows += 1
        if total_rows > MAX_CSV_ROWS:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="file",
                    message=f"Row limit exceeded: maximum {MAX_CSV_ROWS} rows per upload.",
                )
            )
            break

        raw_title = (row.get(title_col) or "").strip()
        raw_body = (row.get(body_col) or "").strip()
        if not raw_title:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="title",
                    message="Row is missing required 'title' value.",
                )
            )
            continue
        if not raw_body:
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="body",
                    message="Row is missing required 'body' (or 'description') value.",
                )
            )
            continue

        ext_col = header_map.get("external_id")
        raw_ext = (row.get(ext_col) or "").strip() if ext_col else ""
        external_id = raw_ext or _deterministic_csv_external_id(raw_title, raw_body)

        cat_col = header_map.get("category")
        category = ((row.get(cat_col) or "").strip().lower() if cat_col else "") or "general"

        sev_col = header_map.get("severity")
        severity = ((row.get(sev_col) or "").strip().lower() if sev_col else "") or "medium"

        sent_col = header_map.get("sentiment")
        sentiment = ((row.get(sent_col) or "").strip().lower() if sent_col else "") or None

        seg_col = header_map.get("customer_segment")
        customer_segment = ((row.get(seg_col) or "").strip().lower() if seg_col else "") or None

        url_col = header_map.get("source_url")
        raw_url = ((row.get(url_col) or "").strip() if url_col else "") or None
        if raw_url is not None and not raw_url.startswith(("http://", "https://")):
            errors.append(
                IngestionErrorItem(
                    row_number=row_idx,
                    field="source_url",
                    message="source_url must start with http:// or https://.",
                )
            )
            continue

        ts_col = header_map.get("created_at")
        created_at = _parse_optional_timestamp(row.get(ts_col) if ts_col else None)

        valid_records.append(
            IngestedFeedbackRecord(
                external_id=external_id,
                title=_truncate(raw_title, MAX_TITLE_CHARS),
                body=_truncate(raw_body, MAX_BODY_CHARS),
                category=category,
                severity=severity,
                sentiment=sentiment,
                customer_segment=customer_segment,
                source_url=raw_url,
                created_at=created_at,
                provenance="customer_uploaded",
            )
        )

    return (valid_records, errors, total_rows)


def _embed_new_records(
    records: list[IngestedFeedbackRecord],
    *,
    existing_external_ids: set[str],
    embedding_adapter: EmbeddingAdapter | None,
) -> tuple[list[IngestedFeedbackRecord], list[IngestionErrorItem]]:
    """Compute embeddings only for non-duplicate records; degrade cleanly to FTS-only."""
    warnings: list[IngestionErrorItem] = []
    seen_external_ids = set(existing_external_ids)
    new_indices: list[int] = []
    for idx, rec in enumerate(records):
        if rec.external_id not in seen_external_ids:
            seen_external_ids.add(rec.external_id)
            new_indices.append(idx)
    if not new_indices:
        return (records, warnings)

    if embedding_adapter is None:
        warnings.append(
            IngestionErrorItem(
                row_number=None,
                field="embedding",
                message=(
                    "GEMINI_API_KEY is not configured; records were indexed for PostgreSQL FTS "
                    "with NULL vector embeddings."
                ),
            )
        )
        return (records, warnings)

    texts = [
        _format_record_embedding_text(
            title=records[i].title,
            body=records[i].body,
            source_metadata=records[i].source_metadata,
        )
        for i in new_indices
    ]
    try:
        vectors = embedding_adapter.embed_documents(texts)
        if len(vectors) != len(new_indices):
            raise EmbeddingAdapterError(
                f"Expected {len(new_indices)} embeddings, received {len(vectors)}."
            )
    except (EmbeddingConfigError, EmbeddingAdapterError) as exc:
        warnings.append(
            IngestionErrorItem(
                row_number=None,
                field="embedding",
                message=(
                    f"Embedding generation failed ({exc}); records were stored with NULL "
                    "embeddings and remain searchable via PostgreSQL FTS."
                ),
            )
        )
        return (records, warnings)

    enriched = list(records)
    for idx, vec in zip(new_indices, vectors, strict=True):
        enriched[idx] = enriched[idx].model_copy(update={"embedding": vec})
    return (enriched, warnings)


def _determine_job_status(
    *,
    imported: int,
    duplicates: int,
    rejected: int,
    has_fatal_header_error: bool = False,
) -> JobStatus:
    if has_fatal_header_error:
        return "FAILED"
    if imported + duplicates == 0 and rejected > 0:
        return "FAILED"
    if rejected > 0:
        return "PARTIAL"
    return "COMPLETED"


def ingest_csv_feedback(
    *,
    store: IngestionStore,
    workspace_id: uuid.UUID,
    triggered_by: uuid.UUID,
    source_name: str,
    raw_bytes: bytes,
    embedding_adapter: EmbeddingAdapter | None,
    csv_format: CsvFormatType = "standard",
    repository: str | None = None,
) -> tuple[DataSourceRecord, IngestionJobRecord]:
    """Run bounded CSV ingestion, deduplication, embedding, and job persistence."""
    cleaned_name = source_name.strip()
    if len(cleaned_name) < 2 or len(cleaned_name) > 100:
        raise CsvPayloadError("Source name must be between 2 and 100 characters.", field="source_name")

    if csv_format == "github_issues":
        valid_records, errors, total_rows = parse_github_issues_csv(
            raw_bytes,
            default_repository=repository,
        )
    else:
        valid_records, errors, total_rows = parse_csv_feedback(raw_bytes)
    has_fatal_header = total_rows == 0 and any(e.field == "headers" for e in errors)

    source_config: dict[str, Any] = {"max_rows": MAX_CSV_ROWS, "csv_format": csv_format}
    if csv_format == "github_issues" and repository and repository.strip():
        source_config["repository"] = repository.strip().lower()

    source = store.get_or_create_source(
        workspace_id=workspace_id,
        source_type="csv_upload",
        name=cleaned_name,
        config=source_config,
        provenance="customer_uploaded",
        created_by=triggered_by,
    )
    job = store.create_job(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        triggered_by=triggered_by,
        total_records=total_rows,
    )

    existing_ids = store.get_existing_external_ids(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        external_ids=[r.external_id for r in valid_records],
    )
    enriched_records, embed_warnings = _embed_new_records(
        valid_records,
        existing_external_ids=existing_ids,
        embedding_adapter=embedding_adapter,
    )
    all_errors = [*errors, *embed_warnings]

    imported, duplicates = store.insert_feedback_records(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        dataset_version=INGESTED_DATASET_VERSION,
        records=enriched_records,
    )
    rejected = len(errors) if not has_fatal_header else total_rows
    final_status = _determine_job_status(
        imported=imported,
        duplicates=duplicates,
        rejected=rejected,
        has_fatal_header_error=has_fatal_header,
    )

    completed_job = store.complete_job(
        workspace_id=workspace_id,
        job_id=uuid.UUID(job.id),
        source_id=uuid.UUID(source.id),
        status=final_status,
        total_records=total_rows,
        imported_count=imported,
        duplicate_count=duplicates,
        rejected_count=rejected,
        errors=all_errors,
    )
    refreshed_source = source.model_copy(
        update={"last_synced_at": completed_job.completed_at, "latest_job": completed_job}
    )
    return (refreshed_source, completed_job)


def _infer_github_category(labels: list[Any]) -> str:
    names = {
        str(lbl.get("name", "")).strip().lower()
        for lbl in labels
        if isinstance(lbl, dict)
    }
    if any("perf" in n or "slow" in n or "latency" in n for n in names):
        return "performance"
    if any("bug" in n or "error" in n or "crash" in n for n in names):
        return "bug"
    if any("feature" in n or "enhancement" in n for n in names):
        return "feature_request"
    return "github_issue"


def ingest_github_issues(
    *,
    store: IngestionStore,
    github_client: GitHubIssuesClient,
    workspace_id: uuid.UUID,
    triggered_by: uuid.UUID,
    repo: str,
    limit: int = DEFAULT_GITHUB_ISSUES,
    embedding_adapter: EmbeddingAdapter | None,
) -> tuple[DataSourceRecord, IngestionJobRecord]:
    """Run bounded public GitHub issues sync with SSRF guard, PR filtering, and dedup."""
    safe_repo = validate_github_repo(repo)
    bounded_limit = max(1, min(limit, MAX_GITHUB_ISSUES))

    raw_items = github_client.fetch_issues(repo=safe_repo, limit=bounded_limit)
    # Strictly exclude pull requests returned by GitHub's /issues endpoint
    issue_items = [item for item in raw_items if "pull_request" not in item][:bounded_limit]

    source = store.get_or_create_source(
        workspace_id=workspace_id,
        source_type="github_issues",
        name=safe_repo,
        config={"repo": safe_repo, "limit": bounded_limit},
        provenance="real_world",
        created_by=triggered_by,
    )
    job = store.create_job(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        triggered_by=triggered_by,
        total_records=len(issue_items),
    )

    records: list[IngestedFeedbackRecord] = []
    errors: list[IngestionErrorItem] = []

    for idx, item in enumerate(issue_items, start=1):
        number = item.get("number")
        title = str(item.get("title") or "").strip()
        body = str(item.get("body") or "").strip() or title
        html_url = str(item.get("html_url") or "").strip() or None
        if number is None or not title:
            errors.append(
                IngestionErrorItem(
                    row_number=idx,
                    field="issue",
                    message="Skipped malformed GitHub issue missing number or title.",
                )
            )
            continue

        raw_labels = item.get("labels")
        labels: list[Any] = raw_labels if isinstance(raw_labels, list) else []
        records.append(
            IngestedFeedbackRecord(
                external_id=str(number),
                title=_truncate(title, MAX_TITLE_CHARS),
                body=_truncate(body, MAX_BODY_CHARS),
                category=_infer_github_category(labels),
                severity="medium",
                source_url=html_url,
                created_at=_parse_optional_timestamp(
                    str(item.get("created_at")) if item.get("created_at") else None
                ),
                provenance="real_world",
            )
        )

    existing_ids = store.get_existing_external_ids(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        external_ids=[r.external_id for r in records],
    )
    enriched_records, embed_warnings = _embed_new_records(
        records,
        existing_external_ids=existing_ids,
        embedding_adapter=embedding_adapter,
    )
    all_errors = [*errors, *embed_warnings]

    imported, duplicates = store.insert_feedback_records(
        workspace_id=workspace_id,
        source_id=uuid.UUID(source.id),
        dataset_version=INGESTED_DATASET_VERSION,
        records=enriched_records,
    )
    rejected = len(errors)
    final_status = _determine_job_status(
        imported=imported,
        duplicates=duplicates,
        rejected=rejected,
    )

    completed_job = store.complete_job(
        workspace_id=workspace_id,
        job_id=uuid.UUID(job.id),
        source_id=uuid.UUID(source.id),
        status=final_status,
        total_records=len(issue_items),
        imported_count=imported,
        duplicate_count=duplicates,
        rejected_count=rejected,
        errors=all_errors,
    )
    refreshed_source = source.model_copy(
        update={"last_synced_at": completed_job.completed_at, "latest_job": completed_job}
    )
    return (refreshed_source, completed_job)


class EmbeddingBackfillResult(BaseModel):
    """Structured summary of a bounded, idempotent, workspace-scoped embedding backfill."""

    workspace_id: str
    scanned: int
    updated: int
    remaining_null: int
    force_reembed: bool = False
    next_cursor: str | None = None
    estimated_tokens: int = 0
    api_batches_executed: int = 0
    api_attempts: int = 0
    retries_executed: int = 0
    warning: str | None = None


def backfill_workspace_embeddings(
    *,
    store: IngestionStore,
    workspace_id: uuid.UUID,
    embedding_adapter: EmbeddingAdapter | None,
    governance_store: GovernanceStore | None = None,
    limit: int = 100,
    force_reembed: bool = False,
    cursor: str | None = None,
) -> EmbeddingBackfillResult:
    """Backfill NULL embeddings (or regenerate all when `force_reembed=True`) in-place."""
    after_cursor = parse_backfill_cursor(cursor) if cursor is not None else None
    bounded_limit = max(1, min(limit, MAX_CSV_ROWS))

    with store.workspace_backfill_lock(workspace_id=workspace_id):
        candidates, total_matching, next_cursor = store.list_tickets_for_embedding_backfill(
            workspace_id=workspace_id,
            limit=bounded_limit,
            force_reembed=force_reembed,
            after_cursor=after_cursor,
        )
        if not candidates:
            _, remaining_null, _ = store.list_tickets_for_embedding_backfill(
                workspace_id=workspace_id,
                limit=1,
                force_reembed=False,
            )
            return EmbeddingBackfillResult(
                workspace_id=str(workspace_id),
                scanned=0,
                updated=0,
                remaining_null=remaining_null,
                force_reembed=force_reembed,
                next_cursor=None,
                estimated_tokens=0,
                api_batches_executed=0,
                warning=None,
            )

        if embedding_adapter is None:
            remaining = total_matching if not force_reembed else 0
            return EmbeddingBackfillResult(
                workspace_id=str(workspace_id),
                scanned=len(candidates),
                updated=0,
                remaining_null=remaining,
                force_reembed=force_reembed,
                next_cursor=None,
                estimated_tokens=0,
                api_batches_executed=0,
                warning=(
                    "GEMINI_API_KEY is not configured; existing records remain searchable via "
                    "PostgreSQL FTS until embeddings are enabled."
                ),
            )

        texts = [
            _format_record_embedding_text(
                title=c.title,
                body=c.body,
                source_metadata=c.source_metadata,
            )
            for c in candidates
        ]
        estimated_tokens = max(1, sum(len(t) for t in texts) // 4)
        batch_size = max(1, int(getattr(embedding_adapter, "_batch_size", DEFAULT_EMBED_BATCH_SIZE)))
        expected_batches = math.ceil(len(candidates) / batch_size)

        ledger_id: uuid.UUID | None = None
        if governance_store is not None:
            ledger_id = governance_store.reserve_budget(
                workspace_id=workspace_id,
                investigation_id=None,
                estimated_tokens=estimated_tokens,
                estimated_cost_usd=0.0,
            )

        try:
            vectors = embedding_adapter.embed_documents(texts)
            if len(vectors) != len(candidates):
                raise EmbeddingAdapterError(
                    f"Expected {len(candidates)} embeddings, received {len(vectors)}."
                )
        except (EmbeddingConfigError, EmbeddingAdapterError) as exc:
            completed_items = exc.completed_items if isinstance(exc, EmbeddingAdapterError) else 0
            completed_batches = (
                exc.completed_batches if isinstance(exc, EmbeddingAdapterError) else 0
            )
            api_attempts = exc.api_attempts if isinstance(exc, EmbeddingAdapterError) else 0
            retries_executed = (
                exc.retries_executed if isinstance(exc, EmbeddingAdapterError) else 0
            )
            if (
                isinstance(exc, EmbeddingAdapterError)
                and api_attempts == 0
                and exc.http_status is not None
            ):
                api_attempts = 1

            consumed_tokens = 0
            if api_attempts == 0 and completed_items == 0:
                if governance_store is not None and ledger_id is not None:
                    governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
            else:
                completed_tokens = sum(len(t) for t in texts[:completed_items]) // 4
                failed_slice = texts[completed_items : completed_items + batch_size]
                failed_batch_tokens = (
                    max(1, sum(len(t) for t in failed_slice) // 4) if failed_slice else 0
                )
                failed_attempts = max(1, api_attempts - completed_batches)
                consumed_tokens = max(1, completed_tokens + failed_batch_tokens * failed_attempts)
                if governance_store is not None and ledger_id is not None:
                    governance_store.reconcile_budget(
                        workspace_id=workspace_id,
                        ledger_id=ledger_id,
                        actual_tokens=consumed_tokens,
                        actual_cost_usd=0.0,
                    )

            _, remaining_null, _ = store.list_tickets_for_embedding_backfill(
                workspace_id=workspace_id,
                limit=1,
                force_reembed=False,
            )
            return EmbeddingBackfillResult(
                workspace_id=str(workspace_id),
                scanned=len(candidates),
                updated=0,
                remaining_null=remaining_null,
                force_reembed=force_reembed,
                next_cursor=None,
                estimated_tokens=consumed_tokens,
                api_batches_executed=completed_batches,
                api_attempts=api_attempts,
                retries_executed=retries_executed,
                warning=(
                    f"Embedding backfill failed ({exc}); existing records were not modified "
                    "and remain searchable via PostgreSQL FTS."
                ),
            )
        except Exception:
            if governance_store is not None and ledger_id is not None:
                governance_store.release_budget(workspace_id=workspace_id, ledger_id=ledger_id)
            raise

        last_stats = getattr(embedding_adapter, "_last_run_stats", None)
        if (
            isinstance(last_stats, tuple)
            and len(last_stats) == 3
            and all(isinstance(v, int) for v in last_stats)
            and last_stats[1] > 0
        ):
            completed_batches, total_attempts, total_retries = last_stats
        else:
            completed_batches = expected_batches
            total_attempts = expected_batches
            total_retries = 0

        if total_retries > 0:
            per_batch_est = max(1, estimated_tokens // max(1, completed_batches))
            actual_tokens = estimated_tokens + per_batch_est * total_retries
        else:
            actual_tokens = estimated_tokens

        updates = [
            (candidate.id, vec) for candidate, vec in zip(candidates, vectors, strict=True)
        ]
        updated = store.update_ticket_embeddings(workspace_id=workspace_id, updates=updates)
        if governance_store is not None and ledger_id is not None:
            governance_store.reconcile_budget(
                workspace_id=workspace_id,
                ledger_id=ledger_id,
                actual_tokens=actual_tokens,
                actual_cost_usd=0.0,
            )

        _, remaining_null, _ = store.list_tickets_for_embedding_backfill(
            workspace_id=workspace_id,
            limit=1,
            force_reembed=False,
        )
        return EmbeddingBackfillResult(
            workspace_id=str(workspace_id),
            scanned=len(candidates),
            updated=updated,
            remaining_null=remaining_null,
            force_reembed=force_reembed,
            next_cursor=next_cursor if force_reembed else (next_cursor if remaining_null > 0 else None),
            estimated_tokens=actual_tokens,
            api_batches_executed=completed_batches,
            api_attempts=total_attempts,
            retries_executed=total_retries,
            warning=None,
        )
