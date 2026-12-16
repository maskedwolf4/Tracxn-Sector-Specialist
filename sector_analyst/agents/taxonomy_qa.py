"""Taxonomy QA (deterministic) and targeted refine (AGENTS.md §3.9).

QA: singleton leaf ratio, max leaf share, per-leaf embedding cohesion outliers, near-duplicate companies
in different leaves. On failure, refine once: drop empty leaves, fold singleton leaves into their siblings
(or collapse an only child into its parent), split oversized leaves with seeded k-means + cluster labels,
then bump the taxonomy version. Only companies whose leaf no longer exists are reclassified.
"""

from __future__ import annotations

import copy
import math
from collections import Counter
from typing import Any

import numpy as np

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.taxonomy_proposer import ClusterLabel, card_docs, embed_text, slug, validate_tree
from sector_analyst.models.schemas import AgentResult, FrozenTaxonomy


def qa(ctx: Any, cards: dict[str, str], tax: FrozenTaxonomy, cls: dict[str, dict[str, Any]]) -> dict[str, Any]:
    from sector_analyst.tools.embed import embed

    t = ctx.settings.guardrails.taxonomy
    unc = ctx.settings.guardrails.classification["unclassified_leaf_id"]
    leaf_ids = [lf for lf in tax.leaf_ids() if lf != unc]
    counts = Counter(r["leaf_id"] for r in cls.values() if r["leaf_id"] != unc)
    classified = sum(counts.values())
    nonempty = [lf for lf in leaf_ids if counts[lf] > 0]
    singletons = [lf for lf in nonempty if counts[lf] == 1]
    share = {lf: counts[lf] / classified for lf in nonempty} if classified else {}
    ids = sorted(c for c, r in cls.items() if r["leaf_id"] != unc and c in cards)
    outliers: list[str] = []
    near_dupes = 0
    if ids:
        emb = embed(ctx, [embed_text(cards[i]) for i in ids]).vectors
        leaf_of = [cls[i]["leaf_id"] for i in ids]
        for lf in nonempty:
            idx = [j for j, x in enumerate(leaf_of) if x == lf]
            if len(idx) < 3:
                continue
            centre = emb[idx].mean(axis=0)
            centre = centre / (np.linalg.norm(centre) or 1)
            sims = emb[idx] @ centre
            sd = float(sims.std())
            if sd > 0:
                z = (sims - sims.mean()) / sd
                outliers += [ids[idx[j]] for j in range(len(idx)) if z[j] < t["cohesion_outlier_z"]]
        sim = emb @ emb.T
        same = np.array(leaf_of)[:, None] == np.array(leaf_of)[None, :]
        near = ctx.settings.scoring["taxonomy_qa"]["near_duplicate_cosine"]
        near_dupes = int(np.triu((sim >= near) & ~same, 1).sum())
    singleton_ratio = len(singletons) / len(nonempty) if nonempty else 0.0
    max_share = max(share.values()) if share else 0.0
    return {
        "taxonomy_version": tax.version,
        "classified": classified,
        "unclassified": sum(1 for r in cls.values() if r["leaf_id"] == unc),
        "leaves_total": len(leaf_ids),
        "leaves_nonempty": len(nonempty),
        "singleton_leaf_ratio": round(singleton_ratio, 4),
        "max_leaf_share": round(max_share, 4),
        "node_cohesion_outlier_rate": round(len(outliers) / classified, 4) if classified else 0.0,
        "near_duplicates_across_leaves": near_dupes,
        "singletons": singletons,
        "oversized": sorted(lf for lf, s in share.items() if s > t["max_leaf_share"]),
        "empty": sorted(set(leaf_ids) - set(nonempty)),
        "outliers": sorted(outliers),
        "passed": singleton_ratio <= t["singleton_ratio_warn"] and max_share <= t["max_leaf_share"],
    }


def _index(nodes: list[dict[str, Any]]) -> tuple[dict[str, dict], dict[str, dict | None]]:
    by_id: dict[str, dict] = {}
    parent: dict[str, dict | None] = {}

    def walk(n: dict[str, Any], p: dict | None) -> None:
        by_id[n["id"]], parent[n["id"]] = n, p
        for c in n.get("children") or []:
            walk(c, n)

    for n in nodes:
        walk(n, None)
    return by_id, parent


def _remove(nodes: list[dict[str, Any]], nid: str) -> None:
    """Remove node `nid`; a parent left with no children had no companies either, so it goes too."""
    by_id, parent = _index(nodes)
    p = parent.get(nid)
    sib = p["children"] if p else nodes
    sib[:] = [c for c in sib if c["id"] != nid]
    if p is not None and not p["children"]:
        _remove(nodes, p["id"])


def refine(
    ctx: Any, cards: dict[str, str], tax: FrozenTaxonomy, cls: dict[str, dict[str, Any]], q: dict[str, Any]
) -> FrozenTaxonomy | None:
    """Return the refined taxonomy (version + 1), or None when nothing changes or the result is invalid."""
    from sklearn.cluster import KMeans

    from sector_analyst.tools import llm
    from sector_analyst.tools.embed import embed

    t = ctx.settings.guardrails.taxonomy
    unc = ctx.settings.guardrails.classification["unclassified_leaf_id"]
    nodes = copy.deepcopy([n.model_dump() for n in tax.nodes])
    changed: list[str] = []

    for nid in q["empty"]:  # 1. drop empty leaves (and parents they leave empty)
        if nid in _index(nodes)[0] and nid != unc:
            _remove(nodes, nid)
            changed.append(f"drop {nid}")

    for nid in q["singletons"]:  # 2. singleton sub-leaves: fold into siblings, or collapse an only child
        by_id, parent = _index(nodes)
        if nid not in by_id:
            continue
        p = parent[nid]
        if nid.count(".") < 2:
            continue  # a whole market with one company is a real (small) market, not a split to undo
        if p is not None and len(p["children"]) > 1:
            _remove(nodes, nid)
            changed.append(f"merge {nid}")
        elif p is not None:
            p["children"] = []
            changed.append(f"collapse {nid} into {p['id']}")

    classified = q["classified"] or 1
    for nid in q["oversized"]:  # 3. split oversized leaves into labeled sub-clusters
        by_id, parent = _index(nodes)
        if nid not in by_id or nid.count(".") + 1 >= t["max_depth"]:
            ctx.event("TAXONOMY_SPLIT_SKIPPED", nid, stage="taxonomy_qa", level="warning")
            continue
        members = sorted(c for c, r in cls.items() if r["leaf_id"] == nid and c in cards)
        k = min(
            len(members),
            t["max_children_per_node"],
            max(2, math.ceil(len(members) / (t["max_leaf_share"] * classified)) + 1),
        )
        if k < 2:
            continue
        vec = embed(ctx, [embed_text(cards[i]) for i in members]).vectors
        labels = KMeans(n_clusters=k, random_state=ctx.settings.guardrails.scale["random_seed"], n_init=10).fit_predict(
            vec
        )
        kids: dict[str, dict[str, Any]] = {}
        for c in sorted(set(int(x) for x in labels)):
            idx = [j for j, x in enumerate(labels) if x == c]
            centre = vec[idx].mean(axis=0)
            med = [members[j] for j in sorted(idx, key=lambda j: (-float(vec[j] @ centre), members[j]))]
            med = med[: t["medoids_per_cluster"]]
            res = llm.structured(
                ctx,
                agent="taxonomy_labeler",
                schema=ClusterLabel,
                payload={"market_ids": [nid]},
                sources=card_docs(cards, med),
                tier="reasoner",
            )
            if not res.ok or res.value is None:
                continue
            kid = f"{nid}.{slug(res.value.name)}"
            kids.setdefault(
                kid,
                {
                    "id": kid,
                    "name": res.value.name,
                    "definition": res.value.definition,
                    "inclusion_rule": res.value.inclusion_rule,
                },
            )
        if len(kids) >= 2:
            by_id[nid]["children"] = list(kids.values())
            changed.append(f"split {nid} into {len(kids)}")

    if not changed:
        return None
    if problems := validate_tree(ctx, nodes):
        ctx.event("TAXONOMY_REFINE_INVALID", "; ".join(problems[:5]), stage="taxonomy_qa", level="warning")
        return None
    ctx.event("TAXONOMY_REFINED", "; ".join(changed)[:2000], stage="taxonomy_qa")
    return FrozenTaxonomy(version=tax.version + 1, nodes=nodes, source="refined", degraded=tax.degraded)


@agent_guard("taxonomy_qa")
def run(
    ctx: Any, *, cards: dict[str, str], taxonomy: FrozenTaxonomy, classifications: dict[str, dict[str, Any]], loops: int
) -> AgentResult:
    """QA, and one targeted refine while loops < max_reviewer_loops. output = {"qa": ..., "refined": tax | None}."""
    q = qa(ctx, cards, taxonomy, classifications)
    new = None
    if not q["passed"] and loops < ctx.settings.guardrails.loops["max_reviewer_loops"]:
        new = refine(ctx, cards, taxonomy, classifications, q)
    return AgentResult(status="ok" if q["passed"] else "needs_review", output={"qa": q, "refined": new})
