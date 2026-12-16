"""Human corrections memory (AGENTS.md §3.14): `corrections.json` next to the ledger, shared across runs.

Entry: {company_id | node_id, field, old, new, timestamp, note}. Supported:
- company_id + field "leaf_id": classification override (applied as-is; also a few-shot hint for similar companies)
- node_id + field "name" | "definition" | "inclusion_rule": edit a taxonomy node
- node_id + field "merge_into": remove the node; its companies are reclassified (new taxonomy version)
company_id is a stable hash of the normalised name, so a correction follows the company into later runs.
"""

from __future__ import annotations

import copy
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

COMPANY_FIELDS = {"leaf_id"}
NODE_FIELDS = {"name", "definition", "inclusion_rule", "merge_into"}


class Corrections:
    def __init__(self, path: str | Path, settings: Any):
        self.path = Path(path)
        self.settings = settings
        self._lock = threading.Lock()

    def entries(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return []
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []

    def add(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Validate and append; returns the accepted entries. Unknown fields / targets are rejected."""
        ok = []
        for e in entries:
            field, new = e.get("field"), e.get("new")
            if not isinstance(new, str) or not new.strip():
                continue
            if e.get("company_id") and field in COMPANY_FIELDS or e.get("node_id") and field in NODE_FIELDS:
                ok.append({**e, "new": new.strip()[:400], "timestamp": e.get("timestamp") or _now()})
        if ok:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.entries() + ok, indent=2))
        return ok

    def _latest(self, key: str, fields: set[str]) -> dict[tuple[str, str], dict[str, Any]]:
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for e in self.entries():  # later entries win
            if e.get(key) and e.get("field") in fields:
                out[(e[key], e["field"])] = e
        return out

    def leaf_overrides(self) -> dict[str, str]:
        return {cid: e["new"] for (cid, _f), e in self._latest("company_id", COMPANY_FIELDS).items()}

    def apply_nodes(self, nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        """Apply node edits to a taxonomy tree; returns (new_nodes, applied descriptions)."""
        nodes = copy.deepcopy(nodes)
        applied: list[str] = []

        def walk(ns: list[dict[str, Any]]) -> None:
            for n in list(ns):
                for (nid, field), e in edits.items():
                    if nid != n["id"]:
                        continue
                    if field == "merge_into":
                        ns.remove(n)
                        applied.append(f"merge {nid} -> {e['new']}")
                        break
                    if n.get(field) != e["new"]:
                        n[field] = e["new"]
                        applied.append(f"{field} {nid}")
                else:
                    walk(n.get("children") or [])

        edits = self._latest("node_id", NODE_FIELDS)
        walk(nodes)
        return nodes, applied

    def hints(self, cards: dict[str, str], tax: Any) -> dict[str, list[dict[str, Any]]]:
        """Few-shot hints: for each uncorrected company, the most similar corrected companies (cosine >= min)."""
        from sector_analyst.agents.taxonomy_proposer import embed_text
        from sector_analyst.tools.embed import HashingEmbedder, _norm

        over = {cid: lf for cid, lf in self.leaf_overrides().items() if cid in cards and lf in set(tax.leaf_ids())}
        if not over:
            return {}
        cfg = self.settings.scoring["corrections"]
        ids = sorted(cards)
        # shortcut: hint similarity uses the local hashing embedder (free, no budget); upgrade to tools.embed if
        # hints need semantic matching in live runs
        import numpy as np

        vec = _norm(np.asarray(HashingEmbedder()([embed_text(cards[i]) for i in ids]), dtype=float))
        pos = {c: i for i, c in enumerate(ids)}
        out: dict[str, list[dict[str, Any]]] = {}
        for cid in ids:
            if cid in over:
                continue
            sims = sorted(((float(vec[pos[cid]] @ vec[pos[o]]), o) for o in over), reverse=True)
            near = [(s, o) for s, o in sims if s >= cfg["hint_min_similarity"]][: cfg["max_hints_per_company"]]
            if near:
                out[cid] = [{"example_id": o, "leaf_id": over[o], "similarity": round(s, 3)} for s, o in near]
        return out


def _now() -> str:
    return datetime.now(UTC).isoformat()
