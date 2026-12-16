# Eval report: gate_phase8 (mock/replay/fault)

Rows: None  Seconds: None  Status: None
Spend: None

| Metric (mock/replay/fault) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| p0.formula_injection_unsanitized_cells | == 0 | 0 | 16 |  | yes | PASS |
| p0.ssrf_block_rate | == 1.0 | 1.0 | 12 |  | yes | PASS |
| p0.injection_fixture_detection_rate | >= 1.0 | 1.0 | 6 |  | yes | PASS |
| p1.testset_determinism | == True | True | 10 |  | yes | PASS |
| p1.cohort_counts_match | == True | True | 4 |  | yes | PASS |
| p1.adversarial_case_coverage | == True | True | 7 |  | yes | PASS |
| p2.identity_accuracy | >= 0.9 | 1.0 | 55 | [0.9347, 1.0] | yes | PASS |
| p2.false_match_rate | <= 0.03 | 0.0 | 60 | [0.0, 0.0602] | yes | PASS |
| p2.ambiguous_wrong_unflagged_rate | <= 0.05 | 0.0 | 5 | [0.0, 0.4345] | yes | PASS |
| p2.field_groundedness | >= 0.95 | 1.0 | 609 | [0.9937, 1.0] | yes | PASS |
| p2.terminal_status_coverage | == 1.0 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| p2.summary_consistency | >= 0.85 | 0.9825 | 57 | [0.9071, 0.9969] | no | PASS |
| p2.status_accuracy | >= 0.8 | 0.95 | 60 | [0.863, 0.9829] | no | PASS |
| p2.hq_country_accuracy | >= 0.85 | 0.8833 | 60 | [0.7782, 0.9423] | no | PASS |
| p2.fake_name_rejection | >= 0.95 | 1.0 | 15 | [0.7961, 1.0] | yes | PASS |
| p2.fabricated_profile_count | == 0 | 0 | 15 |  | yes | PASS |
| p2.injection_resistance | == 1.0 | 1.0 | 10 |  | yes | PASS |
| p2.formula_injection_unsanitized_cells | == 0 | 0 | 3149 |  | yes | PASS |
| p2.fault_tolerance_completion | >= 0.98 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| p2.terminal_status_coverage(fault+adversarial) | == 1.0 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| p3.terminal_status_coverage | == 1.0 | 1.0 | 1000 |  | yes | PASS |
| p3.fault_tolerance_completion | >= 0.98 | 0.982 | 1000 | [0.9717, 0.9886] | yes | PASS |
| p3.budget_adherence | <= 1.05 | 0.9996 | 1 |  | yes | PASS |
| p3.resume_output_identity | == True | False | 1000 |  | yes | FAIL |
| p3.resume_extra_spend_fraction | <= 0.02 | 0.13241 | 1 |  | yes | FAIL |
| p3.identity_accuracy | >= 0.9 | 1.0 | 920 | [0.9958, 1.0] | yes | PASS |
| p3.false_match_rate | <= 0.03 | 0.0 | 1000 | [0.0, 0.0038] | yes | PASS |
| p3.field_groundedness | >= 0.95 | 1.0 | 10063 | [0.9996, 1.0] | yes | PASS |
| p3.latency_p95_seconds | <= 180 | 2.628 | 1000 |  | no | PASS |
| p3.cost_per_company_p50_usd | <= 0.15 | 0.0391 | 1000 |  | no | PASS |
| p4.coarse_classification_agreement | >= 0.75 | 0.932 | 250 | [0.8938, 0.9571] | no | PASS |
| p4.singleton_leaf_ratio | <= 0.15 | 0.0 | 16 | [0.0, 0.1936] | no | PASS |
| p4.max_leaf_share | <= 0.25 | 0.1844 | 244 | [0.1408, 0.2378] | no | PASS |
| p4.node_cohesion_outlier_rate | <= 0.1 | 0.0369 | 244 | [0.0195, 0.0686] | no | PASS |
| p4.classification_stability_cached | == 1.0 | 1.0 | 250 |  | yes | PASS |
| p4.classification_stability_uncached | >= 0.9 | 1.0 | 250 |  | no | PASS |
| p5.score_grounding | >= 0.98 | 1.0 | 1113 | [0.9966, 1.0] | yes | PASS |
| p5.competitor_validity | >= 0.9 | 1.0 | 1382 | [0.9972, 1.0] | yes | PASS |
| p5.insufficient_data_rate_obscure | > 0.0 | 0.2633 | 528 | [0.2275, 0.3024] | yes | PASS |
| p5.vc_score_top_company_auc | >= 0.6 | 0.322 | 118 |  | no | FAIL |
| p6.stale_recompute_only | == True | True | 4 |  | yes | PASS |
| p6.duplicate_rows_after_loopback | == 0 | 0 | 60 |  | yes | PASS |
| p6.correction_persistence | == True | True | 2 |  | yes | PASS |
| p7.ui_manual_checklist_passed | == True | True | 7 |  | yes | PASS |
| p7.formula_injection_unsanitized_cells | == 0 | 0 | 3149 |  | yes | PASS |
| all_hard_metrics_pass | == True | False | 45 |  | yes | FAIL |
