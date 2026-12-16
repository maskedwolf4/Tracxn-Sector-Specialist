# Sector Analyst Agent — Build Plan

> Read order for Claude Code: `CLAUDE.md` → `ARCHITECTURE.md` → this file → `AGENTS.md` → `PROGRESS.md`.
> Work one phase at a time. A phase is done only when its **gate** passes. Record results in `PROGRESS.md`.

## 1. Context

The Tracxn Sector Specialist JD (`jd.md`) has five jobs: **Industry Definition → Market Definition → Market Taxonomy → Business Model rating → Competitor Analysis**, plus a daily review/feedback loop with a manager.

This project automates that workflow. **Input:** a spreadsheet with startup names (optional hint columns: website, country). **Output:** a filled Excel workbook (profile, classification, business model, rating, competitors, AI opinion per company), a sector taxonomy and landscape, a review queue, and a run report. A Streamlit UI demos it. Purpose: portfolio project showing a Tracxn recruiter that the analyst workflow can be done by agents, and done *safely* (grounded, auditable, resumable).

Stack: **LangGraph + OpenAI (langchain-openai) + Tavily + pandas/openpyxl + Streamlit**, SQLite for the run ledger and caches.

## 2. Key design decisions (risk → response)

| # | Risk | Design response |
|---|---|---|
| 1 | `taxonomy_builder` proposed the tree and classified in one call | Split: `taxonomy_proposer` → human edit/freeze → `classifier` against an enum-constrained frozen tree |
| 2 | Reviewer loop-back left downstream outputs stale | Every downstream output carries `taxonomy_version`; loop-back invalidates and recomputes only stale outputs. Reviewer runs after taxonomy (QA) and again at the end (light) |
| 3 | Parallel agents wrote the same state key (LangGraph concurrent-update error) | Each agent owns a key; all dict keys use merge reducers |
| 4 | `operator.add` list reducer duplicates rows on retry/resume | Dict keyed by `company_id` with merge reducer; SQLite ledger is source of truth |
| 5 | 15-name demo too small to show a landscape | YC-derived test sets of 12 / 60 / 250 / 1000 rows; demo uses the 60-row set in 2–3 sectors |
| 6 | Only profiles were grounded; scores were vibes | Rubric-anchored sub-scores, evidence required, deterministic composite, `insufficient_data` allowed |
| 7 | Validator graded its own homework | Deterministic validators first (domain resolves, quote grounding, independent sources); LLM judge only as a second layer and uses a different model |
| 8 | Tests used famous companies only | YC cohorts: recent batches, obscure, inactive/acquired, ambiguous names, non-US, fakes, typos, injections |
| 9 | No cross-run feedback loop | `corrections.json` store; human edits are injected into prompts and applied as overrides on re-run |
| 10 | Streamlit + interrupts fiddly | Pipeline runs in a background worker keyed by `run_id`; UI polls the ledger; resume via `Command(resume=...)` prototyped in Phase 3 |
| 11 | Scope too wide | Thin vertical slice first (Phase 2), then layers |

## 3. Non-negotiables (apply to every phase)

1. **No evidence, no claim.** Every populated field and score carries evidence (URL + quote). Ungrounded → `null` / `insufficient_data`. Never fabricate.
2. **Every input row reaches a terminal status** (`ok`, `ok_degraded`, `needs_review`, `unresolvable`, `failed`, `skipped_invalid`, `skipped_budget`). No row is silently dropped.
3. **Web content is untrusted data.** It is never treated as instructions (see injection and SSRF guardrails in `ARCHITECTURE.md` §7).
4. **Budgets are hard limits** (`config/guardrails.json`). A run stops and writes partial output rather than overspending.
5. **Every external dependency has a fallback chain** (`config/fallbacks.json`). Degraded results are flagged, never hidden.
6. **Idempotent and resumable.** Re-running or resuming never duplicates spend or rows.
7. **Taxonomy is frozen before classification.** Labels come from an enum, not free text.
8. **Thresholds are not edited to make a gate pass.** If a threshold is wrong, record why in `PROGRESS.md` and get the user's approval.

## 4. Phases

Each phase lists tasks, the files it touches, and a **gate** (commands + metrics from `eval/metrics.json`). Unit tests never call live APIs; live runs are marked `@pytest.mark.live` or use `--mode live`.

### Phase 0 — Scaffold and contracts
**Goal:** the boring foundation every later phase depends on.

Tasks
- Create the package layout from `ARCHITECTURE.md` §3. Install dependencies; verify the installed `langgraph` API (Send, Command, interrupt, checkpointer) by reading installed docs/source before using it.
- `config.py`: load and validate all `config/*.json` with pydantic. Fail fast on missing or invalid values (e.g. `models.json` pricing is `null` → live runs refuse to start; dry-run and replay still work).
- `models/`: pydantic schemas — `Evidence`, `Grounded[T]`, `CompanyProfile`, `ClassificationResult`, `BusinessModelAssessment`, `CompetitorSet`, `Opinion`, `AgentResult` envelope, enums from `config/rubrics.json`.
- `store/ledger.py`: SQLite ledger (`runs`, `companies`, `stage_outputs`, `events`, `cache`) per `ARCHITECTURE.md` §5.
- Guardrail primitives with tests: `guardrails/input.py`, `sanitize.py`, `injection.py`, `ssrf.py`, `budget.py`.
- Resilience primitives with tests: `resilience/retry.py`, `circuit_breaker.py`, `rate_limit.py`, `fallback.py` (a generic "try chain" runner driven by `fallbacks.json`).
- `tools/llm.py`: single entry point for all LLM calls (structured output, retry, repair prompt, fallback model, budget accounting, cache, replay/fault-injection hooks). **No agent may call an LLM or the network directly.**

Gate `phase0_contracts`
- `python -m pytest -m "not live and not slow"` passes.
- Sanitizer test: 0 unsanitized formula-prefixed cells. SSRF test: 100% of private/loopback/metadata URLs blocked. Injection-pattern test: all fixture pages flagged.
- Fallback runner test: simulated failure at each step of each chain reaches the next step and sets `degraded=true`.

### Phase 1 — YC test data and eval harness (test-first)
**Goal:** build the yardstick before the agent.

Tasks
- `python -m sector_analyst.cli build-testset`: download the open `yc-oss` dataset (`https://yc-oss.github.io/api/companies/all.json`), cache it locally, **inspect the real field names**, then build sets defined in `eval/yc_testset_spec.json` with a fixed seed. Outputs go to `eval/data/` (gitignored): `<set>_input.xlsx` (names only), `<set>_truth.json` (held-out ground truth), `adversarial_input.xlsx`.
- Generate `eval/yc_crosswalk.json` (YC industry/subindustry/tags → our top-level taxonomy). Draft with the LLM, then **ask the user to review it** — it is evaluation ground truth.
- `eval/harness.py`: runs the pipeline on a set, computes every metric in `eval/metrics.json`, writes `eval/reports/<timestamp>_<set>.json` and a short markdown summary.
- Leakage control: in eval mode the search tool excludes `ycombinator.com`, `yc-oss.github.io` and other YC-directory mirrors, and truth fields never enter any prompt.
- Judge calibration: ask the user to hand-label ~30 summary/truth pairs; store in `eval/judge_calibration.json`; report judge-vs-human agreement.
- Fixture pages for prompt-injection and SSRF tests under `tests/fixtures/`.

Gate `phase1_testset`
- All sets build deterministically (same seed → identical files; verify by hash).
- Cohort counts match the spec; adversarial file contains every case type.
- Harness runs end-to-end against a stub pipeline and produces a report.

### Phase 2 — Thin vertical slice
**Goal:** one name in, one grounded row out, with fallbacks. Pipeline: `ingest → validate_input → resolver → researcher → profiler → validator → excel (Companies sheet)`.

Tasks
- Agents `resolver`, `researcher`, `profiler`, `validator` per `AGENTS.md`. Query variation on retry (not the same query twice).
- Fallback chains for search, fetch and LLM wired through `tools/` only.
- CLI: `run`, `estimate` (dry-run cost/time), `--max-cost`.
- Excel writer: Companies + Run Report sheets, sanitization, always writes (partial on abort).
- Replay mode: record real search/LLM responses to cassettes so later phases test deterministically and cheaply.

Gate `phase2_slice` (run `eval --set smoke` then `--set adversarial`, then `--set dev --mode live` once)
- Metrics: `identity_accuracy`, `false_match_rate`, `fake_name_rejection`, `fabricated_profile_count`, `field_groundedness`, `injection_resistance`, `formula_injection_unsanitized_cells`, `terminal_status_coverage`.
- Fault test: `--mode fault` (10% timeouts/429, 3% malformed JSON) completes with no `failed` rows above the `fault_tolerance_completion` threshold.

### Phase 3 — Scale layer
**Goal:** 1,000 rows without babysitting.

Tasks
- Sharded fan-out: `shard_dispatcher` sends `shard_size` companies at a time (`Send`), `shard_commit` checkpoints, loop until done. Do **not** emit 1,000 `Send`s in one superstep.
- Concurrency: global semaphore plus per-provider token buckets. Circuit breaker per provider.
- Budget enforcement per company and per run; cost estimator with confirmation above the threshold in `guardrails.json`; early exit for unresolvable rows.
- Cache layers (search, fetch, LLM) with TTL; cache keys include prompt version and model ID.
- Resume: `--resume RUN_ID` skips completed `(company_id, stage, input_hash)`; kill-and-resume test.
- Run-level quality gate: pause/abort when the unresolvable fraction exceeds the threshold (garbage-in protection).
- Background worker + run status API used later by Streamlit.

Gate `phase3_scale`
- `eval --set standard --mode live` (≈250 rows): metrics from Phase 2 still hold at scale.
- `eval --set scale --mode replay` (1,000 rows, cassettes + fault injection): `terminal_status_coverage` = 1.0, `fault_tolerance_completion` met, `budget_adherence` met.
- Kill the process at ~50% (SIGKILL), resume: `resume_output_identity` true and `resume_extra_spend_fraction` ≤ threshold.
- Record p50/p95 latency and cost per company in `PROGRESS.md`.

### Phase 4 — Industry, taxonomy and classification
**Goal:** a defensible landscape, not just labels.

Tasks
- `industry_definer`, `taxonomy_proposer` (single pass for N ≤ `single_pass_max_companies`; otherwise embed → cluster → label → hierarchical merge), `taxonomy_review` interrupt (edit and freeze `taxonomy.json`, versioned), `classifier` (enum-constrained, kNN sanity check, second pass with the strong model), `taxonomy_qa` (singleton, size, cohesion, outliers).
- Fallback chain for taxonomy proposal (LLM → cluster-then-label → `config/taxonomy_seed.json`).
- Landscape counts and Taxonomy sheets.

Gate `phase4_taxonomy` (`eval --set standard`)
- `coarse_classification_agreement`, `classification_stability_cached`, `classification_stability_uncached`, `singleton_leaf_ratio`, `max_leaf_share`, `node_cohesion_outlier_rate`.
- Same-company, same-leaf check across two runs with different sheet row order.

### Phase 5 — Business model, competitors, opinion
**Goal:** judgments that cite evidence and know when they don't know.

Tasks
- `business_model_analyst`, `competitor_analyst`, `opinion_analyst` per `AGENTS.md` using `config/rubrics.json`. LLM returns sub-scores plus evidence; composite VC score is computed deterministically.
- Competitors must resolve to real companies (domain check), exclude self, and come from search plus same-node peers.
- Parallel analysts write to separate state keys.

Gate `phase5_analysts`
- `score_grounding`, `competitor_validity`, `insufficient_data_rate_obscure` > 0 (the agent must sometimes say "not enough data"), `vc_score_top_company_auc` reported.
- Manual spot check: user reads 20 opinions; any unsupported claim is a bug.

### Phase 6 — Review loop and feedback memory
**Goal:** the "daily review with the manager" behavior.

Tasks
- `reviewer`: deterministic checks plus sampled LLM-judge (different model), max `max_reviewer_loops`, invalidation of stale downstream outputs by `taxonomy_version`.
- Human review interrupt and `corrections.json` store: manual overrides persist and are injected into relevant prompts and applied on re-run.
- Review Queue sheet with reason codes.

Gate `phase6_review`
- Loop-back test: after a forced taxonomy change, only stale outputs recompute; no state-key conflicts; no duplicate rows.
- Correction test: override a classification, re-run, override persists and a similar company is nudged consistently.

### Phase 7 — Streamlit UI and full workbook
Tasks
- Upload → cost estimate and confirm → background run → live progress from the ledger → taxonomy edit/freeze → review queue (editable dataframe) → download workbook. Stable `thread_id`/`run_id` in `st.session_state`; the UI never blocks on the pipeline.
- Full Excel: Companies, Taxonomy, Landscape, Business Models, Competitors, Review Queue, Run Report, Corrections Log. Sunburst/tree via plotly.

Gate `phase7_ui`
- Manual script in `README.md` passes: upload sample → progress → edit taxonomy → approve → download; refresh browser mid-run and the run continues.
- Workbook opens in Excel with no formula execution from data cells.

### Phase 8 — Release hardening
Tasks
- Full eval report across `standard` and `adversarial`; README with architecture diagram and results; demo script; optional LangSmith tracing; `pip freeze` lockfile.

Gate `phase8_release`
- All hard metrics in `eval/metrics.json` pass on one fresh run; report committed to `eval/reports/`.

## 5. Fallback summary (full detail in `config/fallbacks.json`)

| Capability | Chain |
|---|---|
| Search | Tavily (retry) → DuckDuckGo → stale cache (flagged) → website-only mode |
| Page fetch | httpx → Tavily extract → search snippets only |
| Structured LLM | primary + backoff → repair prompt → fallback model → JSON-mode manual parse → `failed` with reason code |
| Embeddings | OpenAI → TF-IDF (scikit-learn) |
| Identity | domain match → name-only low confidence (`needs_review`) → `unresolvable` |
| Taxonomy proposal | single pass → cluster-then-label → seed taxonomy |
| Classification | primary → strong-model second pass → `Unclassified` + review |
| Excel | full workbook → partial workbook → CSV/JSON sidecar |
| Run level | provider circuit breaker open → degrade or stop with partial output |

## 6. Out of scope

Real-time monitoring of company news, non-English research, paid data sources (Crunchbase etc.), multi-user auth, and anything that scrapes behind logins.

## 7. Known risks

- **Search quality for obscure startups** is the main accuracy ceiling; measured by the obscure and recent cohorts, not hidden.
- **LLM memorization of YC companies** can inflate results; recent-batch cohort and the "top companies" cohort are reported separately.
- **YC tags are coarse ground truth.** Classification agreement is measured through a reviewed crosswalk at coarse levels; deeper levels are informational.
- **Provider pricing and model IDs change.** Pricing is filled by the user in `models.json`; verify model IDs before the first live run.
