# ProductPulse AI — V3 FR-104 Automated Regression & Rubric Judge Report

- **Generated (UTC):** `2026-12-01T13:41:58.616103+00:00`
- **Run Mode:** `live_supabase`
- **Overall Regression Status:** **PASS**

## Deterministic Regression Gates (`evidence_type: deterministic`)

| Gate | Target | Actual | Status |
|---|---|---|---|
| Task Success vs. Baseline Threshold | >= 95.0% | 100.00% | PASS |
| Evidence Groundedness (NFR-07) | >= 95.0% | 100.00% | PASS |
| Causal & Provenance Guardrail Compliance | == 100.0% | 100.00% | PASS |

## Calibrated Rubric Judge (`evidence_type: independent_review`)

- **Cases Judged:** `5`
- **Mean Composite Score:** `0.0600` (Faithfulness `0.1000`, Relevancy `0.0400`, Coverage `0.0000`, Uncertainty `0.1000`)
- **Override Policy:** `can_override_deterministic_gates = False`
