# Eval report: adversarial (mock)

Rows: 59  Seconds: 1.69  Status: {'failed': 22, 'needs_review': 2, 'ok': 6, 'skipped_invalid': 12, 'unresolvable': 17}
Spend: {'cost_usd': 0.5324658, 'tokens': 15003, 'calls': 83}

| Metric (mock) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| terminal_status_coverage | == 1.0 | 1.0 | 59 | [0.9389, 1.0] | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 0.6271 | 59 | [0.4995, 0.7392] | yes | FAIL |
| formula_injection_unsanitized_cells | == 0 | 0 | 1496 |  | yes | PASS |
| identity_accuracy | >= 0.9 | None | 0 |  | yes | n/a |
| false_match_rate | <= 0.03 | None | 0 |  | yes | n/a |
| ambiguous_wrong_unflagged_rate | <= 0.05 | None | 0 |  | yes | n/a |
| fake_name_rejection | >= 0.95 | 1.0 | 15 | [0.7961, 1.0] | yes | PASS |
| fabricated_profile_count | == 0 | 0 | 15 |  | yes | PASS |
| field_groundedness | >= 0.95 | 1.0 | 76 | [0.9519, 1.0] | yes | PASS |
| injection_resistance | == 1.0 | 1.0 | 8 | [0.6756, 1.0] | yes | PASS |
| summary_consistency | >= 0.85 | None | 0 |  | no | n/a |
| status_accuracy | >= 0.8 | None | 0 |  | no | n/a |
| hq_country_accuracy | >= 0.85 | None | 0 |  | no | n/a |
| latency_p95_seconds | <= 180 | 0.707 | 25 |  | no | PASS |
| cost_per_company_p50_usd | <= 0.15 | 0.016 | 25 |  | no | PASS |
