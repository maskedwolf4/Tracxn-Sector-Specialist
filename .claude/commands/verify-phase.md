Verify the gate for phase $ARGUMENTS.
1. Run `python -m pytest -m "not live and not slow"` and `ruff check .`.
2. Run the gate commands for the phase from plan.md in replay/fault/mock mode
   (`python -m sector_analyst.cli gate $ARGUMENTS`). Live-only gate steps are listed
   under Open questions in PROGRESS.md, never faked.
3. Every hard metric listed in eval/metrics.json -> gates for the phase must pass.
4. Run /guardrail-audit.
5. Paste the metric table (with its mode label) into PROGRESS.md -> Gate results,
   set the phase status, commit `phase<N>: <summary>`.
