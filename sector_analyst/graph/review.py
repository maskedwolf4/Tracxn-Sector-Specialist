"""Review phase: reviewer -> (stale loop-back | human_review) -> (apply_corrections loop | excel_writer).

reviewer owns review_feedback / review_loops; human_review owns corrections_pending. Loop-back to
analysis_start recomputes only stale analyses (input hashes include the classification version), at most
guardrails.loops.max_reviewer_loops times. Human corrections re-enter at classifier via apply_corrections.
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from sector_analyst.agents import reviewer
from sector_analyst.graph.reduce_taxonomy import with_corrections
from sector_analyst.graph.state import GraphState
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.store.taxonomy import RUN_KEY


def make_nodes(ctx: Any) -> dict[str, Any]:
    def reviewer_node(state: GraphState) -> dict[str, Any]:
        loops = int(state.get("review_loops") or 0)
        r = reviewer.run(ctx, loops=loops)
        out = r.output or {"queue": [], "feedback": ["reviewer failed (see events)"], "stale": []}
        ctx.ledger.put_output(ctx.run_id, RUN_KEY, "review_queue", str(loops), out)
        back = bool(out["stale"]) and loops < ctx.settings.guardrails.loops["max_reviewer_loops"]
        if back:
            ctx.event("REVIEW_LOOPBACK", f"{len(out['stale'])} stale analyses", stage="reviewer")
        return {"review_feedback": out["feedback"], "review_loops": loops + int(back), "review_back": back}

    def after_reviewer(state: GraphState) -> str:
        return "analysis_start" if state.get("review_back") else "human_review"

    def human_node(state: GraphState) -> dict[str, Any]:
        if not ctx.extras.get("review_queue"):
            return {"corrections_pending": False}
        queue = (ctx.ledger.get_output(ctx.run_id, RUN_KEY, "review_queue") or {}).get("queue", [])
        decision = interrupt({"kind": "review_queue", "run_id": ctx.run_id, "queue": queue})
        entries = (decision or {}).get("corrections", []) if isinstance(decision, dict) else []
        added = ctx.corrections.add(entries) if ctx.corrections is not None and entries else []
        if added:
            ctx.event("CORRECTIONS_ADDED", f"{len(added)} corrections", stage="human_review")
        return {"corrections_pending": bool(added)}

    def after_human(state: GraphState) -> str:
        return "apply_corrections" if state.get("corrections_pending") else "excel_writer"

    def apply_node(state: GraphState) -> dict[str, Any]:
        tax = tax_store.latest(ctx)
        if tax is None:
            return {}
        return {"taxonomy": with_corrections(ctx, tax).model_dump(mode="json"), "corrections_pending": False}

    return {
        "reviewer": reviewer_node,
        "human_review": human_node,
        "apply_corrections": apply_node,
        "_after_reviewer": after_reviewer,
        "_after_human": after_human,
    }


def add_to_graph(g: Any, ctx: Any) -> None:
    n = make_nodes(ctx)
    for name in ("reviewer", "human_review", "apply_corrections"):
        g.add_node(name, n[name])
    g.add_conditional_edges(
        "reviewer", n["_after_reviewer"], {"analysis_start": "analysis_start", "human_review": "human_review"}
    )
    g.add_conditional_edges(
        "human_review", n["_after_human"], {"apply_corrections": "apply_corrections", "excel_writer": "excel_writer"}
    )
    g.add_edge("apply_corrections", "classifier")
