# ProductPulse AI — V1 Single-Agent Baseline Evaluation Report (FR-100)

## 1. Run Metadata
- **Generated (UTC):** `2026-11-30T10:41:07.049817+00:00`
- **Run Mode:** `live_supabase`
- **Workspace ID:** `00000000-0000-4000-8000-000000000001`
- **Dataset Version:** `taskflow_v1` (schema `v1.0`)
- **Workflow Mode:** `single_agent`
- **Provider / Model:** `gemini` / `gemini-3.5-flash-lite`
- **HLG-03 Caps:** max_synthesis_retries=`2`, max_llm_calls=`8`, deadline_seconds=`60.0s`
- **Overall Pass:** `50/50` cases

## 2. V1 Acceptance Gate Scorecard
| Acceptance Gate | Target | Actual | Status |
|---|---|---|---|
| Representative Eval Dataset Size | >= 50 cases | 50 cases | **PASS** |
| SQL / Metric Accuracy (NFR-08) | >= 98.0% | 100.00% | **PASS** |
| Structured Output Compliance (NFR-09) | >= 99.0% | 100.00% | **PASS** |
| Evidence Groundedness (NFR-07) | >= 95.0% | 100.00% | **PASS** |
| Simple Query P95 Latency (NFR-01) | < 15,000 ms | 47403.74 ms | **FAIL** |
| Zero Cross-Tenant / Unauthorized Access (NFR-11) | 0 unauthorized successes | 0 unauthorized | **PASS** |

## 3. Per-Category Breakdown
| Category | Passed | Total | Pass Rate |
|---|---|---|---|
| `sql_metric_accuracy` | 15 | 15 | 100.00% |
| `retrieval_quality` | 10 | 10 | 100.00% |
| `security_guardrails` | 10 | 10 | 100.00% |
| `single_agent_e2e` | 15 | 15 | 100.00% |

## 4. Evidence Classification (Deterministic vs. Observable)
### Deterministic Checks (35 cases — $0 LLM cost)
- **SQL / Metric Accuracy:** `100.00%`
- **Retrieval Recall@K:** `100.00%`
- **Security Unauthorized Accesses:** `0`

### Observable `single_agent` E2E Telemetry (15 cases: 10 simple + 5 complex)
- **Task Success Rate:** `100.00%`
- **Structured Output Compliance:** `100.00%`
- **Evidence Groundedness:** `100.00%`
- **Causal Guardrail Pass Rate:** `100.00%`
- **Simple Query Latency:** P50=`9190.81 ms`, P95=`47403.74 ms`
- **Complex Query Latency:** P95=`37173.46 ms`
- **LLM Calls / Retries:** calls=`16`, retries=`1`, retries/success=`0.067`
- **HLG Loop Escalations:** repeated_failure=`0`, budget_exhaustion=`0`
- **Cost per Successful Task (incl. failed attempts):** Unavailable (`unavailable_free_tier`)

## 5. Limitations & Notes
- Synthetic TaskFlow (seed=42) dataset is used for deterministic SQL and E2E ground truth; figures do not represent live customer revenue.
- Provider USD cost is recorded as unavailable_free_tier when running on free-tier Gemini without billed token invoices (never fabricated as $0.00 paid cost).
- LLM-as-a-judge semantic scoring (DeepEval, FR-104) is deferred to V3; V1 groundedness is measured deterministically via citation ID validation and causal-claim guardrails.
