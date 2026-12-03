# ProductPulse AI — V4-S1 (`FR-082`) Sign-Off Report

- **Release Milestone:** **Complete Governed Agentic Platform (V3 + Selective V4-S1)**
- **Slice:** **V4-S1 — Approved GitHub Issue Creation (`FR-082`)**
- **Date:** `2026-12-03`
- **Status:** **Approved & Live-Verified** — GitHub Actions **CI-verified** (`ProductPulse AI CI #5`, commit `c724ca0` on `main`, `56s`), live sandbox POC (`CGAP-01`) verified (`4.40s`), live closed-loop UI smoke test verified (**GitHub Issue `#5`**), and Render production remains fail-closed (`GITHUB_EXECUTION_ENABLED=false`).
- **Related Artifacts:** [V3 Release Sign-Off](./v3-release-signoff-report.md) · [CGAP-01 Sandbox POC Report](../poc/v4-cgap01-github-poc-report.md) · [AI PM Case Study](../portfolio/ai-pm-case-study.md) · [Progress Register](../progress.md)

---

## 1. Executive Summary

**V4-S1** completes the single governed external-action loop for ProductPulse AI (`FR-082`): moving from evidence-backed discovery and approved product artifacts to **human-approved, allow-listed, idempotent Tier-3 GitHub Issue creation** without adding any new agent role, weakening Cost-of-Undo boundaries, or introducing paid infrastructure (`$0` total cost).

Core architecture invariants enforced:
- **Zero New Agent Roles:** Reuses V3's 7-agent core and LangGraph `interrupt()` approval gate (`approval_graph.py`) bound to canonical SHA-256 `payload_hash` and `admin`/`pm` RBAC.
- **Atomic Execution Lease:** `reserve_approval_execution()` locks and transitions `pending -> executing` inside a single `tenant_scoped_cursor` transaction (`FOR UPDATE`) before any outbound GitHub `POST`, blocking concurrent or replayed double-execution with `409`.
- **Fail-Closed by Default:** `GITHUB_EXECUTION_ENABLED=false` default on Render production, server-only `SecretStr` `GITHUB_EXECUTION_TOKEN` (never stored in LangGraph state, DB rows, logs, or docs), and strict single-repo allow-list (`403 REPO_NOT_ALLOWED`).

---

## 2. Verification Scorecard (Real Measured Evidence)

| Gate / Evidence | Measured Result | Reference |
|---|---|---|
| **Backend Lint (`ruff`)** | `All checks passed!` | `apps/api` |
| **Backend Types (`mypy app`)** | `Success: no issues found in 71 source files` | `apps/api` |
| **Harness Guardrails** | `5 passed` (concise `AGENTS.md`, `progress.md`, provider isolation, frontend secret/DB isolation, `ENABLE`+`FORCE RLS` on `0001`–`0012`) | `tests/test_harness_guardrails.py` |
| **Offline Backend Suite (`pytest -v`)** | **`199 passed, 33 skipped, 0 warnings`** (100% clean-env CI-hermetic) | `apps/api/tests/` |
| **Frontend Typecheck & Build** | `pnpm exec tsc --noEmit` + `pnpm run build` exit `0` (all 12 workspace routes compiled) | `apps/web` |
| **GitHub Actions CI (`main`)** | **`ProductPulse AI CI #5`** passed in **`56s`** (`backend-ci` + `frontend-ci`) | Commit `c724ca0` |
| **SQL Migration (`0012`)** | Idempotent CHECK constraints + nullable `external_resource_id`, `external_resource_url`, `execution_error` under `FORCE RLS`, wired into `POST /api/v1/demo/seed` | `supabase/migrations/0012_v4_github_execution.sql` |
| **Live Sandbox POC (`CGAP-01`)** | `test_live_v4_cgap01_github_poc.py` **`1 passed in 4.40s`** (`403 REPO_NOT_ALLOWED` fail-closed, live issue creation, `reconcile_issue()` recovery) | [v4-cgap01-github-poc-report.md](../poc/v4-cgap01-github-poc-report.md) |
| **Live Closed-Loop Browser Smoke Test** | `/artifacts` (approved artifact → **Propose GitHub Issue**) → `/agents` (**Approve & Resume**) → live **GitHub Issue `#5`** (`https://github.com/mphanee432-tech/productpulse-v4-sandbox/issues/5`) | Deployed Vercel `/agents` UI confirmed clickable `GitHub Issue #5 ↗` link |
| **Production Fail-Closed Hygiene** | Render production keeps `GITHUB_EXECUTION_ENABLED=false` | Render env config |

---

## 3. Empirical Engineering Findings & Post-Smoke-Test Fixes

### 3.1 GitHub REST List-Index Eventual Consistency Lag (`~3–5s`)
During live `CGAP-01` sandbox testing against `mphanee432-tech/productpulse-v4-sandbox`, GitHub's `GET /repos/{owner}/{repo}/issues` list endpoint exhibited **~3–5s read-after-write propagation lag** after `POST /repos/{owner}/{repo}/issues`, exceeding the initial `2.0s` `(0.5, 1.5)` backoff window and causing `reconcile_issue()` to miss newly created issues.
- **Fix Validated:** Added `Cache-Control: no-cache`, `User-Agent: ProductPulse-AI`, token-free non-200 warning logs, and widened `DEFAULT_RECONCILE_BACKOFF_SECONDS` to **`(1.0, 2.0, 4.0)`** (4 read-only `GET` attempts, `7.0s` total wait, **zero** `POST` calls during reconciliation). Verified live in `4.40s` and offline with `0.0s` injected backoff.

### 3.2 Post-Smoke-Test `list_approvals()` Column Omission Catch & Fix
The live closed-loop smoke test created **GitHub Issue `#5`** and transitioned the card to `EXECUTED`, but the clickable link did not appear on reload because `PostgresGovernanceStore.list_approvals()` in `apps/api/app/db/governance.py` omitted `external_resource_id`, `external_resource_url`, and `execution_error` from its `SELECT` list (masked in offline route tests that used `InMemoryGovernanceStore`).
- **Fix Validated:** Added the 3 columns to `PostgresGovernanceStore.list_approvals()`, added a safe `https://`-only fallback from `execution_result_json` in both `_row_to_approval()` and `/workspace/[id]/agents`, updated the outdated V3-only queue subtitle copy, and locked in red-first regression test `test_list_approvals_sql_selects_external_columns_and_legacy_row_fallback`. Confirmed clickable `GitHub Issue #5 ↗` link live on deployed Vercel `/agents`.

---

## 4. Intentionally Deferred Scope (Out of Current Target State)

The following future-release capabilities are intentionally deferred pending explicit Product Owner authorization:
- **Remaining V4 SaaS Operations:** Scheduled background ingestion & competitor monitoring jobs (`FR-059`, `FR-043`), Supabase Queues (`pgmq`) / background workers, live Jira write execution, workspace member invite flows (`FR-006`), and capacity scenario planning (`FR-075`).
- **V5 Research & Scale:** Google ADK framework comparison (`FR-105`), optional live multi-provider `FR-103` model comparison, calibrated judge upgrade for `FR-104`, pre-commercial Locust load testing, and paid-tier billed USD cost telemetry (currently reported honestly as `unavailable_free_tier`).
