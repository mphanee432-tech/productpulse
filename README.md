# ProductPulse AI

![CI](https://img.shields.io/badge/CI-GitHub%20Actions%20%235%20Passing-brightgreen)
![Release](https://img.shields.io/badge/Release-V3%20%2B%20V4--S1%20Governed%20Agentic%20Platform-indigo)
![Backend](https://img.shields.io/badge/Backend-FastAPI%20%7C%20LangGraph%20%7C%20PostgreSQL%20RLS-0f766e)
![Frontend](https://img.shields.io/badge/Frontend-Next.js%2015%20%7C%20TypeScript%20%7C%20Tailwind-1e293b)

**ProductPulse AI** is a multi-tenant, governed **AI Product Discovery & Decision Intelligence Platform** (`V3 + Selective V4-S1`, migrations `0001`–`0012`) built for Product Managers. It unifies read-only SQL product analytics, Hybrid RAG customer feedback intelligence, SSRF-guarded competitive research, deterministic prioritization (`RICE`, `ICE`, `Weighted`), quarterly roadmapping, versioned product artifact generation, Human-in-the-Loop (HITL) approval governance, and fail-closed Tier-3 GitHub Issue execution (`FR-082`).

---

## Architecture Overview

```mermaid
flowchart LR
    WEB["Next.js 15 App Router (12 Screens)"] --> API["FastAPI + Supabase JWT RBAC"]
    API --> DB["Supabase PostgreSQL (FORCE RLS + pgvector + FTS)"]
    API --> GRAPH["LangGraph StateGraph (single_agent / fixed_workflow / multi_agent)"]
    GRAPH --> LLM["FallbackModelAdapter (Gemini -> NVIDIA -> OpenRouter)"]
    GRAPH --> CRITIC["Clean-Context Critic + Deterministic Guardrails"]
    API --> HITL["LangGraph interrupt() Approvals (SHA-256 + Atomic Lease) + Budgets"]
    HITL --> GH["Tier-3 GitHub Execution (FR-082, Allow-Listed, Fail-Closed Default)"]
```

---

## Platform Capabilities (7 Agents · 12 Workspace Screens)

| Domain | Capabilities & Modules |
|---|---|
| **Multi-Agent Investigations (`M06`)** | `single_agent`, `fixed_workflow`, and `multi_agent` modes with SSE streaming, event replay, SHA-256 frozen-node reuse, Evidence Inspector drawer, and checkpoint resumption (`FR-058`) |
| **Customer Intelligence (`M03`)** | Deterministic SQL explorer, Hybrid RAG (`pgvector` + FTS + RRF `k=60`), cosine semantic clustering with outlier isolation (`FR-019`), period-over-period trends (`FR-024`), and JTBD synthesis (`FR-025`) |
| **Product Analytics (`M04`)** | Governed read-only SQL metrics (MRR, ARR, churn, retention, feature adoption, 5-stage funnel) + Metric Dictionary v1.0 |
| **Data Sources (`M02`)** | Bounded CSV upload (`<= 1 MB`, `<= 500` rows) and public GitHub issues sync with deduplication and row-level error reporting |
| **Opportunity Discovery & Roadmapping (`M07`, `M08`)** | Evidence-grounded opportunities, Solution Hypotheses & Opportunity Solution Trees (`FR-066`/`FR-067`), deterministic RICE / ICE / Weighted scoring (`FR-073`), PM decision audit log, and Quarterly Roadmap Board (`Q1`–`Q4` + `Unscheduled`, `FR-074`) |
| **Competitive Intelligence (`M05`)** | SSRF-guarded external snapshots (`Firecrawl` / `$0` public HTTP), feature comparison matrix, and optional 3rd parallel `market_agent` branch |
| **Product Artifacts (`M09`)** | Versioned `PRD`, `User Stories`, `Experiment Plan`, and `Backlog Items` reviewed by an independent clean-context Critic Agent (`HLG-02`), plus one-click **Propose GitHub Issue** from approved artifacts |
| **Governance & Observability (`M11`, `POC-12`, `FR-007`, `FR-082`)** | Agent Control Center, sanitized timelines, LangGraph `interrupt()` HITL Approval Queue (`409` tamper guard, edit-to-new-version, atomic `pending -> executing` lease), fail-closed Tier-3 GitHub Issue execution with idempotency reconciliation (`(1.0, 2.0, 4.0)` backoff), `admin`-only atomic Workspace AI Budgets (`429 BUDGET_EXCEEDED`), and AI Evaluations dashboard (`FR-100`–`FR-104`) |

---

## Verified Evaluation Highlights

All figures below come directly from persisted live evaluation reports in [`docs/evals/`](docs/evals/v3-fr102-three-way-comparison-report.md) on Supabase + `gemini-3.5-flash-lite`:

- **V1 Single-Agent Baseline (`FR-100`):** `50/50` cases passed (`100%` SQL accuracy, `100%` Retrieval Recall@K, `0` unauthorized accesses, `100%` groundedness & causal guardrails).
- **V2 Architecture Comparison (`FR-101`):** `multi_agent` matched `100%` groundedness/causal compliance while reducing P50 latency by `2,813 ms` (`6,214 ms` vs. `9,027 ms`) and P95 latency by `2,230 ms` (`7,903 ms` vs. `10,133 ms`) at `2.0x` LLM calls.
- **V3 3-Way Comparison (`FR-102`):** `single_agent` (P50 `10,757 ms` / P95 `42,441 ms`, `16` calls), `fixed_workflow` (P50 `8,084 ms` / P95 `28,104 ms`, `15` calls), and `multi_agent` (P50 `7,896 ms` / P95 `12,012 ms`, `30` calls) all achieved `100%` task success, groundedness, and causal compliance.
- **V3 Regression Suite (`FR-104`):** `PASS` (`100%` across all 3 deterministic regression gates; independent rubric judge cannot override deterministic gates).
- **V4-S1 Tier-3 GitHub Execution (`FR-082`):** Live `CGAP-01` sandbox POC passed (`1 passed in 4.40s`, `403 REPO_NOT_ALLOWED`, `(1.0, 2.0, 4.0)` reconciliation backoff); live closed-loop UI smoke test (`/artifacts` → `/agents` Approve & Resume) created **GitHub Issue `#5`** with verified clickable link; Render production remains fail-closed (`GITHUB_EXECUTION_ENABLED=false`).
- **Offline & CI Quality Gates:** `199 passed, 33 skipped, 0 warnings` (`pytest`), `5/5` harness guardrails (`0001`–`0012` `FORCE RLS`), `ruff` clean, `mypy` `0` issues across `71` Python source files, `Next.js` TypeScript + production build clean, and `ProductPulse AI CI #5` passing in `56s` (`c724ca0`).

---

## Quick Local Setup

### 1. Backend (`apps/api`)
```bash
cd apps/api
cp .env.example .env   # Fill in Supabase & LLM provider keys (never commit .env)
uv sync --group dev
uv run uvicorn app.main:app --reload --port 8000
```

Run offline verification gates:
```bash
cd apps/api
uv run ruff check app tests api
uv run mypy app
uv run pytest tests/test_harness_guardrails.py -v
uv run pytest -v
```

### 2. Frontend (`apps/web`)
```bash
cd apps/web
cp .env.example .env.local   # Set NEXT_PUBLIC_API_BASE_URL & Supabase public keys
pnpm install --frozen-lockfile
pnpm dev
```

---

## Documentation Map

- **Release Sign-Offs:** [V4-S1 Sign-Off Report (`FR-082`)](docs/releases/v4-s1-signoff-report.md) · [V3 Release Sign-Off & Readiness Report](docs/releases/v3-release-signoff-report.md)
- **Portfolio Case Study:** [AI PM Case Study](docs/portfolio/ai-pm-case-study.md)
- **Product & Architecture:** [PRD (`PP-PRD-001`)](docs/product/prd.md) · [System Design](docs/architecture/systemdesig.md) · [Progress Register](docs/progress.md)
- **Architecture Decision Records:** [ADR-001 LLM Gateway Policy](docs/adr/001-llm-gateway-policy.md) · [ADR-002 Hosting Split](docs/adr/002-hosting-and-deployment-split.md)
- **Evaluations & POCs:** [V0 Technical Validation](docs/poc/v0-technical-validation-report.md) · [V4 `CGAP-01` Sandbox POC](docs/poc/v4-cgap01-github-poc-report.md) · [V1 Baseline (`FR-100`)](docs/evals/v1-single-agent-baseline-report.md) · [V2 Comparison (`FR-101`)](docs/evals/v2-fr101-comparison-report.md) · [V3 3-Way (`FR-102`)](docs/evals/v3-fr102-three-way-comparison-report.md) · [V3 Regression (`FR-104`)](docs/evals/v3-fr104-regression-report.md)
