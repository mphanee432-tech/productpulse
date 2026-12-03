# ProductPulse AI — AI Product Management Case Study

**Complete Governed Agentic Platform (V3 + Selective V4-S1 `FR-082`)**

---

## 1. Problem Statement, JTBD & Product Vision

Product teams drown in fragmented signals: quantitative product analytics live in SQL warehouses, qualitative customer pain lives across support tickets and GitHub issues, competitive intelligence lives in ad-hoc spreadsheets, and roadmap prioritization relies on unversioned slide decks. Generic LLM chatbots fail in this domain because they hallucinate metrics, confuse correlation with causation, leak cross-tenant context, and cannot execute governed workflows.

- **Core Job-to-be-Done (JTBD):** *When investigating a KPI shift or planning a quarterly roadmap, a Product Manager wants to synthesize quantitative analytics, customer feedback, and competitive signals into evidence-backed opportunities and artifacts—with deterministic scoring and explicit human approval—so they can make auditable product decisions in minutes instead of days.*
- **Product Vision:** Deliver a **governed, multi-tenant AI Decision Platform** where deterministic tools handle all arithmetic and access control, specialized agents synthesize evidence with traceable citations, and humans retain final authority over prioritization and side-effect actions.
- **North Star Metric:** **Approved, Evidence-Backed Product Decisions per Active Workspace** (recorded with explicit PM rationale and linked to traceable evidence and deterministic scores).

---

## 2. System & Multi-Agent Architecture

ProductPulse AI cleanly separates **deterministic security/computation layers**, **bounded LLM specialist agents**, and **human-in-the-loop (HITL) approval gates**:

```mermaid
flowchart TD
    UI["Next.js 15 Workspace UI (12 Screens)"] --> API["FastAPI Gateway + Supabase JWT RBAC"]
    API --> BUDGET["Atomic Workspace AI Budget Check (FR-007)"]
    BUDGET --> ORCH["LangGraph StateGraph + PostgresSaver Checkpointer"]

    subgraph SPECIALISTS["Parallel Specialist Layer (Frozen-Node Caching)"]
        AN["Analytics Agent (Read-Only Parameterized SQL)"]
        FB["Feedback Agent (Hybrid RAG: pgvector + FTS + RRF)"]
        MK["Market Agent (SSRF-Safe External Snapshots)"]
    end

    ORCH --> SPECIALISTS
    SPECIALISTS --> MERGE["Deterministic Evidence Merger ($0 LLM)"]
    MERGE --> SYNTH["Synthesis & Artifact Agents (M07 / M09)"]
    SYNTH --> CRITIC["Independent Clean-Context Critic (HLG-02)"]
    CRITIC --> GUARD["Deterministic Guardrails (Citations + Causal + Schema)"]
    GUARD -->|Retry <= 2, Frozen Specialists| SYNTH
    GUARD -->|Pass / Bounded Exit| OUT["SSE Stream + Persisted Evidence Inspector"]

    OUT --> SCORE["Deterministic Prioritization ($0 LLM: RICE / ICE / Weighted)"]
    SCORE --> HITL["LangGraph interrupt() Approval Gate (SHA-256 payload_hash + Atomic Lease)"]
    HITL -->|V3 Drafts| AUDIT["Audited Dry-Run Execution & Decision Log"]
    HITL -->|V4-S1 Tier-3 Allow-Listed| GH["Governed GitHub Issue Execution (FR-082 + GET Reconciliation)"]
```

- **Zero Provider Lock-In (`NFR-19`):** All LLM calls route through `FallbackModelAdapter` (`gemini` → `nvidia` → `openrouter` per [ADR-001](../adr/001-llm-gateway-policy.md)); AST guardrails forbid provider SDK imports inside `apps/api/app/orchestration/`.
- **Three Comparable Execution Modes (`FR-102`):** `single_agent`, `fixed_workflow` (no Supervisor LLM), and `multi_agent` (parallel specialists + independent Critic).

---

## 3. Reliability, Governance & Multi-Tenant Security

### 3.1 Harness → Loop → Graph Reliability Engineering
- **Harness:** Concise `< 10 KB` root `AGENTS.md`, durable `docs/progress.md`, and 5 automated guardrail tests (`test_harness_guardrails.py`) enforcing provider isolation, frontend secret/DB isolation, and `ENABLE` + `FORCE ROW LEVEL SECURITY` on every tenant migration.
- **Loop:** Bounded runtime caps (`HLG-03`: max `2` synthesis retries, max `8` LLM calls, `60s` deadline) with structured `ValidationFeedback` quoting exact offending phrases and a deterministic 3-exit router (`passed`, `same_failure_twice`, budget cap).
- **Graph:** SHA-256 `input_hash` frozen-node caching prevents redundant specialist tool calls during synthesis retries or checkpoint resumption.

### 3.2 Cost-of-Undo HITL Governance (`POC-12` / `FR-094` / `FR-082`)
Read-only tools run autonomously (`tier_1_read_only`). Consequential proposals pause inside LangGraph `interrupt()` and bind to a canonical SHA-256 `payload_hash`. Tampered payloads fail with `409 APPROVAL_PAYLOAD_MISMATCH`, edits supersede the prior row (`superseded`) into `action_version + 1`, and only `admin`/`pm` roles can decide.

In **V4-S1 (`FR-082`)**, ProductPulse AI closed the loop from approved product artifacts to **live Tier-3 GitHub Issue creation** without adding a new agent role or weakening Cost-of-Undo / RLS boundaries:
- **Atomic Execution Lease:** `reserve_approval_execution()` locks and transitions `pending -> executing` (`FOR UPDATE`) before any outbound GitHub `POST`, blocking concurrent duplicate execution (`409`).
- **Fail-Closed Production Design:** `GITHUB_EXECUTION_ENABLED=false` default on Render production, server-only `SecretStr` PAT (never persisted in state, DB, or logs), and strict single-repo allow-list (`403 REPO_NOT_ALLOWED`).
- **Empirical Reliability Takeaway (Reconciliation Backoff):** Live sandbox testing (`CGAP-01` against `mphanee432-tech/productpulse-v4-sandbox`) revealed ~3–5s read-after-write propagation lag on GitHub's `GET /repos/{owner}/{repo}/issues` index. Widening read-only reconciliation backoff to `(1.0, 2.0, 4.0)` (`Cache-Control: no-cache`, 4 `GET`s, `0` blind duplicate `POST`s) resolved the lag (`1 passed in 4.40s`), and a live closed-loop UI smoke test created **GitHub Issue `#5`** with a verified clickable link on `/workspace/[id]/agents` (see [V4-S1 Sign-Off Report](../releases/v4-s1-signoff-report.md)).

### 3.3 Fail-Closed Multi-Tenant Security (`POC-05`)
Every runtime SQL query runs inside `tenant_scoped_cursor` (`SET LOCAL ROLE productpulse_rls_poc` with `NOBYPASSRLS`, `SET TRANSACTION READ ONLY` on read paths, and parameterized `app.current_workspace_id`). Cross-workspace lookups fail closed with `404` or `403`.

---

## 4. Verified Empirical Evaluation Summary

All metrics below come directly from persisted live runs on Supabase + `gemini-3.5-flash-lite` against the deterministic *TaskFlow* `v1` golden dataset (see [docs/evals/](../evals/v3-fr102-three-way-comparison-report.md)):

| Benchmark | Key Verified Results | Source |
|---|---|---|
| **V1 Baseline (`FR-100`, 50 cases)** | **`50/50`** passed · `100.00%` SQL accuracy · `100.00%` Retrieval Recall@K · `0` unauthorized accesses · `100.00%` groundedness & causal compliance · Simple P50 `9,190.81 ms` (Simple P95 `47,403.74 ms` failed `<15s` target due to 1 free-tier retry tail) | [v1-single-agent-baseline-report.md](../evals/v1-single-agent-baseline-report.md) |
| **V2 Comparison (`FR-101`, 15 E2E)** | `single_agent` vs. `multi_agent`: both `100.00%` success/groundedness/causal · `multi_agent` reduced P50 by **`-2,813.27 ms`** (`6,214.04` vs. `9,027.31 ms`) and P95 by **`-2,229.82 ms`** (`7,902.72` vs. `10,132.54 ms`) at `2.0x` LLM calls (`30` vs. `15`) | [v2-fr101-comparison-report.md](../evals/v2-fr101-comparison-report.md) |
| **V3 3-Way (`FR-102`, 15 E2E)** | All 3 modes achieved `100.00%` success/groundedness/causal · P50 / P95: `single_agent` (`10,756.70` / `42,440.67 ms`, `16` calls), `fixed_workflow` (`8,083.66` / `28,104.43 ms`, `15` calls), `multi_agent` (`7,895.68` / `12,012.18 ms`, `30` calls) | [v3-fr102-three-way-comparison-report.md](../evals/v3-fr102-three-way-comparison-report.md) |
| **V3 Regression (`FR-104`)** | **PASS** — `100.00%` across all 3 deterministic gates; independent rubric judge (`5` cases, mean `0.0600`) strictly cannot override deterministic gates (`can_override_deterministic_gates = False`) | [v3-fr104-regression-report.md](../evals/v3-fr104-regression-report.md) |
| **V3 Multi-Model (`FR-103`)** | Harness implemented & unit-tested; live multi-model run currently **`pending_live_run`** | [v3-release-signoff-report.md](../releases/v3-release-signoff-report.md) |

**Product Takeaway:** The `FR-102` data justifies **tiered routing** rather than blindly running multi-agent everywhere—`fixed_workflow` cuts latency over `single_agent` with zero extra LLM calls (`15` vs. `16`), while `multi_agent` delivers the lowest P95 tail (`12,012.18 ms`) for complex parallel synthesis at `2x` call volume.

---

## 5. AI Unit Economics (`$0` Portfolio Architecture) & What V4–V5 Would Add

- **`$0` Portfolio Footprint:** Free-tier Supabase PostgreSQL (`pgvector`), free-tier Gemini AI Studio (`gemini-3.5-flash-lite` + `gemini-embedding-2`) with NVIDIA NIM / OpenRouter fallbacks, Vercel (`apps/web`), Render (`apps/api` per [ADR-002](../adr/002-hosting-and-deployment-split.md)), and deterministic `$0` Python engines for RICE/ICE/Weighted scoring, cosine clustering, and period trends.
- **Upgrade Triggers:** Move to paid OpenRouter / dedicated Gemini tiers when free-tier RPM/P95 variance impacts SLA or when billed USD cost telemetry is required; move Render API to an always-on instance to eliminate cold starts.
- **Intentionally Deferred Future Scope:** Remaining V4 SaaS operations (scheduled background jobs `FR-059`, Supabase Queues/`pgmq` workers, live Jira writes, workspace invites `FR-006`, capacity planning `FR-075`) and V5 items (Google ADK comparison `FR-105`, stronger calibrated judge for `FR-104`, pre-commercial Locust load testing).
