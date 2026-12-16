"""Reviewer — the "daily review with the manager" (AGENTS.md §3.13).

Deterministic layer: review-worthy reason codes, independent re-check of every score's evidence, competitor
self-references, stale analyses (classification newer than the analysis). LLM layer: a seeded sample of
companies whose summary and opinion claims are judged by a model different from the one that wrote them.
Output: review queue items (with reason codes), feedback lines and the stale company ids to recompute.
"""

from __future__ import annotations

import random
from typing import Any

from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.guardrails.grounding import quote_found
from sector_analyst.models.schemas import AgentResult, SourceDoc

REVIEW_CODES = {
    "IDENTITY_AMBIGUOUS",
    "LOW_EVIDENCE",
    "UNGROUNDED_FIELD",
    "LOW_CLASSIFICATION_CONFIDENCE",
    "OUTLIER_IN_NODE",
    "INJECTION_DETECTED",
    "PROVIDER_FAILURE",
    "BUDGET_EXCEEDED",
}
SUB_STAGES = {
    "business_model": ("sustainability", "market_size", "capital_efficiency"),
    "competitors": ("differentiation",),
    "opinion": ("traction", "risk_profile"),
}


class Verdict(BaseModel):
    item_id: str
    grounded: bool
    reason: str = Field(default="", max_length=200)


class JudgeOut(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)


def judge_model(ctx: Any) -> str:
    """models.json judge.selection_rule: first candidate that differs from the generator (reasoner) model."""
    gen = ctx.settings.models.tiers["reasoner"].model
    cands = ctx.settings.models.tiers["judge"].candidates or []
    return next((m for m in cands if m != gen), cands[0])


def _item(cid: str, field: str, detail: str, code: str) -> dict[str, Any]:
    return {"company_id": cid, "field": field, "reason_code": code, "detail": detail[:300]}


def _docs(ctx: Any, cid: str, research: list[dict[str, Any]], comp: dict | None, leaf: str | None) -> dict[str, str]:
    from sector_analyst.store.taxonomy import RUN_KEY

    docs = {d["url"]: d["text"] for d in research if not d.get("injection_flag")}
    docs |= {d["url"]: d["text"] for d in (comp or {}).get("docs", [])}
    if leaf:
        docs |= {d["url"]: d["text"] for d in ctx.ledger.get_output(ctx.run_id, RUN_KEY, f"market_docs:{leaf}") or []}
    return docs


def _judge(ctx: Any, cid: str, profile: dict | None, op: dict | None, docs: dict[str, str]) -> list[dict]:
    from sector_analyst.tools import llm

    items = []
    summ = (profile or {}).get("summary") or {}
    if summ.get("value"):
        items.append({"item_id": "summary", "claim": summ["value"], "evidence": summ.get("evidence", [])[:2]})
    for key in ("bull_points", "bear_points", "risks"):
        for i, c in enumerate((op or {}).get(key, [])):
            items.append({"item_id": f"{key}.{i}", "claim": c["text"], "evidence": c["evidence"][:2]})
    if not items:
        return []
    urls = {e["url"] for it in items for e in it["evidence"]}
    sources = [SourceDoc(url=u, domain="", text=docs[u]) for u in sorted(urls) if u in docs]
    payload = {
        "items": [{"item_id": it["item_id"], "evidence_urls": [e["url"] for e in it["evidence"]]} for it in items]
    }
    claims = [SourceDoc(url=f"claim://{it['item_id']}", domain="", text=it["claim"]) for it in items]
    res = llm.structured(
        ctx,
        agent="reviewer",
        schema=JudgeOut,
        payload=payload,
        sources=claims + sources,  # claims are model output over web text: untrusted too
        tier="judge",
        model=judge_model(ctx),
        company_id=cid,
    )
    if not res.ok or res.value is None:
        return [_item(cid, "judge", "judge unavailable", "PROVIDER_FAILURE")]
    return [
        _item(cid, v.item_id, f"judge: {v.reason}", "UNGROUNDED_FIELD") for v in res.value.verdicts if not v.grounded
    ]


@agent_guard("reviewer")
def run(ctx: Any, *, loops: int) -> AgentResult:
    led, rid = ctx.ledger, ctx.run_id
    cls = {c: v["output"] for c, v in led.outputs(rid, "classify").items() if v.get("output")}
    stage_out = {s: led.outputs(rid, s) for s in ("business_model", "competitors", "opinion")}
    profiles = {c: v["output"] for c, v in led.outputs(rid, "profile").items()}
    research = {c: (v["output"] or {}).get("docs", []) for c, v in led.outputs(rid, "research").items()}
    resolve = {c: (v["output"] or {}).get("domain") for c, v in led.outputs(rid, "resolve").items()}
    need = ctx.settings.guardrails.scores.min_evidence_items
    queue: list[dict[str, Any]] = []
    stale: list[str] = []
    for c in led.companies(rid):
        cid = c["company_id"]
        for code in sorted(set(c["reason_codes"]) & REVIEW_CODES):
            queue.append(_item(cid, "status", f"{c['status']}: {code}", code))
        if cid not in cls:
            continue
        ver = int(cls[cid].get("taxonomy_version") or 0)
        outs = {s: (stage_out[s].get(cid) or {}) for s in stage_out}
        if any(not o or int(o.get("taxonomy_version") or 0) < ver for o in outs.values()):
            stale.append(cid)
            continue
        comp = outs["competitors"].get("output")
        docs = _docs(ctx, cid, research.get(cid, []), comp, cls[cid].get("leaf_id"))
        for stage, keys in SUB_STAGES.items():
            o = outs[stage].get("output") or {}
            src = o.get("sub_scores", {}) if stage == "opinion" else o
            for k in keys:
                sc = src.get(k) or {}
                if sc.get("score") is None:
                    continue
                good = [
                    e for e in sc.get("evidence", []) if e["url"] in docs and quote_found(e["quote"], docs[e["url"]])
                ]
                if len(good) < need[k]:
                    queue.append(
                        _item(
                            cid,
                            k,
                            f"score {sc['score']} has {len(good)}/{need[k]} verified evidence",
                            "UNGROUNDED_FIELD",
                        )
                    )
        for x in (comp or {}).get("competitors", []):
            if resolve.get(cid) and x["domain"] == resolve[cid]:
                queue.append(_item(cid, "competitors", f"lists itself ({x['domain']})", "UNGROUNDED_FIELD"))
    judged = sorted(c for c in cls if c not in stale and (stage_out["opinion"].get(c) or {}).get("output"))
    k = min(len(judged), int(ctx.settings.scoring["reviewer"]["judge_sample_size"]))
    sample = random.Random(ctx.settings.guardrails.scale["random_seed"]).sample(judged, k)
    for cid in sorted(sample):
        op = stage_out["opinion"][cid]["output"]
        comp = (stage_out["competitors"].get(cid) or {}).get("output")
        docs = _docs(ctx, cid, research.get(cid, []), comp, cls[cid].get("leaf_id"))
        queue += _judge(ctx, cid, profiles.get(cid), op, docs)
    feedback = [
        f"{len(queue)} review items; {len(stale)} stale analyses; judge sampled {k} companies with {judge_model(ctx)}",
        *sorted(
            {f"{q['reason_code']}: {sum(1 for x in queue if x['reason_code'] == q['reason_code'])}" for q in queue}
        ),
    ]
    return AgentResult(
        status="needs_review" if queue else "ok",
        output={"queue": queue, "feedback": feedback, "stale": stale, "loops": loops, "judged": sorted(sample)},
    )
