"""Write eval/reports/<timestamp>_<set>.json and a short markdown summary."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from sector_analyst.config import ROOT

REPORTS = ROOT / "eval" / "reports"


def metric_table(metrics: dict[str, Any], mode: str) -> str:
    lines = [f"| Metric ({mode}) | Target | Value | n | 95% CI | Hard | Pass |", "|---|---|---|---|---|---|---|"]
    for k, m in metrics.items():
        if k.startswith("_"):
            continue
        p = {True: "PASS", False: "FAIL", None: "n/a"}[m["pass"]]
        lines.append(
            f"| {k} | {m['op']} {m['target']} | {m['value']} | {m['n']} | {m.get('ci95') or ''} | "
            f"{'yes' if m['hard'] else 'no'} | {p} |"
        )
    return "\n".join(lines)


def write_report(result: dict[str, Any], name: str | None = None) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    mode = str(result.get("mode", "")).replace("/", "+")
    base = REPORTS / f"{stamp}_{name or result.get('set', 'run')}_{mode}"
    base.with_suffix(".json").write_text(json.dumps(result, indent=1, default=str))
    md = [
        f"# Eval report: {result.get('set')} ({result.get('mode')})",
        "",
        f"Rows: {result.get('rows')}  Seconds: {result.get('seconds')}  Status: {result.get('status_counts')}",
        f"Spend: {result.get('spend')}",
        "",
        metric_table(result.get("metrics", {}), result.get("mode", "")),
    ]
    if result.get("metrics", {}).get("_by_cohort"):
        md += ["", "## Per cohort", "```", json.dumps(result["metrics"]["_by_cohort"], indent=1), "```"]
    base.with_suffix(".md").write_text("\n".join(md) + "\n")
    return base.with_suffix(".json")
