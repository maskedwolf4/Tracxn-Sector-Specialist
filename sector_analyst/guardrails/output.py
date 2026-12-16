"""L4 numeric and enum sanity checks applied by the validator."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sector_analyst.config import load_settings


def sane(field: str, value: Any) -> bool:
    g = load_settings().guardrails.grounding
    if value is None:
        return True
    if field == "founded_year":
        return isinstance(value, int) and g.founded_year_min <= value <= datetime.now(UTC).year
    if field == "funding_total_usd":
        return isinstance(value, int | float) and value >= g.funding_min_usd
    return True
