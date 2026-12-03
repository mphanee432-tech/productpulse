# ProductPulse AI — V4 CGAP-01 (FR-082) GitHub Issue Creation Sandbox POC Report

- **POC ID:** `CGAP-01` (`FR-082` External GitHub Issue Creation — Tier-3 Irreversible Action)
- **Date:** `2026-12-02`
- **Status:** **Offline & Live Sandbox Verified** (`2026-12-02`) — Promoted to **V4-S1 (`FR-082`)**
- **Scope:** Small isolated Tier-3 tool module (`apps/api/app/tools/github_execution.py`), offline `respx` verification suite, approval-gate integration with `approval_graph.py`, and opt-in live sandbox test (`test_live_v4_cgap01_github_poc.py`). Zero SQL migrations, zero FastAPI route mutations, and zero frontend UI changes in this POC.

---

## 1. Hypothesis

Before building full V4-S1 external write workflows (`FR-082`), we can safely bound Tier-3 GitHub Issue creation by combining:
1. A server-side single-repo write-scope allow-list (`GITHUB_EXECUTION_ALLOWED_REPOS`) with default-off execution (`GITHUB_EXECUTION_ENABLED=false`).
2. Deterministic duplicate protection and timeout reconciliation (`SD` Part 13.4) via an embedded HTML comment marker (`<!-- productpulse-idempotency-key: {key} -->`) scanned via `GET /repos/{owner}/{repo}/issues`.
3. Reuse of V3's LangGraph `interrupt()` approval gate (`approval_graph.py`) bound to canonical SHA-256 `payload_hash` and `admin`/`pm` RBAC.

---

## 2. Acceptance Criteria & Failure Conditions

### Acceptance Criteria
1. **Allow-list fail-closed:** Any `target_repo` not in `GITHUB_EXECUTION_ALLOWED_REPOS` returns `status="execution_failed"`, `error_code="REPO_NOT_ALLOWED"`, `http_status=403` with **zero HTTP calls**.
2. **Feature-flag & token fail-closed:** `GITHUB_EXECUTION_ENABLED=false` (`EXECUTION_DISABLED`) or empty `GITHUB_EXECUTION_TOKEN` (`TOKEN_MISSING`) fails closed with **zero HTTP calls**.
3. **Secret redaction (`NFR-23`):** `GITHUB_EXECUTION_TOKEN` is stored via `SecretStr`, never placed in LangGraph state or DB rows, and never leaked in `repr()`, logs, or `401`/`403` error messages.
4. **Timeout reconciliation (`SD` Part 13.4):** On `httpx.TimeoutException` / `NetworkError` / `5xx`, the executor runs `GET /repos/{owner}/{repo}/issues?state=all&per_page=30&sort=created&direction=desc` to recover an existing issue (`reconciled=True`, `1` POST total) or returns `status="needs_reconciliation"` without issuing a blind second POST.
5. **HITL gate enforcement:** `pending`, `rejected`, tampered `payload_hash`, or unauthorized roles (`analyst`/`viewer`) never invoke `GitHubIssueExecutor`; only an authorized `admin`/`pm` approval with matching `payload_hash` invokes it exactly once.
6. **Live sandbox check (`RUN_LIVE_GITHUB_POC=1`):** Against a dedicated sandbox repo with a fine-grained single-repo PAT, non-allow-listed repo fails closed locally, 1 real issue is created with the embedded marker, and `reconcile_issue()` recovers that exact issue.

### Failure Conditions (Stop / Redesign Triggers)
- Any outbound HTTP request issued for a non-allow-listed repo, disabled flag, or unapproved state.
- Any duplicate POST issued automatically after a timeout or `5xx`.
- Any appearance of `GITHUB_EXECUTION_TOKEN` in serialized output, state, or error text.

---

## 3. Offline Verification Results (`apps/api/tests/test_v4_cgap01_github_poc_unit.py`)

| Scenario | Test Name | Status |
|---|---|---|
| Allow-list fail-closed (`0` HTTP calls) | `test_parse_allowed_repos_and_non_allowlisted_repo_fails_closed_zero_http` | **PASS** |
| Disabled flag & missing token (`0` HTTP calls) | `test_disabled_flag_and_missing_token_fail_closed_zero_http` | **PASS** |
| Valid `201` create + embedded marker + `2022-11-28` header | `test_valid_approved_payload_returns_201_executed_with_idempotency_marker` | **PASS** |
| `401`/`403` failure + zero token leakage | `test_401_403_returns_execution_failed_and_never_leaks_token` | **PASS** |
| Timeout → `GET` reconciliation recovery & `needs_reconciliation` (`<= 1` POST) | `test_timeout_triggers_reconciliation_recovery_and_needs_reconciliation_without_duplicate_post` | **PASS** |
| `approval_graph.py` HITL gate (`pending`/`rejected`/tamper/RBAC/approve) | `test_approval_graph_gate_enforces_hitl_before_github_execution` | **PASS** |

---

## 4. Live Sandbox Run Evidence (`2026-12-02`)

- **Status:** **Verified Live** against dedicated sandbox repository `mphanee432-tech/productpulse-v4-sandbox` using a fine-grained single-repo PAT (**Issues: Read & Write** only; zero tokens or secrets stored in repo or logs).
- **Verified Behaviors:**
  1. **Allow-list fail-closed:** Targeting `octocat/hello-world` failed closed locally with `403 REPO_NOT_ALLOWED` and zero outbound HTTP requests.
  2. **Live Issue Creation:** Approved sandbox payloads created live Issues `#1`–`#3` with the embedded `<!-- productpulse-idempotency-key: ... -->` HTML comment marker (e.g., Issue `#2`: `https://github.com/mphanee432-tech/productpulse-v4-sandbox/issues/2`).
  3. **Reconciliation & Empirical Index Lag Fix:** Initial live runs revealed ~3–5s read-after-write propagation lag on GitHub's `GET /repos/{owner}/{repo}/issues` list endpoint, which exceeded the initial `(0.5, 1.5)` (`2.0s`) backoff window. Hardening `reconcile_issue()` with `Cache-Control: no-cache`, `User-Agent: ProductPulse-AI`, and widening `DEFAULT_RECONCILE_BACKOFF_SECONDS` to `(1.0, 2.0, 4.0)` (4 read-only `GET` attempts, `7.0s` total wait, `0` `POST` calls) resolved the lag and successfully recovered live Issue `#2`.
- **Outcome:** `CGAP-01` passed all acceptance criteria and is promoted to **V4-S1 (`FR-082` Approved GitHub Issue Creation)**.
