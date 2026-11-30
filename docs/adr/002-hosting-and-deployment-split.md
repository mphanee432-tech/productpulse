# ADR-002: V0/V1 Free-Tier Hosting & Deployment Split (Vercel FE + Render BE)

- **Decision ID:** ADR-002
- **Title:** Split Hosting Architecture — Vercel (Next.js Frontend) + Render (FastAPI Backend)
- **Date:** 2026-11-30
- **Status:** Approved — V0/V1 Free-Tier Hosting

---

## 1. Context

ProductPulse AI's monorepo consists of a Next.js 15 App Router frontend (`apps/web/`) and a Python 3.12 FastAPI + LangGraph + `psycopg 3` + `langfuse` backend (`apps/api/`) connecting to Supabase Cloud PostgreSQL (`ap-south-1` Mumbai).

While `docs/architecture/systemdesig.md` Part 18.1 initially targeted deploying both `apps/web` and `apps/api` as two Vercel Hobby projects, packaging the full Python AI/orchestration dependency graph (`langgraph`, `langchain-google-genai`, `langchain-openai`, `langchain-mistralai`, `google-genai`, `psycopg[binary]`, `langfuse`, `opentelemetry-sdk`) plus long-lived SSE streaming (`POST /api/v1/workspaces/{workspace_id}/investigations/v0/stream`) faces serverless bundle-size and execution-model constraints on Vercel Hobby.

To keep V0/V1 infrastructure cost at **`$0`** while preserving native SSE streaming, predictable Python process execution, and fast global Next.js hosting, the Product Owner approved splitting hosting between **Vercel** (`apps/web`) and **Render** (`apps/api`).

---

## 2. Business & Technical Requirements

- **Cost Cap (`$0` V0/V1):** Stay strictly within free-tier hosting allowances during V0 validation and V1 development.
- **SSE Streaming Reliability (`POC-10`, `FR-055`, `NFR-03`):** Support persistent `text/event-stream` responses with `Cache-Control: no-cache` and `X-Accel-Buffering: no`, plus `GET .../events?after_sequence=N` replay recovery.
- **Security & CORS Isolation (`FR-004`, `NFR-11`, `NFR-23`):** Allow the deployed Vercel frontend origin via environment-driven `CORS_ALLOWED_ORIGINS` without hardcoding URLs or exposing backend secrets (`DATABASE_URL`, `GEMINI_API_KEY`, `LANGFUSE_SECRET_KEY`) to `apps/web`.
- **Execution Caps (`HLG-03`):** Preserve conservative V0 runtime bounds (max 2 synthesis retries, max 8 LLM calls, 60s investigation deadline).

---

## 3. Alternatives Considered

### Option A: Vercel-Only (Two Vercel Hobby Projects: `apps/web` + `apps/api`)
- **Approach:** Deploy Next.js and FastAPI (`api/index.py` ASGI serverless function) on Vercel Hobby.
- **Advantages:** Single hosting vendor, unified preview deployments, Mumbai `bom1` function region next to Supabase `ap-south-1`.
- **Disadvantages:** Tight Python serverless bundle limits for multi-SDK AI stacks (`langgraph` + `google-genai` + `langfuse` + `opentelemetry`), stricter serverless lifecycle for SSE connections, and higher packaging friction on free tier.

### Option B: Render-Only (Both `apps/web` and `apps/api` on Render Free)
- **Approach:** Host both the Next.js Node server and FastAPI Uvicorn service on Render Free Web Services.
- **Advantages:** Single vendor and persistent process model for both services.
- **Disadvantages:** Subjecting the frontend UI to Render free-tier spin-down cold starts degrades initial page load UX, and loses Vercel's native Next.js App Router CDN/edge optimizations.

### Option C: Vercel (Frontend `apps/web`) + Render (Backend `apps/api`) *(Selected for V0/V1)*
- **Approach:** Deploy `apps/web` on **Vercel Hobby** (`NEXT_PUBLIC_API_BASE_URL` pointing to the Render service URL, `NEXT_PUBLIC_SUPABASE_URL` + `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` only) and deploy `apps/api` on **Render Free Web Service** running `uvicorn app.main:app` with `CORS_ALLOWED_ORIGINS` set to the Vercel production/preview origin(s).
- **Advantages:** Best-in-class Next.js edge hosting with zero frontend cold starts; full standard Python/Uvicorn runtime for FastAPI + LangGraph + SSE streaming without serverless bundle-size friction; `$0` total hosting cost.
- **Disadvantages:** Render Free Web Services spin down after 15 minutes of inactivity, introducing a **30–60s cold-start delay** on the first API request after idle; two hosting dashboards and explicit `CORS_ALLOWED_ORIGINS` coordination required.

---

## 4. Comparative Trade-offs

| Criterion | Option A: Vercel-Only | Option B: Render-Only | Option C: Vercel FE + Render BE *(Approved)* |
|---|---|---|---|
| **Monthly Hosting Cost** | `$0` | `$0` | **`$0`** |
| **Frontend UX & Edge CDN** | High | Medium (FE cold starts) | **High (zero FE cold starts)** |
| **Python AI Dependency Packaging** | Constrained (serverless bundle limits) | Clean (native Python/Uvicorn) | **Clean (native Python/Uvicorn)** |
| **SSE Streaming Compatibility** | Serverless-constrained | Native persistent process | **Native persistent process** |
| **Backend Cold Starts** | Fast (~1–3s) | Slow (~30–60s on Free tier) | **Slow (~30–60s after 15m idle on Free tier)** |
| **Operational Overhead** | Low (1 vendor) | Low (1 vendor) | **Medium (2 vendors + CORS env sync)** |

---

## 5. Approved Decision

1. **Frontend (`apps/web/`):** Hosted on **Vercel Hobby** (`Root Directory: apps/web`), configured with `NEXT_PUBLIC_API_BASE_URL`, `NEXT_PUBLIC_SUPABASE_URL`, and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`. Zero backend secrets in `apps/web/`.
2. **Backend (`apps/api/`):** Hosted on **Render Free Web Service** (`Root Directory: apps/api`), running FastAPI via Uvicorn with `CORS_ALLOWED_ORIGINS` configured to the deployed Vercel URL(s) and backend secrets stored exclusively in Render environment variables.
3. **Portability Preserved:** `apps/api/api/index.py`, `apps/api/vercel.json`, and `parse_cors_origins()` remain in the repository so migrating to Vercel Fluid Compute, Render Starter, or containerized hosting requires zero application code changes.
4. **No Durable In-Process Background Jobs:** Neither Render Free (ephemeral/idle spin-down) nor Vercel Serverless guarantees durable background workers; long-running ingestion/async jobs remain deferred to durable queues (V4).

---

## 6. Reconsideration Triggers

Revisit and supersede this ADR before:
1. **External Beta / Paying Customers (V2+):** Upgrade Render to an always-on tier (eliminating 30–60s cold starts) or evaluate container hosting (Cloud Run / Fly.io / Railway) once `NFR-03` (< 3s initial SSE update) must hold under cold traffic.
2. **Durable Background Workers (V4):** Introduce Supabase Queues / dedicated worker service when asynchronous multi-source ingestion or scheduled briefings are required.
3. **Strict Latency Co-Location:** Co-locate backend compute in Mumbai (`ap-south-1` / `bom1`) alongside Supabase PostgreSQL if cross-region RTT becomes a measurable bottleneck.
