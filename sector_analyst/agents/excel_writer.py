"""Excel writer (deterministic): builds every sheet from the ledger; always runs; partial on abort.

Fallback chain excel_write: full workbook -> partial workbook (Companies + Run Report) -> CSV/JSON sidecar.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import PROFILE_FIELDS, AgentResult, TaxonomyNode
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.tools import excel_io

ANALYSIS_SCORES = ("market", "model", "capital_efficiency", "differentiation", "traction", "risk_profile")
COMPANY_COLS = [
    "row",
    "input_name",
    "company_id",
    "status",
    "reason_codes",
    "degraded",
    "confidence",
    "identity_confidence",
    *PROFILE_FIELDS,
    "evidence_urls",
    "duplicate_of",
    "leaf_id",
    "taxonomy_version",
    "business_model",
    *(f"score_{k}" for k in ANALYSIS_SCORES),
    "vc_score",
    "competitors",
    "bull_points",
    "bear_points",
    "risks",
    "opinion_label",
]


def _val(p: dict[str, Any] | None, f: str) -> Any:
    if not p:
        return None
    v = (p.get(f) or {}).get("value")
    return v


def companies_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    led, run_id = ctx.ledger, ctx.run_id
    profiles = led.outputs(run_id, "profile")
    res = led.outputs(run_id, "resolve")
    cls = led.outputs(run_id, "classify")
    bms = led.outputs(run_id, "business_model")
    comps = led.outputs(run_id, "competitors")
    ops = led.outputs(run_id, "opinion")
    na = ctx.settings.guardrails.excel["insufficient_data_text"]
    rows = []
    for c in led.companies(run_id):
        cid = c["company_id"]
        p = (profiles.get(cid) or {}).get("output")
        r = (res.get(cid) or {}).get("output") or {}
        k = (cls.get(cid) or {}).get("output") or {}
        degraded = bool((profiles.get(cid) or {}).get("degraded")) or c["status"] == "ok_degraded"
        ev = sorted({e["url"] for f in PROFILE_FIELDS for e in ((p or {}).get(f) or {}).get("evidence", [])})
        rows.append(
            [
                c["row_index"],
                c["raw_name"],
                cid,
                c["status"],
                c["reason_codes"],
                degraded,
                (p or {}).get("confidence"),
                r.get("identity_confidence"),
                *[_val(p, f) for f in PROFILE_FIELDS],
                ev,
                c.get("duplicate_of"),
                k.get("leaf_id"),
                k.get("taxonomy_version"),
                *_analysis_cells(
                    (bms.get(cid) or {}).get("output"),
                    (comps.get(cid) or {}).get("output"),
                    (ops.get(cid) or {}).get("output"),
                    na,
                ),
            ]
        )
    return COMPANY_COLS, rows


def _analysis_cells(bm: dict | None, comp: dict | None, op: dict | None, na: str) -> list[Any]:
    """Scores show the rubric value or 'Insufficient data'; claims are 'text [url]' so every cell cites a source."""
    if not (bm or comp or op):
        return [None] * (len(ANALYSIS_SCORES) + 7)
    subs = (op or {}).get("sub_scores") or {
        "market": (bm or {}).get("market_size"),
        "model": (bm or {}).get("sustainability"),
        "capital_efficiency": (bm or {}).get("capital_efficiency"),
        "differentiation": (comp or {}).get("differentiation"),
    }

    def claims(key: str) -> list[str]:
        return [f"{c['text']} [{c['evidence'][0]['url']}]" for c in (op or {}).get(key, [])]

    score = lambda k: (subs.get(k) or {}).get("score") or na  # noqa: E731
    return [
        (bm or {}).get("primary_model"),
        *[score(k) for k in ANALYSIS_SCORES],
        (op or {}).get("vc_score") or na,
        [f"{x['name']} ({x['domain']})" for x in (comp or {}).get("competitors", [])],
        claims("bull_points"),
        claims("bear_points"),
        claims("risks"),
        (op or {}).get("label"),
    ]


def run_report_sheet(ctx: Any, extra: dict[str, Any] | None = None) -> tuple[list[str], list[list[Any]]]:
    led, run_id = ctx.ledger, ctx.run_id
    run = led.get_run(run_id) or {}
    comps = led.companies(run_id)
    timing = [v["output"]["seconds"] for v in led.outputs(run_id, "timing").values()]
    spend = led.total_spend(run_id)
    per_co = [v for k, v in led.spend_by_company(run_id).items() if k]
    events = Counter(e["code"] for e in led.events(run_id))
    reasons = Counter(r for c in comps for r in c["reason_codes"])
    rows: list[list[Any]] = [
        ["run_id", run_id],
        ["mode", run.get("mode")],
        ["run_status", run.get("status")],
        ["config_hash", run.get("config_hash")],
        ["taxonomy_version", run.get("taxonomy_version")],
        ["rows", len(comps)],
        *[[f"status:{k}", v] for k, v in sorted(led.status_counts(run_id).items())],
        ["degraded_rows", sum(1 for c in comps if c["status"] == "ok_degraded")],
        ["total_cost_usd", round(spend["cost_usd"], 6)],
        ["total_tokens", spend["tokens"]],
        ["cost_per_company_p50_usd", round(statistics.median(per_co), 6) if per_co else None],
        ["latency_p50_s", round(statistics.median(timing), 3) if timing else None],
        ["latency_p95_s", round(statistics.quantiles(timing, n=20)[-1], 3) if len(timing) > 1 else None],
        *[
            [f"fallback:{k}", v]
            for k, v in sorted(events.items())
            if k
            in ("DEGRADED_FALLBACK", "STALE_DATA", "PROVIDER_FAILURE", "LOW_EVIDENCE", "circuit_open", "step_failed")
        ],
        *[[f"reason:{k}", v] for k, v in reasons.most_common(10)],
        ["pricing_note", "mock placeholder prices" if run.get("mode") != "live" else "config/models.json"],
        ["opinion_label", ctx.settings.guardrails.excel["opinion_label"]],
    ]
    for k, v in (extra or {}).items():
        rows.append([k, json.dumps(v, default=str) if isinstance(v, dict | list) else v])
    return ["key", "value"], rows


def _classified(ctx: Any) -> dict[str, dict[str, Any]]:
    return {cid: v["output"] for cid, v in ctx.ledger.outputs(ctx.run_id, "classify").items() if v.get("output")}


def taxonomy_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    tax = tax_store.latest(ctx)
    cols = [
        "level",
        "node_id",
        "name",
        "path",
        "definition",
        "inclusion_rule",
        "companies",
        "is_leaf",
        "version",
        "source",
    ]
    if tax is None:
        return cols, []
    counts = Counter(r["leaf_id"] for r in _classified(ctx).values())
    rows: list[list[Any]] = []

    def total(n: TaxonomyNode) -> int:
        return counts[n.id] + sum(total(c) for c in n.children)

    def walk(n: TaxonomyNode, level: int, path: list[str]) -> None:
        p = [*path, n.name]
        rows.append(
            [
                level,
                n.id,
                ("  " * (level - 1)) + n.name,
                " > ".join(p),
                n.definition,
                n.inclusion_rule,
                total(n),
                not n.children,
                tax.version,
                tax.source,
            ]
        )
        for c in n.children:
            walk(c, level + 1, p)

    for n in tax.nodes:
        walk(n, 1, [])
    return cols, rows


def landscape_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    cols = ["industry", "market", "leaf", "leaf_id", "companies", "share", "avg_confidence", "example_companies"]
    tax = tax_store.latest(ctx)
    if tax is None:
        return cols, []
    names: dict[str, str] = {}

    def walk(n: TaxonomyNode) -> None:
        names[n.id] = n.name
        for c in n.children:
            walk(c)

    for n in tax.nodes:
        walk(n)
    comps = {c["company_id"]: c["raw_name"] for c in ctx.ledger.companies(ctx.run_id)}
    by_leaf: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cid, r in _classified(ctx).items():
        by_leaf[r["leaf_id"]].append({**r, "name": comps.get(cid, cid)})
    total = sum(len(v) for v in by_leaf.values()) or 1
    rows = []
    for lf in tax.leaf_ids():
        members = sorted(by_leaf.get(lf, []), key=lambda r: (-r["confidence"], r["name"]))
        parts = lf.split(".")
        rows.append(
            [
                names.get(parts[0], parts[0]),
                names.get(".".join(parts[:2]), "") if len(parts) > 1 else "",
                names.get(lf, lf),
                lf,
                len(members),
                round(len(members) / total, 4),
                round(sum(r["confidence"] for r in members) / len(members), 3) if members else None,
                ", ".join(r["name"] for r in members[:5]),
            ]
        )
    rows.sort(key=lambda r: (-r[4], r[3]))
    return cols, rows


def business_models_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    """Node-level aggregation (code, not LLM): model mix and average ratings per taxonomy leaf."""
    cols = [
        "leaf_id",
        "companies",
        "top_models",
        "avg_sustainability",
        "avg_market_size",
        "avg_capital_efficiency",
        "insufficient_data_scores",
        "companies_with_scores",
    ]
    cls = _classified(ctx)
    by_leaf: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cid, v in ctx.ledger.outputs(ctx.run_id, "business_model").items():
        if v.get("output") and cid in cls:
            by_leaf[cls[cid]["leaf_id"]].append(v["output"])
    rows = []
    for lf, items in sorted(by_leaf.items(), key=lambda kv: (-len(kv[1]), kv[0])):

        def avg(key: str, items: list[dict[str, Any]] = items) -> float | None:
            vals = [i[key]["score"] for i in items if (i.get(key) or {}).get("score") is not None]
            return round(sum(vals) / len(vals), 2) if vals else None

        keys = ("sustainability", "market_size", "capital_efficiency")
        missing = sum(1 for i in items for k in keys if (i.get(k) or {}).get("score") is None)
        mix = Counter(i["primary_model"] for i in items).most_common(3)
        scored = sum(1 for i in items if any((i.get(k) or {}).get("score") is not None for k in keys))
        rows.append([lf, len(items), ", ".join(f"{m} ({n})" for m, n in mix), *(avg(k) for k in keys), missing, scored])
    return cols, rows


def competitors_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    cols = ["company_id", "company", "competitor", "competitor_domain", "relation", "source", "differentiation"]
    names = {c["company_id"]: c["raw_name"] for c in ctx.ledger.companies(ctx.run_id)}
    na = ctx.settings.guardrails.excel["insufficient_data_text"]
    rows = []
    for cid, v in sorted(ctx.ledger.outputs(ctx.run_id, "competitors").items()):
        o = v.get("output") or {}
        d = (o.get("differentiation") or {}).get("score") or na
        for x in o.get("competitors", []):
            rows.append([cid, names.get(cid, cid), x["name"], x["domain"], x["relation"], x["source"], d])
    return cols, rows


def review_queue_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    cols = ["company_id", "company", "status", "reason_code", "field", "detail"]
    rq = ctx.ledger.get_output(ctx.run_id, tax_store.RUN_KEY, "review_queue") or {}
    comps = {c["company_id"]: c for c in ctx.ledger.companies(ctx.run_id)}
    rows = [
        [
            q["company_id"],
            comps.get(q["company_id"], {}).get("raw_name"),
            comps.get(q["company_id"], {}).get("status"),
            q["reason_code"],
            q["field"],
            q["detail"],
        ]
        for q in rq.get("queue", [])
    ]
    rows += [["", "", "", "FEEDBACK", "", line] for line in rq.get("feedback", [])]
    return cols, rows


def corrections_log_sheet(ctx: Any) -> tuple[list[str], list[list[Any]]]:
    cols = ["timestamp", "company_id", "node_id", "field", "old", "new", "note"]
    entries = ctx.corrections.entries() if ctx.corrections is not None else []
    return cols, [[e.get(c) for c in cols] for e in entries]


SHEET_BUILDERS: dict[str, Any] = {
    "Taxonomy": taxonomy_sheet,
    "Landscape": landscape_sheet,
    "Business Models": business_models_sheet,
    "Competitors": competitors_sheet,
    "Review Queue": review_queue_sheet,
    "Corrections Log": corrections_log_sheet,
}


@agent_guard("excel")
def run(ctx: Any, *, out_path: str | Path, extra: dict[str, Any] | None = None) -> AgentResult:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheets: dict[str, tuple[list[str], list[list[Any]]]] = {"Companies": companies_sheet(ctx)}
    built_errors = []
    for name, fn in SHEET_BUILDERS.items():
        try:
            sheets[name] = fn(ctx)
        except Exception as e:  # noqa: BLE001 - one broken sheet must not lose the workbook
            built_errors.append(f"{name}: {type(e).__name__}: {e}")
    sheets["Run Report"] = run_report_sheet(
        ctx, {**(extra or {}), **({"sheet_errors": built_errors} if built_errors else {})}
    )
    order = [
        "Companies",
        "Taxonomy",
        "Landscape",
        "Business Models",
        "Competitors",
        "Review Queue",
        "Run Report",
        "Corrections Log",
    ]
    sheets = {k: sheets[k] for k in order if k in sheets} | {k: v for k, v in sheets.items() if k not in order}

    def _try(fn: Any) -> Any:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            raise ProviderError("connection_error", f"{type(e).__name__}: {e}") from e

    partial = {k: sheets[k] for k in ("Companies", "Run Report")}
    res = run_chain(
        "excel_write",
        {
            "full_workbook": lambda: _try(lambda: (excel_io.write_workbook(out, sheets), str(out))[1]),
            "partial_workbook": lambda: _try(lambda: (excel_io.write_workbook(out, partial), str(out))[1]),
            "csv_json_sidecar": lambda: _try(lambda: str(excel_io.write_sidecar(out, sheets)[-1])),
        },
        sleep=ctx.sleep,
        on_event=lambda code, d: ctx.event(code, d, stage="excel"),
    )
    if not res.ok:
        return AgentResult(status="failed", reason_codes=res.reason_codes, degraded=True)
    return AgentResult(
        status="ok_degraded" if res.degraded else "ok",
        output={"path": res.value, "step": res.step, "sheets": list(sheets)},
        degraded=res.degraded,
        reason_codes=res.reason_codes,
    )
