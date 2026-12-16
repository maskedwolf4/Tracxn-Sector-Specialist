"""Frozen, versioned taxonomies: ledger rows (source of truth) plus runs/<run_id>/taxonomy_vN.json copies."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sector_analyst.models.schemas import FrozenTaxonomy

RUN_KEY = "__run__"  # stage_outputs company_id for run-level outputs


def run_dir(ctx: Any) -> Path:
    base = Path(ctx.ledger.path).parent if ctx.ledger.path != ":memory:" else Path("runs")
    return base / ctx.run_id


def save(ctx: Any, tax: FrozenTaxonomy) -> Path:
    data = tax.model_dump(mode="json")
    ctx.ledger.put_output(ctx.run_id, RUN_KEY, f"taxonomy_v{tax.version}", str(tax.version), data, tax.version)
    ctx.ledger.put_output(ctx.run_id, RUN_KEY, "taxonomy", str(tax.version), data, tax.version, degraded=tax.degraded)
    ctx.ledger.set_run(ctx.run_id, taxonomy_version=tax.version)
    path = run_dir(ctx) / f"taxonomy_v{tax.version}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    ctx.event("TAXONOMY_FROZEN", f"v{tax.version} ({tax.source}) -> {path}", stage="taxonomy")
    return path


def latest(ctx: Any) -> FrozenTaxonomy | None:
    data = ctx.ledger.get_output(ctx.run_id, RUN_KEY, "taxonomy")
    return FrozenTaxonomy.model_validate(data) if data else None


def version(ctx: Any, v: int) -> FrozenTaxonomy | None:
    data = ctx.ledger.get_output(ctx.run_id, RUN_KEY, f"taxonomy_v{v}")
    return FrozenTaxonomy.model_validate(data) if data else None


def freeze(ctx: Any, nodes: list[dict[str, Any]], source: str, degraded: bool) -> FrozenTaxonomy:
    """Freeze `nodes`. Re-freezing identical nodes (resume) keeps the current version instead of bumping it."""
    cur = latest(ctx)
    if (
        cur is not None
        and [n.model_dump() for n in cur.nodes] == FrozenTaxonomy(version=0, nodes=nodes).model_dump()["nodes"]
    ):
        return cur
    tax = FrozenTaxonomy(version=(cur.version + 1) if cur else 1, nodes=nodes, source=source, degraded=degraded)
    save(ctx, tax)
    return tax
