"""Excel writer (deterministic): builds every sheet from the ledger; always runs; partial on abort.

Fallback chain excel_write: full workbook -> partial workbook (Companies + Run Report) -> CSV/JSON sidecar.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from sector_analyst.agents.base import agent_guard
from sector_analyst.models.schemas import PROFILE_FIELDS, AgentResult
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools import excel_io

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
            ]
        )
    return COMPANY_COLS, rows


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


SHEET_BUILDERS: dict[str, Any] = {}  # later phases register: Taxonomy, Landscape, Business Models, ...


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
