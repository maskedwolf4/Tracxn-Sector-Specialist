"""Validator (deterministic first): grounding, sanity, independence, confidence formula, outcome.

Ungrounded fields become null. `inferred` is allowed only for grounding.inferable_fields.
Confidence = weighted identity + grounded-field coverage + source independence (weights in guardrails.json).
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from sector_analyst.agents.base import agent_guard
from sector_analyst.guardrails.grounding import quote_found
from sector_analyst.guardrails.output import sane
from sector_analyst.models.schemas import PROFILE_FIELDS, AgentResult, CompanyProfile, Evidence, InputRow, now
from sector_analyst.tools.fetch import registered_domain

CARD_MAX_CHARS = 480  # ~120 tokens


def make_card(p: CompanyProfile) -> str:
    """Compressed card for global steps: name, summary, products, customer type, model, HQ."""
    parts = [f"Name: {p.canonical_name.value or p.input_name}"]
    if p.summary.value:
        parts.append(f"Summary: {p.summary.value}")
    if p.products.value:
        parts.append("Products: " + ", ".join(p.products.value))
    if p.customer_type.value:
        parts.append(f"Customers: {p.customer_type.value}")
    if p.revenue_model.value:
        parts.append(f"Model: {p.revenue_model.value}")
    if p.hq_country.value:
        parts.append(f"HQ: {p.hq_country.value}")
    return " | ".join(parts)[:CARD_MAX_CHARS]


def ground_fields(raw: dict[str, Any], docs: list[dict[str, Any]], inferable: list[str]) -> tuple[dict, list[str]]:
    """Return (fields, ungrounded_field_names). Evidence must quote a document we fetched."""
    texts = {d["url"]: d["text"] for d in docs if not d.get("injection_flag")}
    fetched_at = {d["url"]: d.get("retrieved_at") for d in docs}
    out: dict[str, Any] = {}
    bad: list[str] = []
    for f in PROFILE_FIELDS:
        g = raw.get(f) or {}
        val, status, ev = g.get("value"), g.get("status", "unknown"), g.get("evidence") or []
        empty = val in (None, "", [])
        ok = (
            not empty
            and status in ("grounded", "inferred")
            and ev
            and all(e.get("url") in texts and quote_found(e.get("quote", ""), texts[e["url"]]) for e in ev)
            and (status == "grounded" or f in inferable)
            and sane(f, val)
        )
        if ok:
            out[f] = {
                "value": val,
                "status": status,
                "evidence": [
                    Evidence(url=e["url"], quote=e["quote"], retrieved_at=fetched_at.get(e["url"]) or now()) for e in ev
                ],
            }
        else:
            out[f] = {"value": None, "status": "unknown", "evidence": []}
            if not empty:
                bad.append(f)
    return out, bad


@agent_guard("validate")
def run(
    ctx: Any,
    *,
    row: InputRow,
    company_id: str,
    resolution: dict[str, Any],
    docs: list[dict[str, Any]],
    raw_profile: dict[str, Any],
    cap_confidence: float | None = None,
) -> AgentResult:
    gcfg = ctx.settings.guardrails.grounding
    fields, ungrounded = ground_fields(raw_profile, docs, gcfg.inferable_fields)
    reasons = ["UNGROUNDED_FIELD"] if ungrounded else []
    if ungrounded:
        ctx.event("UNGROUNDED_FIELD", ",".join(ungrounded), company_id=company_id, stage="validate")
    try:
        profile = CompanyProfile(company_id=company_id, input_name=row.norm_name, **fields)
    except ValidationError as e:  # enum/type mismatch from the model: null those fields
        bad = {err["loc"][0] for err in e.errors()}
        for f in bad:
            fields[f] = {"value": None, "status": "unknown", "evidence": []}
        reasons.append("UNGROUNDED_FIELD")
        profile = CompanyProfile(company_id=company_id, input_name=row.norm_name, **fields)
    used = [d for d in docs if not d.get("injection_flag")]
    ev_domains = {registered_domain(e.url) for f in PROFILE_FIELDS for e in getattr(profile, f).evidence}
    independent = len(ev_domains | {d["domain"] for d in used if d.get("kind") == "page"})
    grounded = sum(1 for f in PROFILE_FIELDS if getattr(profile, f).value not in (None, [], ""))
    w = gcfg.confidence_weights
    conf = (
        w["identity"] * float(resolution.get("identity_confidence") or 0)
        + w["grounded_field_coverage"] * grounded / len(PROFILE_FIELDS)
        + w["source_independence"] * min(1.0, independent / gcfg.min_independent_domains)
    )
    if cap_confidence is not None:
        conf = min(conf, cap_confidence)
    profile.identity_confidence = float(resolution.get("identity_confidence") or 0)
    profile.confidence = round(conf, 4)
    profile.sources = [d["url"] for d in used]
    profile.card = make_card(profile)
    if independent < gcfg.min_independent_domains:
        reasons.append("LOW_EVIDENCE")
    status = "ok" if conf >= gcfg.min_confidence_ok and grounded > 0 else "needs_review"
    if status == "needs_review" and "LOW_EVIDENCE" not in reasons:
        reasons.append("LOW_EVIDENCE")
    return AgentResult(
        status=status,
        output=profile.model_dump(mode="json"),
        reason_codes=sorted(set(reasons)),
        evidence_refs=profile.sources,
    )
