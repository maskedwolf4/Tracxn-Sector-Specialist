"""Reduce phase, part 1: industry_definer -> taxonomy_proposer -> taxonomy_review -> classifier <-> taxonomy_qa.

State ownership: industry_map (industry_definer), proposed_taxonomy (taxonomy_proposer), classifications
(classifier), qa (taxonomy_qa). `taxonomy` is written by taxonomy_review (first freeze) and by taxonomy_qa
(refined version); the two are sequential nodes, never parallel.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from langgraph.types import interrupt

from sector_analyst.agents import classifier, industry_definer, taxonomy_proposer, taxonomy_qa
from sector_analyst.agents.industry_definer import seed_map
from sector_analyst.agents.taxonomy_proposer import seed_nodes, validate_tree, with_unclassified
from sector_analyst.graph.state import GraphState
from sector_analyst.models.schemas import FrozenTaxonomy
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.store.taxonomy import RUN_KEY

USABLE = {"ok", "ok_degraded", "needs_review"}


def collect_cards(ctx: Any) -> dict[str, str]:
    """Cards of companies with a usable profile (sorted by id downstream for row-order independence)."""
    status = {c["company_id"]: c["status"] for c in ctx.ledger.companies(ctx.run_id)}
    out = {}
    for cid, v in ctx.ledger.outputs(ctx.run_id, "profile").items():
        card = (v.get("output") or {}).get("card")
        if card and status.get(cid) in USABLE:
            out[cid] = card
    return out


def _h(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def with_corrections(ctx: Any, tax: FrozenTaxonomy) -> FrozenTaxonomy:
    """Apply human node corrections (rename / merge); a change freezes a new version (idempotent on resume)."""
    if ctx.corrections is None:
        return tax
    nodes, applied = ctx.corrections.apply_nodes([n.model_dump() for n in tax.nodes])
    if not applied:
        return tax
    if problems := validate_tree(ctx, nodes):
        ctx.event("CORRECTION_REJECTED", "; ".join(problems[:5]), stage="taxonomy", level="warning")
        return tax
    new = tax_store.freeze(ctx, nodes, "correction", tax.degraded)
    if new.version != tax.version:
        ctx.event("CORRECTION_APPLIED", "; ".join(applied)[:2000], stage="taxonomy")
    return new


def make_nodes(ctx: Any) -> dict[str, Any]:
    def industry_node(state: GraphState) -> dict[str, Any]:
        cards = collect_cards(ctx)
        if not cards:
            return {"industry_map": {}}
        ih = _h(sorted(cards.items()), "industry")
        prev = ctx.ledger.get_output(ctx.run_id, RUN_KEY, "industry", ih)
        if prev is None:
            r = industry_definer.run(ctx, cards=cards)
            prev = r.output if r.output else {**seed_map(ctx), "source": "seed"}
            ctx.ledger.put_output(ctx.run_id, RUN_KEY, "industry", ih, prev, degraded=r.degraded or not r.output)
        return {"industry_map": prev}

    def proposer_node(state: GraphState) -> dict[str, Any]:
        cards = collect_cards(ctx)
        imap = state.get("industry_map") or {}
        if not cards:
            return {"proposed_taxonomy": None}
        ih = _h(sorted(cards.items()), imap, "taxonomy")
        prev = ctx.ledger.get_output(ctx.run_id, RUN_KEY, "proposed_taxonomy", ih)
        if prev is None:
            r = taxonomy_proposer.run(ctx, cards=cards, industry_map=imap)
            prev = r.output or {"nodes": with_unclassified(ctx, seed_nodes(ctx)), "source": "seed_taxonomy"}
            prev["degraded"] = bool(r.degraded or not r.output)
            ctx.ledger.put_output(ctx.run_id, RUN_KEY, "proposed_taxonomy", ih, prev, degraded=prev["degraded"])
        return {"proposed_taxonomy": prev}

    def review_node(state: GraphState) -> dict[str, Any]:
        prop = state.get("proposed_taxonomy")
        if not prop:
            return {"taxonomy": None}
        nodes = prop["nodes"]
        origin = _h(prop["nodes"], "origin")
        cur = tax_store.latest(ctx)
        if cur is not None and not ctx.extras.get("review_taxonomy"):
            if ctx.ledger.get_output(ctx.run_id, RUN_KEY, "taxonomy_origin", origin) is not None:
                return {"taxonomy": with_corrections(ctx, cur).model_dump(mode="json")}  # resume: keep the frozen line
        if ctx.extras.get("review_taxonomy"):
            decision = interrupt({"kind": "taxonomy_review", "run_id": ctx.run_id, "proposed": prop})
            edited = (decision or {}).get("nodes") if isinstance(decision, dict) else None
            if edited:
                edited = with_unclassified(ctx, edited)
                if problems := validate_tree(ctx, edited):
                    ctx.event("TAXONOMY_EDIT_REJECTED", "; ".join(problems[:5]), stage="taxonomy", level="warning")
                else:
                    nodes = edited
                    ctx.event("TAXONOMY_EDITED", "human edit accepted", stage="taxonomy")
        tax = tax_store.freeze(ctx, nodes, prop.get("source", "proposed"), bool(prop.get("degraded")))
        ctx.ledger.put_output(ctx.run_id, RUN_KEY, "taxonomy_origin", origin, {"version": tax.version})
        return {"taxonomy": with_corrections(ctx, tax).model_dump(mode="json")}

    def classifier_node(state: GraphState) -> dict[str, Any]:
        if not state.get("taxonomy"):
            return {"classifications": {}}
        tax = FrozenTaxonomy.model_validate(state["taxonomy"])
        cards = collect_cards(ctx)
        q = state.get("qa") or {}
        todo = None
        if q.get("pending_reclassify"):  # after a refine: only companies whose leaf no longer exists
            leaves = set(tax.leaf_ids())
            prev = {cid: v["output"] for cid, v in ctx.ledger.outputs(ctx.run_id, "classify").items()}
            todo = {cid for cid in cards if (prev.get(cid) or {}).get("leaf_id") not in leaves}
            ctx.event("RECLASSIFY", f"{len(todo)} companies affected by v{tax.version}", stage="classify")
        hints = ctx.corrections.hints(cards, tax) if ctx.corrections is not None else None
        res = classifier.run(ctx, cards=cards, taxonomy=tax, todo=todo, hints=hints)
        return {"classifications": res.output or {}}

    def qa_node(state: GraphState) -> dict[str, Any]:
        if not state.get("taxonomy"):
            return {"qa": {}}
        tax = FrozenTaxonomy.model_validate(state["taxonomy"])
        cards = collect_cards(ctx)
        cls = {cid: v["output"] for cid, v in ctx.ledger.outputs(ctx.run_id, "classify").items() if cid in cards}
        loops = int((state.get("qa") or {}).get("loops", 0))
        r = taxonomy_qa.run(ctx, cards=cards, taxonomy=tax, classifications=cls, loops=loops)
        if r.output is None:  # QA crashed (logged by agent_guard): keep the taxonomy, skip refine
            return {"qa": {"loops": loops, "pending_reclassify": False, "error": True}}
        q, new = r.output["qa"], r.output["refined"]
        if new is not None:
            tax_store.save(ctx, new)
            q |= {"loops": loops + 1, "pending_reclassify": True, "refined_to": new.version}
            ctx.ledger.put_output(ctx.run_id, RUN_KEY, f"taxonomy_qa_v{tax.version}", str(tax.version), q)
            return {"taxonomy": new.model_dump(mode="json"), "qa": q}
        q |= {"loops": loops, "pending_reclassify": False}
        ctx.ledger.put_output(ctx.run_id, RUN_KEY, "taxonomy_qa", str(tax.version), q, tax.version)
        for cid in q["outliers"]:  # review queue signal; the row's terminal status is unchanged
            row = ctx.ledger.company(ctx.run_id, cid)
            if row is not None and "OUTLIER_IN_NODE" not in row["reason_codes"]:
                ctx.ledger.set_company(ctx.run_id, cid, reason_codes=[*row["reason_codes"], "OUTLIER_IN_NODE"])
        return {"qa": q}

    def after_qa(state: GraphState) -> str:
        return "classifier" if (state.get("qa") or {}).get("pending_reclassify") else "next"

    return {
        "industry_definer": industry_node,
        "taxonomy_proposer": proposer_node,
        "taxonomy_review": review_node,
        "classifier": classifier_node,
        "taxonomy_qa": qa_node,
        "_after_qa": after_qa,
    }


def add_to_graph(g: Any, ctx: Any, prev: str, nxt: str) -> None:
    """Wire prev -> industry_definer ... taxonomy_qa -> (classifier | nxt)."""
    n = make_nodes(ctx)
    for name in ("industry_definer", "taxonomy_proposer", "taxonomy_review", "classifier", "taxonomy_qa"):
        g.add_node(name, n[name])
    g.add_edge(prev, "industry_definer")
    g.add_edge("industry_definer", "taxonomy_proposer")
    g.add_edge("taxonomy_proposer", "taxonomy_review")
    g.add_edge("taxonomy_review", "classifier")
    g.add_edge("classifier", "taxonomy_qa")
    g.add_conditional_edges("taxonomy_qa", n["_after_qa"], {"classifier": "classifier", "next": nxt})
