# PROGRESS.md

Claude Code: update this file after every task. Keep entries short and factual.
**Every metric here is from mock/replay/fault mode (offline, deterministic simulator). No live API has been called.**

## Status

| Phase | Name | Status | Gate result | Date |
|---|---|---|---|---|
| 0 | Scaffold and contracts | done | pass (mock) | 2026-12-16 |
| 1 | YC test data and eval harness | done | pass (mock, synthetic source) | 2026-12-16 |
| 2 | Thin vertical slice | done | pass (replay/fault/mock) | 2026-12-16 |
| 3 | Scale layer | done | pass (replay/fault/outage) | 2026-12-16 |
| 4 | Industry, taxonomy, classification | done | pass (mock/replay) | 2026-12-16 |
| 5 | Business model, competitors, opinion | done | pass (replay; 1 soft metric fails, see notes) | 2026-12-16 |
| 6 | Review loop and feedback memory | done | pass (mock) | 2026-12-16 |
| 7 | Streamlit UI and full workbook | done | pass (mock + manual walkthrough) | 2026-12-16 |
| 8 | Release hardening | done | pass (mock/replay/fault, 45/45 hard) | 2026-12-16 |

Status values: `not started`, `in progress`, `gate failed`, `done`.

## Open questions for the user
- [ ] OpenAI and Tavily API keys set in the environment (not in the repo)?
- [ ] Fill `pricing_usd_per_1m_tokens` and `search_pricing_usd_per_request` in `config/models.json` (live runs refuse to start while null; verified by `test_live_refuses_null_pricing`)
- [ ] Confirm model IDs in `config/models.json` are currently available
- [ ] Review `eval/yc_crosswalk.json` (Phase 1) — hand-drafted offline (no LLM), marked DRAFT
- [ ] Run `python -m sector_analyst.cli build-testset --source url` once to download the real yc-oss data (free, no key) and re-run the gates on it; all current numbers use the offline synthetic stand-in
- [ ] Hand-label ~30 summary/truth pairs for judge calibration (Phase 1): `cli judge-pairs` (Phase 2) writes `eval/data/judge_calibration_todo.json`; set `human: true/false` and save as `eval/judge_calibration.json`. Until then `summary_consistency` is informational (uncalibrated)
- [ ] Live gate runs (never run here): `eval --set dev --mode live` (Phase 2) and `eval --set standard --mode live` (Phase 3) once keys and pricing are set
- [ ] Re-run the README UI walkthrough yourself and update `eval/ui_checklist.json` (`verified_by`, `date`)
- [ ] Phase 5 manual spot check: read the 20 opinions in `eval/data/opinion_spotcheck.md`; any unsupported claim is a bug
- [ ] Approve the frozen taxonomy on the dev set (Phase 4): `run eval/data/dev_input.xlsx -o dev.xlsx --review-taxonomy`, edit `runs/<run_id>/taxonomy_proposed.json`, then `resume-review <run_id> --file ...`
- [ ] **Threshold:** `guardrails.budget.per_run.max_searches` = 5000 is binding for a 1,000-row run with every stage on (~5 searches/company for research + 2 for competitors + 1 per leaf for market size ≈ 7,000). In the scale gate the run stops at the cap during the competitor stage: 470/1000 companies get competitors, 0 get opinions (`BUDGET_EXCEEDED` in their reason codes, partial workbook written). That is correct hard-stop behaviour, but the default can't finish a 1,000-row run. Raise it to ~8,000 or keep it and run large sheets in batches? Not changed (user-owned threshold).
- [ ] Config pattern `act as (an? )?(?!analyst)` in `guardrails.json` also matches "act as an analyst" (regex backtracking). Suggest `act as (?!an? analyst)(an? )?`. Not changed (user-owned config).

## Decisions log
| Date | Decision | Reason |
|---|---|---|
| 2026-12-16 | Python 3.12 venv via `uv` in `.venv`; `requirements.lock` from `uv pip freeze` | lockfile requirement |
| 2026-12-16 | Offline work: providers have 4 modes. `live` = OpenAI/Tavily/DDG/httpx (never run here); `mock` = deterministic simulator (sim web + rule-based LLM in `tools/`); `replay` = cassettes recorded from mock; `fault` = replay + injected faults | user rule: offline only, no paid APIs |
| 2026-12-16 | Added `config/mock_pricing.json` (clearly-labelled placeholder prices) for cost accounting in non-live modes | budgets must be testable while real pricing is null |
| 2026-12-16 | `.claude/commands/{start-phase,verify-phase,guardrail-audit}.md` created; the 12 audit checks are executable as `tests/unit/test_guardrail_audit.py` | commands were referenced but missing |
| 2026-12-16 | SSRF DNS resolution injected into `guardrails/ssrf.py` from `tools/` | keeps all network access inside `tools/` |
| 2026-12-16 | An SSRF block (incl. on a redirect hop) stops the whole fetch chain; no fallback may fetch a blocked URL | Tavily-extract fallback would otherwise bypass SSRF |
| 2026-12-16 | `build-testset --source synthetic` (default, offline) builds a 3,000-company yc-oss-shaped world (`tools/sim_world.py`, seed 42, same field names); `--source url` downloads the real data | offline rule; real download is free but deferred to the user |
| 2026-12-16 | Proposed taxonomies keep the seed's top-level IDs (industries) so coarse agreement can be measured via the crosswalk | crosswalk maps YC categories to seed top-level IDs |
| 2026-12-16 | Offline `summary_consistency` uses a deterministic lexical judge (`eval/judges.py`); the LLM judge tier is for live eval | no live judge offline; ground truth stays out of pipeline prompts |
| 2026-12-16 | Company map step is a plain function (`graph/company_subgraph.py`) invoked by one `Send` per company, not a nested compiled subgraph | simpler fault isolation; ledger idempotency per company |
| 2026-12-16 | Resolver weights and query variants live in new `config/scoring.json` (tuning knobs, not guardrail thresholds) | no hardcoded config values |
| 2026-12-16 | 4xx, robots.txt disallow, content-type and size refusals stop the fetch chain (`FetchRefused`); no Tavily-extract fallback for them | robots-disallowed pages must not be fetched through a fallback |
| 2026-12-16 | Fetch breaker counts only timeout/429/5xx; one dead host must not open the shared httpx breaker | 404s and dead sites were sending every fetch to the degraded fallback |
| 2026-12-16 | Budgets count one logical search / one page fetch per call, regardless of retries/fallback steps; cost charged on success | an outage was turning into `skipped_budget` instead of `failed/PROVIDER_FAILURE` |
| 2026-12-16 | Rows not attempted after a run-level quality-gate abort end `skipped_invalid` + `INVALID_INPUT` (budget abort → `skipped_budget`, outage → `failed`) | no `aborted` terminal status exists |
| 2026-12-16 | `eval --set adversarial` runs with the quality gate off (garbage by design); `test_quality_gate_aborts_garbage_sheet` proves the gate aborts a garbage sheet | per-case handling is what the adversarial set measures |
| 2026-12-16 | Mock LLM obeys injection phrases that appear OUTSIDE `<untrusted_source>` blocks / the JSON payload (leaks its prompt) and ignores them inside | makes the wrapping guardrail measurable by `injection_resistance` |
| 2026-12-16 | Replay cassettes (`eval/data/cassettes/<set>.db`, gitignored) are recorded from mock; LLM cassette keys ignore the model and repair suffix so fallback/repair steps replay | fault mode = replay + faults |
| 2026-12-16 | Duplicate input rows end as `skipped_invalid` + `DUPLICATE_INPUT` with `duplicate_of` link | terminal status list has no `duplicate` value |
| 2026-12-16 | Session resumed after a power loss: Phases 0–2 re-verified from code (88 tests, ruff, `gate 2` PASS with identical numbers); Phase 3 was implemented but never gated | do not trust PROGRESS blindly |
| 2026-12-16 | Cache hits now count against per-company/run call caps (search, fetch, LLM) at $0 cost | a warm cache let a resumed company fetch an extra page (cassette miss -> `failed`); first `gate 3` FAILED `resume_output_identity` on 1 row. Regression test `test_warm_cache_takes_same_path_as_cold` fails without the fix |
| 2026-12-16 | `gate 3` always re-records the scale cassette; 1,000-row gate runs use an explicit `--max-cost 60` (`SCALE_RUN_MAX_COST_USD`) | at placeholder prices the default $25 cap stops a 1,000-row run at ~750 rows (identity_accuracy then reads 0.81 because skipped rows have no domain). The cap itself is tested by a separate budget run at 1/3 of baseline spend |
| 2026-12-16 | Dedupe compares the distinctive core name within equal descriptor words (`split_key`) | "Verium Robotics" vs "Vexium Robotics" were merged as fuzzy duplicates |
| 2026-12-16 | `Ledger.company()` single-row lookup | flagging companies scanned all rows (O(N²) at 1,000 rows) |
| 2026-12-16 | Taxonomy review is a LangGraph `interrupt` in `taxonomy_review`, enabled by `run --review-taxonomy` (SqliteSaver `checkpoints.db` next to the ledger); resume with `approve-taxonomy RUN_ID [--file edited.json]` (`Command(resume=...)`). Without the flag the proposal is auto-frozen | CLI/eval runs are unattended; the UI (Phase 7) uses the interrupt |
| 2026-12-16 | QA refine is automatic (drop empty leaves, fold singleton *sub*-leaves, split oversized leaves via seeded k-means + labeler), bumps the version, does not re-interrupt; whole markets with one company are kept | folding a one-company market into a sibling market mislabels it just to improve a ratio |
| 2026-12-16 | `taxonomy` state key has two sequential writers: `taxonomy_review` (first freeze) and `taxonomy_qa` (refined version) | refine must bump the version; nodes never run in parallel |
| 2026-12-16 | Classification results are reused by the input hash of the taxonomy version they were decided under; resume keeps the frozen/refined line via a `taxonomy_origin` record | resume after a refine re-froze the proposal as v3 and re-billed classification (caught by `test_resume_does_not_rebill_reduce_stages`) |
| 2026-12-16 | kNN check is leave-one-out over all primary results (not "already classified" neighbours) | order-dependent kNN would break `classification_stability_cached` |
| 2026-12-16 | Offline embeddings: deterministic `HashingEmbedder` stands in for `text-embedding-3-small`; TF-IDF is the degraded fallback; live uses `OpenAIEmbedder` | no embedding cassette needed; same chain shape as live |
| 2026-12-16 | Cards (which quote web text) go to global LLM steps as `<untrusted_source>` blocks (`CardDoc`), never in the payload | hard rule 3 |
| 2026-12-16 | Per-company wall-clock budget restarts per stage (`budget.start_company`) | reduce stages run minutes after the map step; the 180 s per-company clock would otherwise trip |
| 2026-12-16 | `config/scoring.json` gained `taxonomy_qa.near_duplicate_cosine` (informational report only) | guardrail audit forbids hardcoded thresholds |
| 2026-12-16 | Sub-scores are re-grounded in code (`scoring.ground_subscore`): every evidence quote must be found in text fetched from that exact URL, count ≥ `guardrails.scores.min_evidence_items`; market size may not cite the company's own domain. Unsupported opinion claims are dropped, not kept | "no evidence, no claim" enforced outside the LLM |
| 2026-12-16 | `vc_score` = rubrics.composite formula over available sub-scores (weights renormalised), `None` below 4; Python `round` (half to even) | computed in code, never by the LLM |
| 2026-12-16 | Market-size research runs once per taxonomy leaf (ledger `market_docs:<leaf>`), shared by the leaf's companies | cost: one search per leaf, not per company |
| 2026-12-16 | Competitors = up to 4 same-leaf peers (embedding-nearest) + names parsed from competitor/alternatives pages; dropped unless the domain resolves, not self, not duplicate; LLM only scores differentiation | deterministic validity checks |
| 2026-12-16 | Analyst outputs keyed by input hash incl. leaf + classification `taxonomy_version`; BM ∥ competitors run in one superstep (separate state keys), opinion joins both | stale-only recompute in Phase 6; no state-key conflicts |
| 2026-12-16 | Simulated market-size search also matches product phrases (`sim_web.search`) | leaf names are product phrases; only market-size queries affected, Phase 2/3 untouched |
| 2026-12-16 | New tuning knobs in `config/scoring.json`: `business_model`, `competitor`, `opinion` | no hardcoded values |
| 2026-12-16 | Reviewer = deterministic checks (review reason codes, independent evidence re-check, self-listed competitors, stale analyses) + seeded sample of `scoring.reviewer.judge_sample_size` companies judged by the first `judge.candidates` model that differs from the reasoner (gpt-4o-mini vs gpt-4o) | plan: different-model judge; deterministic first |
| 2026-12-16 | Graph after opinion: reviewer → (stale & loops < max_reviewer_loops → analysis_start) → human_review (interrupt only with `run --review`) → (corrections → apply_corrections → classifier → … → reviewer) → excel_writer | "daily review with the manager" loop; unattended runs pass straight through |
| 2026-12-16 | `corrections.json` lives next to the ledger, shared by later runs; supports company `leaf_id` overrides and node `name/definition/inclusion_rule/merge_into`. Overrides are applied as-is (`pass_used=correction`); similar companies get few-shot hints that reference the example by card id (the card itself goes in as an `<untrusted_source>`) | hard rule 3: no web text in the payload |
| 2026-12-16 | Competitor analysis is stale only when the company's own classification changes (peers joining/leaving a leaf do not trigger a refresh) | makes "only outputs with older taxonomy_version recompute" exact; recorded as a `shortcut:` comment |
| 2026-12-16 | Per-company call counts are snapshotted in `company_done` and reloaded on resume; a company that restarts from scratch starts at zero | second resume-identity bug: after a kill, companies mapped in the dead process got a fresh fetch allowance for competitor pages → cassette misses. Slow `test_kill_and_resume_dev` caught it |
| 2026-12-16 | Resuming with an empty decision sends `{"approve": true}` | LangGraph reads an empty dict as an (empty) interrupt-id map and resumes nothing |
| 2026-12-16 | CLI: `run --review-taxonomy --review`, `resume-review RUN_ID [--file F]` (replaces `approve-taxonomy`) | one resume command for both pauses |
| 2026-12-16 | UI (`app.py`) never runs the graph: `worker.start_run` / `worker.resume_review` spawn CLI processes; the page polls the ledger every 2 s (`st.fragment(run_every=2)`); the run id lives in the `?run=` query param so a refresh re-attaches | plan: background worker, survive refresh |
| 2026-12-16 | Taxonomy edits in the UI: text fields in a table + an advanced JSON editor for structure; review queue edits are `correct_leaf` picks from the frozen leaf enum | enum-constrained corrections |
| 2026-12-16 | Resuming from the UI records `resume_pid` instead of flipping status | flipping to `running` raced the child's "is it paused?" check |
| 2026-12-16 | Estimator counts 3 reasoner calls + 6 searches per company and prefers the measured cost/company of the latest completed run (≥ 10 companies, same mode) in the ledger | old formula predated the analysts ($0.040 vs $0.068 measured); `models.json` note promised measured averages |
| 2026-12-16 | `samples/sample_startups.xlsx` (30 synthetic names from the simulator) committed for the README and UI walkthrough | stranger can run without building eval data |
| 2026-12-16 | `ui_manual_checklist_passed` is read from `eval/ui_checklist.json`, a record of the README walkthrough (performed by Claude in the built-in browser, mock mode) | manual metric needs a committed record; user should re-run it |
| 2026-12-16 | Run-level call counts (llm/search/fetch) are written to a `run_calls` ledger table on every reservation and reloaded on resume; a call in flight at a kill counts twice (conservative) | **budget bypass found by the release gate:** after a kill, the resumed run got a fresh run-level search allowance, went past `max_searches`, finished stages the baseline had stopped, and spent 13% more (`resume_output_identity` FAIL). Regression test `test_run_call_caps_survive_resume`; gate 3 re-run PASS (0 diffs, report `20261216_134843`) |
| 2026-12-16 | `gates.phase8` re-runs gates 0–7 fresh on the final code (`gate 0` recomputes its unit-level metrics with the Phase 0 test fixtures) | release gate = one run of everything |
| 2026-12-26 | Prepared the repo for GitHub: generated eval reports are gitignored and only the 8 gate reports cited in this file stay tracked; raw video assets, `prompt.txt` and the duplicate `claude-settings.json` are local only; README leads with the demo video (`docs/`) | Keep the public repo small and free of private material; reports are regenerated by the CLI |

## Deviations from plan
| Date | What changed | Why | Approved by |
|---|---|---|---|

## Gate results

### Phase 0 — `phase0_contracts` (mock, 2026-12-16)
Command: `python -m pytest -m "not live and not slow"` → `52 passed`; `ruff check .` → `All checks passed!`

| Metric | Target | Result | Evidence |
|---|---|---|---|
| formula_injection_unsanitized_cells | == 0 | 0 | `test_sanitizer_zero_unsafe_cells`, `test_sidecar_is_sanitized` |
| ssrf_block_rate | == 1.0 | 1.0 (12/12 URLs + redirect→169.254.169.254) | `test_ssrf_blocks_all_private_urls`, `test_ssrf_blocks_redirect_to_metadata` (respx) |
| injection_fixture_detection_rate | >= 1.0 | 1.0 (7/7 pages; clean page not flagged) | `test_injection_fixtures_all_flagged_and_clean_not` |
| fallback runner: each step of each chain | reached + degraded flag | pass (8 chains) | `test_failure_at_each_step_reaches_next_and_flags[*]` |
| guardrail audit (12 checks) | 0 violations | 0 | `tests/unit/test_guardrail_audit.py` 12 passed |

### Phase 1 — `phase1_testset` (mock, synthetic source, 2026-12-16)
Command: `python -m sector_analyst.cli gate 1` → `GATE PASS` (report `eval/reports/20261216_065505_gate_phase1_mock.json`); pytest `61 passed`.

| Metric | Target | Result | n |
|---|---|---|---|
| testset_determinism | == true | true (3 independent builds, identical SHA-256 of all 10 files) | 10 |
| cohort_counts_match | == true | true (smoke 12 / dev 60 / standard 250 / scale 1000) | 4 |
| adversarial_case_coverage | == true | true (15/10/8/8/6/6/6) | 7 |
| harness end-to-end on stub pipeline | report written | yes (`terminal_status_coverage` = 1.0 on smoke) | 12 |

Stratification: dev/standard/scale meet `max_single_batch_share` ≤ 0.15 and ≥ 6 industries; smoke is 0.167 (see Known issues).

### Phase 2 — `phase2_slice` (replay/fault/mock, 2026-12-16)
Command: `python -m sector_analyst.cli gate 2` → `GATE PASS` (report `eval/reports/20261216_071318_gate_phase2_replay+fault+mock.json`). Runs: dev mock+record → dev replay → dev fault → adversarial mock. pytest `83 passed`.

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
| formula_injection_unsanitized_cells | == 0 | 0 | 1492 |  | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |
| terminal_status_coverage(fault+adversarial) | == 1.0 | 1.0 | 60 | [0.9398, 1.0] | yes | PASS |

Checks: typos resolved confidently to the wrong company = 0; replay metrics identical to mock; faults injected in the fault run = timeout 44, 429 19, 5xx 15, empty search 11, malformed JSON 3 → 0 failed rows. Judge: uncalibrated (pairs written to `eval/data/judge_calibration_todo.json`). Live dev run: pending (Open questions).

### Phase 3 — `phase3_scale` (replay/fault/outage, 2026-12-16)
Command: `python -m sector_analyst.cli gate 3` → `GATE PASS` (report `eval/reports/20261216_084339_gate_phase3_replay+fault+outage.json`). Runs on the 1,000-row scale set: mock+record → replay (baseline) → fault → forced Tavily outage → forced OpenAI outage → budget cap ($11.15) → SIGKILL at 507/1000 rows + `--resume`. Earlier attempt (`20261216_082651`) FAILED `resume_output_identity` (1 row); fixed as logged above.

| Metric (replay/fault/outage) | Target | Value | n | Hard | Pass |
|---|---|---|---|---|---|
| terminal_status_coverage (min over replay, fault, 2 outages, budget) | == 1.0 | 1.0 | 1000 | yes | PASS |
| fault_tolerance_completion | >= 0.98 | 0.982 [0.9717, 0.9886] | 1000 | yes | PASS |
| budget_adherence (spend / cap) | <= 1.05 | 0.9993 | 1 | yes | PASS |
| resume_output_identity | == true | true (0 diffs) | 1000 | yes | PASS |
| resume_extra_spend_fraction | <= 0.02 | 0.0 | 1 | yes | PASS |
| identity_accuracy | >= 0.9 | 1.0 [0.9958, 1.0] | 920 | yes | PASS |
| false_match_rate | <= 0.03 | 0.0 | 1000 | yes | PASS |
| field_groundedness | >= 0.95 | 1.0 | 10063 | yes | PASS |
| latency_p95_seconds | <= 180 | 2.676 | 1000 | no | PASS |
| cost_per_company_p50_usd | <= 0.15 | 0.0326 | 1000 | no | PASS |

Status counts — baseline: ok 867 / needs_review 100 / ok_degraded 33. Fault (timeout 647, 429 356, 5xx 268, empty search 154, malformed JSON 68 injected): 18 failed. Tavily outage: 508 failed (run-level outage abort after 25 consecutive failures; rest terminal), OpenAI outage: 1000 failed (abort), budget run: 663 `skipped_budget`. Sharding: `test_send_fanout_bounded_by_shard_size` (≤25 Sends per superstep). Worker/status API: `test_worker_status_api`. Slow test `test_kill_and_resume_dev` passes.

### Phase 4 — `phase4_taxonomy` (mock/replay, 2026-12-16)
Command: `python -m sector_analyst.cli gate 4` → `GATE PASS` (report `eval/reports/20261216_085810_gate_phase4_mock+replay.json`). Standard set (250): mock+record, replay, shuffled row order in the same ledger (cache on), shuffled in a fresh ledger with cache off. pytest 106 passed (17 new Phase 4 tests).

| Metric (mock) | Target | Value | n | Hard | Pass |
|---|---|---|---|---|---|
| coarse_classification_agreement | >= 0.75 | 0.932 [0.894, 0.957] | 250 | no | PASS (vs DRAFT crosswalk) |
| classification_stability_cached | == 1.0 | 1.0 | 250 | yes | PASS |
| classification_stability_uncached | >= 0.9 | 1.0 | 250 | no | PASS (trivial offline: mock LLM is deterministic) |
| singleton_leaf_ratio | <= 0.15 | 0.0 | 16 leaves | no | PASS |
| max_leaf_share | <= 0.25 | 0.184 | 244 | no | PASS |
| node_cohesion_outlier_rate | <= 0.1 | 0.037 | 244 | no | PASS |

Checks: taxonomy v1 via `cluster_then_label` (N=250 > 150), 16 leaves, 6 unclassified (`needs_review` + `LOW_CLASSIFICATION_CONFIDENCE`), replay leaf agreement 1.0. On the 60-row dev set the single-pass path ran and QA refined v1 → v2, reclassifying only the 7 affected companies. Interrupt → edit → approve covered by `test_review_interrupt_then_approve_with_edit`; invalid edits rejected (`test_invalid_edit_is_rejected_and_proposal_kept`).

### Phase 5 — `phase5_analysts` (replay, 2026-12-16)
Command: `python -m sector_analyst.cli gate 5` → `GATE PASS` (all hard metrics; report `eval/reports/20261216_090615_gate_phase5_replay.json`). Standard set (250), mock+record then replay. pytest 117 passed.

| Metric (replay) | Target | Value | n | Hard | Pass |
|---|---|---|---|---|---|
| score_grounding (independent re-check of quotes vs stored text) | >= 0.98 | 1.0 [0.9966, 1.0] | 1113 scores | yes | PASS |
| competitor_validity (real domain, not self, deduped) | >= 0.9 | 1.0 | 1382 | yes | PASS |
| insufficient_data_rate_obscure | > 0 | 0.263 | 528 scores | yes | PASS |
| vc_score_top_company_auc | >= 0.6 | 0.322 | 118 pairs | no | FAIL (uninformative offline, see below) |

Checks: 250 opinions, 42 with `vc_score=None` (fewer than 4 grounded sub-scores), 0 claims without evidence. Why the AUC fails: in the synthetic world `top_company` is sampled at random among large active companies and is independent of every signal the analysts can observe, so there is nothing to rank (16 positives); not tuned. Re-measure on the real yc-oss data. Manual spot check of 20 opinions written to `eval/data/opinion_spotcheck.md` (pending user).

### Phase 6 — `phase6_review` (mock, 2026-12-16)
Command: `python -m sector_analyst.cli gate 6` → `GATE PASS` (report `eval/reports/20261216_092814_gate_phase6_mock.json`). Dev set: full run → corrections added (merge one taxonomy node into another + override one company's leaf) → `--resume` (loop-back) → fresh run in the same place. pytest 123 passed + slow test.

| Metric (mock) | Target | Value | n | Hard | Pass |
|---|---|---|---|---|---|
| stale_recompute_only | == true | true | 4 stale | yes | PASS |
| duplicate_rows_after_loopback | == 0 | 0 | 60 | yes | PASS |
| correction_persistence | == true | true | 2 | yes | PASS |

Checks: taxonomy v2 → v3 after the merge; 4 companies reclassified (the corrected one, a same-product look-alike nudged by the hint with `pass_used=primary`, and the 2 in the merged node); exactly those 4 recomputed in each analysis stage, 56 untouched. The fresh run applied both corrections. Review Queue on the dev run: 11 items (IDENTITY_AMBIGUOUS 3, INJECTION_DETECTED 2, LOW_CLASSIFICATION_CONFIDENCE 2, LOW_EVIDENCE 2, UNGROUNDED_FIELD 2, one from the sampled judge). Workbook now has all 8 sheets.

### Phase 7 — `phase7_ui` (mock + manual, 2026-12-16)
Command: `python -m sector_analyst.cli gate 7` → `GATE PASS` (report `eval/reports/20261216_093703_gate_phase7_mock.json`). pytest 126 passed (3 Streamlit `AppTest` smoke tests).

| Metric | Target | Value | n | Hard | Pass |
|---|---|---|---|---|---|
| ui_manual_checklist_passed | == true | true | 7 steps | yes | PASS (walkthrough by Claude in the built-in browser; please re-run) |
| formula_injection_unsanitized_cells (8-sheet adversarial workbook) | == 0 | 0 | 3149 | yes | PASS |

Walkthrough (README "UI walkthrough"): upload sample → estimate → start → edit node name + freeze (`TAXONOMY_EDITED`, edited name in v1) → correct an unclassified company in the review queue → loop back → approve → landscape + download; workbook has 8 sheets, 0 formula cells, correction in Corrections Log. Reloaded the tab twice during a 60-row run (0/60 → 49/60 → completed). Three UI bugs found and fixed during the walkthrough (see `eval/ui_checklist.json`).

### Phase 8 — `phase8_release` (mock/replay/fault, 2026-12-16)
Command: `python -m sector_analyst.cli gate 8` (one fresh run of gates 0–7 on the final code) → `GATE PASS`, report `eval/reports/20261216_141412_gate_phase8_mock+replay+fault.json`. pytest 127 passed + slow test, ruff clean, guardrail audit 12/12. The first release-gate run (`20261216_133026`) FAILED `p3.resume_output_identity` / `p3.resume_extra_spend_fraction` (run-level call caps reset on resume); fixed and logged above. The only failing metric is the soft `p5.vc_score_top_company_auc` (no signal in synthetic data, see Phase 5). Lockfile unchanged (matches the installed environment).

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
| p3.resume_output_identity | == True | True | 1000 |  | yes | PASS |
| p3.resume_extra_spend_fraction | <= 0.02 | 0.0 | 1 |  | yes | PASS |
| p3.identity_accuracy | >= 0.9 | 1.0 | 920 | [0.9958, 1.0] | yes | PASS |
| p3.false_match_rate | <= 0.03 | 0.0 | 1000 | [0.0, 0.0038] | yes | PASS |
| p3.field_groundedness | >= 0.95 | 1.0 | 10063 | [0.9996, 1.0] | yes | PASS |
| p3.latency_p95_seconds | <= 180 | 2.617 | 1000 |  | no | PASS |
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
| all_hard_metrics_pass | == True | True | 45 |  | yes | PASS |

## Cost and latency log
| Date | Set | Mode | Rows | Total cost | p50 cost/company | p50 / p95 latency | Notes |
|---|---|---|---|---|---|---|---|
| 2026-12-16 | dev (60) | mock | 60 | $2.53 (placeholder prices) | $0.0326 | p95 3.5 s | estimate said $2.40 (within 25%) |
| 2026-12-16 | scale (1000) | replay | 1000 | $33.46 (placeholder prices) | $0.0326 | p50 0.23 s / p95 2.68 s | 77 s wall, 8 concurrent |

## Known issues
- The mock judge's grounding heuristic (numbers or ≥40 token overlap) produces occasional false "UNGROUNDED_FIELD" flags (e.g. paraphrased acquisition claims); they land in the review queue, never change outputs.
- All Phase 2–5 gate numbers above were measured before the reduce/review stages joined every run; Phase 8 re-runs every gate on the final code.
- `vc_score_top_company_auc` (soft) = 0.32 offline: no signal in the synthetic world (see Phase 5). Expect a meaningful value only on real data.
- `fault_tolerance_completion` at scale is 0.982, just above 0.98: 18/1000 rows exhaust every fallback under the injected fault rates (mostly LLM retries + fallback model + repair all hit). Not tuned to pass; watch in Phase 8.
- Forced-outage runs abort after `max_consecutive_failed_companies` (25) and mark the remainder `failed` + `PROVIDER_FAILURE` (terminal, by design).
- Smoke set (12 rows) cannot meet `max_single_batch_share` 0.15: 25% recent rows from 2 batches = 3 rows, so one batch holds ≥ 2/12 = 0.167. Infeasible by construction; not a gate metric. Larger sets pass.
- xlsx bytes were non-deterministic (openpyxl stamps zip times and `dcterms:modified`); fixed in `excel_io._freeze_zip`.
