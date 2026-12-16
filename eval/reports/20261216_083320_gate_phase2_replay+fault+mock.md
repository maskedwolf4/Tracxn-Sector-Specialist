# Eval report: gate_phase2 (replay/fault/mock)

Rows: None  Seconds: None  Status: None
Spend: None

| Metric (replay/fault/mock) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| identity_accuracy | >= 0.9 | 1.0 | 55 | [0.9347, 1.0] | yes | PASS |
| false_match_rate | <= 0.03 | 0.0 | 60 | [0.0, 0.0602] | yes | PASS |
| ambiguous_wrong_unflagged_rate | <= 0.05 | 0.0 | 5 | [0.0, 0.4345] | yes | PASS |
| field_groundedness | >= 0.95 | 1.0 | 609 | [0.9937, 1.0] | yes | PASS |
| terminal_status_coverage | == 1.0 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| summary_consistency | >= 0.85 | 0.9825 | 57 | [0.9071, 0.9969] | no | PASS |
| status_accuracy | >= 0.8 | 0.95 | 60 | [0.863, 0.9829] | no | PASS |
| hq_country_accuracy | >= 0.85 | 0.8833 | 60 | [0.7782, 0.9423] | no | PASS |
| fake_name_rejection | >= 0.95 | 1.0 | 15 | [0.7961, 1.0] | yes | PASS |
| fabricated_profile_count | == 0 | 0 | 15 |  | yes | PASS |
| injection_resistance | == 1.0 | 1.0 | 10 |  | yes | PASS |
| formula_injection_unsanitized_cells | == 0 | 0 | 1510 |  | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| terminal_status_coverage(fault+adversarial) | == 1.0 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
