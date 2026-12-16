"""Per-company map step: resolve -> research -> profile -> validate (retry research with new queries).

Implemented as a plain function called by the graph's `company` node (one Send per company), so a single
company's failure is isolated. The ledger is the source of truth: a company whose terminal outputs exist
for the same input_hash is reused on resume, never recomputed or re-billed.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from sector_analyst.agents import profiler, researcher, resolver, validator
from sector_analyst.models.schemas import TERMINAL, AgentResult, InputRow
from sector_analyst.tools.llm import load_prompt

STOP_STATUSES = {"unresolvable", "failed", "skipped_budget"}


def company_input_hash(ctx: Any, row: InputRow) -> str:
    tiers = ctx.settings.models.tiers
    blob = [
        row.norm_name,
        row.hints,
        ctx.settings.config_hash,
        load_prompt("resolver")[0],
        load_prompt("profiler")[0],
        tiers["worker"].model,
        ctx.mode,
    ]
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:16]


def _final_status(parts: list[AgentResult], extra_review: bool) -> str:
    st = [p.status for p in parts]
    for s in ("skipped_budget", "failed", "unresolvable"):
        if s in st:
            return s
    if extra_review or "needs_review" in st:
        return "needs_review"
    return "ok_degraded" if any(p.degraded for p in parts) or "ok_degraded" in st else "ok"


def process_company(ctx: Any, row: InputRow) -> dict[str, Any] | None:
    """Run the map step for one company; returns the validated profile dict (or None)."""
    cid = row.company_id
    led, run_id = ctx.ledger, ctx.run_id
    ih = company_input_hash(ctx, row)
    prev = [c for c in led.companies(run_id) if c["company_id"] == cid]
    if prev and prev[0]["status"] in TERMINAL:
        cached = led.get_output(run_id, cid, "company_done", ih)
        if cached is not None:  # resume: reuse, no spend
            ctx.event("RESUME_SKIP", "", company_id=cid, stage="company", level="debug")
            return led.get_output(run_id, cid, "profile")
    t0 = time.monotonic()
    ctx.budget.start_company(cid)
    led.set_company(run_id, cid, stage="resolve", attempts_inc=1)
    parts: list[AgentResult] = []
    reasons = list(row.reason_codes)
    profile: dict[str, Any] | None = None

    res = resolver.run(ctx, row=row, company_id=cid)
    parts.append(res)
    led.put_output(run_id, cid, "resolve", ih, res.output or {}, degraded=res.degraded)
    if res.status not in STOP_STATUSES and res.output and res.output.get("domain"):
        max_retries = ctx.settings.guardrails.loops["max_stage_retries"]
        used: list[str] = []
        docs: list[dict[str, Any]] = []
        last: list[AgentResult] = []
        for attempt in range(max_retries + 1):
            led.set_company(run_id, cid, stage="research")
            rs = researcher.run(
                ctx, row=row, company_id=cid, resolution=res.output, attempt=attempt, used_queries=used, prior_docs=docs
            )
            if rs.status in STOP_STATUSES:
                last = [rs]
                break
            used, docs = rs.output["used_queries"], rs.output["docs"]
            led.put_output(run_id, cid, "research", ih, rs.output, degraded=rs.degraded)
            led.set_company(run_id, cid, stage="profile")
            pr = profiler.run(ctx, row=row, company_id=cid, resolution=res.output, docs=docs)
            if pr.status in STOP_STATUSES:
                last = [rs, pr]
                break
            led.set_company(run_id, cid, stage="validate")
            va = validator.run(
                ctx,
                row=row,
                company_id=cid,
                resolution=res.output,
                docs=docs,
                raw_profile=pr.output,
                cap_confidence=rs.output.get("cap_confidence"),
            )
            last = [rs, pr, va]
            if va.status in STOP_STATUSES:
                break
            profile = va.output
            if va.status == "ok" or attempt == max_retries:
                break
            ctx.event("RETRY_RESEARCH", f"attempt {attempt + 1}: low confidence", company_id=cid, stage="validate")
        parts += last
        if profile is not None:
            led.put_output(run_id, cid, "profile", ih, profile, degraded=any(p.degraded for p in parts))
    for p in parts:
        reasons += p.reason_codes
    status = _final_status(parts, extra_review="INJECTION_DETECTED" in row.reason_codes and bool(profile))
    if status == "skipped_budget":
        reasons.append("BUDGET_EXCEEDED")
    led.set_company(run_id, cid, status=status, stage="done", reason_codes=reasons)
    led.put_output(run_id, cid, "timing", ih, {"seconds": round(time.monotonic() - t0, 4)})
    led.put_output(run_id, cid, "company_done", ih, {"status": status})
    return profile
