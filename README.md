# ProductPulse AI

![CI](https://img.shields.io/badge/CI-GitHub%20Actions-blue)
![Release](https://img.shields.io/badge/Release-V3%20Governed%20AI%20Decision%20Platform-indigo)
![Backend](https://img.shields.io/badge/Backend-FastAPI%20%7C%20LangGraph%20%7C%20PostgreSQL%20RLS-0f766e)
![Frontend](https://img.shields.io/badge/Frontend-Next.js%2015%20%7C%20TypeScript%20%7C%20Tailwind-1e293b)

**ProductPulse AI** is a multi-tenant, governed **AI Product Discovery & Decision Intelligence Platform** built for Product Managers. It unifies read-only SQL product analytics, Hybrid RAG customer feedback intelligence, SSRF-guarded competitive research, deterministic prioritization (`RICE`, `ICE`, `Weighted`), quarterly roadmapping, versioned product artifact generation, and Human-in-the-Loop (HITL) approval governance.

---

## Architecture Overview

```mermaid
flowchart LR
    WEB["Next.js 15 App Router (12 Screens)"] --> API["FastAPI + Supabase JWT RBAC"]
    API --> DB["Supabase PostgreSQL (FORCE RLS + pgvector + FTS)"]
    API --> GRAPH["LangGraph StateGraph (single_agent / fixed_workflow / multi_agent)"]
    GRAPH --> LLM["FallbackModelAdapter (Gemini -> NVIDIA -> OpenRouter)"]
    GRAPH --> CRITIC["Clean-Context Critic + Deterministic Guardrails"]
    API --> HITL["LangGraph interrupt() Approvals (SHA-256 payload_hash) + Atomic Budgets"]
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
| **Product Artifacts (`M09`)** | Versioned `PRD`, `User Stories`, `Experiment Plan`, and `Backlog Items` reviewed by an independent clean-context Critic Agent (`HLG-02`) |
| **Governance & Observability (`M11`, `POC-12`, `FR-007`)** | Agent Control Center, sanitized timelines, LangGraph `interrupt()` HITL Approval Queue (`409` tamper guard), `admin`-only atomic Workspace AI Budgets (`429 BUDGET_EXCEEDED`), and AI Evaluations dashboard (`FR-100`–`FR-104`) |

---

## Verified Evaluation Highlights

All figures below come directly from persisted live evaluation reports in [`docs/evals/`](docs/evals/v3-fr102-three-way-comparison-report.md) on Supabase + `gemini-3.5-flash-lite`:

- **V1 Single-Agent Baseline (`FR-100`):** `50/50` cases passed (`100%` SQL accuracy, `100%` Retrieval Recall@K, `0` unauthorized accesses, `100%` groundedness & causal guardrails).
- **V2 Architecture Comparison (`FR-101`):** `multi_agent` matched `100%` groundedness/causal compliance while reducing P50 latency by `2,813 ms` (`6,214 ms` vs. `9,027 ms`) and P95 latency by `2,230 ms` (`7,903 ms` vs. `10,133 ms`) at `2.0x` LLM calls.
- **V3 3-Way Comparison (`FR-102`):** `single_agent` (P50 `10,757 ms` / P95 `42,441 ms`, `16` calls), `fixed_workflow` (P50 `8,084 ms` / P95 `28,104 ms`, `15` calls), and `multi_agent` (P50 `7,896 ms` / P95 `12,012 ms`, `30` calls) all achieved `100%` task success, groundedness, and causal compliance.
- **V3 Regression Suite (`FR-104`):** `PASS` (`100%` across all 3 deterministic regression gates; independent rubric judge cannot override deterministic gates).
- **Offline Quality Gates:** `184 passed, 32 skipped` (`pytest`), `5/5` harness guardrails, `ruff` clean, `mypy` `0` issues across `70` Python source files, and `Next.js` TypeScript + production build clean.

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

- **Release Sign-Off:** [V3 Release Sign-Off & Readiness Report](docs/releases/v3-release-signoff-report.md)
- **Portfolio Case Study:** [AI PM Case Study](docs/portfolio/ai-pm-case-study.md)
- **Product & Architecture:** [PRD (`PP-PRD-001`)](docs/product/prd.md) · [System Design](docs/architecture/systemdesig.md) · [Progress Register](docs/progress.md)
- **Architecture Decision Records:** [ADR-001 LLM Gateway Policy](docs/adr/001-llm-gateway-policy.md) · [ADR-002 Hosting Split](docs/adr/002-hosting-and-deployment-split.md)
- **Evaluations & POCs:** [V0 Technical Validation](docs/poc/v0-technical-validation-report.md) · [V1 Baseline (`FR-100`)](docs/evals/v1-single-agent-baseline-report.md) · [V2 Comparison (`FR-101`)](docs/evals/v2-fr101-comparison-report.md) · [V3 3-Way (`FR-102`)](docs/evals/v3-fr102-three-way-comparison-report.md) · [V3 Regression (`FR-104`)](docs/evals/v3-fr104-regression-report.md)
