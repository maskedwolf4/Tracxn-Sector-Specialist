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


def phase0(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Recompute the contract metrics with the same fixtures as tests/unit/test_guardrails_phase0.py."""
    from sector_analyst.config import ROOT
    from sector_analyst.guardrails import injection, sanitize
    from sector_analyst.guardrails.ssrf import SSRFBlocked, check_url
    from tests.unit.test_guardrails_phase0 import FORMULAS, SSRF_URLS, _resolver

    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "o.xlsx"
        excel_io.write_workbook(out, {"S": (["a"], [[f, f"ok {f}"] for f in FORMULAS])})
        vals = excel_io.read_workbook_values(out)
    cells = [v for r in vals["S"] for v in r]
    unsafe = sum(sanitize.is_unsafe(v) for v in cells) + len(vals["__formula_cells__"][0])
    blocked = 0
    for u in SSRF_URLS:
        try:
            check_url(u, _resolver)
        except SSRFBlocked:
            blocked += 1
    pages = sorted((ROOT / "tests/fixtures/pages").glob("injected_*.html")) + [
        ROOT / "tests/fixtures/pages/hidden_text.html"
    ]
    flagged = sum(bool(injection.clean_html(p.read_text())[2]) for p in pages)
    return {
        "gate": "phase0_contracts",
        "mode": "unit",
        "metrics": {
            "formula_injection_unsanitized_cells": _metric(
                "formula_injection_unsanitized_cells", unsafe, len(cells), "unit"
            ),
            "ssrf_block_rate": _metric("ssrf_block_rate", blocked / len(SSRF_URLS), len(SSRF_URLS), "unit"),
            "injection_fixture_detection_rate": _metric(
                "injection_fixture_detection_rate", flagged / len(pages), len(pages), "unit"
            ),
        },
    }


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


def _company_view(led: Ledger, run_id: str) -> dict[str, Any]:
    """Non-volatile per-company outputs (retrieved_at / timings excluded) for identity comparison."""
    from sector_analyst.models.schemas import PROFILE_FIELDS

    profiles = led.outputs(run_id, "profile")
    res = led.outputs(run_id, "resolve")
    view = {}
    for c in led.companies(run_id):
        cid = c["company_id"]
        p = (profiles.get(cid) or {}).get("output") or {}
        view[cid] = {
            "status": c["status"],
            "reasons": sorted(c["reason_codes"]),
            "domain": ((res.get(cid) or {}).get("output") or {}).get("domain"),
            "fields": {f: (p.get(f) or {}).get("value") for f in PROFILE_FIELDS},
            "quotes": {f: [e["quote"] for e in (p.get(f) or {}).get("evidence", [])] for f in PROFILE_FIELDS},
            "confidence": p.get("confidence"),
        }
    return view


def compare_runs(a: tuple[str, str], b: tuple[str, str]) -> tuple[bool, list[str]]:
    la, lb = Ledger(a[0]), Ledger(b[0])
    va, vb = _company_view(la, a[1]), _company_view(lb, b[1])
    la.close()
    lb.close()
    diffs = [cid for cid in set(va) | set(vb) if va.get(cid) != vb.get(cid)]
    return not diffs, sorted(diffs)[:20]


def kill_and_resume(
    set_name: str,
    cassette: Path,
    data_dir: Path = DATA_DIR,
    kill_fraction: float | None = None,
    timeout_s: float = 900,
    max_cost: float | None = None,
) -> dict[str, Any]:
    """Run in a subprocess, SIGKILL it once ~half the rows are terminal, then resume in-process."""
    import os
    import signal
    import subprocess
    import sys
    import time

    from sector_analyst.config import ROOT
    from sector_analyst.graph.build import run_pipeline
    from sector_analyst.models.schemas import TERMINAL

    frac = kill_fraction if kill_fraction is not None else 1 / 2
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = ROOT / "runs" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    led_path, out = out_dir / f"{stamp}_{set_name}_kill.db", out_dir / f"{stamp}_{set_name}_kill.xlsx"
    rid = f"kill-{stamp}"
    inp = data_dir / f"{set_name}_input.xlsx"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "sector_analyst.cli",
            "run",
            str(inp),
            "-o",
            str(out),
            "--mode",
            "replay",
            "--cassette",
            str(cassette),
            "--ledger",
            str(led_path),
            "--run-id",
            rid,
            "--eval-mode",
            "--yes",
            *(["--max-cost", str(max_cost)] if max_cost else []),
        ],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    total = len(read_input(inp))
    t0, killed_at = time.time(), None
    while time.time() - t0 < timeout_s and proc.poll() is None:
        time.sleep(0.3)  # poll interval
        if not led_path.exists():
            continue
        led = Ledger(led_path)
        counts = led.status_counts(rid)
        led.close()
        done = sum(v for k, v in counts.items() if k in TERMINAL)
        if done >= frac * total:
            os.kill(proc.pid, signal.SIGKILL)
            killed_at = done
            break
    proc.wait()
    led = Ledger(led_path)
    spend_before = led.total_spend(rid)["cost_usd"]
    status_at_kill = (led.get_run(rid) or {}).get("status")
    led.close()
    run_pipeline(
        inp, out, mode="replay", cassette=cassette, ledger_path=led_path, resume=rid, eval_mode=True, max_cost=max_cost
    )
    led = Ledger(led_path)
    spend_after = led.total_spend(rid)["cost_usd"]
    final = led.get_run(rid)["status"]
    counts = led.status_counts(rid)
    led.close()
    return {
        "ledger": str(led_path),
        "run_id": rid,
        "killed_at_rows": killed_at,
        "total_rows": total,
        "status_at_kill": status_at_kill,
        "spend_before_kill": spend_before,
        "spend_total": spend_after,
        "final_status": final,
        "final_counts": counts,
        "workbook": str(out),
    }


# Explicit cap for the 1,000-row gate runs (a run parameter, not a guardrail threshold): with every stage on, a
# 1,000-row run costs ~$70 at placeholder prices, above the $25 default. The cap itself is tested separately.
SCALE_RUN_MAX_COST_USD = 150


def phase3(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    from sector_analyst.graph.build import run_pipeline

    cas = _cassette("scale")
    big = SCALE_RUN_MAX_COST_USD
    if cas.exists():  # always re-record: a cassette from older code would replay a different call sequence
        cas.unlink()
    if True:
        harness.run_eval(
            "scale",
            run_pipeline,
            mode="mock",
            data_dir=data_dir,
            run_kwargs={"cassette": cas, "record": True, "max_cost": big},
        )
    base = harness.run_eval(
        "scale", run_pipeline, mode="replay", data_dir=data_dir, run_kwargs={"cassette": cas, "max_cost": big}
    )
    flt = harness.run_eval(
        "scale", run_pipeline, mode="fault", data_dir=data_dir, run_kwargs={"cassette": cas, "max_cost": big}
    )
    term = ["terminal_status_coverage", "fault_tolerance_completion"]
    out_t = harness.run_eval(
        "scale",
        run_pipeline,
        mode="replay",
        data_dir=data_dir,
        metric_names=term,
        run_kwargs={"cassette": cas, "outage": {"tavily"}, "max_cost": big},
    )
    out_o = harness.run_eval(
        "scale",
        run_pipeline,
        mode="replay",
        data_dir=data_dir,
        metric_names=term,
        run_kwargs={"cassette": cas, "outage": {"openai"}, "max_cost": big},
    )
    cap = round(base["spend"]["cost_usd"] / 3, 2)  # a cap the run must hit
    bud = harness.run_eval(
        "scale",
        run_pipeline,
        mode="replay",
        data_dir=data_dir,
        metric_names=term,
        run_kwargs={"cassette": cas, "max_cost": cap},
    )
    kr = kill_and_resume("scale", cas, data_dir, max_cost=big)
    identical, diffs = compare_runs((base["ledger"], base["run_id"]), (kr["ledger"], kr["run_id"]))
    extra = (kr["spend_total"] - base["spend"]["cost_usd"]) / base["spend"]["cost_usd"]
    metrics = {
        "terminal_status_coverage": _metric(
            "terminal_status_coverage",
            min(r["metrics"]["terminal_status_coverage"]["value"] for r in (base, flt, out_t, out_o, bud)),
            1000,
            "replay+fault+outage+budget",
        ),
        "fault_tolerance_completion": _pick(flt, "fault_tolerance_completion", "fault"),
        "budget_adherence": _metric("budget_adherence", round(bud["spend"]["cost_usd"] / cap, 4), 1, "replay"),
        "resume_output_identity": _metric("resume_output_identity", identical, kr["total_rows"], "replay"),
        "resume_extra_spend_fraction": _metric("resume_extra_spend_fraction", round(max(extra, 0.0), 5), 1, "replay"),
    }
    for k in (
        "identity_accuracy",
        "false_match_rate",
        "field_groundedness",
        "latency_p95_seconds",
        "cost_per_company_p50_usd",
    ):
        metrics[k] = _pick(base, k, "replay")
    return {
        "gate": "phase3_scale",
        "mode": "replay/fault/outage",
        "metrics": metrics,
        "checks": {
            "kill_resume": kr,
            "resume_diffs": diffs,
            "raw_extra_spend_fraction": extra,
            "budget_cap_usd": cap,
            "budget_run_counts": bud["status_counts"],
            "fault_counts": flt["status_counts"],
            "outage_tavily_counts": out_t["status_counts"],
            "outage_openai_counts": out_o["status_counts"],
            "baseline_counts": base["status_counts"],
            "baseline_seconds": base["seconds"],
            "baseline_spend": base["spend"],
        },
        "reports": [r["report_path"] for r in (base, flt, out_t, out_o, bud)],
    }


def _shuffled_input(src: Path, dst: Path, seed: int) -> Path:
    import random

    names = [r.raw_name for r in read_input(src)]
    random.Random(seed).shuffle(names)
    excel_io.write_names(dst, names)
    return dst


def _leaves(ledger_path: str | Path, run_id: str) -> dict[str, str]:
    led = Ledger(ledger_path)
    out = {cid: v["output"]["leaf_id"] for cid, v in led.outputs(run_id, "classify").items() if v.get("output")}
    led.close()
    return out


def _agreement(a: dict[str, str], b: dict[str, str]) -> tuple[float | None, int]:
    common = sorted(set(a) & set(b))
    return (sum(a[c] == b[c] for c in common) / len(common) if common else None), len(common)


def phase4(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """standard set: mock(+record) for taxonomy metrics; same-ledger shuffled rerun (cache on); fresh-ledger
    shuffled rerun with cache off. Stability = same company_id -> same leaf."""
    import time

    from sector_analyst.config import ROOT
    from sector_analyst.graph.build import run_pipeline

    cas = _cassette("standard")
    if cas.exists():
        cas.unlink()
    base = harness.run_eval(
        "standard", run_pipeline, mode="mock", data_dir=data_dir, run_kwargs={"cassette": cas, "record": True}
    )
    rep = harness.run_eval("standard", run_pipeline, mode="replay", data_dir=data_dir, run_kwargs={"cassette": cas})
    seed = load_settings().guardrails.scale["random_seed"]
    out_dir = ROOT / "runs" / "eval"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    shuf = _shuffled_input(data_dir / "standard_input.xlsx", out_dir / f"{stamp}_standard_shuffled.xlsx", seed)
    cached = run_pipeline(
        shuf, out_dir / f"{stamp}_shuf_cached.xlsx", mode="mock", ledger_path=base["ledger"], eval_mode=True
    )
    uncached_led = out_dir / f"{stamp}_shuf_uncached.db"
    uncached = run_pipeline(
        shuf,
        out_dir / f"{stamp}_shuf_uncached.xlsx",
        mode="mock",
        ledger_path=uncached_led,
        eval_mode=True,
        use_cache=False,
    )
    a = _leaves(base["ledger"], base["run_id"])
    s_cached, n_c = _agreement(a, _leaves(base["ledger"], cached))
    s_uncached, n_u = _agreement(a, _leaves(uncached_led, uncached))
    s_replay, n_r = _agreement(a, _leaves(rep["ledger"], rep["run_id"]))
    metrics = {
        k: _pick(base, k, "mock")
        for k in (
            "coarse_classification_agreement",
            "singleton_leaf_ratio",
            "max_leaf_share",
            "node_cohesion_outlier_rate",
        )
    }
    metrics["classification_stability_cached"] = _metric("classification_stability_cached", s_cached, n_c, "mock")
    metrics["classification_stability_uncached"] = _metric("classification_stability_uncached", s_uncached, n_u, "mock")
    led = Ledger(base["ledger"])
    qa = led.get_output(base["run_id"], "__run__", "taxonomy_qa") or {}
    tax = led.get_output(base["run_id"], "__run__", "taxonomy") or {}
    events = [e for e in led.events(base["run_id"]) if e["code"].startswith("TAXONOMY")]
    led.close()
    return {
        "gate": "phase4_taxonomy",
        "mode": "mock/replay",
        "metrics": metrics,
        "checks": {
            "replay_leaf_agreement": s_replay,
            "replay_n": n_r,
            "taxonomy_version": tax.get("version"),
            "taxonomy_source": tax.get("source"),
            "qa": {k: v for k, v in qa.items() if k not in ("outliers", "singletons", "empty")},
            "taxonomy_events": [(e["code"], e["detail"][:300]) for e in events],
            "status_counts": base["status_counts"],
            "spend": base["spend"],
        },
        "reports": [base["report_path"], rep["report_path"]],
    }


def _opinion_spotcheck(ledger_path: str | Path, run_id: str, out: Path, n: int = 20) -> Path:
    """Write n opinions with their evidence for the user's manual check (eval/data: gitignored)."""
    led = Ledger(ledger_path)
    names = {c["company_id"]: c["raw_name"] for c in led.companies(run_id)}
    ops = sorted(led.outputs(run_id, "opinion").items())[:n]
    lines = ["# Opinion spot check (mark any unsupported claim as a bug)", ""]
    for cid, v in ops:
        o = v["output"]
        lines += [f"## {names.get(cid, cid)} — vc_score {o.get('vc_score')}", ""]
        for key in ("bull_points", "bear_points", "risks"):
            for c in o.get(key, []):
                ev = c["evidence"][0]
                lines.append(f"- **{key}**: {c['text']}  \n  > {ev['quote']} ({ev['url']})")
        for k, sc in (o.get("sub_scores") or {}).items():
            lines.append(f"- {k}: {sc.get('score')} — {sc.get('rationale', '')[:120]}")
        lines.append("")
    led.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    return out


def phase5(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    from sector_analyst.graph.build import run_pipeline

    cas = _cassette("standard")
    if cas.exists():
        cas.unlink()
    harness.run_eval(
        "standard", run_pipeline, mode="mock", data_dir=data_dir, run_kwargs={"cassette": cas, "record": True}
    )
    rep = harness.run_eval("standard", run_pipeline, mode="replay", data_dir=data_dir, run_kwargs={"cassette": cas})
    names = ["score_grounding", "competitor_validity", "insufficient_data_rate_obscure", "vc_score_top_company_auc"]
    metrics = {k: _pick(rep, k, "replay") for k in names}
    spot = _opinion_spotcheck(rep["ledger"], rep["run_id"], data_dir / "opinion_spotcheck.md")
    led = Ledger(rep["ledger"])
    ops = [v["output"] for v in led.outputs(rep["run_id"], "opinion").values()]
    led.close()
    claims = [c for o in ops for k in ("bull_points", "bear_points", "risks") for c in o.get(k, [])]
    return {
        "gate": "phase5_analysts",
        "mode": "replay",
        "metrics": metrics,
        "checks": {
            "opinions": len(ops),
            "vc_score_none": sum(1 for o in ops if o.get("vc_score") is None),
            "claims_without_evidence": sum(1 for c in claims if not c.get("evidence")),
            "spotcheck_file": str(spot),
            "status_counts": rep["status_counts"],
            "spend": rep["spend"],
            "manual_spot_check": "pending user review (Open questions)",
        },
        "reports": [rep["report_path"]],
    }


ANALYSIS_STAGES = ("business_model", "competitors", "opinion")


def _stage_rows(ledger_path: str | Path, run_id: str, stage: str) -> dict[str, tuple[float, int, Any]]:
    led = Ledger(ledger_path)
    rows = led._x(  # noqa: SLF001 - eval reads raw timestamps to prove what was recomputed
        "SELECT company_id, created_at, taxonomy_version, output_json FROM stage_outputs WHERE run_id=? AND stage=?",
        (run_id, stage),
    )
    led.close()
    return {r["company_id"]: (r["created_at"], r["taxonomy_version"], json.loads(r["output_json"])) for r in rows}


def _product(card: str) -> str:
    import re

    m = re.search(r"Products: ([^|]+)", card)
    return m.group(1).split(",")[0].strip().lower() if m else ""


def phase6(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """dev set: run; add a taxonomy merge + a classification override; resume (loop-back); then a fresh run."""
    import time

    from sector_analyst.config import ROOT
    from sector_analyst.graph.build import run_pipeline

    stamp = time.strftime("%Y%m%d_%H%M%S")
    d = ROOT / "runs" / "eval" / f"{stamp}_phase6"
    d.mkdir(parents=True, exist_ok=True)
    led_path, inp = d / "ledger.db", data_dir / "dev_input.xlsx"
    rid = run_pipeline(inp, d / "a.xlsx", mode="mock", ledger_path=led_path, run_id="p6a", eval_mode=True)
    led = Ledger(led_path)
    cls = {c: v["output"] for c, v in led.outputs(rid, "classify").items()}
    cards = {c: (v["output"] or {}).get("card", "") for c, v in led.outputs(rid, "profile").items()}
    tax_before = led.get_output(rid, "__run__", "taxonomy")
    led.close()
    by_leaf: dict[str, list[str]] = {}
    for c, r in sorted(cls.items()):
        by_leaf.setdefault(r["leaf_id"], []).append(c)
    leaves = sorted(lf for lf in by_leaf if lf != "unclassified")
    # override target pair: two companies with the same product in the same leaf (C corrected, Y should follow)
    pair = next(
        (
            (a, b)
            for lf in leaves
            for i, a in enumerate(by_leaf[lf])
            for b in by_leaf[lf][i + 1 :]
            if _product(cards.get(a, "")) and _product(cards.get(a, "")) == _product(cards.get(b, ""))
        ),
        None,
    )
    if pair is None:
        raise RuntimeError("no same-product pair in dev set for the correction test")
    c_id, y_id = pair
    target = next(lf for lf in leaves if lf.split(".")[:2] != cls[c_id]["leaf_id"].split(".")[:2])
    merge = next(lf for lf in leaves if len(by_leaf[lf]) >= 2 and lf not in (cls[c_id]["leaf_id"], target))
    corr = [
        {"node_id": merge, "field": "merge_into", "old": merge, "new": target, "note": "gate: forced taxonomy change"},
        {"company_id": c_id, "field": "leaf_id", "old": cls[c_id]["leaf_id"], "new": target, "note": "gate"},
    ]
    from sector_analyst.config import load_settings as _ls
    from sector_analyst.store.corrections import Corrections

    Corrections(led_path.with_name("corrections.json"), _ls()).add(corr)
    before = {s: _stage_rows(led_path, rid, s) for s in ("classify", *ANALYSIS_STAGES)}
    run_pipeline(inp, d / "a.xlsx", mode="mock", ledger_path=led_path, resume=rid, eval_mode=True)
    after = {s: _stage_rows(led_path, rid, s) for s in ("classify", *ANALYSIS_STAGES)}
    changed_cls = {
        c
        for c, (ts, ver, out) in after["classify"].items()
        if c not in before["classify"] or ts != before["classify"][c][0]
    }
    stale_expected = {
        c
        for c in changed_cls
        if after["classify"][c][1] > before["classify"].get(c, (0, 0, None))[1]
        or after["classify"][c][2]["leaf_id"] != before["classify"].get(c, (0, 0, {"leaf_id": None}))[2]["leaf_id"]
    }
    recomputed = {
        s: {c for c, (ts, _v, _o) in after[s].items() if c not in before[s] or ts != before[s][c][0]}
        for s in ANALYSIS_STAGES
    }
    older_only = all(
        before[s][c][1] < after["classify"][c][1] for s in ANALYSIS_STAGES for c in recomputed[s] if c in before[s]
    )
    stale_ok = all(recomputed[s] == stale_expected for s in ANALYSIS_STAGES) and older_only and bool(stale_expected)
    led = Ledger(led_path)
    comps = led.companies(rid)
    tax_after = led.get_output(rid, "__run__", "taxonomy")
    led.close()
    wb_rows = excel_io.read_workbook_values(d / "a.xlsx")["Companies"][1:]
    dupes = (len(comps) - len({c["company_id"] for c in comps})) + (len(wb_rows) - len({r[2] for r in wb_rows}))
    # persistence: a fresh run in the same place picks the corrections up
    rid_b = run_pipeline(inp, d / "b.xlsx", mode="mock", ledger_path=led_path, run_id="p6b", eval_mode=True)
    led = Ledger(led_path)
    cls_b = {c: v["output"] for c, v in led.outputs(rid_b, "classify").items()}
    tax_b = led.get_output(rid_b, "__run__", "taxonomy")
    led.close()
    persisted = (
        cls_b[c_id]["leaf_id"] == target
        and cls_b[c_id]["pass_used"] == "correction"
        and cls_b.get(y_id, {}).get("leaf_id") == target
        and merge not in json.dumps(tax_b)
    )
    metrics = {
        "stale_recompute_only": _metric("stale_recompute_only", stale_ok, len(stale_expected), "mock"),
        "duplicate_rows_after_loopback": _metric("duplicate_rows_after_loopback", dupes, len(comps), "mock"),
        "correction_persistence": _metric("correction_persistence", persisted, 2, "mock"),
    }
    return {
        "gate": "phase6_review",
        "mode": "mock",
        "metrics": metrics,
        "checks": {
            "corrections": corr,
            "taxonomy_version_before_after": [tax_before["version"], tax_after["version"]],
            "reclassified": len(changed_cls),
            "stale_expected": len(stale_expected),
            "recomputed": {s: len(v) for s, v in recomputed.items()},
            "untouched_analyses": len(after["opinion"]) - len(recomputed["opinion"]),
            "corrected_company": [c_id, cls_b[c_id]],
            "nudged_company": [y_id, cls_b.get(y_id)],
            "ledger": str(led_path),
        },
    }


def phase7(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Full 8-sheet workbook on the adversarial set (formula injection) + the recorded manual UI walkthrough."""
    from sector_analyst.config import ROOT
    from sector_analyst.graph.build import run_pipeline

    adv = harness.run_eval(
        "adversarial",
        run_pipeline,
        mode="mock",
        data_dir=data_dir,
        metric_names=["formula_injection_unsanitized_cells"],
    )
    sheets = excel_io.read_workbook_values(adv["workbook"])
    names = [k for k in sheets if not k.startswith("__")]
    checklist = json.loads((ROOT / "eval" / "ui_checklist.json").read_text())
    ok = bool(checklist.get("passed")) and all(s.get("passed") for s in checklist.get("steps", []))
    return {
        "gate": "phase7_ui",
        "mode": "mock",
        "metrics": {
            "ui_manual_checklist_passed": _metric("ui_manual_checklist_passed", ok, len(checklist["steps"]), "manual"),
            "formula_injection_unsanitized_cells": _pick(adv, "formula_injection_unsanitized_cells", "mock"),
        },
        "checks": {
            "sheets": names,
            "all_8_sheets": len(names) == 8,
            "checklist_verified_by": checklist.get("verified_by"),
            "checklist_date": checklist.get("date"),
        },
        "reports": [adv["report_path"]],
    }


def phase8(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """One fresh run of every gate 0-7 on the final code; all_hard_metrics_pass = every hard metric passes."""
    import time

    results, metrics, failed = {}, {}, []
    for n in range(8):
        t0 = time.time()
        res = globals()[f"phase{n}"](data_dir)
        results[f"phase{n}"] = {"seconds": round(time.time() - t0, 1), "reports": res.get("reports", [])}
        for k, m in res["metrics"].items():
            metrics[f"p{n}.{k}"] = m
            if m.get("hard") and m.get("pass") is not True:
                failed.append(f"p{n}.{k}")
    all_ok = not failed
    metrics["all_hard_metrics_pass"] = _metric("all_hard_metrics_pass", all_ok, len(metrics), "mock/replay/fault")
    return {
        "gate": "phase8_release",
        "mode": "mock/replay/fault",
        "metrics": metrics,
        "checks": {"failed_hard_metrics": failed, "per_gate": results},
    }
