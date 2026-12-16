# PROGRESS.md

Claude Code: update this file after every task. Keep entries short and factual.
**Every metric here is from mock/replay/fault mode (offline, deterministic simulator). No live API has been called.**

## Status

| Phase | Name | Status | Gate result | Date |
|---|---|---|---|---|
| 0 | Scaffold and contracts | done | pass (mock) | 2026-12-16 |
| 1 | YC test data and eval harness | done | pass (mock, synthetic source) | 2026-12-16 |
| 2 | Thin vertical slice | done | pass (replay/fault/mock) | 2026-12-16 |
| 3 | Scale layer | not started | — | — |
| 4 | Industry, taxonomy, classification | not started | — | — |
| 5 | Business model, competitors, opinion | not started | — | — |
| 6 | Review loop and feedback memory | not started | — | — |
| 7 | Streamlit UI and full workbook | not started | — | — |
| 8 | Release hardening | not started | — | — |

Status values: `not started`, `in progress`, `gate failed`, `done`.

## Open questions for the user
- [ ] OpenAI and Tavily API keys set in the environment (not in the repo)?
- [ ] Fill `pricing_usd_per_1m_tokens` and `search_pricing_usd_per_request` in `config/models.json` (live runs refuse to start while null; verified by `test_live_refuses_null_pricing`)
- [ ] Confirm model IDs in `config/models.json` are currently available
- [ ] Review `eval/yc_crosswalk.json` (Phase 1) — hand-drafted offline (no LLM), marked DRAFT
- [ ] Run `python -m sector_analyst.cli build-testset --source url` once to download the real yc-oss data (free, no key) and re-run the gates on it; all current numbers use the offline synthetic stand-in
- [ ] Hand-label ~30 summary/truth pairs for judge calibration (Phase 1): `cli judge-pairs` (Phase 2) writes `eval/data/judge_calibration_todo.json`; set `human: true/false` and save as `eval/judge_calibration.json`. Until then `summary_consistency` is informational (uncalibrated)
- [ ] Live gate runs (never run here): `eval --set dev --mode live` (Phase 2) and `eval --set standard --mode live` (Phase 3) once keys and pricing are set
- [ ] Approve the frozen taxonomy on the dev set (Phase 4)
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

## Cost and latency log
| Date | Set | Mode | Rows | Total cost | p50 cost/company | p50 / p95 latency | Notes |
|---|---|---|---|---|---|---|---|
| 2026-12-16 | dev (60) | mock | 60 | $2.53 (placeholder prices) | $0.0326 | p95 3.5 s | estimate said $2.40 (within 25%) |

## Known issues
- Smoke set (12 rows) cannot meet `max_single_batch_share` 0.15: 25% recent rows from 2 batches = 3 rows, so one batch holds ≥ 2/12 = 0.167. Infeasible by construction; not a gate metric. Larger sets pass.
- xlsx bytes were non-deterministic (openpyxl stamps zip times and `dcterms:modified`); fixed in `excel_io._freeze_zip`.
