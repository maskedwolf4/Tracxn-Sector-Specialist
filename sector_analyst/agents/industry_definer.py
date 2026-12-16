"""Industry definer (LLM, reasoner) — Industry Definition (AGENTS.md §3.6).

Industry -> Markets -> Sectors over the batch. Above single_pass_max_companies it reads cluster medoids,
not every card. Fallback: config/taxonomy_seed.json (degraded).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.taxonomy_proposer import allowed_top_ids, card_docs, cluster_cards, seed_nodes
from sector_analyst.models.schemas import AgentResult


class MarketIn(BaseModel):
    id: str
    name: str = Field(max_length=120)
    definition: str = Field(default="", max_length=400)
    sectors: list[str] = Field(default_factory=list)


class IndustryIn(BaseModel):
    id: str
    name: str = Field(max_length=120)
    definition: str = Field(default="", max_length=400)
    markets: list[MarketIn] = Field(default_factory=list)


class IndustryMap(BaseModel):
    industries: list[IndustryIn]


def seed_map(ctx: Any) -> dict[str, Any]:
    allowed = set(allowed_top_ids(ctx))
    return {
        "industries": [
            {
                "id": n["id"],
                "name": n["name"],
                "definition": n.get("definition", ""),
                "markets": [
                    {"id": c["id"], "name": c["name"], "definition": c.get("definition", ""), "sectors": []}
                    for c in n.get("children", [])
                ],
            }
            for n in seed_nodes(ctx)
            if n["id"] in allowed
        ]
    }


def clean_map(ctx: Any, m: IndustryMap) -> dict[str, Any]:
    """Keep only allowed industries and markets whose id extends their industry id."""
    allowed = set(allowed_top_ids(ctx))
    out = []
    for ind in m.industries:
        if ind.id not in allowed:
            continue
        mk = [x.model_dump() for x in ind.markets if x.id.startswith(ind.id + ".") and x.id.count(".") == 1]
        if mk:
            out.append({**ind.model_dump(exclude={"markets"}), "markets": mk})
    return {"industries": out}


@agent_guard("industry")
def run(ctx: Any, *, cards: dict[str, str]) -> AgentResult:
    from sector_analyst.tools import llm

    ids = sorted(cards)
    if len(ids) > ctx.settings.guardrails.taxonomy["single_pass_max_companies"]:
        ids = sorted({i for med in cluster_cards(ctx, ids, cards)["medoids"].values() for i in med})
    res = llm.structured(
        ctx,
        agent="industry_definer",
        schema=IndustryMap,
        payload={"industry_ids": allowed_top_ids(ctx)},
        sources=card_docs(cards, ids),
        tier="reasoner",
    )
    imap = clean_map(ctx, res.value) if res.ok and res.value is not None else {"industries": []}
    if not imap["industries"]:
        ctx.event("DEGRADED_FALLBACK", "industry map from seed taxonomy", stage="industry", level="warning")
        return AgentResult(
            status="ok_degraded",
            output={**seed_map(ctx), "source": "seed"},
            degraded=True,
            reason_codes=sorted(set(res.reason_codes) | {"DEGRADED_FALLBACK"}),
            cost_usd=res.cost_usd,
        )
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output={**imap, "source": "llm"},
        degraded=res.degraded,
        reason_codes=res.reason_codes,
        cost_usd=res.cost_usd,
    )
