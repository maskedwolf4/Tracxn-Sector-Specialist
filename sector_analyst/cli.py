"""Command line entry point: python -m sector_analyst.cli <command>."""

from __future__ import annotations

import argparse
import json
import sys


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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sector_analyst")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-testset", help="build eval sets from yc-oss (or the offline synthetic stand-in)")
    b.add_argument("--source", default="synthetic", help="synthetic (offline) | url (download yc-oss) | PATH.json")
    b.set_defaults(fn=cmd_build_testset)
    g = sub.add_parser("gate", help="run a phase gate offline and print the metric table")
    g.add_argument("phase", type=int)
    g.set_defaults(fn=cmd_gate)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
