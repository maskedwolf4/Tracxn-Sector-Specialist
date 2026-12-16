"""Reduce phase, part 2: business_model_analyst ∥ competitor_analyst -> opinion_analyst.

Each node owns one state key (bm_results / competitor_results / opinions) and one ledger stage. Every output
records the taxonomy_version of the classification it used; its input hash includes the leaf and that version,
so after a taxonomy change only companies whose classification changed are recomputed (stale-only recompute).
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sector_analyst.agents import business_model_analyst, competitor_analyst, opinion_analyst
from sector_analyst.agents.taxonomy_proposer import embed_text
from sector_analyst.graph.reduce_taxonomy import collect_cards
from sector_analyst.graph.state import GraphState
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.tools.llm import load_prompt


class Snapshot:
    """Read-once view of the ledger the analysts need."""

    def __init__(self, ctx: Any):
        led, rid = ctx.ledger, ctx.run_id
        self.cards = collect_cards(ctx)
        self.cls = {c: v["output"] for c, v in led.outputs(rid, "classify").items() if v.get("output")}
        self.profiles = {c: v["output"] for c, v in led.outputs(rid, "profile").items() if v.get("output")}
        self.resolve = {c: v["output"] or {} for c, v in led.outputs(rid, "resolve").items()}
        self.research = {c: (v["output"] or {}).get("docs", []) for c, v in led.outputs(rid, "research").items()}
        self.names = {c["company_id"]: c["raw_name"] for c in led.companies(rid)}
        tax = tax_store.latest(ctx)
        self.node_names: dict[str, str] = {}
        if tax is not None:
            stack = list(tax.nodes)
            while stack:
                n = stack.pop()
                self.node_names[n.id] = n.name
                stack += n.children
        self.unclassified = ctx.settings.guardrails.classification["unclassified_leaf_id"]

    def ids(self) -> list[str]:
        return sorted(self.cards)

    def name(self, cid: str) -> str:
        return ((self.profiles.get(cid) or {}).get("canonical_name") or {}).get("value") or self.names.get(cid, cid)

    def leaf(self, cid: str) -> tuple[str, str, int]:
        c = self.cls.get(cid) or {}
        lf = c.get("leaf_id") or self.unclassified
        return lf, self.node_names.get(lf, lf), int(c.get("taxonomy_version") or 0)

    def domain(self, cid: str) -> str | None:
        return self.resolve.get(cid, {}).get("domain")


def _ih(ctx: Any, agent: str, *parts: Any) -> str:
    blob = [agent, load_prompt(agent)[0], ctx.settings.models.tiers["reasoner"].model, ctx.settings.config_hash, parts]
    return hashlib.sha256(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _flag(ctx: Any, cid: str, codes: list[str]) -> None:
    row = ctx.ledger.company(ctx.run_id, cid)
    if row is not None and not set(codes) <= set(row["reason_codes"]):
        ctx.ledger.set_company(ctx.run_id, cid, reason_codes=sorted(set(row["reason_codes"]) | set(codes)))


def _for_each(ctx: Any, ids: list[str], fn: Any) -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=int(ctx.settings.guardrails.scale["max_concurrent_companies"])) as ex:
        return {cid: r for cid, r in zip(ids, ex.map(fn, ids), strict=True) if r is not None}


def make_nodes(ctx: Any) -> dict[str, Any]:
    def stage(name: str, agent: str, compute: Any, key_parts: Any) -> Any:
        """Shared per-company loop: reuse by input hash, run the agent, persist, flag failures."""

        def node(state: GraphState) -> dict[str, Any]:
            snap = Snapshot(ctx)
            if not snap.cls:
                return {}
            extra = compute.prepare(snap) if hasattr(compute, "prepare") else None

            def one(cid: str) -> Any:
                ih = _ih(ctx, agent, key_parts(snap, cid))
                prev = ctx.ledger.get_output(ctx.run_id, cid, name, ih)
                if prev is not None:
                    return prev
                if ctx.budget.stopped:
                    _flag(ctx, cid, ["BUDGET_EXCEEDED"])
                    return None
                ctx.budget.start_company(cid)
                res = compute(snap, cid, extra)
                if res.output is None:
                    _flag(ctx, cid, res.reason_codes or ["PROVIDER_FAILURE"])
                    return None
                ctx.ledger.put_output(
                    ctx.run_id, cid, name, ih, res.output, taxonomy_version=snap.leaf(cid)[2], degraded=res.degraded
                )
                return res.output

            return {f"{name}_out": _for_each(ctx, snap.ids(), one)}

        return node

    # ---- business model ----
    def bm(snap: Snapshot, cid: str, _: Any) -> Any:
        lf, lname, ver = snap.leaf(cid)
        market = [] if lf == snap.unclassified else business_model_analyst.market_docs(ctx, lf, lname)
        return business_model_analyst.run(
            ctx,
            company_id=cid,
            name=snap.name(cid),
            own_domain=snap.domain(cid),
            leaf_name=lname,
            taxonomy_version=ver,
            research_docs=snap.research.get(cid, []),
            market=market,
        )

    # ---- competitors ----
    def comp(snap: Snapshot, cid: str, peers_by: dict[str, list[dict[str, Any]]]) -> Any:
        lf, _, ver = snap.leaf(cid)
        return competitor_analyst.run(
            ctx,
            company_id=cid,
            name=snap.name(cid),
            own_domain=snap.domain(cid),
            taxonomy_version=ver,
            peers=peers_by.get(cid, []),
            research_docs=snap.research.get(cid, []),
        )

    def comp_prepare(snap: Snapshot) -> dict[str, list[dict[str, Any]]]:
        """Same-leaf peers, most similar card first (embedding cosine), ties by company_id."""
        from sector_analyst.tools.embed import embed

        ids = snap.ids()
        vec = embed(ctx, [embed_text(snap.cards[i]) for i in ids]).vectors
        pos = {c: i for i, c in enumerate(ids)}
        out: dict[str, list[dict[str, Any]]] = {}
        for cid in ids:
            lf = snap.leaf(cid)[0]
            if lf == snap.unclassified:
                continue
            same = [o for o in ids if o != cid and snap.leaf(o)[0] == lf and snap.domain(o)]
            same.sort(key=lambda o: (-float(vec[pos[o]] @ vec[pos[cid]]), o))
            out[cid] = [{"name": snap.name(o), "domain": snap.domain(o)} for o in same]
        return out

    comp.prepare = comp_prepare  # type: ignore[attr-defined]

    def comp_key(snap: Snapshot, cid: str) -> Any:
        # Own card + classification only: a company is stale when its classification is newer than its analysis.
        # shortcut: peers joining/leaving the leaf do not refresh its competitor list until it is reclassified
        return [snap.cards[cid], snap.leaf(cid)]

    # ---- opinion ----
    def opinion(snap: Snapshot, cid: str, _: Any) -> Any:
        lf, lname, ver = snap.leaf(cid)
        bm_out = ctx.ledger.get_output(ctx.run_id, cid, "business_model")
        comp_out = ctx.ledger.get_output(ctx.run_id, cid, "competitors")
        extra = (comp_out or {}).get("docs", [])
        if lf != snap.unclassified:
            extra = extra + business_model_analyst.market_docs(ctx, lf, lname)
        return opinion_analyst.run(
            ctx,
            company_id=cid,
            name=snap.name(cid),
            leaf_name=lname,
            taxonomy_version=ver,
            bm=bm_out,
            comp=comp_out,
            research_docs=snap.research.get(cid, []),
            extra_docs=extra,
        )

    def opinion_key(snap: Snapshot, cid: str) -> Any:
        return [
            snap.cards[cid],
            snap.leaf(cid),
            ctx.ledger.get_output(ctx.run_id, cid, "business_model"),
            ctx.ledger.get_output(ctx.run_id, cid, "competitors"),
        ]

    nodes = {
        "business_model": stage("business_model", "business_model_analyst", bm, lambda s, c: [s.cards[c], s.leaf(c)]),
        "competitors": stage("competitors", "competitor_analyst", comp, comp_key),
        "opinion": stage("opinion", "opinion_analyst", opinion, opinion_key),
    }
    # map the node's generic return key onto the state key it owns
    keys = {"business_model": "bm_results", "competitors": "competitor_results", "opinion": "opinions"}

    def owned(name: str) -> Any:
        fn = nodes[name]
        return lambda state: {keys[name]: fn(state).get(f"{name}_out", {})}

    return {k: owned(k) for k in nodes}


def add_to_graph(g: Any, ctx: Any, prev: str, nxt: str) -> None:
    """prev -> (business_model ∥ competitors) -> opinion -> nxt. The two analysts run in the same superstep."""
    n = make_nodes(ctx)
    for name in ("business_model", "competitors", "opinion"):
        g.add_node(name, n[name])
    g.add_edge(prev, "business_model")
    g.add_edge(prev, "competitors")
    g.add_edge(["business_model", "competitors"], "opinion")
    g.add_edge("opinion", nxt)
