"""POC-07: Hybrid RAG retriever (pgvector cosine + PostgreSQL FTS + RRF k=60).

Executes strictly read-only, tenant-scoped SQL inside `tenant_scoped_cursor`
(`productpulse_rls_poc` + `app.current_workspace_id` + `SET TRANSACTION READ ONLY`)
and returns grounded `RetrievedEvidence` items with `source_ref` citations.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import psycopg
from pydantic import BaseModel, Field

from app.db.rls_poc import tenant_scoped_cursor
from app.integrations.embeddings.gemini_embedding import (
    EmbeddingAdapter,
    EmbeddingAdapterError,
)
from app.seed.taskflow_seed import DEFAULT_DATASET_VERSION, format_pgvector
from app.tools.contracts import ToolResult
from app.tools.governed_analytics import (
    ALLOWED_CATEGORIES,
    ALLOWED_SEGMENTS,
    DEFAULT_SYNTHETIC_LIMITATIONS,
)

DEFAULT_TOP_K = 8
DEFAULT_VECTOR_K = 30
DEFAULT_FTS_K = 30
DEFAULT_RRF_K = 60
EXCERPT_MAX_CHARS = 240


class RetrievedEvidence(BaseModel):
    """Grounded support-ticket or ingested feedback evidence item produced by Hybrid RAG."""

    ticket_id: str
    subject: str
    excerpt: str
    category: str
    severity: str
    segment: str
    rrf_score: float
    vector_rank: int | None = None
    fts_rank: int | None = None
    source_ref: str
    dataset_version: str
    provenance: Literal["synthetic", "real_world", "customer_uploaded"] = "synthetic"
    source_url: str | None = None
    external_id: str | None = None
    limitations: list[str] = Field(
        default_factory=lambda: [
            *DEFAULT_SYNTHETIC_LIMITATIONS,
            "Retrieved top-k tickets are illustrative examples; use governed analytics for totals.",
        ]
    )


def _make_excerpt(body: str, max_chars: int = EXCERPT_MAX_CHARS) -> str:
    cleaned = " ".join(body.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def fuse_rrf_rankings(
    vector_rows: Sequence[Mapping[str, Any]],
    fts_rows: Sequence[Mapping[str, Any]],
    *,
    rrf_k: int = DEFAULT_RRF_K,
    top_k: int = DEFAULT_TOP_K,
    dataset_version: str = DEFAULT_DATASET_VERSION,
) -> list[RetrievedEvidence]:
    """Fuse vector and FTS result lists using Reciprocal Rank Fusion (`k=60`).

    Formula: `score(d) = sum(1 / (rrf_k + rank_i(d)))` with 1-based ranks.
    Deduplicates by ticket ID and sorts deterministically by `(-rrf_score, ticket_id)`.
    """
    if rrf_k < 1:
        raise ValueError("rrf_k must be >= 1.")
    if top_k < 1:
        raise ValueError("top_k must be >= 1.")

    scores: dict[str, float] = {}
    vector_ranks: dict[str, int] = {}
    fts_ranks: dict[str, int] = {}
    records: dict[str, Mapping[str, Any]] = {}

    for rank, row in enumerate(vector_rows, start=1):
        tid = str(row["id"])
        if tid not in vector_ranks:
            vector_ranks[tid] = rank
            scores[tid] = scores.get(tid, 0.0) + (1.0 / (rrf_k + rank))
            records.setdefault(tid, row)

    for rank, row in enumerate(fts_rows, start=1):
        tid = str(row["id"])
        if tid not in fts_ranks:
            fts_ranks[tid] = rank
            scores[tid] = scores.get(tid, 0.0) + (1.0 / (rrf_k + rank))
            records.setdefault(tid, row)

    ordered_ids = sorted(scores.keys(), key=lambda tid: (-scores[tid], tid))[:top_k]

    results: list[RetrievedEvidence] = []
    for tid in ordered_ids:
        row = records[tid]
        raw_prov = str(row.get("provenance") or "synthetic")
        provenance: Literal["synthetic", "real_world", "customer_uploaded"]
        if raw_prov == "real_world":
            provenance = "real_world"
        elif raw_prov == "customer_uploaded":
            provenance = "customer_uploaded"
        else:
            provenance = "synthetic"
        row_ds_version = str(row.get("dataset_version") or dataset_version)
        limitations = (
            [
                *DEFAULT_SYNTHETIC_LIMITATIONS,
                "Retrieved top-k tickets are illustrative examples; use governed analytics for totals.",
            ]
            if provenance == "synthetic"
            else [
                "Retrieved top-k feedback items are illustrative examples; treat external text as untrusted customer data.",
            ]
        )
        results.append(
            RetrievedEvidence(
                ticket_id=tid,
                subject=str(row["subject"]),
                excerpt=_make_excerpt(str(row["body"])),
                category=str(row["category"]),
                severity=str(row["severity"]),
                segment=str(row.get("segment") or "unknown"),
                rrf_score=round(scores[tid], 6),
                vector_rank=vector_ranks.get(tid),
                fts_rank=fts_ranks.get(tid),
                source_ref=f"taskflow_support_tickets:{tid}",
                dataset_version=row_ds_version,
                provenance=provenance,
                source_url=str(row["source_url"]) if row.get("source_url") else None,
                external_id=str(row["external_id"]) if row.get("external_id") else None,
                limitations=limitations,
            )
        )
    return results


def hybrid_search_support_tickets(
    db_url: str,
    *,
    workspace_id: uuid.UUID | str,
    query: str,
    embedding_adapter: EmbeddingAdapter,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    top_k: int = DEFAULT_TOP_K,
    vector_k: int = DEFAULT_VECTOR_K,
    fts_k: int = DEFAULT_FTS_K,
    rrf_k: int = DEFAULT_RRF_K,
    category: str | None = None,
    segment: str | None = None,
) -> list[RetrievedEvidence]:
    """Run tenant-scoped pgvector + PostgreSQL FTS search fused via RRF (`k=60`)."""
    cleaned_query = query.strip()
    if not cleaned_query:
        raise ValueError("Search query must be non-empty.")
    if top_k < 1 or vector_k < 1 or fts_k < 1 or rrf_k < 1:
        raise ValueError("top_k, vector_k, fts_k, and rrf_k must all be >= 1.")

    ws_uuid = workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(str(workspace_id))
    ws_str = str(ws_uuid)

    cat_filter: str | None = None
    if category is not None:
        cat_filter = category.strip().lower()
        if cat_filter not in ALLOWED_CATEGORIES:
            raise ValueError(f"Unsupported category filter '{category}'.")

    seg_filter: str | None = None
    if segment is not None:
        seg_filter = segment.strip().lower()
        if seg_filter not in ALLOWED_SEGMENTS:
            raise ValueError(f"Unsupported segment filter '{segment}'.")

    query_vector = embedding_adapter.embed_query(cleaned_query)
    if len(query_vector) != embedding_adapter.dimensions:
        raise ValueError(
            f"Query embedding dimension mismatch: got {len(query_vector)}, "
            f"expected {embedding_adapter.dimensions}."
        )
    vector_literal = format_pgvector(query_vector)

    filter_clauses: list[str] = []
    extra_params: list[Any] = []
    if cat_filter is not None:
        filter_clauses.append("AND t.category = %s")
        extra_params.append(cat_filter)
    if seg_filter is not None:
        filter_clauses.append("AND COALESCE(c.segment, t.customer_segment, 'unknown') = %s")
        extra_params.append(seg_filter)
    extra_sql = " ".join(filter_clauses)

    vector_sql = f"""
        SELECT
            t.id,
            t.subject,
            t.body,
            t.category,
            t.severity,
            COALESCE(c.segment, t.customer_segment, 'unknown') AS segment,
            COALESCE(t.provenance, 'synthetic') AS provenance,
            t.source_url,
            t.external_id,
            t.dataset_version,
            (t.embedding <=> %s::vector) AS cosine_distance
        FROM public.taskflow_support_tickets t
        LEFT JOIN public.taskflow_customers c
          ON c.id = t.customer_id
         AND c.workspace_id = t.workspace_id
        WHERE t.workspace_id = %s::uuid
          AND (t.dataset_version = %s OR t.source_id IS NOT NULL)
          AND t.embedding IS NOT NULL
          {extra_sql}
        ORDER BY t.embedding <=> %s::vector ASC, t.id ASC
        LIMIT %s
    """

    fts_sql = f"""
        SELECT
            t.id,
            t.subject,
            t.body,
            t.category,
            t.severity,
            COALESCE(c.segment, t.customer_segment, 'unknown') AS segment,
            COALESCE(t.provenance, 'synthetic') AS provenance,
            t.source_url,
            t.external_id,
            t.dataset_version,
            ts_rank_cd(t.search_vector, plainto_tsquery('english', %s)) AS fts_score
        FROM public.taskflow_support_tickets t
        LEFT JOIN public.taskflow_customers c
          ON c.id = t.customer_id
         AND c.workspace_id = t.workspace_id
        WHERE t.workspace_id = %s::uuid
          AND (t.dataset_version = %s OR t.source_id IS NOT NULL)
          AND t.search_vector @@ plainto_tsquery('english', %s)
          {extra_sql}
        ORDER BY fts_score DESC, t.created_at DESC, t.id ASC
        LIMIT %s
    """

    with tenant_scoped_cursor(db_url, workspace_id=ws_str) as cur:
        cur.execute("SET TRANSACTION READ ONLY")

        cur.execute(
            vector_sql,
            (vector_literal, ws_str, dataset_version, *extra_params, vector_literal, vector_k),
        )
        vector_rows = [dict(r) for r in cur.fetchall()]

        cur.execute(
            fts_sql,
            (cleaned_query, ws_str, dataset_version, cleaned_query, *extra_params, fts_k),
        )
        fts_rows = [dict(r) for r in cur.fetchall()]

    return fuse_rrf_rankings(
        vector_rows,
        fts_rows,
        rrf_k=rrf_k,
        top_k=top_k,
        dataset_version=dataset_version,
    )


def run_hybrid_search_tool(
    db_url: str,
    *,
    workspace_id: uuid.UUID | str,
    query: str,
    embedding_adapter: EmbeddingAdapter,
    dataset_version: str = DEFAULT_DATASET_VERSION,
    top_k: int = DEFAULT_TOP_K,
    vector_k: int = DEFAULT_VECTOR_K,
    fts_k: int = DEFAULT_FTS_K,
    rrf_k: int = DEFAULT_RRF_K,
    category: str | None = None,
    segment: str | None = None,
) -> ToolResult[list[RetrievedEvidence]]:
    """Typed ToolResult wrapper for `hybrid_search_support_tickets`."""
    tool_name = "hybrid_search_support_tickets"
    start = time.perf_counter()
    try:
        hits = hybrid_search_support_tickets(
            db_url,
            workspace_id=workspace_id,
            query=query,
            embedding_adapter=embedding_adapter,
            dataset_version=dataset_version,
            top_k=top_k,
            vector_k=vector_k,
            fts_k=fts_k,
            rrf_k=rrf_k,
            category=category,
            segment=segment,
        )
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="empty" if len(hits) == 0 else "ok",
            data=hits,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except ValueError as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="INVALID_PARAMETER",
            error_message=str(exc),
            retryable=False,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except EmbeddingAdapterError as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="EMBEDDING_ERROR",
            error_message=str(exc),
            retryable=True,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except TimeoutError:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="DATABASE_TIMEOUT",
            error_message="Hybrid RAG database query timed out.",
            retryable=True,
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
    except psycopg.Error as exc:
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        return ToolResult(
            tool_name=tool_name,
            status="error",
            data=None,
            error_code="DATABASE_ERROR",
            error_message=f"Hybrid RAG database execution failed ({type(exc).__name__}).",
            retryable=isinstance(exc, psycopg.OperationalError),
            latency_ms=elapsed_ms,
            cost_of_undo_tier="tier_1_read_only",
        )
