"""L1 input guardrails: file checks, name normalisation, garbage/duplicate detection.

Input names are untrusted: they are normalised, length-capped, scanned for injection
phrases (kept as data, row flagged) and never interpreted.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from rapidfuzz import fuzz, process

from sector_analyst.config import load_settings
from sector_analyst.guardrails.injection import scan
from sector_analyst.models.schemas import InputRow
from sector_analyst.tools import excel_io

_GARBAGE = {"", "n/a", "na", "none", "null", "nil", "-", "--", "tbd", "unknown", "test"}
_LEGAL = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|co|gmbh|pvt|plc|sa)\b\.?", re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁤﻿]")
_COUNTRY = re.compile(r"^[A-Za-z][A-Za-z .'-]{1,55}$")


class InputFileError(ValueError):
    pass


def normalize_name(raw: Any) -> str:
    cfg = load_settings().guardrails.input
    text = "" if raw is None else str(raw)
    text = unicodedata.normalize(cfg.normalize_unicode, text)
    if cfg.strip_control_chars:
        text = _CTRL.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def invalid_reason(norm: str) -> str | None:
    cfg = load_settings().guardrails.input
    if norm.casefold() in _GARBAGE:
        return "empty_or_placeholder"
    if not any(ch.isalpha() for ch in norm):
        return "no_letters"
    if len(norm) > cfg.max_name_length:
        return "too_long"
    return None


def dedupe_key(norm: str) -> str:
    return re.sub(r"[^\w]+", " ", _LEGAL.sub(" ", norm.casefold())).strip()


def company_id(norm: str, website: str | None = None) -> str:
    base = dedupe_key(norm) + "|" + (website or "").lower()
    return hashlib.sha1(base.encode()).hexdigest()[:12]


def _clean_hint(kind: str, value: Any) -> str | None:
    v = normalize_name(value)
    if not v:
        return None
    if kind == "website":
        url = v if "://" in v else f"https://{v}"
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.hostname and "." in parts.hostname:
            return url
        return None
    if kind == "country":
        return v if _COUNTRY.match(v) else None
    return None


def check_file(path: str | Path) -> None:
    cfg = load_settings().guardrails.input
    p = Path(path)
    if p.suffix.lower() not in cfg.allowed_extensions:
        raise InputFileError(f"file type {p.suffix!r} not allowed")
    if not p.exists():
        raise InputFileError(f"file not found: {p}")
    if p.stat().st_size > cfg.max_file_mb * 1024 * 1024:
        raise InputFileError(f"file larger than {cfg.max_file_mb} MB")


def _pick(columns: list[str], candidates: list[str]) -> str | None:
    lower = {c.strip().lower(): c for c in columns if isinstance(c, str)}
    return next((lower[c] for c in candidates if c in lower), None)


def read_input(path: str | Path, max_rows: int | None = None) -> list[InputRow]:
    """Read an xlsx/csv into validated, deduplicated InputRows. Every row is kept (never dropped)."""
    cfg = load_settings().guardrails
    check_file(path)
    header, rows = excel_io.read_table(path)
    name_col = _pick(header, cfg.input.name_column_candidates) or (header[0] if header else None)
    if name_col is None:
        raise InputFileError("no columns found")
    limit = min(max_rows or cfg.input.max_rows_default, cfg.input.max_rows_hard)
    if len(rows) > limit:
        raise InputFileError(f"{len(rows)} rows exceeds the limit of {limit}")
    hint_cols = {k: _pick(header, v) for k, v in cfg.input.hint_columns.items()}
    out: list[InputRow] = []
    for i, rec in enumerate(rows):
        norm = normalize_name(rec.get(name_col))
        hints = {k: h for k, col in hint_cols.items() if col and (h := _clean_hint(k, rec.get(col)))}
        reason = invalid_reason(norm)
        cid = company_id(norm, hints.get("website")) if not reason else f"invalid-{i}"
        row = InputRow(
            company_id=cid, row_index=i, raw_name=str(rec.get(name_col) or ""), norm_name=norm[:500], hints=hints
        )
        if reason:
            row.status, row.reason_codes, row.flags = "skipped_invalid", ["INVALID_INPUT"], [reason]
        elif scan(norm):
            row.flags.append("injection_in_name")
            row.reason_codes.append("INJECTION_DETECTED")
        out.append(row)
    return dedupe(out)


_DESCRIPTORS = {
    "labs",
    "lab",
    "technologies",
    "technology",
    "tech",
    "ai",
    "hq",
    "health",
    "pay",
    "robotics",
    "software",
    "systems",
    "group",
    "holdings",
    "solutions",
    "analytics",
    "app",
    "studio",
    "io",
}


def split_key(key: str) -> tuple[str, frozenset[str]]:
    """(distinctive core, descriptor words). Fuzzy matching applies to the core within equal descriptors."""
    words = key.split()
    core = " ".join(w for w in words if w not in _DESCRIPTORS) or key
    return core, frozenset(w for w in words if w in _DESCRIPTORS)


def dedupe(rows: list[InputRow]) -> list[InputRow]:
    """Fuzzy duplicates keep the first row; others link to it.

    'X' vs 'X Inc' and case/whitespace variants are duplicates. The fuzzy ratio (dedupe.fuzzy_threshold) is
    computed on the distinctive core name among rows with the same descriptor words, so shared words like
    'Robotics' do not make 'Verium Robotics' a duplicate of 'Vexium Robotics'.
    """
    threshold = load_settings().guardrails.dedupe["fuzzy_threshold"] * 100
    kept: dict[frozenset[str], tuple[list[str], list[str]]] = {}
    for row in rows:
        if row.status:
            continue
        core, desc = split_key(dedupe_key(row.norm_name))
        cores, ids = kept.setdefault(desc, ([], []))
        match = process.extractOne(core, cores, scorer=fuzz.ratio, score_cutoff=threshold) if cores else None
        if match is not None:
            orig = ids[match[2]]
            row.status, row.duplicate_of = "skipped_invalid", orig
            row.reason_codes = sorted(set(row.reason_codes) | {"DUPLICATE_INPUT"})
            row.company_id = f"{orig}-dup{row.row_index}"
            continue
        cores.append(core)
        ids.append(row.company_id)
    return rows
