# Sector Analyst Agent

A multi-agent LangGraph system that does the job of a Tracxn **Sector Specialist** (see `jd.md`):
give it a spreadsheet of startup names and it returns a researched, classified and rated Excel workbook —
company profiles, an industry → market → sector taxonomy, a landscape view, business-model ratings,
competitors, an evidence-backed investment opinion per company, and a manager-style review queue.

It is built to be **safe to trust**: every field and score carries a verbatim quote from a page it fetched (or
says `Insufficient data`), web text is treated as untrusted data, budgets are hard stops, every row ends in a
terminal status, and a run can be killed and resumed without re-paying.

| JD responsibility | Agent(s) | Output |
|---|---|---|
| Industry Definition | `industry_definer` | Industry → Markets → Sectors (Taxonomy sheet) |
| Market Definition | `resolver` → `researcher` → `profiler` → `validator` | Grounded company profiles (Companies sheet) |
| Market Taxonomy | `taxonomy_proposer` → human review → `classifier` → `taxonomy_qa` | Frozen, versioned taxonomy; Landscape sheet |
| Top Business Models | `business_model_analyst` | Model + sustainability / market size / capital efficiency, per-leaf aggregates |
| Competitor Analysis | `competitor_analyst` | Verified competitors + differentiation score |
| "AI opinion" | `opinion_analyst` | Bull / bear / risk claims with quotes; VC score computed in code |
| Daily review with the manager | `reviewer` + human review | Review Queue, corrections memory that persists across runs |

## Architecture

```mermaid
flowchart TD
    A[ingest + validate + dedupe] --> B[shard dispatcher<br/>Send x 25]
    B --> C[company map step<br/>resolve → research → profile → validate]
    C --> D[shard commit + run-level gates] --> B
    D --> E[industry_definer] --> F[taxonomy_proposer<br/>single pass / cluster→label / seed]
    F --> G{{taxonomy_review<br/>human interrupt}} --> H[classifier<br/>enum + kNN + 2nd pass]
    H --> I[taxonomy_qa] -- refine once --> H
    I --> J[business_model_analyst] & K[competitor_analyst]
    J & K --> L[opinion_analyst] --> M[reviewer<br/>deterministic + different-model judge]
    M -- stale analyses --> J
    M --> N{{human_review<br/>review queue}} -- corrections --> H
    N --> O[excel_writer<br/>8 sheets, always written]
```

Details: `ARCHITECTURE.md` (design), `AGENTS.md` (agent contracts), `plan.md` (phases and gates),
`PROGRESS.md` (what was built, decisions, every gate result).

Key properties
- **One entry point per dependency** (`tools/llm.py`, `tools/search.py`, `tools/fetch.py`, `tools/embed.py`) with
  budgets, caching, retries, circuit breakers and a fallback chain from `config/fallbacks.json`.
- **SQLite ledger** is the source of truth (`runs`, `companies`, `stage_outputs`, `events`, `cache`); outputs are
  keyed by input hashes, so resume and re-runs only recompute what changed.
- **Four provider modes**: `live` (OpenAI + Tavily), `mock` (deterministic offline simulator of the web and the
  LLM), `replay` (recorded cassettes) and `fault` (replay plus injected timeouts / 429 / 5xx / bad JSON).

## Install

Python 3.11+.

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.lock
```

(or `python -m venv .venv && .venv/bin/pip install -r requirements.lock`)

## Run the sample (offline, no keys, no cost)

```bash
.venv/bin/python -m sector_analyst.cli run samples/sample_startups.xlsx -o out/sample.xlsx --mode mock
```

`--mode mock` uses the built-in simulator (synthetic companies, websites, news and a rule-based LLM), so prices in
the Run Report are placeholders from `config/mock_pricing.json`. Other useful commands:

```bash
.venv/bin/python -m sector_analyst.cli estimate samples/sample_startups.xlsx --mode mock
```

```bash
.venv/bin/python -m sector_analyst.cli run samples/sample_startups.xlsx -o out/s.xlsx --review-taxonomy --review
```

```bash
.venv/bin/python -m sector_analyst.cli resume-review RUN_ID --file decision.json
```

`--review-taxonomy` pauses for you to edit `runs/<run_id>/taxonomy_proposed.json` (`{"nodes": [...]}`);
`--review` pauses at the manager review queue (`runs/<run_id>/review_queue.json`), where a decision file
`{"corrections": [{"company_id": "...", "field": "leaf_id", "new": "<leaf id>"}]}` applies corrections and
loops back. Corrections are stored in `corrections.json` next to the ledger and apply to later runs too.
Kill a run at any time and continue it with `--resume RUN_ID`.

## UI walkthrough

```bash
.venv/bin/streamlit run app.py
```

1. Upload `samples/sample_startups.xlsx`. Expect "30 rows · 30 to research" and a cost estimate.
2. Keep **Pause for taxonomy + review queue** ticked and click **Start run**. Progress updates every 2 s.
3. When the taxonomy appears, edit a node name in the table and click **Freeze taxonomy and classify**.
4. In the **Manager review queue**, pick a `correct_leaf` for an unclassified company and click
   **Apply corrections and re-check**. The company moves to that leaf and the queue comes back.
5. Click **Approve and write workbook**. Expect the landscape sunburst and a **Download workbook** button.
6. Open the workbook: 8 sheets (Companies, Taxonomy, Landscape, Business Models, Competitors, Review Queue,
   Run Report, Corrections Log); your correction is in Corrections Log.
7. Start another run and reload the browser tab while it runs: the page re-attaches through `?run=<id>` and the
   run keeps going (it runs in a separate process).

The last recorded pass of this script is in `eval/ui_checklist.json`.

## Reproduce the evaluation

```bash
.venv/bin/python -m sector_analyst.cli build-testset
```

builds deterministic eval sets (smoke 12 / dev 60 / standard 250 / scale 1,000 / adversarial) in `eval/data/`
(gitignored). The default source is an offline synthetic stand-in shaped like the open
[yc-oss](https://yc-oss.github.io/api/companies/all.json) dataset; `--source url` downloads the real data instead.
Then run the phase gates (each prints a metric table and writes `eval/reports/<timestamp>_gate_phase<N>_*.json`):

```bash
for n in 0 1 2 3 4 5 6 7 8; do .venv/bin/python -m sector_analyst.cli gate $n; done
```

Tests and lint:

```bash
.venv/bin/python -m pytest -m "not live and not slow" && .venv/bin/python -m pytest -m slow && .venv/bin/ruff check .
```

## Live mode (costs money)

1. Put `OPENAI_API_KEY` and `TAVILY_API_KEY` in your environment (see `.env.example`; never commit `.env`).
2. Fill `pricing_usd_per_1m_tokens` and `search_pricing_usd_per_request` in `config/models.json` and confirm the
   model IDs there are current. Live runs refuse to start while pricing is null.
3. Estimate first, then run with a cap: `run INPUT.xlsx -o OUT.xlsx --mode live --max-cost 5`.

## Results

See `PROGRESS.md` → *Gate results* for every phase's metric table. **All numbers so far are from the offline
simulator (mock / replay / fault modes), not from live APIs**; they show the system's guardrails and plumbing
work end to end, not real-world research accuracy. Measuring live accuracy is listed under Open questions.

## Project layout

```
sector_analyst/
  agents/       one module per runtime agent (+ excel_writer)
  graph/        state, build (map phase), reduce_taxonomy, reduce_analysis, review
  tools/        llm / search / fetch / embed entry points, providers, replay + fault injection, simulator
  guardrails/   input, sanitize, injection, ssrf, budget, grounding
  resilience/   retry, circuit breaker, rate limit, fallback chain runner
  store/        ledger, taxonomy versions, corrections
  eval/         test-set builder, harness, metrics, phase gate runners
  scoring.py    evidence grounding of sub-scores, composite VC score
  worker.py     background runs + status API for the UI
app.py          Streamlit UI
config/         guardrails, fallbacks, models, rubrics, scoring knobs, seed taxonomy
prompts/        one versioned prompt per LLM agent
eval/           metrics.json, test-set spec, crosswalk, reports/
```
