"""L4 grounding: an evidence quote must appear in text we actually fetched."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from sector_analyst.config import load_settings


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").casefold()).strip()


def quote_found(quote: str, text: str, min_ratio: float | None = None) -> bool:
    ratio = load_settings().guardrails.grounding.quote_match_min_ratio if min_ratio is None else min_ratio
    q, t = _norm(quote), _norm(text)
    if len(q) < 8:  # too short to be meaningful evidence
        return False
    if q in t:
        return True
    return fuzz.partial_ratio(q, t) / 100.0 >= ratio
