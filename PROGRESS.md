# PROGRESS.md

Claude Code: update this file after every task. Keep entries short and factual.
**Every metric here is from mock/replay/fault mode (offline, deterministic simulator). No live API has been called.**

## Status

| Phase | Name | Status | Gate result | Date |
|---|---|---|---|---|
| 0 | Scaffold and contracts | done | pass (mock) | 2026-12-16 |
| 1 | YC test data and eval harness | not started | — | — |
| 2 | Thin vertical slice | not started | — | — |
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
- [ ] Review `eval/yc_crosswalk.json` (Phase 1)
- [ ] Hand-label ~30 summary/truth pairs for judge calibration (Phase 1)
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

## Cost and latency log
| Date | Set | Mode | Rows | Total cost | p50 cost/company | p50 / p95 latency | Notes |
|---|---|---|---|---|---|---|---|

## Known issues
- (none yet)
