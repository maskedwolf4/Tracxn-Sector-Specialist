"""Taxonomy proposer (hybrid) — Market Taxonomy, step 1 (AGENTS.md §3.7).

Chain `taxonomy_proposal`: llm_single_pass (N <= single_pass_max_companies) -> cluster_then_label
(embed -> seeded k-means -> label clusters from medoids -> merge) -> seed_taxonomy (degraded).
Cards are always processed sorted by company_id so the proposal does not depend on sheet row order.
"""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import AgentResult, CardDoc, TaxonomyNode
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError


class NodeIn(BaseModel):
    id: str
    name: str = Field(max_length=120)
    definition: str = Field(default="", max_length=400)
    inclusion_rule: str = Field(default="", max_length=400)
    children: list[NodeIn] = Field(default_factory=list)


class ProposedTaxonomy(BaseModel):
    nodes: list[NodeIn]


class ClusterLabel(BaseModel):
    market_id: str
    name: str = Field(max_length=80)
    definition: str = Field(default="", max_length=400)
    inclusion_rule: str = Field(default="", max_length=400)


def card_docs(cards: dict[str, str], ids: list[str]) -> list[CardDoc]:
    return [CardDoc(url=f"card://{i}", text=cards[i]) for i in ids]


def embed_text(card: str) -> str:
    """Drop the name: it carries no market signal and would dominate hashing/tf-idf similarity."""
    return " | ".join(p for p in card.split(" | ") if not p.startswith("Name:"))


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40] or "group"


def seed_nodes(ctx: Any) -> list[dict[str, Any]]:
    return [n for n in ctx.settings.taxonomy_seed["nodes"]]


def allowed_top_ids(ctx: Any) -> list[str]:
    unc = ctx.settings.guardrails.classification["unclassified_leaf_id"]
    return [n["id"] for n in seed_nodes(ctx) if n["id"] != unc]


def validate_tree(ctx: Any, nodes: list[dict[str, Any]]) -> list[str]:
    """Structural rules for any taxonomy (proposed, edited or refined). Empty list = valid."""
    t = ctx.settings.guardrails.taxonomy
    allowed = set(allowed_top_ids(ctx)) | {ctx.settings.guardrails.classification["unclassified_leaf_id"]}
    problems: list[str] = []
    seen: set[str] = set()

    def walk(n: dict[str, Any], depth: int, parent: str | None) -> None:
        nid = n.get("id", "")
        if nid in seen:
            problems.append(f"duplicate id {nid}")
        seen.add(nid)
        if parent is None and nid not in allowed:
            problems.append(f"top-level id {nid} not an allowed industry")
        if parent is not None and not nid.startswith(parent + "."):
            problems.append(f"{nid} does not extend parent {parent}")
        if depth > t["max_depth"]:
            problems.append(f"{nid} deeper than {t['max_depth']}")
        kids = n.get("children") or []
        if len(kids) > t["max_children_per_node"]:
            problems.append(f"{nid} has {len(kids)} children")
        for c in kids:
            walk(c, depth + 1, nid)

    for n in nodes:
        walk(n, 1, None)
    if not nodes:
        problems.append("empty taxonomy")
    return problems


def with_unclassified(ctx: Any, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unc = ctx.settings.guardrails.classification["unclassified_leaf_id"]
    nodes = [n for n in nodes if n["id"] != unc]
    return [*nodes, {"id": unc, "name": "Unclassified", "definition": "No leaf fits with enough confidence"}]


def cluster_cards(ctx: Any, ids: list[str], cards: dict[str, str]) -> dict[str, Any]:
    """Seeded k-means over card embeddings. Returns labels, medoid ids per cluster and the embedding result."""
    from sklearn.cluster import KMeans

    from sector_analyst.tools.embed import embed

    t = ctx.settings.guardrails.taxonomy
    emb = embed(ctx, [embed_text(cards[i]) for i in ids])
    lo, hi = t["cluster_k_bounds"]
    k = max(1, min(len(ids), max(lo, min(hi, math.ceil(math.sqrt(len(ids)))))))
    km = KMeans(n_clusters=k, random_state=ctx.settings.guardrails.scale["random_seed"], n_init=10)
    labels = km.fit_predict(emb.vectors) if len(ids) > 1 else np.zeros(len(ids), dtype=int)
    medoids: dict[int, list[str]] = {}
    sizes: dict[int, int] = {}
    for c in sorted(set(int(x) for x in labels)):
        idx = [i for i, lab in enumerate(labels) if lab == c]
        centre = emb.vectors[idx].mean(axis=0)
        order = sorted(idx, key=lambda i: (-float(emb.vectors[i] @ centre), ids[i]))
        medoids[c] = [ids[i] for i in order[: t["medoids_per_cluster"]]]
        sizes[c] = len(idx)
    return {"labels": [int(x) for x in labels], "medoids": medoids, "sizes": sizes, "embed": emb}


def _single_pass(ctx: Any, ids: list[str], cards: dict[str, str], imap: dict[str, Any]) -> list[dict[str, Any]]:
    from sector_analyst.tools import llm

    t = ctx.settings.guardrails.taxonomy
    if len(ids) > t["single_pass_max_companies"]:
        raise ProviderError("empty_result", "batch too large for a single pass")
    res = llm.structured(
        ctx,
        agent="taxonomy_proposer",
        schema=ProposedTaxonomy,
        payload={"industry_map": imap, "max_depth": t["max_depth"], "max_children": t["max_children_per_node"]},
        sources=card_docs(cards, ids),
        tier="reasoner",
    )
    if not res.ok or res.value is None:
        raise ProviderError("empty_result", "single pass failed")
    nodes = [n.model_dump() for n in res.value.nodes]
    if problems := validate_tree(ctx, nodes):
        ctx.event("TAXONOMY_INVALID", "; ".join(problems[:5]), stage="taxonomy", level="warning")
        raise ProviderError("schema_validation_error", problems[0])
    return nodes


def _cluster_then_label(ctx: Any, ids: list[str], cards: dict[str, str], imap: dict[str, Any]) -> list[dict]:
    from sector_analyst.tools import llm

    t = ctx.settings.guardrails.taxonomy
    markets = {m["id"]: (ind, m) for ind in imap["industries"] for m in ind["markets"]}
    if not markets:
        raise ProviderError("empty_result", "industry map has no markets")
    cl = cluster_cards(ctx, ids, cards)
    leaves: dict[str, dict[str, Any]] = {}  # leaf id -> node (+ size)
    for c, med in cl["medoids"].items():
        res = llm.structured(
            ctx,
            agent="taxonomy_labeler",
            schema=ClusterLabel,
            payload={"market_ids": sorted(markets)},
            sources=card_docs(cards, med),
            tier="reasoner",
        )
        if not res.ok or res.value is None or res.value.market_id not in markets:
            ctx.event("CLUSTER_UNLABELED", f"cluster {c}", stage="taxonomy", level="warning")
            continue
        lab = res.value
        lid = f"{lab.market_id}.{slug(lab.name)}"
        node = leaves.setdefault(
            lid,
            {"id": lid, "name": lab.name, "definition": lab.definition, "inclusion_rule": lab.inclusion_rule, "n": 0},
        )
        node["n"] += cl["sizes"][c]
    if not leaves:
        raise ProviderError("empty_result", "no cluster could be labeled")
    out: list[dict[str, Any]] = []
    for ind in imap["industries"]:
        mnodes = []
        for m in ind["markets"]:
            kids = sorted((v for v in leaves.values() if v["id"].startswith(m["id"] + ".")), key=lambda v: -v["n"])
            if not kids:
                continue
            cap = t["max_children_per_node"]
            if len(kids) > cap:  # fold the smallest clusters into one "Other" leaf
                kids = kids[: cap - 1] + [{"id": f"{m['id']}.other", "name": f"Other {m['name']}", "n": 0}]
            mnode = {"id": m["id"], "name": m["name"], "definition": m.get("definition", "")}
            if len(kids) == 1:  # a market with one leaf is itself the leaf
                mnode["inclusion_rule"] = kids[0].get("inclusion_rule", "")
            else:
                mnode["children"] = [{k: v for k, v in kid.items() if k != "n"} for kid in kids]
            mnodes.append(mnode)
        if mnodes:
            out.append(
                {"id": ind["id"], "name": ind["name"], "definition": ind.get("definition", ""), "children": mnodes}
            )
    if problems := validate_tree(ctx, out):
        raise ProviderError("schema_validation_error", problems[0])
    return out


@agent_guard("taxonomy")
def run(ctx: Any, *, cards: dict[str, str], industry_map: dict[str, Any]) -> AgentResult:
    ids = sorted(cards)
    res = run_chain(
        "taxonomy_proposal",
        {
            "llm_single_pass": lambda: _single_pass(ctx, ids, cards, industry_map),
            "cluster_then_label": lambda: _cluster_then_label(ctx, ids, cards, industry_map),
            "seed_taxonomy": lambda: seed_nodes(ctx),
        },
        sleep=ctx.sleep,
        rng=ctx.rng,
        on_event=lambda code, d: ctx.event(code, d, stage="taxonomy"),
    )
    if not res.ok:
        return AgentResult(status="failed", reason_codes=res.reason_codes, degraded=True)
    nodes = with_unclassified(ctx, res.value)
    [TaxonomyNode.model_validate(n) for n in nodes]  # schema check
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output={"nodes": nodes, "source": res.step},
        degraded=res.degraded,
        reason_codes=res.reason_codes,
    )
