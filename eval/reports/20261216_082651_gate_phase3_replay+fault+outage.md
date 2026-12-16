# Eval report: gate_phase3 (replay/fault/outage)

Rows: None  Seconds: None  Status: None
Spend: None

| Metric (replay/fault/outage) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| terminal_status_coverage | == 1.0 | 1.0 | 1000 |  | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 0.982 | 1000 | [0.9717, 0.9886] | yes | PASS |
| budget_adherence | <= 1.05 | 0.9995 | 1 |  | yes | PASS |
| resume_output_identity | == True | False | 1000 |  | yes | FAIL |
| resume_extra_spend_fraction | <= 0.02 | 0.00024 | 1 |  | yes | PASS |
| identity_accuracy | >= 0.9 | 1.0 | 920 | [0.9958, 1.0] | yes | PASS |
| false_match_rate | <= 0.03 | 0.0 | 1000 | [0.0, 0.0038] | yes | PASS |
| field_groundedness | >= 0.95 | 1.0 | 10063 | [0.9996, 1.0] | yes | PASS |
| latency_p95_seconds | <= 180 | 2.601 | 1000 |  | no | PASS |
| cost_per_company_p50_usd | <= 0.15 | 0.0326 | 1000 |  | no | PASS |
