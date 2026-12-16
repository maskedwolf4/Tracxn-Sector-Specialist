"""Mock LLM answers for the taxonomy agents (industry_definer, taxonomy_proposer, taxonomy_labeler, classifier).

Like the rest of the mock, it reads only the payload and the <untrusted_source> card blocks. MARKET_TERMS
stands in for a real model's world knowledge ("cloud kitchen" is food, "KYC" is banking infrastructure).
It was written from the seed market definitions, independently of the simulator's ground truth, so its
mistakes on ambiguous products (e.g. "warehouse robotics", "satellite imaging") are realistic.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from rapidfuzz import fuzz

from sector_analyst.tools.mock_llm import agent

INDUSTRY_NAMES = {
    "technology": "Technology",
    "fintech": "Financial Services",
    "healthcare": "Healthcare",
    "consumer": "Consumer",
    "industrials": "Industrials",
    "education_gov": "Education & Government",
}
MARKET_TERMS: dict[str, tuple[str, list[str]]] = {
    "technology.enterprise_software": (
        "Enterprise Software",
        [
            "analytics",
            "business intelligence",
            "forecasting",
            "dashboard",
            "crm",
            "sales",
            "payroll",
            "hr ",
            "recruiting",
            "workflow software",
        ],
    ),
    "technology.developer_tools": (
        "Developer Tools & Infrastructure",
        ["developer", "code review", "ci/cd", "database", "inference", "observability", "engineering teams"],
    ),
    "technology.ai_ml": ("AI / ML Platforms", ["machine learning platform", "llm", "foundation model"]),
    "technology.cybersecurity": ("Cybersecurity", ["security", "threat", "endpoint"]),
    "fintech.payments": ("Payments", ["payment", "card issuing", "merchants"]),
    "fintech.lending": ("Lending & Credit", ["lending", "credit", "buy now pay later", "loan"]),
    "fintech.insurance_wealth": ("Insurance & Wealth", ["insurance", "wealth", "investing"]),
    "fintech.banking_infra": ("Banking Infrastructure", ["banking", "kyc", "compliance", "accounting"]),
    "healthcare.digital_health": ("Digital Health", ["health records", "patient monitoring", "clinical"]),
    "healthcare.biotech": ("Biotech", ["drug discovery", "gene therapy", "therapeutics", "pharmaceutical"]),
    "healthcare.medtech": ("Medical Devices", ["cardiac", "surgical", "diagnostic device", "medical device"]),
    "healthcare.services": ("Healthcare Services", ["primary care", "home care", "patients"]),
    "consumer.apps_social": ("Consumer Apps & Social", ["social", "creator", "dating"]),
    "consumer.commerce": ("Commerce", ["apparel", "furniture", "resale", "direct-to-consumer", "shoppers"]),
    "consumer.food": ("Food", ["kitchen", "grocery", "restaurant", "food"]),
    "consumer.travel_mobility": ("Travel & Mobility", ["travel", "ride sharing", "vacation", "booking"]),
    "industrials.robotics_manufacturing": (
        "Robotics & Manufacturing",
        ["robotics arm", "factory", "3d printing", "manufactur", "satellite", "drone"],
    ),
    "industrials.logistics": ("Logistics", ["freight", "logistics", "warehouse", "supply chain", "shippers"]),
    "industrials.energy_climate": ("Energy & Climate", ["carbon", "battery", "solar", "energy", "utilities"]),
    "industrials.real_estate_construction": (
        "Real Estate & Construction",
        ["construction", "modular home", "property", "home buying", "real estate", "contractors", "landlords"],
    ),
    "education_gov.education": ("Education", ["tutoring", "bootcamp", "language learning", "students"]),
    "education_gov.government_defense": ("Government & Defense", ["public safety", "defense", "government"]),
}


def _field(card: str, name: str) -> str:
    m = re.search(rf"{name}: ([^|]+)", card)
    return m.group(1).strip() if m else ""


def product(card: str) -> str:
    return (_field(card, "Products").split(",")[0] or _field(card, "Summary")).strip().lower()


def market_scores(card: str) -> Counter:
    text = " ".join([_field(card, "Summary"), _field(card, "Products"), _field(card, "Model")]).lower()
    sc: Counter = Counter()
    for mid, (_, terms) in MARKET_TERMS.items():
        for t in terms:
            if t in text:
                sc[mid] += len(t) * (2 if t in product(card) else 1)
    return sc


def market_of(card: str) -> str | None:
    sc = market_scores(card)
    return max(sorted(sc), key=lambda m: sc[m]) if sc else None


def _cards(sources: list[dict[str, str]]) -> dict[str, str]:
    return {s["url"].removeprefix("card://"): s["text"] for s in sources}


@agent("industry_definer")
def _industry(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    allowed = payload.get("industry_ids", [])
    sectors: dict[str, Counter] = defaultdict(Counter)
    for card in _cards(sources).values():
        m = market_of(card)
        if m:
            sectors[m][product(card)] += 1
    out = []
    for ind in allowed:
        mk = [
            {
                "id": m,
                "name": MARKET_TERMS[m][0],
                "definition": f"Companies in {MARKET_TERMS[m][0].lower()}",
                "sectors": [p for p, _ in sectors[m].most_common(5)],
            }
            for m in sorted(sectors)
            if m.split(".")[0] == ind
        ]
        if mk:
            out.append({"id": ind, "name": INDUSTRY_NAMES.get(ind, ind), "markets": mk})
    return {"industries": out}


def _leaf(mid: str, phrase: str) -> dict[str, str]:
    sl = re.sub(r"[^a-z0-9]+", "_", phrase).strip("_")[:40]
    return {
        "id": f"{mid}.{sl}",
        "name": phrase.title(),
        "definition": f"Companies whose main product is {phrase}",
        "inclusion_rule": f"Primary product is {phrase} or a close variant",
    }


@agent("taxonomy_proposer")
def _proposer(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    imap = payload.get("industry_map", {"industries": []})
    groups: dict[str, Counter] = defaultdict(Counter)
    for card in _cards(sources).values():
        m = market_of(card)
        if m:
            groups[m][product(card)] += 1
    nodes = []
    for ind in imap.get("industries", []):
        mnodes = []
        for m in ind.get("markets", []):
            g = groups.get(m["id"])
            if not g:
                continue
            node = {"id": m["id"], "name": m["name"], "definition": m.get("definition", "")}
            multi = [p for p, n in sorted(g.items()) if n >= 2]
            if sum(g.values()) >= 4 and len(multi) >= 2:
                kids = [_leaf(m["id"], p) for p in multi][: payload.get("max_children", 12) - 1]
                if any(n < 2 for n in g.values()):
                    kids.append(
                        {
                            "id": f"{m['id']}.other",
                            "name": f"Other {m['name']}",
                            "inclusion_rule": "Fits the market but no sibling leaf",
                        }
                    )
                node["children"] = kids
            else:
                node["inclusion_rule"] = f"Any company in {m['name']}"
            mnodes.append(node)
        if mnodes:
            nodes.append({"id": ind["id"], "name": ind["name"], "children": mnodes})
    return {"nodes": nodes}


@agent("taxonomy_labeler")
def _labeler(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    allowed = payload.get("market_ids", [])
    cards = list(_cards(sources).values())
    votes = Counter(m for m in (market_of(c) for c in cards) if m in allowed)
    mid = votes.most_common(1)[0][0] if votes else (allowed[0] if allowed else "")
    phrase = Counter(product(c) for c in cards).most_common(1)[0][0] if cards else "general"
    return {"market_id": mid, **{k: v for k, v in _leaf(mid, phrase).items() if k != "id"}}


def _best(card: str, rows: list[dict[str, str]]) -> tuple[dict[str, str] | None, float]:
    p = product(card)
    scored = [(fuzz.token_set_ratio(p, f"{r['name']} {r.get('inclusion_rule', '')}".lower()), r["id"], r) for r in rows]
    if not scored:
        return None, 0.0
    s, _, r = max(scored, key=lambda x: (x[0], x[1]))
    return r, s


@agent("classifier")
def _classifier(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    cards = _cards(sources)
    card = next(iter(cards.values()), "")
    m = market_of(card)
    allowed = {r["id"] for r in payload.get("leaves", [])}
    for h in payload.get("corrections", []):  # follow a past human decision for a near-identical product
        ex = cards.get(h.get("example", "").removeprefix("card://"), "")
        if ex and h.get("leaf_id") in allowed and fuzz.token_set_ratio(product(ex), product(card)) >= 85:
            return {"leaf_id": h["leaf_id"], "confidence": 0.9, "rationale": "Matches a human-corrected company"}
    if "branches" in payload:
        rows = payload["branches"]
        hit = [r for r in rows if m and (m == r["id"] or m.startswith(r["id"] + ".") or r["id"].startswith(m))]
        pick = hit[0] if hit else _best(card, rows)[0] or rows[0]
        return {"leaf_id": pick["id"], "confidence": 0.85 if hit else 0.4, "rationale": f"Market looks like {m}"}
    rows = [r for r in payload.get("leaves", []) if r["id"] != "unclassified"]
    in_market = [r for r in rows if m and (r["id"] == m or r["id"].startswith(m + "."))]
    if not in_market and m:
        in_market = [r for r in rows if r["id"].split(".")[0] == m.split(".")[0]]
    best, score = _best(card, in_market or rows)
    if best is None:
        return {"leaf_id": "unclassified", "confidence": 0.0, "rationale": "no leaves"}
    if payload.get("second_pass"):
        conf = 0.75 if (in_market or score >= 60) else 0.45
    elif in_market and best["id"] == m:
        conf = 0.8
    else:
        conf = 0.9 if in_market and score >= 80 else 0.7 if in_market else 0.4
    alt = sorted((r for r in in_market if r["id"] != best["id"]), key=lambda r: r["id"])
    return {
        "leaf_id": best["id"],
        "alt_leaf_id": alt[0]["id"] if alt else None,
        "confidence": conf,
        "rationale": f"Product '{product(card)[:60]}' matches {best['name'][:60]}",
    }
