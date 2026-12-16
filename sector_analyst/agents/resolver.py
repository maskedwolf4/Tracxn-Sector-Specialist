"""Resolver (hybrid): map a company name to one official domain.

Candidates are scored deterministically (name~domain similarity, title match, content mentions, presence
across independent domains). The worker LLM only compares the top candidates. Thresholds come from
guardrails.identity; weights from config/scoring.json.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel
from rapidfuzz import fuzz

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import AgentResult, Candidate, InputRow, Resolution
from sector_analyst.tools import llm, search
from sector_analyst.tools.fetch import domain_resolves, registered_domain


class ResolverChoice(BaseModel):
    domain: str | None
    is_match: bool
    reason: str = ""


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _label(domain: str) -> str:
    return domain.split(".")[0]


def score_candidates(name: str, results: list[dict[str, Any]], weights: dict[str, float]) -> list[Candidate]:
    """Deterministic candidate scoring over search results grouped by registered domain."""
    n = _compact(name)
    by_dom: dict[str, dict[str, Any]] = {}
    for r in results:
        if r.get("injection_flag"):
            continue
        d = r["domain"]
        e = by_dom.setdefault(d, {"url": r["url"], "title": r.get("title", ""), "mentions": 0, "other_domains": set()})
        if name.lower() in (r.get("snippet", "") + " " + r.get("title", "")).lower():
            e["mentions"] += 1
    for r in results:  # independent presence: other domains whose text mentions this domain's label
        for d, e in by_dom.items():
            if r["domain"] != d and _label(d) in _compact(r.get("snippet", "") + r.get("title", "") + r["url"]):
                e["other_domains"].add(r["domain"])
    cands = []
    for d, e in by_dom.items():
        label = _compact(_label(d))
        dom_sim = (
            max(fuzz.ratio(n, label), fuzz.ratio(n, label.removeprefix("get").removeprefix("try").removeprefix("use")))
            / 100
        )
        title_head = re.split(r"[|:\-–]", e["title"])[0].strip()
        title_sim = fuzz.ratio(name.lower(), title_head.lower()) / 100
        mention = min(1.0, e["mentions"] / 2)
        presence = min(1.0, len(e["other_domains"]) / 2)
        s = (
            weights["domain_similarity"] * dom_sim
            + weights["title_match"] * title_sim
            + weights["content_mention"] * mention
            + weights["independent_presence"] * presence
        )
        cands.append(Candidate(domain=d, url=e["url"], score=round(s, 4), title=e["title"]))
    return sorted(cands, key=lambda c: (-c.score, c.domain))


@agent_guard("resolve")
def run(ctx: Any, *, row: InputRow, company_id: str, attempt: int = 0) -> AgentResult:
    g = ctx.settings.guardrails.identity
    sc = ctx.settings.scoring["resolver"]
    reasons: list[str] = []
    degraded = False
    cap: float | None = None
    hint = row.hints.get("website")
    results: list[dict[str, Any]] = []
    if hint:
        dom = registered_domain(hint)
        results.append({"url": hint, "domain": dom, "title": row.norm_name, "snippet": row.norm_name})
    variants = sc["query_variants"]
    any_ok = False
    for q in variants[attempt * 2 : attempt * 2 + 2] or variants[-2:]:
        sr = search.search(ctx, q.format(name=row.norm_name), company_id, max_results=8)
        any_ok |= sr.ok and sr.step != "website_only"
        degraded |= sr.degraded
        reasons += sr.reason_codes
        if sr.cap_confidence is not None:
            cap = sr.cap_confidence if cap is None else min(cap, sr.cap_confidence)
        results += sr.results
    if not any_ok and not hint:
        return AgentResult(
            status="failed",
            reason_codes=sorted(set(reasons) | {"PROVIDER_FAILURE"}),
            degraded=True,
            output=Resolution(domain=None, website=None).model_dump(),
        )
    cands = score_candidates(row.norm_name, results, sc["weights"])[: sc["max_candidates"]]
    if hint:
        for c in cands:
            if c.domain == registered_domain(hint):
                c.score = max(c.score, g.min_confidence_ok)  # user-provided hint counts as strong identity evidence
        cands.sort(key=lambda c: (-c.score, c.domain))
    if not cands or cands[0].score < g.min_confidence_review:
        res = Resolution(
            domain=None, website=None, candidates=cands, identity_confidence=cands[0].score if cands else 0
        )
        return AgentResult(status="unresolvable", reason_codes=["IDENTITY_NOT_FOUND"], output=res.model_dump())
    top = cands[: sc["llm_compare_top_k"]]
    choice = llm.structured(
        ctx,
        agent="resolver",
        schema=ResolverChoice,
        tier="worker",
        company_id=company_id,
        payload={
            "name": row.norm_name,
            "candidates": [
                {
                    "domain": c.domain,
                    "title": c.title,
                    "snippet": next((r.get("snippet", "") for r in results if r["domain"] == c.domain), ""),
                }
                for c in top
            ],
        },
    )
    degraded |= choice.degraded
    reasons += choice.reason_codes
    chosen = top[0]
    if choice.ok and choice.value is not None:
        v: ResolverChoice = choice.value  # type: ignore[assignment]
        picked = next((c for c in top if c.domain == v.domain), None)
        if not v.is_match or picked is None:
            res = Resolution(domain=None, website=None, candidates=cands, identity_confidence=0.0)
            return AgentResult(
                status="unresolvable",
                reason_codes=["IDENTITY_NOT_FOUND"],
                output=res.model_dump(),
                cost_usd=choice.cost_usd,
            )
        chosen = picked
    others = [c.score for c in cands if c.domain != chosen.domain]
    margin = chosen.score - max(others) if others else chosen.score
    conf = chosen.score if cap is None else min(chosen.score, cap)
    if not domain_resolves(ctx, chosen.domain):
        res = Resolution(domain=None, website=None, candidates=cands, identity_confidence=0.0)
        return AgentResult(status="unresolvable", reason_codes=["IDENTITY_NOT_FOUND"], output=res.model_dump())
    website = chosen.url if chosen.url.count("/") <= 3 else f"https://{chosen.url.split('/')[2]}/"
    res = Resolution(
        domain=chosen.domain,
        website=website,
        candidates=cands,
        identity_confidence=round(conf, 4),
        ambiguity_margin=round(margin, 4),
    )
    if conf >= g.min_confidence_ok and margin >= g.ambiguity_margin:
        status = "ok_degraded" if degraded else "ok"
    elif conf >= g.min_confidence_review:
        status = "needs_review"
        reasons.append("IDENTITY_AMBIGUOUS")
    else:
        return AgentResult(status="unresolvable", reason_codes=["IDENTITY_NOT_FOUND"], output=res.model_dump())
    return AgentResult(
        status=status,
        output=res.model_dump(),
        degraded=degraded,
        reason_codes=sorted(set(reasons)),
        cost_usd=choice.cost_usd,
        tokens=choice.tokens,
    )
