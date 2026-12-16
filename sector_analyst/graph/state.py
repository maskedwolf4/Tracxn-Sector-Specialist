"""LangGraph working state. One owner per key; dict keys use merge reducers (never list concatenation)."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict


def merge_dict(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, Any]:
    """Keyed merge: re-running a company (retry/resume) overwrites its entry instead of duplicating it."""
    return {**(a or {}), **(b or {})}


def union_set(a: set[str] | None, b: set[str] | None) -> set[str]:
    return set(a or set()) | set(b or set())


class GraphState(TypedDict, total=False):
    run_id: str
    input_rows: list[dict[str, Any]]  # owner: ingest
    work_ids: list[str]  # owner: ingest (companies needing the map step)
    cursor: int  # owner: shard_dispatcher
    shard: list[str]  # owner: shard_dispatcher
    aborted: str | None  # owner: shard_commit / run_quality_gate
    profiles: Annotated[dict[str, Any], merge_dict]  # owner: company (keyed by company_id)
    industry_map: dict[str, Any]  # owner: industry_definer
    taxonomy: dict[str, Any] | None  # owner: taxonomy_review (frozen, versioned)
    proposed_taxonomy: dict[str, Any] | None  # owner: taxonomy_proposer
    classifications: Annotated[dict[str, Any], merge_dict]  # owner: classifier
    bm_results: Annotated[dict[str, Any], merge_dict]  # owner: business_model
    competitor_results: Annotated[dict[str, Any], merge_dict]  # owner: competitor
    opinions: Annotated[dict[str, Any], merge_dict]  # owner: opinion
    review_feedback: list[str]  # owner: reviewer
    review_loops: int  # owner: reviewer
    review_back: bool  # owner: reviewer (stale loop-back requested)
    corrections_pending: bool  # owner: human_review / apply_corrections (sequential)
    qa: dict[str, Any]  # owner: taxonomy_qa
    degraded_flags: Annotated[set[str], union_set]
    workbook: str | None  # owner: excel_writer
