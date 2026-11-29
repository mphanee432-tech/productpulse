# ProductPulse AI — Engineering Agent Map

**Version:** 2.0 (HLG-04 concise map, < 10 KB)
**Scope:** Entire ProductPulse AI repository (`apps/api/`, `apps/web/`, `supabase/`, `docs/`).

---

## 1. Canonical Documentation Map

Read only the relevant section before modifying code; never invent requirements or treat proposed specs as approved without Product Owner sign-off.

- **Product Requirements:** `docs/product/prd.md` (`PP-PRD-001` v2.0 — `FR-001`–`FR-105`, `NFR-01`–`NFR-25`, scenarios `SC-01`–`SC-12`, open decisions `PD-01`–`PD-15` / `TD-01`–`TD-14`).
- **System Design:** `docs/architecture/systemdesig.md` (Parts 4–24 — LangGraph orchestration, tool contracts, PostgreSQL schema, Hybrid RAG, governed SQL, API contracts, RLS, guardrails, observability).
- **Architecture Decision Records:** `docs/adr/` (see `docs/adr/001-llm-gateway-policy.md` for approved V0 gateway/fallback policy).
- **POC Validation Reports:** `docs/poc/` (see `docs/poc/v0-poc01-02-llm-capability-report.md`).
- **Durable Progress Register:** `docs/progress.md` (`Goal / Tried / Known / Next / Never` — read at session start, update before finishing).

---

## 2. Authority & Scope Boundaries

The human **Product Owner** holds final decision authority (**HLG-01**: explicit Product Owner acceptance is required for all V0 changes).

**Never autonomously:**
- Change approved requirements, technology stack, agent topology, auth/RLS policies, or spending/resource caps (**HLG-03**: V0 runtime cap = max 2 synthesis retries, max 8 LLM calls, 60s deadline).
- Introduce paid services, unapproved model IDs (e.g. `openrouter/free`), or new major frameworks/dependencies.
- Run `git commit`, `git push`, or destructive DB/storage commands (`DROP`, `TRUNCATE`, shared DB reset).
- Implement future-release or out-of-phase scope without explicit authorization.

When a meaningful trade-off arises, present 2–3 viable options with risks/trade-offs and wait for approval.

---

## 3. Approved Stack & Architectural Boundaries

| Layer | Approved Baseline |
|---|---|
| Frontend (`apps/web/`) | Next.js (App Router), TypeScript (strict, no `any`), Tailwind CSS, Recharts, TanStack Query (`pnpm`) |
| Backend (`apps/api/`) | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy, `psycopg 3` (`uv`) |
| Orchestration | LangGraph `StateGraph` + `PostgresSaver` checkpointer |
| LLM & Embeddings | `FallbackModelAdapter` (V0: `gemini,nvidia,openrouter` per ADR-001; prod baseline: OpenRouter); `GeminiEmbeddingAdapter` (`gemini-embedding-2`, 1536d) |
| Data & Security | Supabase PostgreSQL + `pgvector` + FTS (`tsvector` + GIN) + RRF (`k=60`) + RBAC & `FORCE ROW LEVEL SECURITY` |

**Hard Boundaries (enforced by `apps/api/tests/test_harness_guardrails.py`):**
- **Provider SDK isolation (`NFR-19`):** `apps/api/app/orchestration/` must NEVER import provider SDKs (`openai`, `google.genai`, `mistralai`, `langchain_google_genai`, `langchain_openai`, `langchain_mistralai`). All LLM calls go through `FallbackModelAdapter`.
- **Frontend isolation:** `apps/web/` must NEVER import DB drivers (`psycopg`, `pg`, `sqlalchemy`, `postgres`) or reference backend-only secret env vars (`DATABASE_URL`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, etc.).
- **Zero credentials in state/checkpoints:** Never store `db_url`, API keys, or SDK client instances inside LangGraph state.
- **Critic baseline (`HLG-02`):** Use the same model in a separate, clean context.
- **Explicit tool contracts:** V0 tools return typed `ToolResult` (`status: "ok" | "empty" | "error"`, `error_code`, `retryable`, `cost_of_undo_tier="tier_1_read_only"`) instead of leaking unhandled exceptions.

---

## 4. Secret Hygiene & Tenant Isolation

- **Secret files off-limits (`NFR-23`):** NEVER read, print, log, or modify `apps/api/.env`. Only update placeholder-only `.env.example` files.
- **Synthetic provenance:** Never present synthetic *TaskFlow* metrics as live customer revenue; never claim correlation proves causation.
- **Mandatory RLS (`FR-004`):** Every tenant-scoped SQL table must enforce both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` with fail-closed `app.current_workspace_id` policies under `productpulse_rls_poc`.
- **Parameterized read-only queries:** All runtime DB access runs inside `tenant_scoped_cursor` (`SET LOCAL ROLE productpulse_rls_poc`, `SET LOCAL search_path = public, extensions`, parameterized `set_config`). Zero SQL string interpolation.

---

## 5. Verification Commands & Loop Stop Rules

**Mandatory Verification (run from repo root):**
- Backend lint: `cd apps/api; .venv\Scripts\ruff.exe check app tests`
- Backend types: `cd apps/api; .venv\Scripts\mypy.exe app`
- Backend offline tests: `cd apps/api; .venv\Scripts\pytest.exe -v`
- Frontend types & build: `cd apps/web; pnpm exec tsc --noEmit; pnpm run build`
- Opt-in live tests (only when explicitly requested): set `RUN_LIVE_LLM_TESTS=1` or `RUN_LIVE_DB_TESTS=1`.

**Verification Loop Stop Rules:**
1. **Red-first:** Write or identify failing checks before changing implementation code.
2. **Never weaken checks:** Never weaken, skip, or delete an existing test or lint/type rule to make a run pass.
3. **Structured failure report:** On failure, report `FAILED`, `EXPECTED`, `SAW`, `WHERE`, `FENCE`, `DEAD ENDS`.
4. **Same-failure-twice escalation:** Stop and escalate to the Product Owner if the same normalized failure occurs twice or an unexpected architectural conflict arises.
5. **Update progress:** Record verified outcomes and dead ends in `docs/progress.md` before finishing.
