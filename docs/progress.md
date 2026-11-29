# ProductPulse AI — Durable Progress Register

## Goal
Validate and harden the **V0 Technical Validation** vertical slice of ProductPulse AI (`apps/api/` FastAPI + LangGraph + Supabase PostgreSQL/pgvector, and `apps/web/` Next.js) under **Harness -> Loop -> Graph** reliability standards:
- **Phase 1 (Verified):** Harness Optimisation — concise `5,578`-byte `AGENTS.md` map, durable `docs/progress.md`, deterministic guardrail tests (`test_harness_guardrails.py`), typed `ToolResult` runtime contracts, and secret-free `ExecutionTraceSummary` metadata on V0 investigation responses.
- **Phase 2 (Verified):** Loop Optimisation — structured `ValidationFeedback` (`FAILED / EXPECTED / SAW / WHERE / FENCE / DEAD_ENDS / failure_signature`), bounded synthesis repair loop (no specialist re-runs), deterministic 3-exit router (`passed`, `same_failure_twice`, `retry_cap_reached`, `llm_call_cap_reached`, `deadline_exceeded`), and HLG-03 caps (`max_synthesis_retries=2`, `max_llm_calls=8`, `deadline_seconds=60.0`).
- **Phase 3 (Verified):** Graph Optimisation — comparable `single_agent` baseline mode (`FR-101`), `FrozenNodeRecord` with deterministic SHA-256 `input_hash` reuse/invalidation, strictly scoped worker contexts, and Early-Start Edge Audit.

## Tried
- **POC-01 & POC-02 (LLM Adapter & Capabilities):** Built `FallbackModelAdapter` (`gemini,nvidia,openrouter` per `ADR-001`) with `.with_fallbacks()`, incomplete-response protection, and verified text, single-turn/multi-turn/parallel tool calling, and structured outputs live (`docs/poc/v0-poc01-02-llm-capability-report.md`).
- **POC-04 & POC-05 (Supabase Checkpointing & RLS):** Verified `PostgresSaver` (`open_postgres_checkpointer`) and `productpulse_rls_poc` (`NOBYPASSRLS` + `FORCE ROW LEVEL SECURITY` + fail-closed `app.current_workspace_id`) live on Supabase (`ap-south-1`, `pgvector 0.8.2`).
- **POC-06 & POC-07 (TaskFlow Seed, Governed Analytics & Hybrid RAG):** Built deterministic `seed=42` *TaskFlow* Scenario S01 dataset (150 customers, 85 support tickets, enterprise churn `3.80%` -> `6.17%`), read-only parameterized SQL tools, `GeminiEmbeddingAdapter` (`gemini-embedding-2`, 1536d, `Content` batch wrapping + bounded 429 retry), and Hybrid RAG (`pgvector` cosine + FTS GIN + RRF `k=60`). Verified live on Supabase.
- **V0 Vertical Slice (FastAPI + Next.js + POC-03):** Built versioned `/api/v1/` FastAPI routes (`health`, `demo/seed`, `workspaces/{id}/metrics`, `workspaces/{id}/investigations/v0`), POC-03 parallel multi-agent LangGraph `StateGraph` (`validate_input` -> `supervisor` -> parallel `analytics_agent` + `feedback_agent` -> `merge_evidence` -> `synthesize_answer` -> `validate_output`), and Next.js V0 Overview + Investigation dashboard.
- **Phase 1 Harness Optimisation (Verified):** Tightened `AGENTS.md` from `44,643` bytes to `5,578` bytes, created `docs/progress.md`, added 5 deterministic guardrail tests (`test_harness_guardrails.py`), added typed `ToolResult` contracts (`app/tools/contracts.py`) across governed analytics & Hybrid RAG, and attached secret-free `ExecutionTraceSummary` metadata to `V0InvestigationResponse`. Verified: `ruff` clean, `mypy` 0 issues (36 files), offline `pytest` `75 passed, 27 skipped`, `apps/web/` `tsc --noEmit` + `next build` clean.
- **Phase 2 Loop Optimisation (Verified):** Added `ValidationFeedback`, `LoopBudgetConfig` (`HLG-03`: max 2 synthesis retries, max 8 LLM calls, 60s deadline), bounded synthesis repair without re-running specialists, deterministic 3-exit router (`passed`, `same_failure_twice`, `retry_cap_reached`, `llm_call_cap_reached`, `deadline_exceeded`), and `outcome`/`loop_exit_reason`/`synthesis_retries` on `ExecutionTraceSummary` + `V0InvestigationResponse` + `apps/web/src/lib/api.ts`. Verified with 7 fault-injection unit tests (`test_loop_optimisation_unit.py`): `ruff` clean, `mypy` 0 issues (36 files), offline `pytest` `82 passed, 27 skipped`, `apps/web/` `tsc --noEmit` + `next build` clean.
- **Phase 3 Graph Optimisation (Verified):** Added `execution_mode` (`"single_agent"` | `"multi_agent"`, default `"multi_agent"`) using identical `ToolResult` tools + 3-exit validation loop, `FrozenNodeRecord` with SHA-256 `input_hash` caching/invalidation (`merge_frozen_nodes_reducer`, `merge_reused_nodes_reducer`), strictly scoped worker context extractors (`extract_analytics_worker_scope`, `extract_feedback_worker_scope`), and `execution_mode`/`frozen_nodes_reused` on `ExecutionTraceSummary` + `apps/web/src/lib/api.ts`. Verified with 4 new unit tests (`test_graph_optimisation_unit.py`): `ruff` clean, `mypy` 0 issues (36 files), offline `pytest` `86 passed, 27 skipped`, `apps/web/` `tsc --noEmit` + `next build` clean.
- **FR-101 Benchmark Harness (Verified Live 7/7):** Built `apps/api/app/evals/v0_architecture_benchmark.py` (3 TaskFlow S01 cases across `single_agent` vs `multi_agent` + `S01_CHURN_COMPLEX_RESUME` frozen-node check, deterministic scoring, Markdown + JSON report generator), offline unit tests (`test_v0_benchmark_unit.py`), and opt-in live entrypoint (`test_live_v0_benchmark_fr101.py`, `@pytest.mark.live_db`). Live `FR-101` benchmark passed (`7/7` runs).
- **POC-05 Auth + JWT + Workspace RBAC (Verified):** Replaced `TODO(POC-05-Auth)` with real Supabase Auth Bearer JWT verification (`GET {SUPABASE_URL}/auth/v1/user` using `SUPABASE_PUBLISHABLE_KEY`, zero `service_role` keys), added `supabase/migrations/0003_v0_workspaces_and_auth.sql` (`workspaces` + `workspace_memberships` with `ENABLE` + `FORCE ROW LEVEL SECURITY` for `productpulse_rls_poc`), enforced `401 AUTH_REQUIRED` and `403 WORKSPACE_ACCESS_DENIED` (including blocking `viewer` on `POST /investigations/v0`), auto-enrolled authenticated users as `admin` of demo workspace on `POST /api/v1/demo/seed`, and added `@supabase/supabase-js` email/password Sign In/Out + `Authorization: Bearer` + `queryClient.clear()` in `apps/web/`. Verified: `ruff` clean, `mypy` 0 issues (39 files), offline `pytest` `94 passed, 28 skipped`, `apps/web/` `tsc --noEmit` + `next build` clean.

## Known
- **Approved Governance (HLG-01–04):** Explicit PO acceptance for V0 changes (`HLG-01`), same-model clean-context Critic baseline (`HLG-02`), V0 runtime cap of max 2 synthesis retries / max 8 LLM calls / 60s deadline (`HLG-03`), concise `< 10 KB` root `AGENTS.md` map (`HLG-04`).
- **Dead Ends & Hard-Won Fixes:**
  - `openrouter/free` is non-deterministic and prohibited; only `nvidia/nemotron-3.5-super-vl:free` is permitted on OpenRouter in V0.
  - `psycopg 3` default server-side `Cursor` rejects multi-statement DDL (`DO $$ ... END $$;`); migrations must use `psycopg.ClientCursor`.
  - Supabase installs `pgvector` in the `extensions` schema; `productpulse_rls_poc` requires `GRANT USAGE ON SCHEMA extensions` and `SET LOCAL search_path = public, extensions`.
  - `google-genai` `Models.embed_content` collapses bare `list[str]` into 1 multi-part `Content` on `gemini-embedding-2`; always wrap each text in `types.Content(parts=[types.Part.from_text(...)])`.
  - Google AI Studio Free Tier enforces 100 RPM on `gemini-embedding-2`; keeping V0 seed at 85 tickets stays under burst limits, backed by bounded 429 retry.
  - Windows `ProactorEventLoop` raises `RuntimeError: Event loop is closed` if `asyncio.run()` is called twice on the same `ChatOpenAI` instance; keep multi-turn async calls in one event loop.
  - Stale `.next` cache can mask route/type updates during local dev; run clean `pnpm run build` and `tsc --noEmit` to verify.
- **Early-Start Edge Audit (Phase 3 — Passed):**
  - `validate_input -> supervisor` (or `single_agent_worker`): real data dependency on validated `query`, `workspace_id`, and `execution_mode`.
  - `supervisor -> [analytics_agent, feedback_agent]`: parallel fan-out; zero dependency between specialist branches, strictly scoped worker contexts.
  - `[analytics_agent, feedback_agent] -> merge_evidence`: deterministic Python reducer (`merge_evidence_reducer`), zero LLM call.
  - `merge_evidence -> synthesize_answer -> validate_output`: real dependency; failed validation routes back **only** to `synthesize_answer`, leaving frozen specialist outputs untouched.
  - FastAPI + `from __future__ import annotations`: passing a closure variable inside `Annotated[str, Depends(local_var)]` gets stringified and fails resolution (`422`); use default `Depends(local_var)` in factory closures so FastAPI resolves the callable eagerly.
- **Note on Architecture Doc Filename:** The repository file is currently named `docs/architecture/systemdesig.md`.

## Next
1. Verify local browser login/logout, demo seeding, metrics, and investigation flow with a Supabase Auth test user (`http://localhost:3000`).
2. Obtain Product Owner sign-off (`HLG-01`) on V0 completion (POC-01 through POC-07 + Harness/Loop/Graph + FR-101 + POC-05 Auth).
3. Begin V1 roadmap (Langfuse observability, SSE streaming, full product artifacts).

## Never
- Never read, print, log, or modify `apps/api/.env`, and never commit secrets.
- Never bypass `tenant_scoped_cursor`, `productpulse_rls_poc`, `ENABLE ROW LEVEL SECURITY`, or `FORCE ROW LEVEL SECURITY`.
- Never import LLM provider SDKs directly in `apps/api/app/orchestration/`, and never store credentials/clients in LangGraph state.
- Never import DB drivers or backend secret env vars in `apps/web/`.
- Never fabricate metrics, benchmarks, or citations, and never claim correlation proves causation.
- Never weaken, skip, or delete an existing test to make a build pass.
- Never run `git commit` or `git push` without explicit Product Owner authorization.
