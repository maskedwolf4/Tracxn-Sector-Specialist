"""Profiler (LLM, worker tier): structured profile with verbatim evidence per field (Market Definition input)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, create_model

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import PROFILE_FIELDS, AgentResult, InputRow, SourceDoc


class EvidenceIn(BaseModel):
    url: str
    quote: str = Field(max_length=600)


class FieldIn(BaseModel):
    value: Any = None
    status: str = "unknown"
    evidence: list[EvidenceIn] = Field(default_factory=list)


ProfilerOutput = create_model(
    "ProfilerOutput", **{f: (FieldIn, Field(default_factory=FieldIn)) for f in PROFILE_FIELDS}
)


@agent_guard("profile")
def run(
    ctx: Any, *, row: InputRow, company_id: str, resolution: dict[str, Any], docs: list[dict[str, Any]]
) -> AgentResult:
    from sector_analyst.tools import llm

    sources = [SourceDoc.model_validate(d) for d in docs if not d.get("injection_flag")]
    payload = {
        "name": row.norm_name,
        "website": resolution.get("website"),
        "inferable_fields": ctx.settings.guardrails.grounding.inferable_fields,
        "fields": PROFILE_FIELDS,
    }
    res = llm.structured(
        ctx,
        agent="profiler",
        schema=ProfilerOutput,
        payload=payload,
        sources=sources,
        tier="worker",
        company_id=company_id,
    )
    if not res.ok or res.value is None:
        return AgentResult(
            status="failed",
            reason_codes=res.reason_codes or ["PROVIDER_FAILURE"],
            degraded=True,
            cost_usd=res.cost_usd,
            tokens=res.tokens,
        )
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output=res.value.model_dump(mode="json"),
        degraded=res.degraded,
        reason_codes=res.reason_codes,
        cost_usd=res.cost_usd,
        tokens=res.tokens,
    )
