"""Business model analyst (LLM, reasoner) — Top Business Models (AGENTS.md §3.10).

Model enum + sustainability / market size / capital efficiency sub-scores (1-5, rubrics.json anchors).
Every score is re-checked in code: evidence quotes must appear in text we fetched, with the per-score minimum
from guardrails.scores; market size must cite a non-company source. Otherwise the score is null.
Market-size research is done once per taxonomy leaf (market_docs) and shared by the leaf's companies.
"""

from __future__ import annotations

import threading
from typing import Any

from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.profiler import EvidenceIn
from sector_analyst.models.schemas import AgentResult, BusinessModelAssessment, BusinessModelEnum, SourceDoc
from sector_analyst.scoring import ground_subscore, min_evidence

_LOCK = threading.Lock()


class SubScoreIn(BaseModel):
    score: int | None = Field(default=None, ge=1, le=5)
    evidence: list[EvidenceIn] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=400)


class BMOut(BaseModel):
    primary_model: BusinessModelEnum
    secondary_model: BusinessModelEnum | None = None
    sustainability: SubScoreIn = Field(default_factory=SubScoreIn)
    market_size: SubScoreIn = Field(default_factory=SubScoreIn)
    capital_efficiency: SubScoreIn = Field(default_factory=SubScoreIn)


def market_docs(ctx: Any, leaf_id: str, leaf_name: str) -> list[dict[str, Any]]:
    """One market-size search (+ top pages) per leaf, memoised in the ledger so resume does not repeat it."""
    from sector_analyst.store.taxonomy import RUN_KEY
    from sector_analyst.tools import fetch, search

    key = f"market_docs:{leaf_id}"
    with _LOCK:
        hit = ctx.ledger.get_output(ctx.run_id, RUN_KEY, key)
        if hit is not None:
            return hit
        n = int(ctx.settings.scoring["business_model"]["market_pages_per_leaf"])
        sr = search.search(ctx, f"{leaf_name} market size", None, max_results=n + 2)
        docs = []
        for r in sr.results:
            if len(docs) >= n or r.get("injection_flag"):
                continue
            fr = fetch.fetch(ctx, r["url"], None, snippet=r.get("snippet"))
            if fr.ok and fr.doc is not None and not fr.doc.injection_flag:
                docs.append(fr.doc.model_dump(mode="json"))
        ctx.ledger.put_output(ctx.run_id, RUN_KEY, key, leaf_id, docs)
        return docs


@agent_guard("business_model")
def run(
    ctx: Any,
    *,
    company_id: str,
    name: str,
    own_domain: str | None,
    leaf_name: str,
    taxonomy_version: int,
    research_docs: list[dict[str, Any]],
    market: list[dict[str, Any]],
) -> AgentResult:
    from sector_analyst.tools import llm

    sources = [SourceDoc.model_validate(d) for d in research_docs + market if not d.get("injection_flag")]
    rub = ctx.settings.rubrics.subscores
    payload = {
        "name": name,
        "leaf": leaf_name,
        "business_models": ctx.settings.rubrics.enums["business_model"],
        "rubric": {k: rub[k]["anchors"] for k in ("model", "market", "capital_efficiency")},
        "min_evidence": {k: min_evidence(ctx.settings, k) for k in ("model", "market", "capital_efficiency")},
    }
    res = llm.structured(
        ctx,
        agent="business_model_analyst",
        schema=BMOut,
        payload=payload,
        sources=sources,
        tier="reasoner",
        company_id=company_id,
    )
    if not res.ok or res.value is None:
        return AgentResult(status="failed", reason_codes=res.reason_codes or ["PROVIDER_FAILURE"], degraded=True)
    v = res.value
    docs = {s.url: s.text for s in sources}
    out = BusinessModelAssessment(
        company_id=company_id,
        taxonomy_version=taxonomy_version,
        primary_model=v.primary_model,
        secondary_model=v.secondary_model if v.secondary_model != v.primary_model else None,
        sustainability=ground_subscore(ctx.settings, "model", v.sustainability.model_dump(), docs),
        market_size=ground_subscore(
            ctx.settings, "market", v.market_size.model_dump(), docs, exclude_domain=own_domain
        ),
        capital_efficiency=ground_subscore(ctx.settings, "capital_efficiency", v.capital_efficiency.model_dump(), docs),
    )
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output=out.model_dump(mode="json"),
        degraded=res.degraded,
        reason_codes=res.reason_codes,
        cost_usd=res.cost_usd,
        tokens=res.tokens,
    )
