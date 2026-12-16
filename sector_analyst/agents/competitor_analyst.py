"""Competitor analyst (hybrid) — Competitor Analysis (AGENTS.md §3.11).

Candidates: (a) same-leaf peers from our own classification, (b) targeted competitor/alternative searches.
Deterministic checks: exclude self, domain must resolve, dedupe by registered domain, cap the count.
The LLM only writes the differentiation sub-score, which is evidence-checked like every other score.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.business_model_analyst import SubScoreIn
from sector_analyst.models.schemas import AgentResult, Competitor, CompetitorSet, SourceDoc
from sector_analyst.scoring import ground_subscore, min_evidence

# "Name (domain.tld)" as listed on comparison / alternatives pages
_LISTED = re.compile(r"([A-Z][\w.&'-]*(?: [A-Z][\w.&'-]*){0,4}) \(((?:[a-z0-9-]+\.)+[a-z]{2,})\)")


class DiffOut(BaseModel):
    differentiation: SubScoreIn = Field(default_factory=SubScoreIn)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def search_candidates(ctx: Any, company_id: str, name: str) -> tuple[list[Competitor], list[dict[str, Any]]]:
    from sector_analyst.tools import fetch, search

    sc = ctx.settings.scoring["competitor"]
    found: list[Competitor] = []
    docs: list[dict[str, Any]] = []
    for q in sc["query_variants"]:
        if ctx.budget.remaining(company_id, "search") < 1:
            break
        sr = search.search(ctx, q.format(name=name), company_id, max_results=6)
        for r in sr.results:
            if r.get("injection_flag") or len(docs) >= sc["competitor_pages"]:
                continue
            if not any(w in (r.get("title") or "").lower() for w in ("competitor", "alternative", " vs ")):
                continue
            if ctx.budget.remaining(company_id, "fetch") < 1:
                break
            fr = fetch.fetch(ctx, r["url"], company_id, snippet=r.get("snippet"))
            if not fr.ok or fr.doc is None or fr.doc.injection_flag:
                continue
            docs.append(fr.doc.model_dump(mode="json"))
            for m in _LISTED.finditer(fr.doc.text):
                found.append(Competitor(name=m.group(1).strip(), domain=m.group(2), relation="search", source=r["url"]))
    return found, docs


@agent_guard("competitors")
def run(
    ctx: Any,
    *,
    company_id: str,
    name: str,
    own_domain: str | None,
    taxonomy_version: int,
    peers: list[dict[str, Any]],
    research_docs: list[dict[str, Any]],
) -> AgentResult:
    """peers: [{name, domain, card}] from the same taxonomy leaf, most similar first."""
    from sector_analyst.tools import llm
    from sector_analyst.tools.fetch import domain_resolves, registered_domain

    sc = ctx.settings.scoring["competitor"]
    from_search, comp_docs = search_candidates(ctx, company_id, name)
    cands = [
        Competitor(name=p["name"], domain=p["domain"], relation="same_node_peer", source="taxonomy")
        for p in peers[: sc["max_same_node_peers"]]
        if p.get("domain")
    ] + from_search
    own = registered_domain(own_domain) if own_domain else None
    kept: list[Competitor] = []
    seen: set[str] = set()
    for c in cands:
        dom = registered_domain(c.domain)
        if not dom or dom == own or _norm(c.name) == _norm(name) or dom in seen:
            continue
        if not domain_resolves(ctx, dom if "." in dom else c.domain):
            ctx.event("COMPETITOR_DROPPED", f"{c.name} ({c.domain}) does not resolve", company_id=company_id)
            continue
        seen.add(dom)
        kept.append(c.model_copy(update={"domain": dom}))
        if len(kept) >= sc["max_competitors"]:
            break
    sources = [SourceDoc.model_validate(d) for d in research_docs + comp_docs if not d.get("injection_flag")]
    payload = {
        "name": name,
        "rubric": {"differentiation": ctx.settings.rubrics.subscores["differentiation"]["anchors"]},
        "min_evidence": {"differentiation": min_evidence(ctx.settings, "differentiation")},
        "competitors": [c.domain for c in kept],  # domains only: verified, not free text from pages
    }
    res = llm.structured(
        ctx,
        agent="competitor_analyst",
        schema=DiffOut,
        payload=payload,
        sources=sources,
        tier="reasoner",
        company_id=company_id,
    )
    docs = {s.url: s.text for s in sources}
    raw = res.value.differentiation.model_dump() if res.ok and res.value is not None else None
    out = CompetitorSet(
        company_id=company_id,
        taxonomy_version=taxonomy_version,
        competitors=kept,
        differentiation=ground_subscore(ctx.settings, "differentiation", raw, docs),
    )
    return AgentResult(
        status="ok_degraded" if (res.degraded or not res.ok) else "ok",
        output=out.model_dump(mode="json") | {"docs": comp_docs},
        degraded=res.degraded or not res.ok,
        reason_codes=res.reason_codes,
        cost_usd=res.cost_usd,
        tokens=res.tokens,
    )
