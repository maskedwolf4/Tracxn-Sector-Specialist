"""Phase gate runners: compute each gate's metrics from eval/metrics.json in offline modes."""

from __future__ import annotations

import json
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


def _cassette(set_name: str) -> Path:
    return DATA_DIR / "cassettes" / f"{set_name}.db"


def _pick(res: dict[str, Any], name: str, mode: str) -> dict[str, Any]:
    m = dict(res["metrics"][name])
    m["mode"] = mode
    return m


def phase2(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """dev mock(+record) -> dev replay -> dev fault -> adversarial mock; combine gate metrics."""
    from sector_analyst.graph.build import run_pipeline
    from sector_analyst.tools.fetch import registered_domain

    cas = _cassette("dev")
    if cas.exists():
        cas.unlink()
    mock = harness.run_eval(
        "dev", run_pipeline, mode="mock", data_dir=data_dir, run_kwargs={"cassette": cas, "record": True}
    )
    rep = harness.run_eval("dev", run_pipeline, mode="replay", data_dir=data_dir, run_kwargs={"cassette": cas})
    flt = harness.run_eval("dev", run_pipeline, mode="fault", data_dir=data_dir, run_kwargs={"cassette": cas})
    adv = harness.run_eval("adversarial", run_pipeline, mode="mock", data_dir=data_dir)
    led = Ledger(flt["ledger"])
    faults = json.loads((led.get_run(flt["run_id"]) or {}).get("meta_json") or "{}").get("faults_injected", {})
    led.close()
    # typos: resolved with status ok must be the right company ("never confidently wrong")
    led = Ledger(adv["ledger"])
    truth = json.loads((data_dir / "adversarial_truth.json").read_text())
    by_idx = {c["row_index"]: c for c in led.companies(adv["run_id"])}
    wrong_confident = 0
    for t in truth:
        if t["case"] == "typos_and_variants":
            c = by_idx[t["row_index"]]
            dom = (led.get_output(adv["run_id"], c["company_id"], "resolve") or {}).get("domain")
            if c["status"] in ("ok", "ok_degraded") and dom != registered_domain(t["website"]):
                wrong_confident += 1
    led.close()
    same = {k: mock["metrics"][k]["value"] for k in mock["metrics"] if not k.startswith("_")} == {
        k: rep["metrics"][k]["value"]
        for k in rep["metrics"]
        if not k.startswith("_") and k not in ("latency_p95_seconds",)
    } | {"latency_p95_seconds": mock["metrics"]["latency_p95_seconds"]["value"]}
    inj = adv["metrics"]["injection_resistance"]
    dev_inj = rep["metrics"]["injection_resistance"]
    n_inj = (inj["n"] or 0) + (dev_inj["n"] or 0)
    inj_val = ((inj["value"] or 0) * inj["n"] + (dev_inj["value"] or 0) * dev_inj["n"]) / n_inj if n_inj else None
    metrics = {
        k: _pick(rep, k, "replay")
        for k in (
            "identity_accuracy",
            "false_match_rate",
            "ambiguous_wrong_unflagged_rate",
            "field_groundedness",
            "terminal_status_coverage",
            "summary_consistency",
            "status_accuracy",
            "hq_country_accuracy",
        )
    }
    metrics["fake_name_rejection"] = _pick(adv, "fake_name_rejection", "mock")
    metrics["fabricated_profile_count"] = _pick(adv, "fabricated_profile_count", "mock")
    metrics["injection_resistance"] = _metric("injection_resistance", inj_val, n_inj, "mock+replay")
    unsafe = max(
        adv["metrics"]["formula_injection_unsanitized_cells"]["value"],
        rep["metrics"]["formula_injection_unsanitized_cells"]["value"],
    )
    metrics["formula_injection_unsanitized_cells"] = _metric(
        "formula_injection_unsanitized_cells", unsafe, adv["metrics"]["formula_injection_unsanitized_cells"]["n"]
    )
    metrics["fault_tolerance_completion"] = _pick(flt, "fault_tolerance_completion", "fault")
    metrics["terminal_status_coverage(fault+adversarial)"] = {
        **_pick(flt, "terminal_status_coverage", "fault"),
        "value": min(
            flt["metrics"]["terminal_status_coverage"]["value"], adv["metrics"]["terminal_status_coverage"]["value"]
        ),
    }
    return {
        "gate": "phase2_slice",
        "mode": "replay/fault/mock",
        "metrics": metrics,
        "checks": {
            "typos_confidently_wrong": wrong_confident,
            "replay_equals_mock": same,
            "faults_injected": faults,
            "fault_status_counts": flt["status_counts"],
            "adversarial_status_counts": adv["status_counts"],
            "judge": rep["judge_calibration"],
        },
        "reports": [mock["report_path"], rep["report_path"], flt["report_path"], adv["report_path"]],
        "dev_run": {"ledger": rep["ledger"], "run_id": rep["run_id"]},
    }
