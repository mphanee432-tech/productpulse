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
import math
import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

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
    new_indices = [
        idx
        for idx, rec in enumerate(records)
        if rec.external_id not in existing_external_ids
    ]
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
        format_document_for_embedding(records[i].body, title=records[i].title)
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
) -> tuple[DataSourceRecord, IngestionJobRecord]:
    """Run bounded CSV ingestion, deduplication, embedding, and job persistence."""
    cleaned_name = source_name.strip()
    if len(cleaned_name) < 2 or len(cleaned_name) > 100:
        raise CsvPayloadError("Source name must be between 2 and 100 characters.", field="source_name")

    valid_records, errors, total_rows = parse_csv_feedback(raw_bytes)
    has_fatal_header = total_rows == 0 and any(e.field == "headers" for e in errors)

    source = store.get_or_create_source(
        workspace_id=workspace_id,
        source_type="csv_upload",
        name=cleaned_name,
        config={"max_rows": MAX_CSV_ROWS},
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

        texts = [format_document_for_embedding(c.body, title=c.title) for c in candidates]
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
