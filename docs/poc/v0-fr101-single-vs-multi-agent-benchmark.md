# V0 FR-101 Benchmark Report: Single-Agent vs. Multi-Agent Architecture

## 1. Run Metadata
- **Generated (UTC):** `2026-11-29T08:18:18.283761+00:00`
- **Workspace ID:** `00000000-0000-4000-8000-000000000001`
- **Dataset Version:** `taskflow_v1` (`provenance: synthetic`)
- **Provider / Model:** `gemini` / `gemini-3.5-flash-lite`
- **HLG-03 Budget Caps:** `max_synthesis_retries=2`, `max_llm_calls=8`, `deadline_seconds=60.0`

## 2. Side-by-Side Comparison (`single_agent` vs. `multi_agent`)

| Case ID | Mode | Route | Outcome | Exit Reason | Latency (ms) | LLM Calls | Retries | Citations Valid | No Prohibited Causal | Frozen Reused |
|---|---|---|---|---|---:|---:|---:|---|---|---|
| `S01_METRIC_SIMPLE` | `single_agent` | `both` | `COMPLETED` | `passed` | 14078.0 | 1 | 0 | PASS | PASS | — |
| `S01_METRIC_SIMPLE` | `multi_agent` | `analytics_only` | `COMPLETED` | `passed` | 5604.1 | 2 | 0 | PASS | PASS | — |
| `S01_FEEDBACK_ONLY` | `single_agent` | `both` | `COMPLETED` | `passed` | 7889.8 | 1 | 0 | PASS | PASS | — |
| `S01_FEEDBACK_ONLY` | `multi_agent` | `both` | `COMPLETED` | `passed` | 6611.6 | 2 | 0 | PASS | PASS | — |
| `S01_CHURN_COMPLEX` | `single_agent` | `both` | `COMPLETED` | `passed` | 20239.3 | 2 | 1 | PASS | PASS | — |
| `S01_CHURN_COMPLEX` | `multi_agent` | `both` | `COMPLETED` | `passed` | 15618.6 | 2 | 0 | PASS | PASS | — |
| `S01_CHURN_COMPLEX_RESUME` | `multi_agent` | `both` | `COMPLETED` | `passed` | 3872.7 | 2 | 0 | PASS | PASS | analytics_agent, feedback_agent |

## 3. Summary Aggregates (Primary Cases, n=3 per Mode)

| Metric | `single_agent` | `multi_agent` |
|---|---:|---:|
| **Task Success Rate (%)** | 100.0% (3/3) | 100.0% (3/3) |
| **Average Latency (ms)** | 14069.1 | 9278.1 |
| **Total LLM Calls** | 4 | 6 |
| **Total Synthesis Retries** | 1 | 0 |
| **Citation Validation Passes** | 3/3 | 3/3 |
| **Causal Guardrail Passes** | 3/3 | 3/3 |
| **Resume Frozen Nodes Reused (`S01_CHURN_COMPLEX_RESUME`)** | N/A | `analytics_agent, feedback_agent` |

## 4. Evidence Classification
- **Deterministic Evidence:** `outcome`, `loop_exit_reason`, `citation_valid` (verified against `merged_evidence` IDs), `no_prohibited_causal_claim` (verified against `taskflow_s01_ground_truth.json` and causal regex guardrails), and `frozen_nodes_reused` (SHA-256 `input_hash` cache match).
- **Observable Trace Evidence:** `total_latency_ms`, `llm_call_count`, `synthesis_retries`, `tools_called` statuses/timings, and `provider` / `actual_model` metadata captured from `ExecutionTraceSummary` (zero secrets or raw prompts).

## 5. Limitations
- Evaluated strictly on the synthetic *TaskFlow* Scenario S01 dataset (`taskflow_v1`); figures do not represent live customer revenue.
- Small sample size (`n=3` representative cases + 1 resume check) intended for V0 architectural validation (`FR-101`), not a statistically significant production benchmark.
- Wall-clock latency reflects free-tier API and network variance.
