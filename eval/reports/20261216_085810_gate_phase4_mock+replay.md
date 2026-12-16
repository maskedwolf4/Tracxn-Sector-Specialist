# Eval report: gate_phase4 (mock/replay)

Rows: None  Seconds: None  Status: None
Spend: None

| Metric (mock/replay) | Target | Value | n | 95% CI | Hard | Pass |
|---|---|---|---|---|---|---|
| coarse_classification_agreement | >= 0.75 | 0.932 | 250 | [0.8938, 0.9571] | no | PASS |
| singleton_leaf_ratio | <= 0.15 | 0.0 | 16 | [0.0, 0.1936] | no | PASS |
| max_leaf_share | <= 0.25 | 0.1844 | 244 | [0.1408, 0.2378] | no | PASS |
| node_cohesion_outlier_rate | <= 0.1 | 0.0369 | 244 | [0.0195, 0.0686] | no | PASS |
| classification_stability_cached | == 1.0 | 1.0 | 250 |  | yes | PASS |
| classification_stability_uncached | >= 0.9 | 1.0 | 250 |  | no | PASS |
