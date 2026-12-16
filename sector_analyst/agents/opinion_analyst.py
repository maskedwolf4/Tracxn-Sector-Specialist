"""Opinion analyst (LLM, reasoner) — the "AI opinion" (AGENTS.md §3.12).

Bull/bear/risk claims must each carry evidence verified against fetched text (unsupported claims are dropped).
The LLM scores only traction and risk_profile; market/model/capital_efficiency come from the business model
analyst and differentiation from the competitor analyst. vc_score is computed in code (scoring.vc_score).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.business_model_analyst import SubScoreIn
from sector_analyst.agents.profiler import EvidenceIn
from sector_analyst.models.schemas import AgentResult, Claim, Opinion, SourceDoc, SubScore
from sector_analyst.scoring import ground_subscore, min_evidence, vc_score, verified_evidence


class ClaimIn(BaseModel):
    text: str = Field(max_length=300)
    evidence: list[EvidenceIn] = Field(default_factory=list)


class OpinionOut(BaseModel):
    bull_points: list[ClaimIn] = Field(default_factory=list)
    bear_points: list[ClaimIn] = Field(default_factory=list)
    risks: list[ClaimIn] = Field(default_factory=list)
    traction: SubScoreIn = Field(default_factory=SubScoreIn)
    risk_profile: SubScoreIn = Field(default_factory=SubScoreIn)


def _claims(raw: list[ClaimIn], docs: dict[str, str], cap: int) -> list[Claim]:
    out = []
    for c in raw:
        ev = verified_evidence([e.model_dump() for e in c.evidence], docs)
        if ev:
            out.append(Claim(text=c.text, evidence=ev))
    return out[:cap]


@agent_guard("opinion")
def run(
    ctx: Any,
    *,
    company_id: str,
    name: str,
    leaf_name: str,
    taxonomy_version: int,
    bm: dict[str, Any] | None,
    comp: dict[str, Any] | None,
    research_docs: list[dict[str, Any]],
    extra_docs: list[dict[str, Any]],
) -> AgentResult:
    from sector_analyst.tools import llm

    sources = [SourceDoc.model_validate(d) for d in research_docs + extra_docs if not d.get("injection_flag")]
    docs = {s.url: s.text for s in sources}
    rub = ctx.settings.rubrics.subscores
    subs: dict[str, SubScore] = {
        "market": SubScore.model_validate((bm or {}).get("market_size") or {}),
        "model": SubScore.model_validate((bm or {}).get("sustainability") or {}),
        "capital_efficiency": SubScore.model_validate((bm or {}).get("capital_efficiency") or {}),
        "differentiation": SubScore.model_validate((comp or {}).get("differentiation") or {}),
    }
    payload = {
        "name": name,
        "leaf": leaf_name,
        "business_model": (bm or {}).get("primary_model"),
        "known_scores": {k: s.score for k, s in subs.items()},
        "competitor_domains": [c["domain"] for c in (comp or {}).get("competitors", [])],
        "rubric": {k: rub[k]["anchors"] for k in ("traction", "risk_profile")},
        "min_evidence": {k: min_evidence(ctx.settings, k) for k in ("traction", "risk_profile")},
    }
    res = llm.structured(
        ctx,
        agent="opinion_analyst",
        schema=OpinionOut,
        payload=payload,
        sources=sources,
        tier="reasoner",
        company_id=company_id,
    )
    if not res.ok or res.value is None:
        return AgentResult(status="failed", reason_codes=res.reason_codes or ["PROVIDER_FAILURE"], degraded=True)
    v = res.value
    cap = int(ctx.settings.scoring["opinion"]["max_claims_per_list"])
    subs["traction"] = ground_subscore(ctx.settings, "traction", v.traction.model_dump(), docs)
    subs["risk_profile"] = ground_subscore(ctx.settings, "risk_profile", v.risk_profile.model_dump(), docs)
    out = Opinion(
        company_id=company_id,
        taxonomy_version=taxonomy_version,
        bull_points=_claims(v.bull_points, docs, cap),
        bear_points=_claims(v.bear_points, docs, cap),
        risks=_claims(v.risks, docs, cap),
        sub_scores=subs,
        vc_score=vc_score(ctx.settings, subs),
        label=ctx.settings.guardrails.excel["opinion_label"],
    )
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output=out.model_dump(mode="json"),
        degraded=res.degraded,
        reason_codes=res.reason_codes,
        cost_usd=res.cost_usd,
        tokens=res.tokens,
    )
