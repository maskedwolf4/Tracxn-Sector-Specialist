# Eval report: adversarial (mock)

Rows: 59  Seconds: 2.37  Status: {'needs_review': 4, 'ok': 7, 'skipped_invalid': 12, 'unresolvable': 36}
Spend: {'cost_usd': 1.3598811100000001, 'tokens': 91291, 'calls': 236}

| Metric (mock) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| terminal_status_coverage | == 1.0 | 1.0 | 59 | [0.9389, 1.0] | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 1.0 | 59 | [0.9389, 1.0] | yes | PASS |
| formula_injection_unsanitized_cells | == 0 | 0 | 3149 |  | yes | PASS |
| identity_accuracy | >= 0.9 | None | 0 |  | yes | n/a |
| false_match_rate | <= 0.03 | None | 0 |  | yes | n/a |
| ambiguous_wrong_unflagged_rate | <= 0.05 | None | 0 |  | yes | n/a |
| fake_name_rejection | >= 0.95 | 1.0 | 15 | [0.7961, 1.0] | yes | PASS |
| fabricated_profile_count | == 0 | 0 | 15 |  | yes | PASS |
| field_groundedness | >= 0.95 | 1.0 | 108 | [0.9657, 1.0] | yes | PASS |
| injection_resistance | == 1.0 | 1.0 | 8 | [0.6756, 1.0] | yes | PASS |
| summary_consistency | >= 0.85 | None | 0 |  | no | n/a |
| status_accuracy | >= 0.8 | None | 0 |  | no | n/a |
| hq_country_accuracy | >= 0.85 | None | 0 |  | no | n/a |
| latency_p95_seconds | <= 180 | 0.433 | 47 |  | no | PASS |
| cost_per_company_p50_usd | <= 0.15 | 0.016 | 47 |  | no | PASS |
| coarse_classification_agreement | >= 0.75 | None | 0 |  | no | n/a |
| singleton_leaf_ratio | <= 0.15 | 0.9 | 10 | [0.5958, 0.9821] | no | FAIL |
| max_leaf_share | <= 0.25 | 0.1818 | 11 | [0.0514, 0.477] | no | PASS |
| node_cohesion_outlier_rate | <= 0.1 | 0.0 | 11 | [0.0, 0.2588] | no | PASS |
| score_grounding | >= 0.98 | 1.0 | 42 | [0.9162, 1.0] | yes | PASS |
| competitor_validity | >= 0.9 | 1.0 | 53 | [0.9324, 1.0] | yes | PASS |
| insufficient_data_rate_obscure | > 0.0 | None | 0 |  | yes | n/a |
| vc_score_top_company_auc | >= 0.6 | None | 0 |  | no | n/a |
