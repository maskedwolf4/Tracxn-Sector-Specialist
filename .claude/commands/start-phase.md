Start phase $ARGUMENTS of plan.md.
1. Read PROGRESS.md; refuse if the previous phase is not `done`.
2. Read the phase's tasks and gate in plan.md and the gate metrics in eval/metrics.json.
3. Set the phase to `in progress` in PROGRESS.md.
4. Write tests first for every guardrail, validator, schema and threshold the phase adds.
5. Implement; keep `python -m pytest -m "not live and not slow"` and `ruff check .` green.
