"""Researcher (tool agent, no creative LLM use): collect source documents for a resolved company.

Fetches the company site pages and independent coverage found by search. Each retry uses query variants
that have not been used before for this company. Sources flagged for prompt injection are dropped.
"""

from __future__ import annotations

from typing import Any

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import AgentResult, InputRow, SourceDoc
from sector_analyst.tools import fetch as fetch_tool
from sector_analyst.tools import search


def next_queries(variants: list[str], used: list[str], n: int, **fmt: str) -> list[str]:
    """The next n query variants not used before (never the same query twice)."""
    out = []
    for v in variants:
        q = v.format(**fmt)
        if q not in used and q not in out:
            out.append(q)
        if len(out) == n:
            break
    return out


@agent_guard("research")
def run(
    ctx: Any,
    *,
    row: InputRow,
    company_id: str,
    resolution: dict[str, Any],
    attempt: int = 0,
    used_queries: list[str] | None = None,
    prior_docs: list[dict[str, Any]] | None = None,
) -> AgentResult:
    inj = ctx.settings.guardrails.injection
    sc = ctx.settings.scoring["researcher"]
    used = list(used_queries or [])
    docs: list[SourceDoc] = [SourceDoc.model_validate(d) for d in (prior_docs or [])]
    have = {d.url for d in docs}
    reasons: list[str] = []
    degraded = False
    cap: float | None = None
    dropped = 0
    domain, website = resolution["domain"], resolution["website"].rstrip("/")

    def add(url: str, snippet: str | None) -> None:
        nonlocal degraded, cap, dropped
        if url in have or len(docs) >= inj.max_pages_per_company or ctx.budget.remaining(company_id, "fetch") < 1:
            return  # plan within the per-company fetch cap instead of tripping it
        have.add(url)
        fr = fetch_tool.fetch(ctx, url, company_id, snippet=snippet)
        if not fr.ok or fr.doc is None:
            return
        if fr.doc.injection_flag:
            dropped += 1
            return
        degraded |= fr.degraded
        reasons.extend(fr.reason_codes)
        if fr.step == "search_snippets_only":
            cap = next(
                s.get("cap_confidence")
                for s in ctx.settings.fallbacks.chains["fetch"]
                if s["name"] == "search_snippets_only"
            )
        docs.append(fr.doc)

    if attempt == 0:
        for path in sc["site_paths"]:
            add(website + path if path != "/" else website + "/", None)
    queries = next_queries(sc["query_variants"], used, sc["queries_per_attempt"], name=row.norm_name, domain=domain)
    for q in queries:
        if ctx.budget.remaining(company_id, "search") < 1:
            break
        used.append(q)
        sr = search.search(ctx, q, company_id, max_results=sc["max_results"])
        degraded |= sr.degraded
        reasons.extend(sr.reason_codes)
        for r in sr.results:
            if r.get("injection_flag"):
                dropped += 1
                continue
            if row.norm_name.lower() in (r["title"] + " " + r["snippet"]).lower():
                add(r["url"], r["snippet"])
    if dropped:
        reasons.append("INJECTION_DETECTED")
        ctx.event(
            "INJECTION_DETECTED",
            f"{dropped} source(s) dropped",
            company_id=company_id,
            stage="research",
            level="warning",
        )
    out = {
        "docs": [d.model_dump(mode="json") for d in docs],
        "used_queries": used,
        "cap_confidence": cap,
        "dropped_injected": dropped,
    }
    if not docs:
        return AgentResult(
            status="needs_review", output=out, degraded=True, reason_codes=sorted(set(reasons) | {"LOW_EVIDENCE"})
        )
    return AgentResult(
        status="ok_degraded" if degraded else "ok",
        output=out,
        degraded=degraded,
        reason_codes=sorted(set(reasons)),
        evidence_refs=[d.url for d in docs],
    )
