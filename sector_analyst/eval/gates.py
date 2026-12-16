"""Phase gate runners: compute each gate's metrics from eval/metrics.json in offline modes."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from sector_analyst.config import load_settings
from sector_analyst.eval import harness
from sector_analyst.eval.yc_loader import DATA_DIR, build_all, cohort_counts
from sector_analyst.guardrails.input import read_input
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import excel_io


def _metric(name: str, value: Any, n: int = 0, mode: str = "mock") -> dict[str, Any]:
    spec = load_settings().metrics["metrics"][name]
    return {
        "value": value,
        "n": n,
        "target": spec["target"],
        "op": spec["op"],
        "hard": spec["hard"],
        "pass": harness.check(name, value),
        "mode": mode,
    }


def stub_pipeline(inp: Path, out: Path, *, mode: str, ledger_path: Path, **_: Any) -> str:
    """Phase 1 stand-in pipeline: every row ends terminal; no research is done."""
    led = Ledger(ledger_path)
    run_id = "stub-" + Path(out).stem
    led.create_run(run_id, "stub", load_settings().config_hash, mode, {})
    rows = read_input(inp)
    for r in rows:
        r.status = r.status or "unresolvable"
        led.add_company(run_id, r)
    excel_io.write_workbook(out, {"Companies": (["input_name", "status"], [[r.raw_name, r.status] for r in rows])})
    led.close()
    return run_id


def phase1(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    spec = load_settings().testset_spec
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        m1, m2 = build_all("synthetic", Path(a)), build_all("synthetic", Path(b))
    m = build_all("synthetic", data_dir)
    determinism = m1["file_hashes"] == m2["file_hashes"] == m["file_hashes"]
    counts_ok = all(
        m["cohort_counts"][p] == {k: v for k, v in cohort_counts(s["size"]).items() if v}
        for p, s in spec["profiles"].items()
    )
    adv_ok = all(m["adversarial_counts"].get(c) == v["count"] for c, v in spec["adversarial"]["cases"].items())
    res = harness.run_eval(
        "smoke", stub_pipeline, mode="mock", data_dir=data_dir, metric_names=["terminal_status_coverage"], report=True
    )
    metrics = {
        "testset_determinism": _metric("testset_determinism", determinism, len(m["file_hashes"])),
        "cohort_counts_match": _metric("cohort_counts_match", counts_ok, len(spec["profiles"])),
        "adversarial_case_coverage": _metric("adversarial_case_coverage", adv_ok, len(spec["adversarial"]["cases"])),
    }
    return {
        "gate": "phase1_testset",
        "metrics": metrics,
        "manifest": {k: m[k] for k in ("fields", "cohort_counts", "adversarial_counts", "stratification", "source")},
        "harness_report": res["report_path"],
        "harness_rows": res["rows"],
    }
