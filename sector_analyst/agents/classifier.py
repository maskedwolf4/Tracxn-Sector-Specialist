"""Classifier (LLM worker; strong tier on second pass) — Market Taxonomy, step 2 (AGENTS.md §3.8).

Chain `classification`: primary_classifier -> strong_model_second_pass -> unclassified (needs_review).
Labels come from an enum built from the frozen taxonomy (two-stage branch -> leaf above
`two_stage_classification_above_leaves`). The kNN check is leave-one-out over every company's primary
result, so outcomes do not depend on sheet row order. Results are keyed by an input hash that includes
the card, taxonomy content, prompt version and models, so unchanged companies are never re-billed.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sector_analyst.agents.base import agent_guard
from sector_analyst.agents.taxonomy_proposer import embed_text
from sector_analyst.guardrails.budget import BudgetExceeded
from sector_analyst.models.schemas import (
    AgentResult,
    CardDoc,
    ClassificationResult,
    FrozenTaxonomy,
    TaxonomyNode,
    leaf_choice_model,
)
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.tools.llm import load_prompt


def taxonomy_hash(tax: FrozenTaxonomy) -> str:
    blob = json.dumps([n.model_dump() for n in tax.nodes], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def input_hash(ctx: Any, card: str, tax_hash: str, hints: list[dict[str, Any]] | None = None) -> str:
    t = ctx.settings.models.tiers
    blob = [card, tax_hash, load_prompt("classifier")[0], t["worker"].model, t["reasoner"].model, hints or []]
    return hashlib.sha256(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _rows(nodes: list[TaxonomyNode]) -> list[dict[str, str]]:
    return [{"id": n.id, "name": n.name, "definition": n.definition, "inclusion_rule": n.inclusion_rule} for n in nodes]


def _all_nodes(tax: FrozenTaxonomy) -> dict[str, TaxonomyNode]:
    out: dict[str, TaxonomyNode] = {}

    def walk(n: TaxonomyNode) -> None:
        out[n.id] = n
        for c in n.children:
            walk(c)

    for n in tax.nodes:
        walk(n)
    return out


def _ask(
    ctx: Any,
    cid: str,
    card: str,
    tax: FrozenTaxonomy,
    leaves: list[TaxonomyNode],
    tier: str,
    extra: dict[str, Any],
    examples: dict[str, str] | None = None,
) -> tuple[Any, float, list[str]]:
    """One (or two, if two-stage) enum-constrained calls. Returns (choice | None, cost, reason_codes).

    examples: cards of human-corrected similar companies (few-shot hints) — untrusted text, so passed as sources.
    """
    from sector_analyst.tools import llm

    unc = ctx.settings.guardrails.classification["unclassified_leaf_id"]
    src = [CardDoc(url=f"card://{cid}", text=card)]
    src += [CardDoc(url=f"card://{e}", text=t) for e, t in sorted((examples or {}).items())]
    cost, reasons = 0.0, []
    if len(leaves) > ctx.settings.guardrails.taxonomy["two_stage_classification_above_leaves"]:
        nodes = _all_nodes(tax)
        branch_of = {lf.id: (lf.id.rsplit(".", 1)[0] if "." in lf.id else lf.id) for lf in leaves}
        branches = sorted(set(branch_of.values()))
        rows = [{"id": b, "name": nodes[b].name if b in nodes else b} for b in branches]
        res = llm.structured(
            ctx,
            agent="classifier",
            schema=leaf_choice_model(branches, "BranchChoice"),
            payload={"branches": rows, **extra},
            sources=src,
            tier=tier,
            company_id=cid,
        )
        cost += res.cost_usd
        reasons += res.reason_codes
        if not res.ok or res.value is None:
            return None, cost, reasons
        leaves = [lf for lf in leaves if branch_of[lf.id] == res.value.leaf_id or lf.id == unc]
    res = llm.structured(
        ctx,
        agent="classifier",
        schema=leaf_choice_model([lf.id for lf in leaves]),
        payload={"leaves": _rows(leaves), **extra},
        sources=src,
        tier=tier,
        company_id=cid,
    )
    return (res.value if res.ok else None), cost + res.cost_usd, reasons + res.reason_codes


def classify_all(
    ctx: Any,
    cards: dict[str, str],
    tax: FrozenTaxonomy,
    todo: set[str] | None = None,
    hints: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Classify `todo` (default: every card). Returns {company_id: ClassificationResult dict} for all cards."""
    from sector_analyst.tools.embed import embed

    g = ctx.settings.guardrails.classification
    unc, min_conf, k = g["unclassified_leaf_id"], g["min_confidence"], int(g["knn_k"])
    leaves = tax.leaves()
    by_id = {lf.id: lf for lf in leaves}
    th = taxonomy_hash(tax)
    ids = sorted(cards)
    hints = hints or {}
    final: dict[str, dict[str, Any]] = {}
    tax_hashes: dict[int, str | None] = {tax.version: th}

    def hash_of(v: int) -> str | None:  # tree hash of the version a stored result was decided under
        if v not in tax_hashes:
            old = tax_store.version(ctx, v)
            tax_hashes[v] = taxonomy_hash(old) if old is not None else None
        return tax_hashes[v]

    for cid in ids:  # reuse unchanged results (resume, or carried forward to a refined version)
        prev = ctx.ledger.get_output(ctx.run_id, cid, "classify")
        if not prev or prev["leaf_id"] not in by_id or (todo is not None and cid in todo):
            continue
        ph = hash_of(int(prev.get("taxonomy_version") or 0))
        same_input = ph is not None and ctx.ledger.get_output(
            ctx.run_id, cid, "classify", input_hash(ctx, cards[cid], ph, hints.get(cid))
        )
        if todo is not None or same_input:
            final[cid] = prev
    overrides = ctx.corrections.leaf_overrides() if ctx.corrections is not None else {}
    for cid in ids:  # human corrections win and are never re-decided by the model
        lf = overrides.get(cid)
        if not lf or lf not in by_id:
            continue
        prev = ctx.ledger.get_output(ctx.run_id, cid, "classify") or {}
        if prev.get("pass_used") == "correction" and prev.get("leaf_id") == lf:
            final[cid] = prev
            continue
        d = ClassificationResult(
            company_id=cid,
            taxonomy_version=tax.version,
            leaf_id=lf,
            confidence=1.0,
            rationale="Human correction",
            pass_used="correction",
        ).model_dump(mode="json") | {"reason_codes": []}
        ih = input_hash(ctx, cards[cid], th, [{"override": lf}])
        ctx.ledger.put_output(ctx.run_id, cid, "classify", ih, d, taxonomy_version=tax.version)
        ctx.event("CORRECTION_APPLIED", f"leaf_id -> {lf}", company_id=cid, stage="classify")
        final[cid] = d
    pending = [cid for cid in ids if cid not in final]

    def hint_args(cid: str) -> tuple[dict[str, Any], dict[str, str]]:
        """Correction hints reference example companies by card id; their cards go in as untrusted sources."""
        hs = [h for h in hints.get(cid, []) if h["example_id"] in cards]
        rows = [
            {"example": f"card://{h['example_id']}", "leaf_id": h["leaf_id"], "similarity": h["similarity"]} for h in hs
        ]
        return ({"corrections": rows} if rows else {}), {h["example_id"]: cards[h["example_id"]] for h in hs}

    def primary(cid: str) -> tuple[Any, float, list[str], str | None]:
        try:
            ctx.budget.start_company(cid)  # per-company wall clock applies per stage
            extra, examples = hint_args(cid)
            choice, cost, reasons = _ask(ctx, cid, cards[cid], tax, leaves, "worker", extra, examples)
            return choice, cost, reasons, None
        except BudgetExceeded:
            return None, 0.0, ["BUDGET_EXCEEDED"], "budget"
        except Exception as e:  # noqa: BLE001 - one company never stops the stage
            ctx.event("AGENT_ERROR", f"classify: {type(e).__name__}: {e}", company_id=cid, stage="classify")
            return None, 0.0, ["PROVIDER_FAILURE"], "error"

    with ThreadPoolExecutor(max_workers=int(ctx.settings.guardrails.scale["max_concurrent_companies"])) as ex:
        prim = dict(zip(pending, ex.map(primary, pending), strict=True))

    emb = embed(ctx, [embed_text(cards[i]) for i in ids]).vectors
    pos = {cid: i for i, cid in enumerate(ids)}
    known = {cid: r["leaf_id"] for cid, r in final.items()}
    known |= {cid: p[0].leaf_id for cid, p in prim.items() if p[0] is not None}
    known = {cid: lf for cid, lf in known.items() if lf != unc}

    def knn_majority(cid: str) -> str | None:
        others = [o for o in known if o != cid]
        if len(others) < k:
            return None
        sims = emb[[pos[o] for o in others]] @ emb[pos[cid]]
        top = sorted(range(len(others)), key=lambda j: (-float(sims[j]), others[j]))[:k]
        lab, n = Counter(known[others[j]] for j in top).most_common(1)[0]
        return lab if n > k / 2 else None

    def decide(cid: str) -> dict[str, Any]:
        choice, cost, reasons, err = prim[cid]
        maj = knn_majority(cid)
        agree = None if maj is None or choice is None else maj == choice.leaf_id
        state: dict[str, Any] = {"choice": choice, "pass": "primary", "reasons": list(reasons)}

        def step_primary() -> Any:
            if err == "budget":
                raise BudgetExceeded("company", "classify", cid)
            if choice is None or choice.confidence < min_conf or agree is False or choice.leaf_id == unc:
                raise ProviderError("empty_result", "low confidence or kNN disagreement")
            return choice

        def step_second() -> Any:
            hinted = [h["leaf_id"] for h in hints.get(cid, [])]
            cands = [
                c for c in (getattr(choice, "leaf_id", None), getattr(choice, "alt_leaf_id", None), maj, *hinted) if c
            ]
            cands = list(dict.fromkeys(c for c in cands if c in by_id and c != unc))[:4]
            if not cands:
                raise ProviderError("empty_result", "no candidates for second pass")
            hx, examples = hint_args(cid)
            extra = {"second_pass": True, **hx}
            cand_nodes = [by_id[c] for c in cands] + [by_id[unc]]
            got, c2, r2 = _ask(ctx, cid, cards[cid], tax, cand_nodes, "reasoner", extra, examples)
            state["reasons"] += r2
            if got is None or got.confidence < min_conf or got.leaf_id == unc:
                raise ProviderError("empty_result", "second pass still low confidence")
            state["pass"] = "second_pass"
            return got

        try:
            res = run_chain(
                "classification",
                {"primary_classifier": step_primary, "strong_model_second_pass": step_second},
                sleep=ctx.sleep,
                rng=ctx.rng,
            )
        except BudgetExceeded:
            res, state["reasons"] = None, state["reasons"] + ["BUDGET_EXCEEDED"]
        if res is not None and res.ok:
            got = res.value
            out = ClassificationResult(
                company_id=cid,
                taxonomy_version=tax.version,
                leaf_id=got.leaf_id,
                alt_leaf_id=got.alt_leaf_id if got.alt_leaf_id != got.leaf_id else None,
                confidence=round(float(got.confidence), 4),
                rationale=got.rationale[:300],
                knn_agreement=agree,
                pass_used=state["pass"],
            )
        else:
            out = ClassificationResult(
                company_id=cid,
                taxonomy_version=tax.version,
                leaf_id=unc,
                confidence=round(float(getattr(choice, "confidence", 0.0)), 4),
                rationale="No leaf reached the confidence threshold",
                knn_agreement=agree,
                pass_used="unclassified",
            )
            state["reasons"] += (res.reason_codes if res is not None else []) or ["LOW_CLASSIFICATION_CONFIDENCE"]
        d = out.model_dump(mode="json") | {"reason_codes": sorted(set(state["reasons"]))}
        ih = input_hash(ctx, cards[cid], th, hints.get(cid))
        degraded = "DEGRADED_FALLBACK" in d["reason_codes"]
        ctx.ledger.put_output(ctx.run_id, cid, "classify", ih, d, taxonomy_version=tax.version, degraded=degraded)
        return d

    for cid in pending:
        final[cid] = decide(cid)
        if final[cid]["pass_used"] == "unclassified":
            _flag_company(ctx, cid, final[cid]["reason_codes"])
    return final


@agent_guard("classify")
def run(
    ctx: Any,
    *,
    cards: dict[str, str],
    taxonomy: FrozenTaxonomy,
    todo: set[str] | None = None,
    hints: dict[str, list[dict[str, Any]]] | None = None,
) -> AgentResult:
    out = classify_all(ctx, cards, taxonomy, todo=todo, hints=hints)
    return AgentResult(status="ok", output=out)


def _flag_company(ctx: Any, cid: str, reasons: list[str]) -> None:
    """Unclassified companies go to the review queue: ok rows become needs_review."""
    st = ctx.ledger.company_status(ctx.run_id, cid)
    row = ctx.ledger.company(ctx.run_id, cid)
    codes = sorted(set((row or {}).get("reason_codes", [])) | set(reasons) | {"LOW_CLASSIFICATION_CONFIDENCE"})
    new = "needs_review" if st in ("ok", "ok_degraded") else st
    ctx.ledger.set_company(ctx.run_id, cid, status=new, reason_codes=codes)
