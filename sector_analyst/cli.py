"""Command line entry point: python -m sector_analyst.cli <command>."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _print(obj: object) -> None:
    sys.stdout.write((json.dumps(obj, indent=1, default=str) if not isinstance(obj, str) else obj) + "\n")


def cmd_build_testset(a: argparse.Namespace) -> int:
    from sector_analyst.eval.yc_loader import build_all

    m = build_all(a.source)
    _print(
        {k: m[k] for k in ("source", "source_hash", "fields", "cohort_counts", "adversarial_counts", "stratification")}
    )
    return 0


def cmd_gate(a: argparse.Namespace) -> int:
    from sector_analyst.eval import gates
    from sector_analyst.eval.report import metric_table, write_report

    fn = getattr(gates, f"phase{a.phase}", None)
    if fn is None:
        _print(f"no gate runner for phase {a.phase}")
        return 2
    res = fn()
    path = write_report(
        {"set": f"gate_phase{a.phase}", "mode": res.get("mode", "mock"), **res}, name=f"gate_phase{a.phase}"
    )
    _print(metric_table(res["metrics"], res.get("mode", "mock")))
    _print(f"report: {path}")
    hard_fail = [k for k, m in res["metrics"].items() if not k.startswith("_") and m["hard"] and m["pass"] is not True]
    _print("GATE PASS" if not hard_fail else f"GATE FAIL: {hard_fail}")
    return 0 if not hard_fail else 1


def _outage(v: str | None) -> set[str] | None:
    return {x.strip() for x in v.split(",") if x.strip()} if v else None


def cmd_run(a: argparse.Namespace) -> int:
    from sector_analyst.graph.build import run_pipeline

    if a.mode == "live" and not a.yes:
        est = _estimate(a.input, a.assume_pricing or False, a.mode, a.ledger)
        from sector_analyst.config import load_settings

        if est["estimated_cost_usd"] > load_settings().guardrails.budget.require_confirmation_above_estimated_usd:
            _print(est)
            _print("Estimated cost exceeds the confirmation threshold; re-run with --yes to proceed.")
            return 3
    rid = run_pipeline(
        a.input,
        a.output,
        mode=a.mode,
        ledger_path=a.ledger,
        resume=a.resume,
        run_id=a.run_id,
        max_cost=a.max_cost,
        cassette=a.cassette,
        record=a.record,
        outage=_outage(a.outage),
        eval_mode=a.eval_mode,
        quality_gate=not a.no_quality_gate,
        review_taxonomy=a.review_taxonomy,
        review_queue=a.review,
    )
    return _report_run(a, rid)


def _report_run(a: argparse.Namespace, rid: str) -> int:
    from sector_analyst.graph.build import DEFAULT_LEDGER
    from sector_analyst.store.ledger import Ledger

    led = Ledger(a.ledger or DEFAULT_LEDGER)
    run = led.get_run(rid) or {}
    out = {
        "run_id": rid,
        "status": run.get("status"),
        "counts": led.status_counts(rid),
        "spend": led.total_spend(rid),
        "workbook": a.output,
    }
    meta = json.loads(run.get("meta_json") or "{}")
    if run.get("status") == "awaiting_taxonomy_review":
        out["next"] = (
            f"edit {meta.get('interrupt_file')} if needed (keep {{'nodes': [...]}}), then: resume-review {rid}"
        )
    elif run.get("status") == "awaiting_review":
        out["next"] = (
            f"read {meta.get('interrupt_file')}; to correct, write {{'corrections': [...]}} to a file and run "
            f"resume-review {rid} --file FILE (no --file finishes the run)"
        )
    _print(out)
    return 0


def cmd_resume_review(a: argparse.Namespace) -> int:
    """Resume a run paused for taxonomy review or for the review queue, with an optional decision file."""
    from sector_analyst.graph.build import DEFAULT_LEDGER, run_pipeline
    from sector_analyst.store.ledger import Ledger

    led = Ledger(a.ledger or DEFAULT_LEDGER)
    run = led.get_run(a.run_id)
    led.close()
    if run is None or run["status"] not in ("awaiting_taxonomy_review", "awaiting_review"):
        _print(f"run {a.run_id} is not paused for review")
        return 2
    meta = json.loads(run.get("meta_json") or "{}")
    decision = json.loads(Path(a.file).read_text()) if a.file else {}
    key = "taxonomy_decision" if run["status"] == "awaiting_taxonomy_review" else "review_decision"
    a.output = meta["out"]
    rid = run_pipeline(
        meta["input"],
        meta["out"],
        mode=run["mode"],
        ledger_path=a.ledger,
        resume=a.run_id,
        cassette=a.cassette,
        max_cost=(json.loads(run.get("budget_json") or "{}") or {}).get("max_cost_usd"),
        review_queue=bool(meta.get("review_queue")),
        **{key: decision},
    )
    return _report_run(a, rid)


def _measured_cost_per_company(ledger_path: str | None, mode: str) -> tuple[float, str] | None:
    """Cost per processed company of the latest completed run (>= 10 companies) in this ledger and mode."""
    from sector_analyst.store.ledger import Ledger

    if not ledger_path or not Path(ledger_path).exists():
        return None
    led = Ledger(ledger_path)
    try:
        for run in reversed(led.list_runs()):
            if run["status"] != "completed" or run["mode"] != mode:
                continue
            n = sum(1 for c in led.companies(run["run_id"]) if c["status"] not in ("skipped_invalid", "skipped_budget"))
            if n >= 10:
                return led.total_spend(run["run_id"])["cost_usd"] / n, f"measured on run {run['run_id']}"
    finally:
        led.close()
    return None


def _estimate(path: str, assume_pricing: bool, mode: str, ledger_path: str | None = None) -> dict:
    from sector_analyst.config import load_settings
    from sector_analyst.guardrails.input import read_input

    s = load_settings().for_live() if mode == "live" else load_settings()
    rows = read_input(path)
    n = sum(1 for r in rows if not r.status)
    if s.pricing_ready():
        tokens, search = s.pricing("live")
        basis = "config/models.json"
    elif assume_pricing or mode != "live":
        tokens, search = s.pricing("mock")
        basis = "config/mock_pricing.json (PLACEHOLDER prices)"
    else:
        return {
            "rows": len(rows),
            "to_process": n,
            "error": "pricing is null in config/models.json; pass --assume-pricing for a placeholder estimate",
        }
    d = s.models.estimator_defaults
    w, r = s.models.tiers["worker"].model, s.models.tiers["reasoner"].model
    per = (
        (d["profiler_input_tokens"] + d["resolver_input_tokens"] + d["classifier_input_tokens"]) * tokens[w]["input"]
        + d["profiler_output_tokens"] * tokens[w]["output"]
        + d["reasoner_calls_per_company"]
        * (d["opinion_input_tokens"] * tokens[r]["input"] + d["reasoner_output_tokens"] * tokens[r]["output"])
    ) / 1e6 + d["searches_per_company"] * (search["tavily"] or 0)
    measured = _measured_cost_per_company(ledger_path, mode)
    if measured is not None:
        per, how = measured
        basis = f"{basis}; {how}"
    return {
        "rows": len(rows),
        "to_process": n,
        "estimated_cost_usd": round(per * n, 4),
        "estimated_cost_per_company_usd": round(per, 5),
        "pricing_basis": basis,
        "budget_per_run_usd": s.guardrails.budget.per_run.max_cost_usd,
        "requires_confirmation": per * n > s.guardrails.budget.require_confirmation_above_estimated_usd,
    }


def cmd_estimate(a: argparse.Namespace) -> int:
    _print(_estimate(a.input, a.assume_pricing, a.mode, a.ledger))
    return 0


def cmd_eval(a: argparse.Namespace) -> int:
    from sector_analyst.eval import harness
    from sector_analyst.eval.report import metric_table
    from sector_analyst.graph.build import run_pipeline

    cassette = a.cassette or (f"eval/data/cassettes/{a.set}.db" if a.mode in ("replay", "fault") or a.record else None)
    if a.mode == "fault" and a.cassette is None and not __import__("os").path.exists(cassette or ""):
        cassette = None  # fault on top of the mock simulator when no cassette was recorded
    res = harness.run_eval(
        a.set,
        run_pipeline,
        mode=a.mode,
        run_kwargs={"cassette": cassette, "record": a.record, "max_cost": a.max_cost, "outage": _outage(a.outage)},
    )
    _print(metric_table(res["metrics"], a.mode))
    _print({k: res[k] for k in ("rows", "seconds", "status_counts", "spend", "report_path")})
    return 0


def cmd_judge_pairs(a: argparse.Namespace) -> int:
    from sector_analyst.eval.harness import write_judge_todo

    _print(str(write_judge_todo(a.ledger, a.run_id, a.set)))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sector_analyst")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-testset", help="build eval sets from yc-oss (or the offline synthetic stand-in)")
    b.add_argument("--source", default="synthetic", help="synthetic (offline) | url (download yc-oss) | PATH.json")
    b.set_defaults(fn=cmd_build_testset)
    g = sub.add_parser("gate", help="run a phase gate offline and print the metric table")
    g.add_argument("phase", type=int)
    g.set_defaults(fn=cmd_gate)
    modes = ["live", "replay", "fault", "mock"]
    r = sub.add_parser("run", help="run the pipeline on an input sheet")
    r.add_argument("input")
    r.add_argument("-o", "--output", required=True)
    r.add_argument("--mode", choices=modes, default="mock")
    r.add_argument("--max-cost", type=float, default=None, help="per-run cost cap (USD), overrides guardrails.json")
    r.add_argument("--resume", default=None, metavar="RUN_ID")
    r.add_argument("--run-id", default=None)
    r.add_argument("--ledger", default=None)
    r.add_argument("--cassette", default=None)
    r.add_argument("--record", action="store_true", help="record provider responses to --cassette")
    r.add_argument("--outage", default=None, help="comma list of providers forced down, e.g. tavily,openai")
    r.add_argument("--assume-pricing", action="store_true")
    r.add_argument("--yes", action="store_true", help="skip the cost confirmation for live runs")
    r.add_argument("--eval-mode", action="store_true", help="exclude YC directory domains from search (eval runs)")
    r.add_argument("--no-quality-gate", action="store_true", help="disable the run-level garbage-input gate")
    r.add_argument("--review-taxonomy", action="store_true", help="pause for human taxonomy review before classifying")
    r.add_argument("--review", action="store_true", help="pause at the review queue for human corrections")
    r.set_defaults(fn=cmd_run)
    t = sub.add_parser("resume-review", help="resume a run paused for taxonomy review or the review queue")
    t.add_argument("run_id")
    t.add_argument("--file", default=None, help="taxonomy {'nodes': [...]} or {'corrections': [...]}; omit to approve")
    t.add_argument("--ledger", default=None)
    t.add_argument("--cassette", default=None)
    t.set_defaults(fn=cmd_resume_review)
    e = sub.add_parser("estimate", help="dry-run cost/time estimate")
    e.add_argument("input")
    e.add_argument("--mode", choices=modes, default="live")
    e.add_argument("--assume-pricing", action="store_true")
    e.add_argument("--ledger", default=None, help="use the measured cost of the latest completed run in this ledger")
    e.set_defaults(fn=cmd_estimate)
    v = sub.add_parser("eval", help="run an eval set and score it")
    v.add_argument("--set", required=True, choices=["smoke", "dev", "standard", "scale", "adversarial"])
    v.add_argument("--mode", choices=modes, default="mock")
    v.add_argument("--cassette", default=None)
    v.add_argument("--record", action="store_true")
    v.add_argument("--max-cost", type=float, default=None)
    v.add_argument("--outage", default=None)
    v.set_defaults(fn=cmd_eval)
    j = sub.add_parser("judge-pairs", help="write summary/truth pairs for human judge calibration")
    j.add_argument("--ledger", required=True)
    j.add_argument("--run-id", required=True)
    j.add_argument("--set", default="dev")
    j.set_defaults(fn=cmd_judge_pairs)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    from dotenv import load_dotenv

    from sector_analyst.config import ROOT

    load_dotenv(ROOT / ".env")  # API keys; already-exported variables win
    raise SystemExit(main())
