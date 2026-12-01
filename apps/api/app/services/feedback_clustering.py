"""FR-019: Deterministic Semantic Feedback Clustering ($0 LLM cost).

Clusters workspace feedback records using cosine-distance agglomerative clustering
(average linkage) over stored embeddings when available, falling back to TF-IDF
cosine vectors when embeddings are absent.

Strict hygiene rules:
- Never forcibly groups unrelated outliers: singletons / low-similarity records are
  returned transparently in `unclustered_items`.
- Deterministic output ordering and transparent member IDs (`member_ids`).
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "were",
        "when",
        "with",
        "you",
        "your",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]{1,30}")


class FeedbackClusterInput(BaseModel):
    """Minimal workspace feedback record required for semantic clustering."""

    id: str
    subject: str
    body: str
    category: str = "general"
    sentiment: str = "unclassified"
    segment: str = "unavailable"
    embedding: list[float] | None = None


class ClusterMemberSummary(BaseModel):
    """Inspectable feedback member reference inside a cluster or unclustered bucket."""

    id: str
    subject: str
    category: str
    sentiment: str
    segment: str


class FeedbackClusterGroup(BaseModel):
    """Semantically cohesive feedback cluster with deterministic label and member IDs."""

    cluster_id: str
    label: str
    top_terms: list[str] = Field(default_factory=list)
    dominant_category: str
    member_count: int
    avg_cosine_similarity: float
    member_ids: list[str] = Field(default_factory=list)
    members: list[ClusterMemberSummary] = Field(default_factory=list)


class FeedbackClusteringResult(BaseModel):
    """Result of FR-019 semantic clustering with explicit unclustered outlier bucket."""

    method: Literal["embedding_cosine", "tfidf_cosine", "empty"]
    distance_threshold: float
    total_records: int
    clustered_count: int
    unclustered_count: int
    clusters: list[FeedbackClusterGroup] = Field(default_factory=list)
    unclustered_items: list[ClusterMemberSummary] = Field(default_factory=list)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Single-item outliers below the similarity threshold remain in `unclustered_items` and are never forcibly merged.",
            "Cluster labels are deterministically extracted from top domain terms and dominant category.",
        ]
    )


def _tokenize(text: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOPWORDS]


def _normalize_dense(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return [0.0 for _ in vec]
    return [v / norm for v in vec]


def _build_tfidf_vectors(records: Sequence[FeedbackClusterInput]) -> list[dict[str, float]]:
    tokenized: list[list[str]] = [_tokenize(f"{r.subject} {r.body}") for r in records]
    doc_count = len(records)
    df: Counter[str] = Counter()
    for tokens in tokenized:
        for tok in set(tokens):
            df[tok] += 1

    vectors: list[dict[str, float]] = []
    for tokens in tokenized:
        if not tokens:
            vectors.append({})
            continue
        tf = Counter(tokens)
        total = float(len(tokens))
        vec: dict[str, float] = {}
        for tok, count in tf.items():
            idf = math.log((1.0 + doc_count) / (1.0 + df[tok])) + 1.0
            vec[tok] = (count / total) * idf
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm > 0.0:
            vec = {k: v / norm for k, v in vec.items()}
        vectors.append(vec)
    return vectors


def _dense_cosine_sim(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    return max(-1.0, min(1.0, dot))


def _sparse_cosine_sim(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(val * b[k] for k, val in a.items() if k in b)
    return max(-1.0, min(1.0, dot))


def _extract_top_terms(records: Sequence[FeedbackClusterInput], limit: int = 4) -> list[str]:
    counts: Counter[str] = Counter()
    for rec in records:
        counts.update(_tokenize(f"{rec.subject} {rec.subject} {rec.body}"))
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [term for term, _ in ranked[:limit]]


def cluster_feedback_records(
    records: Sequence[FeedbackClusterInput],
    *,
    distance_threshold: float | None = None,
    min_cluster_size: int = 2,
) -> FeedbackClusteringResult:
    """Cluster feedback deterministically via average-linkage cosine agglomerative clustering."""
    n = len(records)
    if n == 0:
        return FeedbackClusteringResult(
            method="empty",
            distance_threshold=distance_threshold if distance_threshold is not None else 0.35,
            total_records=0,
            clustered_count=0,
            unclustered_count=0,
            clusters=[],
            unclustered_items=[],
        )

    use_embeddings = all(
        rec.embedding is not None and len(rec.embedding) > 0 for rec in records
    ) and len({len(rec.embedding or []) for rec in records}) == 1

    method: Literal["embedding_cosine", "tfidf_cosine"] = (
        "embedding_cosine" if use_embeddings else "tfidf_cosine"
    )
    threshold = (
        distance_threshold
        if distance_threshold is not None
        else (0.35 if use_embeddings else 0.78)
    )

    # Precompute pairwise cosine distance matrix (1 - cosine_similarity)
    dist: list[list[float]] = [[0.0] * n for _ in range(n)]
    if use_embeddings:
        norm_vecs = [_normalize_dense(rec.embedding or []) for rec in records]
        for i in range(n):
            for j in range(i + 1, n):
                d = 1.0 - _dense_cosine_sim(norm_vecs[i], norm_vecs[j])
                dist[i][j] = d
                dist[j][i] = d
    else:
        tfidf_vecs = _build_tfidf_vectors(records)
        for i in range(n):
            for j in range(i + 1, n):
                d = 1.0 - _sparse_cosine_sim(tfidf_vecs[i], tfidf_vecs[j])
                dist[i][j] = d
                dist[j][i] = d

    # Average-linkage agglomerative clustering stopping when min distance > threshold
    active: dict[int, list[int]] = {i: [i] for i in range(n)}
    while len(active) > 1:
        keys = sorted(active.keys())
        best_pair: tuple[int, int] | None = None
        best_dist = float("inf")
        for idx_a in range(len(keys)):
            ka = keys[idx_a]
            members_a = active[ka]
            for idx_b in range(idx_a + 1, len(keys)):
                kb = keys[idx_b]
                members_b = active[kb]
                avg_d = sum(dist[i][j] for i in members_a for j in members_b) / (
                    len(members_a) * len(members_b)
                )
                if avg_d < best_dist:
                    best_dist = avg_d
                    best_pair = (ka, kb)
        if best_pair is None or best_dist > threshold:
            break
        ka, kb = best_pair
        active[ka] = sorted(active[ka] + active[kb])
        del active[kb]

    clusters: list[FeedbackClusterGroup] = []
    unclustered: list[ClusterMemberSummary] = []

    for member_indices in active.values():
        group_records = [records[i] for i in member_indices]
        summaries = [
            ClusterMemberSummary(
                id=r.id,
                subject=r.subject,
                category=r.category,
                sentiment=r.sentiment,
                segment=r.segment,
            )
            for r in group_records
        ]
        if len(member_indices) < min_cluster_size:
            unclustered.extend(summaries)
            continue

        pair_sims: list[float] = []
        for idx_a in range(len(member_indices)):
            for idx_b in range(idx_a + 1, len(member_indices)):
                i = member_indices[idx_a]
                j = member_indices[idx_b]
                pair_sims.append(1.0 - dist[i][j])
        avg_sim = round(sum(pair_sims) / len(pair_sims), 4) if pair_sims else 1.0

        cat_counts: dict[str, int] = defaultdict(int)
        for r in group_records:
            cat_counts[r.category] += 1
        dominant_cat = sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        top_terms = _extract_top_terms(group_records, limit=4)
        label_terms = ", ".join(top_terms[:3]) if top_terms else dominant_cat
        label = f"{dominant_cat.replace('_', ' ').title()}: {label_terms}"

        clusters.append(
            FeedbackClusterGroup(
                cluster_id=f"cluster-{len(clusters) + 1}",
                label=label,
                top_terms=top_terms,
                dominant_category=dominant_cat,
                member_count=len(group_records),
                avg_cosine_similarity=avg_sim,
                member_ids=[r.id for r in group_records],
                members=summaries,
            )
        )

    clusters.sort(key=lambda c: (-c.member_count, -c.avg_cosine_similarity, c.label))
    for idx, cluster in enumerate(clusters, start=1):
        cluster.cluster_id = f"cluster-{idx}"
    unclustered.sort(key=lambda u: (u.category, u.subject, u.id))

    clustered_count = sum(c.member_count for c in clusters)
    return FeedbackClusteringResult(
        method=method,
        distance_threshold=threshold,
        total_records=n,
        clustered_count=clustered_count,
        unclustered_count=len(unclustered),
        clusters=clusters,
        unclustered_items=unclustered,
    )
