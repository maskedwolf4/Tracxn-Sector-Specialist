# ARCHITECTURE.md

## 1. Goals and non-goals

**Goals**
- Turn a sheet of startup names into grounded profiles, a frozen taxonomy, classifications, business-model ratings, competitors and an AI opinion per company.
- Handle 1,000+ rows without manual babysitting: resumable, budget-bounded, fault-tolerant.
- Make every claim auditable (evidence URL + quote) and every degraded result visible.

**Non-goals**: real-time monitoring, paid data sources, multi-user auth, non-English research.

## 2. Design principles

1. Deterministic first, LLM second. Anything checkable by code (domains, quotes, ranges, enums, composites) is checked by code.
2. Fault isolation per row. One bad company never stops the run.
3. A ledger (SQLite) is the source of truth; LangGraph state is working memory.
4. Compress before the global step. Global agents see short profiles, not raw pages.
5. Fail loud, degrade visibly. Every fallback sets `degraded=true` and a reason code.
6. Taxonomy is a frozen, versioned artifact. Downstream outputs record the version they used.

## 3. Repository layout

```
traxcn/
  CLAUDE.md  AGENTS.md  ARCHITECTURE.md  plan.md  PROGRESS.md  README.md
  .claude/settings.json  .claude/commands/*.md
  config/        guardrails.json models.json fallbacks.json rubrics.json taxonomy_seed.json
  eval/          yc_testset_spec.json metrics.json yc_crosswalk.json judge_calibration.json
                 data/ (gitignored)  reports/
  prompts/       <agent>.md (versioned headers)
  sector_analyst/
    config.py
    models/      schemas, enums
    store/       ledger.py (SQLite), corrections.py
    graph/       state.py build.py company_subgraph.py shards.py
    agents/      resolver researcher profiler validator industry_definer taxonomy_proposer
                 classifier taxonomy_qa business_model competitor opinion reviewer
    guardrails/  input.py injection.py ssrf.py grounding.py budget.py sanitize.py output.py
    resilience/  retry.py circuit_breaker.py rate_limit.py fallback.py
    tools/       llm.py search.py fetch.py embeddings.py cache.py excel_io.py
    eval/        harness.py yc_loader.py judges.py report.py
    cli.py
  app.py         # Streamlit
  tests/         unit/ integration/ fixtures/ cassettes/
```

## 4. Runtime graph

```
ingest ─► validate_input ─► dedupe ─► estimate_cost ─► budget_gate
                                                         │
                                           ┌─────────────▼─────────────┐
                                           │  shard_dispatcher         │◄──────────┐
                                           │  Send × shard_size        │           │ more shards
                                           └─────────────┬─────────────┘           │
                                                         ▼                         │
                    company_subgraph (per company):                                │
                      resolve ─► research ─► profile ─► validate                   │
                          ▲                               │                        │
                          └──── retry ≤2, new queries ────┘                        │
                      outcome: ok | ok_degraded | needs_review | unresolvable      │
                                                         ▼                         │
                                                   shard_commit ───────────────────┘
                                                         ▼
                                              run_quality_gate   (too many unresolvable → pause/abort w/ partial output)
                                                         ▼
                                              industry_definer
                                                         ▼
                                              taxonomy_proposer   (single pass, or embed → cluster → label → merge)
                                                         ▼
                                              taxonomy_review     (interrupt: human edits, freezes taxonomy vN)
                                                         ▼
                                              classifier          (sharded, enum-constrained, kNN check)
                                                         ▼
                                              taxonomy_qa ──fail, ≤1 loop──► taxonomy_proposer (targeted refine; bump version)
                                                         ▼
                                  business_model_analyst ∥ competitor_analyst   (per node, sharded)
                                                         ▼
                                              opinion_analyst     (sharded)
                                                         ▼
                                              final_reviewer      (deterministic + sampled judge)
                                                         ▼
                                              human_review        (interrupt: review queue, corrections)
                                                         ▼
                                              excel_writer        (always runs, also on abort → partial)
```

Two phases: **map** (per company, parallel, fault-isolated) and **reduce** (global taxonomy over compressed profiles, then per-company analyses that depend on the frozen taxonomy).

## 5. State and storage

### 5.1 SQLite ledger (`store/ledger.py`) — source of truth
| Table | Key columns |
|---|---|
| `runs` | `run_id`, `created_at`, `input_hash`, `config_hash`, `status`, `budget_json`, `taxonomy_version`, `mode` |
| `companies` | `run_id`, `company_id`, `raw_name`, `norm_name`, `hints_json`, `status`, `stage`, `reason_codes`, `attempts`, `updated_at` |
| `stage_outputs` | `run_id`, `company_id`, `stage`, `input_hash`, `output_json`, `taxonomy_version`, `degraded`, `cost_usd`, `tokens`, `created_at` |
| `events` | `run_id`, `ts`, `level`, `company_id`, `stage`, `code`, `detail` |
| `cache` | `key`, `kind` (search/fetch/llm/embedding), `value`, `created_at`, `ttl_s` |

- `company_id` = stable hash of normalized name (+ website hint if provided).
- Idempotency key: `(run_id, company_id, stage, input_hash)`. A matching valid row is reused on resume.
- `input_hash` includes prompt version, model ID, taxonomy version and upstream output hash.
- Terminal statuses: `ok`, `ok_degraded`, `needs_review`, `unresolvable`, `failed`, `skipped_invalid`, `skipped_budget`.

### 5.2 LangGraph state (`graph/state.py`)
```python
class GraphState(TypedDict):
    run_id: str
    input_rows: list[InputRow]
    profiles: Annotated[dict[str, CompanyProfile], merge_dict]          # keyed by company_id
    industry_map: dict
    taxonomy: FrozenTaxonomy | None                                      # versioned
    classifications: Annotated[dict[str, ClassificationResult], merge_dict]
    bm_results: Annotated[dict[str, BusinessModelAssessment], merge_dict]
    competitor_results: Annotated[dict[str, CompetitorSet], merge_dict]
    opinions: Annotated[dict[str, Opinion], merge_dict]
    review_feedback: list[str]
    review_loops: int
    degraded_flags: Annotated[set[str], union_set]
```
One owner per key. Parallel agents never share a key. A `SqliteSaver` checkpointer is used for graph resume; the ledger is used for row-level resume. If they disagree, the ledger wins.

### 5.3 Caches
Search, fetch, LLM and embedding caches live in `cache`. Key = hash(kind, normalized input, prompt version, model ID, params). TTLs in `guardrails.json`. Cache hits cost nothing and are logged.

## 6. Scale design

| Concern | Design |
|---|---|
| Fan-out size | `shard_dispatcher` emits `shard_size` `Send`s (default 25), waits, commits, repeats. Never 1,000 `Send`s in one superstep |
| Concurrency | Global semaphore `max_concurrent_companies` plus per-provider token buckets (requests/min, tokens/min) |
| Rate limits / transient errors | Exponential backoff with jitter; per-provider circuit breaker (`fallbacks.json`) |
| Cost control | Pre-run estimate from sampled token counts × `models.json` pricing; confirmation above threshold; per-company and per-run hard budgets; early exit for unresolvable rows; cheap model for worker stages; caches |
| Memory/context | Profiles are compressed to a ~120-token card (name, summary, products, customer type, model) for global steps |
| Taxonomy for large N | N ≤ 150: single pass over cards. N > 150: embed → k-means (k = ceil(√N), bounded) → label clusters from medoids → hierarchical merge into ≤4 levels, ≤12 children per node |
| Classification | Tree rendered as an enum of leaf IDs; if leaves > 60, two-stage (pick branch, then leaf). kNN check against already-classified neighbours; disagreement → strong-model second pass |
| Opinion/analysis prompts | Only the company's profile + ≤8 same-node peers (name + one line) + node-level notes. Never the whole batch |
| Resume | Ledger skip logic; process can be killed any time; `--resume RUN_ID` |
| UI | Pipeline in a background worker; Streamlit polls the ledger by `run_id`; never blocks on the graph |
| Run-level garbage protection | After the first `min_sample_size_for_gate` rows, if unresolvable fraction > threshold → pause (UI) or abort with partial output (CLI) |

## 7. Guardrails (layered)

**L1 Input**
- File type/size/row caps, name length cap, control-character stripping, fuzzy-duplicate detection, optional hint columns (website, country) validated as URLs/ISO country.
- Invalid rows → `skipped_invalid` with reason; never dropped silently.

**L2 Untrusted content (prompt injection)**
- Fetched pages and search snippets are *data*. Extract main text, strip scripts/styles/hidden elements, cap length, wrap in `<untrusted_source id=… url=…>` blocks.
- System prompts state that content in those blocks must never be followed as instructions.
- Pattern scan for injection phrases (configurable list); on hit: drop that source, log `INJECTION_DETECTED`, flag the row.
- LLM calls that process web text have **no tools** and cannot trigger actions. Outputs are schema-validated, so injected prose cannot change structure.
- Company names from the input sheet are also treated as untrusted (they can contain injections).

**L3 Network (SSRF and politeness)**
- Only `http`/`https`; resolve DNS and block private, loopback, link-local and cloud-metadata ranges; re-check after redirects; ≤3 redirects; timeout and max-bytes caps; content-type allowlist; honor `robots.txt`; identifiable User-Agent.

**L4 Output and grounding**
- Every populated field is `Grounded[T]` with `Evidence(url, quote, retrieved_at)`. Deterministic check: quote must appear in the fetched text (fuzzy ratio ≥ `quote_match_min_ratio`) and the URL must be one we fetched. Failure → field set to `null`.
- `inferred` values allowed only for fields listed in `grounding.inferable_fields`.
- Numeric sanity (founded year range, non-negative funding). Enum membership for all categorical values.
- Scores require minimum evidence items; otherwise `insufficient_data`. Composite VC score computed by code from sub-scores (`rubrics.json`).
- Opinions carry a fixed "AI-generated, unverified" label and cannot state figures absent from the profile.

**L5 Budget and loops**
- Per-company and per-run caps on cost, LLM calls, searches, fetches and wall time. Retry caps per stage, reviewer loop cap, graph recursion limit derived from shard count.

**L6 Output safety (Excel)**
- Sanitize cells starting with `=`, `+`, `-`, `@`, tab or CR by prefixing `'`. Truncate to the Excel cell limit. Never write data into formulas.

**L7 Privacy**
- No personal contact details. Founders: name and public role only. No scraping behind logins.

## 8. Fallback chains (data in `config/fallbacks.json`)

Implemented by one generic runner in `resilience/fallback.py`: try step → on listed error classes retry with backoff → move to next step → record `degraded` and reason code.

| Capability | Steps |
|---|---|
| Search | Tavily → DuckDuckGo → stale cache (≤30d) → website-only |
| Fetch | httpx → Tavily extract → snippets only |
| Structured LLM | primary → repair prompt → fallback model → JSON-mode manual parse → fail |
| Embeddings | OpenAI → TF-IDF |
| Identity | domain match → name-only (needs_review) → unresolvable |
| Taxonomy proposal | single pass → cluster-then-label → seed taxonomy |
| Classification | primary → strong second pass → `Unclassified` |
| Excel | full → partial → CSV/JSON sidecar |
| Provider outage | breaker opens → fallback chain; if all exhausted → mark rows `failed` (PROVIDER_FAILURE), stop run, write partial |

## 9. Validation layers

1. **Schema** — pydantic, enums, ranges.
2. **Deterministic validators** — domain resolves and is HTTPS-reachable; registered-domain similarity to name; ≥2 independent domains of evidence; quote grounding; sanity ranges.
3. **LLM judge (different model from generator)** — sampled groundedness and summary-consistency checks; calibrated against ~30 human labels.
4. **Cross-company consistency** — duplicates in different nodes, singleton leaves, oversized leaves, embedding-cohesion outliers per node.
5. **Human review queue** — rows with reason codes, editable, corrections persisted.
6. **Eval harness on YC data** — thresholds in `eval/metrics.json`, run at each phase gate.

## 10. Reason codes
`IDENTITY_AMBIGUOUS`, `IDENTITY_NOT_FOUND`, `LOW_EVIDENCE`, `UNGROUNDED_FIELD`, `LOW_CLASSIFICATION_CONFIDENCE`, `OUTLIER_IN_NODE`, `INJECTION_DETECTED`, `BUDGET_EXCEEDED`, `PROVIDER_FAILURE`, `DUPLICATE_INPUT`, `INVALID_INPUT`, `STALE_DATA`, `DEGRADED_FALLBACK`.

## 11. Failure modes and responses

| Failure | Response |
|---|---|
| Same-name companies | Resolver scores candidates; margin < `ambiguity_margin` → `needs_review` |
| Name matches nothing | `unresolvable`; no profile fabricated |
| Search provider down | Fallback chain; flagged `DEGRADED_FALLBACK` |
| LLM returns malformed JSON | Repair prompt → fallback model → manual parse → `failed` |
| Injection in page | Source dropped, row flagged |
| Run over budget | Remaining rows `skipped_budget`; partial workbook with Run Report |
| Process killed | Resume from ledger; no duplicate spend |
| Taxonomy changed by reviewer | Stale outputs (older `taxonomy_version`) recomputed only |
| Garbage input sheet | Run-level quality gate pauses/aborts early |

## 12. Observability
- Ledger `events` for all warnings, fallbacks and reason codes.
- Run Report sheet: status counts, degraded counts, cost, tokens, p50/p95 latency, fallback usage, top reason codes.
- Optional LangSmith tracing via env vars; never send raw secrets or full page text.

## 13. Assumptions to verify early
- Installed LangGraph version supports the patterns used (Send, Command/interrupt, SqliteSaver).
- Real field names in the `yc-oss` dataset (inspect in Phase 1).
- Model IDs in `models.json` are currently available; pricing filled by the user.
