"""Hybrid RAG retrieval (pgvector + PostgreSQL FTS + Reciprocal Rank Fusion)."""

from app.retrieval.hybrid_rag import (
    DEFAULT_FTS_K,
    DEFAULT_RRF_K,
    DEFAULT_TOP_K,
    DEFAULT_VECTOR_K,
    RetrievedEvidence,
    fuse_rrf_rankings,
    hybrid_search_support_tickets,
)

__all__ = [
    "DEFAULT_FTS_K",
    "DEFAULT_RRF_K",
    "DEFAULT_TOP_K",
    "DEFAULT_VECTOR_K",
    "RetrievedEvidence",
    "fuse_rrf_rankings",
    "hybrid_search_support_tickets",
]
