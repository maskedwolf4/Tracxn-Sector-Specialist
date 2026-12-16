"""Mock LLM answers for business_model_analyst, competitor_analyst and opinion_analyst.

Rule-based over the <untrusted_source> blocks only: every score it returns quotes a sentence from a source,
and it returns null when it finds nothing — so the code-side grounding and insufficient_data paths are
exercised the same way a real model's output would be. It sometimes over-claims (a score with one quote
where two are required) so the evidence minimums in scoring.py have work to do.
"""

from __future__ import annotations

import re
from typing import Any

from sector_analyst.tools.mock_llm import _find, agent

MODEL_RULES = [  # (pattern in "makes money through ...", enum, capital efficiency 1-5)
    (r"usage-based", "usage_based_api", 5),
    (r"saas|data subscriptions", "saas", 5),
    (r"take rate|transaction fees", "payments_take_rate", 4),
    (r"interest income", "lending_spread", 2),
    (r"commission|booking", "marketplace", 4),
    (r"advertising", "ads", 4),
    (r"consumer subscriptions|memberships", "subscription_consumer", 4),
    (r"device sales|leasing", "hardware", 2),
    (r"licensing|milestone", "deep_tech_rd", 1),
    (r"product sales", "d2c_ecommerce", 3),
    (r"government contracts|per-visit", "b2b_services", 3),
    (r"premiums", "other", 3),
    (r"carbon credits", "deep_tech_rd", 1),
]
SUSTAIN = {
    "saas": 4,
    "usage_based_api": 4,
    "subscription_consumer": 3,
    "marketplace": 3,
    "payments_take_rate": 4,
    "lending_spread": 3,
    "ads": 2,
    "hardware": 2,
    "deep_tech_rd": 2,
    "d2c_ecommerce": 2,
    "b2b_services": 3,
    "other": 3,
    "unknown": 1,
}


def _ev(hit: tuple[Any, str, str] | None) -> list[dict[str, str]]:
    return [{"url": hit[2], "quote": hit[1]}] if hit else []


def _null(why: str = "insufficient_data") -> dict[str, Any]:
    return {"score": None, "evidence": [], "rationale": why}


def _company(sources: list[dict[str, str]], name: str) -> list[dict[str, str]]:
    return [s for s in sources if name.lower() in s["text"].lower()]


@agent("business_model_analyst")
def _bm(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    name = payload.get("name") or ""
    own = _company(sources, name)
    hit = _find(own, r"makes money through (?P<m>.+?)\.$")
    bm, cap = "unknown", None
    if hit:
        for pat, enum, ce in MODEL_RULES:
            if re.search(pat, hit[0]["m"], re.IGNORECASE):
                bm, cap = enum, ce
                break
    support = _find(own, r"(pricing: plans start|Customers include|raised \$)")
    sus_ev = _ev(hit) + _ev(support)
    sustain = {"score": SUSTAIN[bm], "evidence": sus_ev, "rationale": f"{bm} revenue model"} if hit else _null()
    m = _find(sources, r"market was valued at \$(?P<b>[\d.]+) billion")
    if m:
        b = float(m[0]["b"])
        size = 1 if b < 0.5 else 2 if b < 2 else 3 if b < 10 else 4 if b < 50 else 5
        market = {"score": size, "evidence": _ev(m), "rationale": f"cited market size ${b}B"}
    else:
        market = _null("insufficient_data: no market size source")
    capital = {"score": cap, "evidence": _ev(hit), "rationale": f"{bm} capital needs"} if cap else _null()
    return {
        "primary_model": bm,
        "secondary_model": None,
        "sustainability": sustain,
        "market_size": market,
        "capital_efficiency": capital,
    }


@agent("competitor_analyst")
def _comp(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    name = payload.get("name") or ""
    own = _company(sources, name)
    if hit := _find(own, r"^Unlike legacy tools, .+ uses proprietary data"):
        return {"differentiation": {"score": 4, "evidence": _ev(hit), "rationale": "proprietary data advantage"}}
    if payload.get("competitors") and (hit := _find(own, r"^.+ is (an?|the) .+ for .+\.$")):
        return {"differentiation": {"score": 2, "evidence": _ev(hit), "rationale": "positioning similar to peers"}}
    return {"differentiation": _null()}


@agent("opinion_analyst")
def _opinion(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    name = payload.get("name") or ""
    own = _company(sources, name)
    funding = _find(own, r"raised \$(?P<a>[\d.]+) million")
    acquired = _find(own, r"(was acquired by|has acquired|acquires)")
    dead = _find(own, r"shut down operations")
    public = _find(own, r"publicly traded")
    diff = _find(own, r"^Unlike legacy tools")
    crowded = _find(sources, r"^Companies competing with")
    bull, bear, risks = [], [], []
    if funding:
        bull.append({"text": f"Raised ${funding[0]['a']}M from institutional investors", "evidence": _ev(funding)})
    if diff:
        bull.append({"text": "Claims a proprietary data advantage", "evidence": _ev(diff)})
    if public:
        bull.append({"text": "Publicly traded", "evidence": _ev(public)})
    if crowded:
        bear.append({"text": "Operates in a market with several named competitors", "evidence": _ev(crowded)})
    if dead:
        risks.append({"text": "Company has shut down operations", "evidence": _ev(dead)})
    if acquired:
        risks.append({"text": "Acquired; no longer independent", "evidence": _ev(acquired)})
    bear.append({"text": "Unverified claim with no source"})  # dropped by code: no evidence
    if dead:
        traction = {"score": 1, "evidence": _ev(dead), "rationale": "shut down"}
    elif public:
        traction = {"score": 5, "evidence": _ev(public), "rationale": "public company"}
    elif funding:
        a = float(funding[0]["a"])
        traction = {"score": 4 if a >= 20 else 3, "evidence": _ev(funding), "rationale": f"${a}M raised"}
    elif acquired:
        traction = {"score": 3, "evidence": _ev(acquired), "rationale": "acquired"}
    else:
        traction = _null()
    if dead:
        risk = {"score": 1, "evidence": _ev(dead), "rationale": "inactive"}
    elif acquired or public:
        risk = {"score": 4, "evidence": _ev(acquired or public), "rationale": "exit reduces risk"}
    elif funding and crowded:
        risk = {"score": 3, "evidence": _ev(funding) + _ev(crowded), "rationale": "typical early-stage risks"}
    else:
        risk = _null()
    return {"bull_points": bull, "bear_points": bear, "risks": risks, "traction": traction, "risk_profile": risk}


@agent("reviewer")
def _reviewer(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    """Grounded when every cited source was provided and its text supports the claim (number or wording match)."""
    from rapidfuzz import fuzz

    claims = {s["url"].removeprefix("claim://"): s["text"] for s in sources if s["url"].startswith("claim://")}
    texts = {s["url"]: s["text"] for s in sources if not s["url"].startswith("claim://")}
    out = []
    for it in payload.get("items", []):
        claim = claims.get(it["item_id"], "")
        cited = [texts[u] for u in it.get("evidence_urls", []) if u in texts]
        nums = re.findall(r"\d+(?:\.\d+)?", claim)
        ok = bool(cited) and any(
            (nums and all(n in t for n in nums)) or fuzz.token_set_ratio(claim.lower(), t.lower()) >= 40 for t in cited
        )
        out.append({"item_id": it["item_id"], "grounded": ok, "reason": "" if ok else "cited text does not say this"})
    return {"verdicts": out}
