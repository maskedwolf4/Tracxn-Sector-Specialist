"""Deterministic scoring: ground LLM sub-scores in fetched text, and compute the composite VC score in code.

Sub-score keys follow config/rubrics.json (`model`, `market`, ...). guardrails.scores.min_evidence_items uses
its own names for two of them, mapped by EVIDENCE_KEY.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from sector_analyst.guardrails.grounding import quote_found
from sector_analyst.models.schemas import Evidence, SubScore

EVIDENCE_KEY = {"model": "sustainability", "market": "market_size"}
INSUFFICIENT = "insufficient_data"


def min_evidence(settings: Any, key: str) -> int:
    return int(settings.guardrails.scores.min_evidence_items[EVIDENCE_KEY.get(key, key)])


def verified_evidence(raw: list[dict[str, Any]], docs: dict[str, str]) -> list[Evidence]:
    """Keep evidence whose quote appears in the text we fetched from that exact URL; dedupe by (url, quote)."""
    out: list[Evidence] = []
    seen: set[tuple[str, str]] = set()
    for e in raw or []:
        url, quote = str(e.get("url", "")), str(e.get("quote", ""))
        if url in docs and quote_found(quote, docs[url]) and (url, quote) not in seen:
            seen.add((url, quote))
            out.append(Evidence(url=url, quote=quote))
    return out


def ground_subscore(
    settings: Any,
    key: str,
    raw: dict[str, Any] | None,
    docs: dict[str, str],
    exclude_domain: str | None = None,
) -> SubScore:
    """Score survives only with >= min evidence items verified in `docs`; otherwise null (insufficient_data).

    exclude_domain: evidence from this registered domain does not count (market size must not cite the company).
    """
    from sector_analyst.tools.fetch import registered_domain

    raw = raw or {}
    ev = verified_evidence(raw.get("evidence") or [], docs)
    if exclude_domain:
        ev = [e for e in ev if registered_domain(urlparse(e.url).netloc) != exclude_domain]
    score = raw.get("score")
    need = min_evidence(settings, key)
    if not isinstance(score, int) or not 1 <= score <= 5 or len(ev) < need:
        why = raw.get("rationale") or ""
        note = f"{INSUFFICIENT}: {len(ev)}/{need} verified evidence" if score is not None else INSUFFICIENT
        return SubScore(score=None, evidence=ev, rationale=f"{note}. {why}".strip()[:400])
    return SubScore(score=score, evidence=ev, rationale=str(raw.get("rationale") or "")[:400])


def vc_score(settings: Any, subs: dict[str, SubScore | dict[str, Any] | None]) -> int | None:
    """rubrics.composite: weights renormalised over available sub-scores; None below the minimum count."""
    comp = settings.rubrics.composite
    vals = {k: (s.score if isinstance(s, SubScore) else (s or {}).get("score")) for k, s in subs.items()}
    avail = {k: v for k, v in vals.items() if v is not None and k in comp["weights"]}
    need = max(comp["min_subscores_available"], settings.guardrails.scores.min_subscores_for_composite)
    if len(avail) < need:
        return None
    w = {k: comp["weights"][k] for k in avail}
    tot = sum(w.values())
    avg = sum(avail[k] * w[k] for k in avail) / tot
    lo, hi = comp["output_range"]
    return max(lo, min(hi, round(1 + 9 * (avg - 1) / 4)))
