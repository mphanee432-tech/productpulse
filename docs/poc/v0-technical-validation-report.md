# ProductPulse AI — V0 Technical Validation Report

- **Release Phase:** V0 — Technical Validation (`PP-PRD-001` §4.5, §22, §23)
- **Date:** 2026-11-30
- **Status:** V0 Engineering Complete (Live deployed smoke-test on Vercel + Render pending final sign-off; POC-08 deferred to V2, POC-12 deferred to V3)
- **Related ADRs:** [ADR-001: V0 LLM Gateway Policy](../adr/001-llm-gateway-policy.md), [ADR-002: V0/V1 Hosting Split](../adr/002-hosting-and-deployment-split.md)
- **Data Provenance:** Synthetic *TaskFlow* SaaS dataset (`taskflow_v1`, `seed=42`) only — zero live customer data.

---

## 1. Executive Summary

V0 validated the core architectural risks of ProductPulse AI across LLM orchestration, PostgreSQL checkpointing, Row Level Security + Supabase Auth RBAC, governed SQL analytics, Hybrid RAG (`pgvector` + FTS + RRF), SSE streaming with event replay, fail-open Langfuse observability, and the **Harness → Loop → Graph** reliability pass:

- **Offline Test Suite (`apps/api/`):** **`106 passed, 28 skipped (opt-in live tests), 0 failed`** (`101 passed` prior to POC-09 + `5` POC-09 deployment-prep tests), with `ruff check` (`All checks passed!`) and `mypy app` (`0` issues across `42` source files).
- **Frontend Verification (`apps/web/`):** `pnpm exec tsc --noEmit` (`0` errors), `pnpm run build` (`Compiled successfully`), and live `pnpm dev --turbopack` verified with 4 sequential `GET / 200` responses.
- **Live FR-101 Architecture Benchmark:** Executed **`7/7`** runs live on Supabase + Gemini (`docs/poc/v0-fr101-single-vs-multi-agent-benchmark.md`), confirming `100%` task success (`3/3` in both `single_agent` and `multi_agent`), `34%` lower average latency in `multi_agent` (`9,278.1 ms` vs. `14,069.1 ms`), `0` synthesis retries in `multi_agent` (vs. `1` in `single_agent`), and frozen-node reuse on resume (`3,872.7 ms`, reusing `analytics_agent` and `feedback_agent`).

---

## 2. Complete POC Status Matrix (POC-01 through POC-12)

| POC ID | Scope | Status | Evidence & Artifacts |
|---|---|---|---|
| **POC-01** | LangGraph `StateGraph` + Multi-Provider LLM Adapter (`NFR-19`) | **Verified (Live + Offline)** | `app/integrations/llm/fallback_adapter.py`, `ADR-001`, [v0-poc01-02-llm-capability-report.md](./v0-poc01-02-llm-capability-report.md) |
| **POC-02** | Structured Outputs, Tool Calling (Single/Multi-Turn/Parallel) & Fallbacks | **Verified (Live + Offline)** | Verified live across `gemini`, `nvidia`, `openrouter` (`test_fallback_model_adapter.py`, `test_live_fallback_llm.py`) |
| **POC-03** | Parallel Specialist Agents, Shared State Merging, 3-Exit Repair Loop & Frozen Nodes | **Verified (Live + Offline)** | `app/orchestration/investigation_graph.py`, `test_poc03_multi_agent_unit.py`, `test_loop_optimisation_unit.py`, `test_graph_optimisation_unit.py`, `test_live_poc03_supabase.py` |
| **POC-04** | LangGraph PostgreSQL Checkpointer (`PostgresSaver`) Persistence & Resume | **Verified (Live + Offline)** | `app/orchestration/checkpoint_poc.py`, `test_db_poc_unit.py`, `test_live_supabase_poc.py` (Supabase `ap-south-1` Session Pooler) |
| **POC-05** | Supabase Auth JWT + Restricted `NOBYPASSRLS` Role + `FORCE ROW LEVEL SECURITY` + RBAC | **Verified (DB Live + Auth Offline)** | `0001_v0_rls_poc.sql`, `0003_v0_workspaces_and_auth.sql`, `app/core/auth.py`, `test_poc05_auth_unit.py`, `apps/web/src/lib/supabase.ts` (`401 AUTH_REQUIRED`, `403 WORKSPACE_ACCESS_DENIED`) |
| **POC-06** | Deterministic *TaskFlow* Scenario S01 Seed & Governed Read-Only SQL Analytics | **Verified (Live + Offline)** | `0002_v0_taskflow_analytics_rag.sql`, `app/seed/taskflow_seed.py`, `app/tools/governed_analytics.py`, `tests/fixtures/taskflow_s01_ground_truth.json`, `test_live_poc06_07_supabase.py` |
| **POC-07** | Hybrid RAG (`gemini-embedding-2` 1536d `pgvector` + FTS GIN + RRF `k=60`) | **Verified (Live + Offline)** | `app/integrations/embeddings/gemini_embedding.py`, `app/retrieval/hybrid_rag.py`, `test_analytics_rag_unit.py`, `test_live_poc06_07_supabase.py` |
| **POC-08** | Structured Product Artifact Generation & Export (PRD/Spec Templates) | **Deferred to V2** | Out of V0 technical validation scope per `PP-PRD-001` §22; V0 validated structured Pydantic outputs (`POC-02`, `POC-03`). |
| **POC-09** | Cloud Deployment Feasibility (Vercel FE + Render BE per `ADR-002`) | **Deployed (Pending Live Smoke-Test)** | `apps/web` deployed to Vercel, `apps/api` deployed to Render; dynamic `CORS_ALLOWED_ORIGINS`, `api/index.py`, `vercel.json`, and `test_poc09_vercel_prep_unit.py` verified offline. |
| **POC-10** | Persisted SSE Progress Streaming, Disconnection & Event Replay | **Verified (Offline + Local Dev)** | `0004_v0_investigation_events.sql`, `app/db/run_events.py`, `POST .../investigations/v0/stream`, `GET .../events?after_sequence=N`, `test_poc10_sse_unit.py`, Next.js timeline + replay UI |
| **POC-11** | Langfuse Observability, Usage Tracking & Secret Redaction (Fail-Open) | **Verified (Offline)** | `langfuse==5.2.0`, `app/observability/langfuse_tracer.py` (`redact_sensitive_payload`, fail-open no-op when keys unset), `test_poc11_langfuse_unit.py` |
| **POC-12** | Human-in-the-Loop Approval Interrupts (`interrupt_before` Action Gates) | **Deferred to V3** | Checkpointer pause/resume mechanics validated in `POC-04`; write-action approval workflows are V3 scope. |

---

## 3. Harness → Loop → Graph Reliability Pass Summary

| Phase | Deliverables Verified | Governance Alignment |
|---|---|---|
| **Phase 1: Harness** | Root `AGENTS.md` condensed to `5,578` bytes (`< 10 KB`), durable `docs/progress.md`, `test_harness_guardrails.py` (provider SDK AST isolation, frontend DB/secret scan, SQL `ENABLE`+`FORCE RLS`), typed `ToolResult[T]` (`tier_1_read_only`), secret-free `ExecutionTraceSummary`. | `HLG-04`, `NFR-18`, `NFR-19`, `NFR-23` |
| **Phase 2: Loop** | Structured `ValidationFeedback` (`FAILED / EXPECTED / SAW / WHERE / FENCE / DEAD_ENDS / failure_signature`), bounded synthesis repair without re-running specialists, deterministic 3-exit router (`passed`, `same_failure_twice`, `retry_cap_reached`, `llm_call_cap_reached`, `deadline_exceeded`). | `HLG-03` (max 2 retries, max 8 LLM calls, 60s deadline), `FR-053`, `FR-090`, `FR-091` |
| **Phase 3: Graph** | Comparable `single_agent` baseline mode (`FR-101`), `FrozenNodeRecord` with SHA-256 `input_hash` reuse/invalidation, strictly scoped worker context extractors, Early-Start Edge Audit in `docs/progress.md`. | `FR-049`, `FR-050`, `FR-101` |

---

## 4. Measured Live FR-101 Benchmark Summary (`2026-11-29`, `gemini-3.5-flash-lite`)

Source: [v0-fr101-single-vs-multi-agent-benchmark.md](./v0-fr101-single-vs-multi-agent-benchmark.md) & [v0-fr101-benchmark-results.json](./v0-fr101-benchmark-results.json).

| Metric (Primary Cases, `n=3` per Mode) | `single_agent` | `multi_agent` |
|---|---:|---:|
| **Task Success Rate** | `100.0%` (`3/3`) | `100.0%` (`3/3`) |
| **Average Latency (ms)** | `14,069.1` | `9,278.1` |
| **Total LLM Calls** | `4` | `6` |
| **Total Synthesis Retries** | `1` | `0` |
| **Citation Validation Passes** | `3/3` | `3/3` |
| **Causal Guardrail Passes** | `3/3` | `3/3` |
| **Resume Frozen Nodes Reused (`S01_CHURN_COMPLEX_RESUME`)** | N/A | `analytics_agent, feedback_agent` (`3,872.7 ms`) |

---

## 5. Known Technical Debt, Limitations & Risks

1. **Deployed Smoke-Test Pending (POC-09):** `apps/web` (Vercel) and `apps/api` (Render) are deployed, but end-to-end live cloud smoke verification (`GET /api/v1/health`, Supabase Auth sign-in, demo seed, and live SSE investigation across Vercel → Render → Supabase) has not yet been formally signed off.
2. **Render Free-Tier Cold Starts (`ADR-002`):** First request after 15 minutes of inactivity incurs a 30–60s cold-start delay; acceptable for V0/V1 internal validation but requires upgrade before external beta.
3. **Small Benchmark Sample Size (`n=3`):** The FR-101 benchmark proves architectural parity and parallel/dynamic-routing benefits on Scenario S01, but is not a statistically significant production evaluation across diverse cohorts.
4. **Synthetic Workspace Only in V0:** Only the fixed demo *TaskFlow* workspace (`00000000-0000-4000-8000-000000000001`, `85` tickets to respect Gemini 100 RPM free tier) is active; multi-workspace switching and real-world ingestion (CSV + PostHog GitHub issues) begin in V1.
5. **Architecture Doc Filename:** The repository file is currently named `docs/architecture/systemdesig.md` (missing trailing `n`).
6. **Live Langfuse Export:** `LangfuseTracer` is verified offline (no-op + fail-open + redaction); live Langfuse Cloud trace inspection requires populating optional `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` in the deployed backend environment.
