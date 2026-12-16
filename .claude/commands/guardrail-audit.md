Run the guardrail audit: `python -m pytest tests/unit/test_guardrail_audit.py -v`.
Each check below is one test; the audit is clean only with zero failures.

1. network_isolation: `openai`, `langchain_openai`, `tavily`, `langchain_tavily`, `ddgs`,
   `httpx`, `requests`, `urllib.request`, `socket` are imported only under
   `sector_analyst/tools/` and `sector_analyst/resilience/`.
2. llm_single_entry: no module outside `tools/` builds chat messages or calls a model; agents use `tools.llm.structured`.
3. prompt_files: every agent has `prompts/<agent>.md` with a `version:` header and the untrusted-data rule.
4. untrusted_wrapping: `tools/llm.py` puts source text only in the user message via `guardrails.injection.wrap`; the system prompt comes only from the prompt file.
5. excel_sanitized: `openpyxl` is imported only in `tools/excel_io.py`, and every cell write there passes through `guardrails.sanitize`.
6. input_sanitized: input names are read only through `guardrails.input`.
7. agents_never_raise: every agent's `run` is decorated with `agent_guard`.
8. budget_before_call: `tools/llm.py`, `tools/search.py`, `tools/fetch.py` charge the budget before each provider call.
9. no_hardcoded_thresholds: no float threshold from `config/*.json` appears as a literal in `sector_analyst/`.
10. no_print_no_list_add: no `print(` in library code; no `operator.add` reducer in graph state.
11. eval_leakage: truth files are read only in `sector_analyst/eval/`; the search tool drops YC domains in eval mode.
12. secrets_and_data: `.gitignore` covers `.env` and `eval/data/`; no `.env` or eval data file is tracked by git.
