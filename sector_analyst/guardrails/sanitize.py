"""L6 output safety: neutralise spreadsheet formula prefixes and cap cell length."""

from __future__ import annotations

from typing import Any

from sector_analyst.config import load_settings


def sanitize_cell(value: Any) -> Any:
    """Return a value safe to write into a spreadsheet cell. Numbers and None pass through."""
    if value is None or isinstance(value, bool | int | float):
        return value
    cfg = load_settings().guardrails.excel
    text = str(value)
    if text and text[0] in cfg["sanitize_prefixes"]:
        text = cfg["sanitize_prefix_char"] + text
    return text[: cfg["max_cell_chars"]]


def is_unsafe(value: Any) -> bool:
    """True if a written cell value would be interpreted as a formula/DDE payload."""
    if not isinstance(value, str) or not value:
        return False
    return value[0] in load_settings().guardrails.excel["sanitize_prefixes"]
