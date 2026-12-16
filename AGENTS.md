# AGENTS.md — Runtime agent contracts

These are the agents **inside the product**. (Instructions for Claude Code are in `CLAUDE.md`.)

## 1. Common contract

Every agent is a function `(state_slice, ctx) -> AgentResult`.

```python
class AgentResult(BaseModel):
    status: Literal["ok", "ok_degraded", "needs_review", "unresolvable", "failed", "skipped_budget"]
    output: BaseModel | None
    degraded: bool = False
    reason_codes: list[str] = []      # from ARCHITECTURE.md §10
    cost_usd: float = 0.0
    tokens: int = 0
    evidence_refs: list[str] = []
```

Rules for all agents
- Never raise to the graph. Catch everything and return `status="failed"` with a reason code.
- Never call an LLM, search or the network directly; use `tools/llm.py`, `tools/search.py`, `tools/fetch.py`.
- Check budget before each external call (`guardrails/budget.py`).
- Prompts live in `prompts/<agent>.md` with a `version:` header. Untrusted text appears only inside `<untrusted_source>` blocks.
- Temperature 0 for extraction/classification. Outputs validated by pydantic; enum fields use `Literal` built from config/frozen taxonomy.
- Write results to the ledger `stage_outputs` with `input_hash`.

## 2. Shared schemas (sketch; implement in `models/`)

```python
class Evidence(BaseModel):
    url: str
    quote: str              # verbatim, must appear in fetched text
    retrieved_at: datetime

class Grounded(BaseModel, Generic[T]):
    value: T | None
    status: Literal["grounded", "inferred", "unknown"]
    evidence: list[Evidence] = []

class CompanyProfile(BaseModel):
    company_id: str
    input_name: str
    canonical_name: Grounded[str]
    website: Grounded[str]                     # registered domain verified to resolve
    summary: Grounded[str]                     # 2–3 lines
    hq_country: Grounded[str]
    hq_city: Grounded[str]
    founded_year: Grounded[int]
    products: Grounded[list[str]]
    customer_type: Grounded[CustomerType]      # B2B/B2C/B2B2C/B2G/unknown
    revenue_model: Grounded[str]
    stage: Grounded[Stage]
    funding_total_usd: Grounded[float]
    founders: Grounded[list[str]]              # names + public role only
    identity_confidence: float
    sources: list[str]
    card: str                                  # ~120-token compressed card for global steps

class ClassificationResult(BaseModel):
    company_id: str
    taxonomy_version: int
    leaf_id: str                               # validated against frozen taxonomy
    alt_leaf_id: str | None
    confidence: float
    rationale: str                             # ≤ 40 words, cites profile fields only
    knn_agreement: bool | None

class SubScore(BaseModel):
    score: int | None                          # rubric scale, None = insufficient_data
    evidence: list[Evidence]
    rationale: str

class BusinessModelAssessment(BaseModel):
    company_id: str
    taxonomy_version: int
    primary_model: BusinessModelEnum
    secondary_model: BusinessModelEnum | None
    sustainability: SubScore                   # 1–5, rubric key `model`
    market_size: SubScore                      # 1–5, rubric key `market`, requires cited source
    capital_efficiency: SubScore               # 1–5, 5 = capital-light

class CompetitorSet(BaseModel):
    company_id: str
    taxonomy_version: int
    competitors: list[Competitor]              # name, domain (verified), relation, source
    differentiation: SubScore

class Opinion(BaseModel):
    company_id: str
    taxonomy_version: int
    bull_points: list[Claim]                   # each Claim has evidence
    bear_points: list[Claim]
    risks: list[Claim]
    sub_scores: dict[str, SubScore]            # keys: market, model, capital_efficiency, differentiation, traction, risk_profile
    vc_score: int | None                       # computed in code from rubric weights; None if too many sub-scores missing
    label: str = "AI-generated, unverified. Verify before investing decisions."
```

## 3. Agent specs

### 3.1 `ingest` / `validate_input` / `dedupe` (deterministic)
- **In:** xlsx/csv. **Out:** `InputRow[]` with `company_id`, normalized name, hints.
- **Guardrails:** `guardrails/input.py` limits; control chars stripped; names length-capped; injection patterns in names flagged (name kept, treated as data, row marked `needs_review` if matched).
- **Dedupe:** fuzzy ratio ≥ `dedupe.fuzzy_threshold` → keep first, mark others `DUPLICATE_INPUT` and link to the kept row.

### 3.2 `resolver` (hybrid) — identity
- **Goal:** map a name to one official website/domain.
- **Method:** hint website if provided; else search `"<name>" startup`, `"<name>" official site`; candidate domains scored deterministically (name↔domain similarity, title match, content mentions, presence across independent domains); LLM only to compare top candidates (tier: worker).
- **Out:** `{domain, candidates[], identity_confidence, ambiguity_margin}`.
- **Rules:** confidence ≥ `identity.min_confidence_ok` → `ok`; between review and ok thresholds → `needs_review (IDENTITY_AMBIGUOUS)`; top-2 margin < `ambiguity_margin` → `needs_review`; below `min_confidence_review` or nothing found → `unresolvable (IDENTITY_NOT_FOUND)` and **stop spending on this row**.
- **Fallback:** search chain; if all search fails and no hint → `failed (PROVIDER_FAILURE)`.

### 3.3 `researcher` (tool agent, no creative LLM use)
- **Goal:** collect source documents for a resolved company.
- **Method:** fetch homepage and up to `max_pages_per_company` relevant pages (about, product, pricing, news); search for funding, customers, competitors. Retry uses **different query variants**, never the same query.
- **Out:** list of `SourceDoc(url, domain, text, retrieved_at, injection_flag)`; injected sources dropped.
- **Fallback:** fetch chain (httpx → Tavily extract → snippets only). Snippet-only results set `degraded=true` and cap achievable confidence.

### 3.4 `profiler` (LLM, worker tier) — Market Definition input
- **Goal:** structured profile with evidence per field.
- **Rules:** only facts present in provided sources; quote verbatim; unknown → `status="unknown"`. `inferred` allowed only for `grounding.inferable_fields`. Produces `card` (≤120 tokens).
- **Fallback:** LLM chain (repair → fallback model → manual JSON parse).

### 3.5 `validator` (deterministic first, LLM second)
- **Deterministic:** domain resolves; quote grounding (fuzzy match against fetched text); ≥`min_independent_domains` independent domains overall; numeric/enum sanity. Ungrounded fields → `null`.
- **Overall confidence** = weighted from identity, grounded-field coverage, source independence (formula in code, not LLM).
- **LLM judge (sampled, different model):** checks summary vs sources.
- **Outcome:** `ok` / `needs_review (LOW_EVIDENCE|UNGROUNDED_FIELD)`; if retries remain and confidence is low → back to `researcher` with new query variants (≤ `max_stage_retries`).

### 3.6 `industry_definer` (LLM, reasoner tier) — Industry Definition
- **In:** all profile cards (compressed).
- **Out:** `Industry → Markets → Sectors` covering the batch, with one-line definitions.
- **At scale:** operates on cluster summaries (see `taxonomy_proposer`), not raw cards.
- **Fallback:** `config/taxonomy_seed.json`.

### 3.7 `taxonomy_proposer` (hybrid) — Market Taxonomy, step 1
- **N ≤ 150:** one reasoner call over cards. **N > 150:** embed cards → k-means (seeded) → up to `medoids_per_cluster` medoids per cluster → LLM labels each cluster → hierarchical merge to ≤4 levels, ≤12 children per node.
- **Out:** `ProposedTaxonomy` with stable node IDs, definitions, and inclusion rules.
- **Then:** `taxonomy_review` interrupt: user edits, approves → `FrozenTaxonomy(version=N)` saved as `runs/<run_id>/taxonomy_vN.json`.
- **Fallback:** cluster-then-label → seed taxonomy.

### 3.8 `classifier` (LLM, worker tier; strong tier on second pass) — Market Taxonomy, step 2
- **In:** one card + frozen taxonomy (as enum of leaf IDs; two-stage if >60 leaves) + correction hints for similar companies.
- **Out:** `ClassificationResult` with `leaf_id` validated against the frozen set.
- **Checks:** confidence < `classification.min_confidence` → strong-model second pass with top-3 candidates; kNN disagreement → second pass; still low → `Unclassified` + `LOW_CLASSIFICATION_CONFIDENCE`.
- **Stability:** same input + same taxonomy version + cache → identical output.

### 3.9 `taxonomy_qa` (deterministic)
- Singleton leaf ratio, max leaf share, per-node embedding cohesion, outlier detection, duplicate-looking companies in different leaves.
- **Fail →** targeted refine (split oversized leaf, merge singletons) → bump taxonomy version → reclassify affected companies only. Max `max_reviewer_loops`.

### 3.10 `business_model_analyst` (LLM, reasoner) — Top Business Models
- Uses `rubrics.json` anchors. Returns model enum, sustainability 1–5 (rubric `model`), capital efficiency 1–5 (5 = capital-light), market size 1–5 (rubric `market`).
- **Market size** requires a cited source (search); no source → `insufficient_data`.
- Node-level aggregation: model distribution and average ratings per taxonomy node (code, not LLM).

### 3.11 `competitor_analyst` (hybrid) — Competitor Analysis
- Candidates from (a) same-taxonomy-node peers and (b) targeted search for alternatives/competitors.
- **Deterministic checks:** exclude self; each competitor must resolve to a domain; dedupe; cap count.
- LLM writes differentiation (rubric sub-score + evidence). Missing evidence → `insufficient_data`.

### 3.12 `opinion_analyst` (LLM, reasoner) — "AI opinion"
- Inputs: profile, classification, BM assessment, competitor set. No new facts allowed.
- **Rules:** each bull/bear/risk claim cites evidence; sub-scores per `rubrics.json`; `vc_score` computed in code (weighted); if fewer than `scores.min_subscores_for_composite` (4 of 6) sub-scores are available, `vc_score=None` and the Excel cell shows "Insufficient data".
- Fixed label on every opinion.

### 3.13 `reviewer` ("Manager") (hybrid)
- **Deterministic:** consistency checks from §3.9, score-grounding checks, competitor validity, missing-evidence counts.
- **LLM judge (different model, sampled):** groundedness of summaries and opinions.
- **Output:** `review_feedback[]`, rows to re-run (only stale ones by `taxonomy_version`), queue items with reason codes. Max `max_reviewer_loops`.

### 3.14 `human_review` (interrupt)
- UI/CLI shows the review queue. User edits classification, taxonomy labels, summaries or opinions.
- Edits stored in `corrections.json` (company_id or node_id, field, old, new, timestamp, note). On re-run, corrections apply as overrides and relevant ones are injected into prompts as few-shot hints.

### 3.15 `excel_writer` (deterministic)
- Sheets: Companies, Taxonomy, Landscape, Business Models, Competitors, Review Queue, Run Report, Corrections Log.
- Sanitizes cells; shows `degraded`, `confidence`, `reason_codes`, sources; always runs (partial on abort); falls back to CSV/JSON sidecar if xlsx write fails.

## 4. Model tiers (see `config/models.json`)
- **worker**: resolver comparison, profiler, classifier (cheap, high volume)
- **reasoner**: industry definer, taxonomy proposer, business model, opinion, classifier second pass
- **judge**: validator/reviewer judge. Must differ from the model that produced the output being judged.
- **embedding**: cards for clustering and kNN

## 5. Per-agent test requirements
Each agent ships with: schema test, guardrail test (injection / malformed input), fallback test (forced failure at each chain step), and one replay-cassette test on a known YC company.
