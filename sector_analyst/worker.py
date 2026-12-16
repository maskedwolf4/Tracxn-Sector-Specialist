"""Background worker and run-status API (used by the Streamlit UI; the UI never blocks on the graph).

start_run() launches `python -m sector_analyst.cli run ...` as a detached process keyed by run_id.
run_status() reads progress from the ledger only, so a browser refresh can re-attach by run_id.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from sector_analyst.config import ROOT
from sector_analyst.models.schemas import TERMINAL
from sector_analyst.store.ledger import Ledger


def start_run(
    input_path: str | Path,
    out_path: str | Path,
    run_id: str,
    *,
    ledger_path: str | Path,
    mode: str = "mock",
    max_cost: float | None = None,
    resume: bool = False,
    extra_args: list[str] | None = None,
) -> int:
    """Spawn the pipeline in its own session; returns the pid. Logs go to runs/<run_id>.log."""
    args = [
        sys.executable,
        "-m",
        "sector_analyst.cli",
        "run",
        str(input_path),
        "-o",
        str(out_path),
        "--mode",
        mode,
        "--ledger",
        str(ledger_path),
        "--yes",
    ]
    args += ["--resume", run_id] if resume else ["--run-id", run_id]
    if max_cost is not None:
        args += ["--max-cost", str(max_cost)]
    args += extra_args or []
    log = Path(ledger_path).parent / f"{run_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as fh:
        proc = subprocess.Popen(args, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    return proc.pid


def is_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # reap if it is our child and has exited (zombie)
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


def stop_run(pid: int) -> None:
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except OSError:
        pass


def run_status(ledger_path: str | Path, run_id: str) -> dict[str, Any]:
    led = Ledger(ledger_path)
    try:
        run = led.get_run(run_id)
        if run is None:
            return {"run_id": run_id, "exists": False}
        import json

        meta = json.loads(run.get("meta_json") or "{}")
        counts = led.status_counts(run_id)
        total = sum(counts.values())
        done = sum(v for k, v in counts.items() if k in TERMINAL)
        stages: dict[str, int] = {}
        for c in led.companies(run_id):
            if c["status"] not in TERMINAL:
                stages[c["stage"]] = stages.get(c["stage"], 0) + 1
        return {
            "run_id": run_id,
            "exists": True,
            "status": run["status"],
            "mode": run["mode"],
            "total": total,
            "done": done,
            "progress": done / total if total else 0.0,
            "counts": counts,
            "in_flight": stages,
            "spend": led.total_spend(run_id),
            "taxonomy_version": run.get("taxonomy_version"),
            "meta": meta,
            "pid_alive": is_alive(meta.get("pid")),
            "resuming": run["status"].startswith("awaiting") and is_alive(meta.get("resume_pid")),
            "recent_events": [
                {k: e[k] for k in ("ts", "level", "code", "company_id", "detail")}
                for e in led.events(run_id)[-15:]
                if e["code"] != "CACHE_HIT"
            ],
        }
    finally:
        led.close()


def resume_review(run_id: str, *, ledger_path: str | Path, decision: dict[str, Any] | None) -> int:
    """Answer a paused run (taxonomy review or review queue) in the background; returns the pid."""
    import json

    args = [sys.executable, "-m", "sector_analyst.cli", "resume-review", run_id, "--ledger", str(ledger_path)]
    if decision:
        d = Path(ledger_path).parent / run_id
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"decision_{len(list(d.glob('decision_*.json'))) + 1}.json"
        f.write_text(json.dumps(decision, indent=2))
        args += ["--file", str(f)]
    log = Path(ledger_path).parent / f"{run_id}.log"
    with log.open("ab") as fh:
        proc = subprocess.Popen(args, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    led = Ledger(ledger_path)
    led.set_run(run_id, meta={"resume_pid": proc.pid})  # status stays "awaiting_*" until the child picks it up
    led.close()
    return proc.pid
