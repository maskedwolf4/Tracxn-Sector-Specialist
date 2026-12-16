"""Runtime graph (ARCHITECTURE.md §4) and the run_pipeline entry point.

ingest -> shard_dispatcher -(Send x shard_size)-> company -> shard_commit -> (loop | finalize_map)
       -> industry_definer -> taxonomy_proposer -> taxonomy_review -> classifier <-> taxonomy_qa
       -> analysis_start -> (business_model ∥ competitors) -> opinion -> reviewer (<-> analysis_start)
       -> human_review (-> apply_corrections -> classifier ...) -> excel_writer
The RunContext (ledger, budget, providers) is closed over by node functions; it is never put in state.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send

from sector_analyst.agents import excel_writer
from sector_analyst.config import ROOT, load_settings
from sector_analyst.graph import reduce_analysis, reduce_taxonomy, review
from sector_analyst.graph.company_subgraph import process_company
from sector_analyst.graph.state import GraphState
from sector_analyst.guardrails.budget import Budget
from sector_analyst.guardrails.input import read_input
from sector_analyst.models.schemas import TERMINAL, InputRow
from sector_analyst.runtime import RunContext
from sector_analyst.store import taxonomy as tax_store
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import replay

DEFAULT_LEDGER = ROOT / "runs" / "ledger.db"


def build_graph(
    ctx: RunContext,
    input_path: str | Path,
    out_path: str | Path,
    checkpointer: Any = None,
) -> Any:
    s = ctx.settings.guardrails
    shard_size = int(s.scale["shard_size"])

    def ingest(state: GraphState) -> dict[str, Any]:
        rows = read_input(input_path)
        known = {c["company_id"]: c for c in ctx.ledger.companies(ctx.run_id)}
        for r in rows:
            if r.company_id not in known:
                ctx.ledger.add_company(ctx.run_id, r)
            if r.status:
                ctx.ledger.set_company(
                    ctx.run_id, r.company_id, status=r.status, stage="ingest", reason_codes=r.reason_codes
                )
        work = [r.company_id for r in rows if not r.status]
        ctx.event("INGEST", f"{len(rows)} rows, {len(work)} to process")
        return {"input_rows": [r.model_dump() for r in rows], "work_ids": work, "cursor": 0, "aborted": None}

    def shard_dispatcher(state: GraphState) -> dict[str, Any]:
        cur = state.get("cursor", 0)
        if state.get("aborted"):
            return {"shard": []}
        ids = state.get("work_ids", [])[cur : cur + shard_size]
        return {"shard": ids, "cursor": cur + len(ids)}

    def route_shard(state: GraphState) -> Any:
        if not state.get("shard"):
            return "finalize_map"
        rows = {r["company_id"]: r for r in state["input_rows"]}
        return [Send("company", {"row": rows[cid]}) for cid in state["shard"]]

    def company(payload: dict[str, Any]) -> dict[str, Any]:
        row = InputRow.model_validate(payload["row"])
        if ctx.budget.stopped:
            ctx.ledger.set_company(
                ctx.run_id,
                row.company_id,
                status="skipped_budget",
                stage="skipped",
                reason_codes=row.reason_codes + ["BUDGET_EXCEEDED"],
            )
            return {"profiles": {}}
        try:
            prof = process_company(ctx, row)
        except Exception as e:  # noqa: BLE001 - fault isolation: one company never stops the run
            ctx.event("COMPANY_ERROR", f"{type(e).__name__}: {e}", company_id=row.company_id, level="error")
            ctx.ledger.set_company(
                ctx.run_id,
                row.company_id,
                status="failed",
                stage="error",
                reason_codes=row.reason_codes + ["PROVIDER_FAILURE"],
            )
            prof = None
        return {"profiles": {row.company_id: prof} if prof else {}}

    def shard_commit(state: GraphState) -> dict[str, Any]:
        return {"aborted": run_level_check(ctx)}

    def finalize_map(state: GraphState) -> dict[str, Any]:
        reason = state.get("aborted")
        for c in ctx.ledger.companies(ctx.run_id):
            if c["status"] not in TERMINAL:
                if ctx.budget.stopped or reason == "budget":
                    st, code = "skipped_budget", "BUDGET_EXCEEDED"
                elif reason == "quality_gate":  # the sheet as a whole was judged garbage; rows not attempted
                    st, code = "skipped_invalid", "INVALID_INPUT"
                else:
                    st, code = "failed", "PROVIDER_FAILURE"
                ctx.ledger.set_company(
                    ctx.run_id, c["company_id"], status=st, stage="aborted", reason_codes=c["reason_codes"] + [code]
                )
        return {}

    def write_excel(state: GraphState) -> dict[str, Any]:
        res = excel_writer.run(ctx, out_path=out_path, extra={"aborted": state.get("aborted")})
        return {"workbook": (res.output or {}).get("path")}

    g = StateGraph(GraphState)
    g.add_node("ingest", ingest)
    g.add_node("shard_dispatcher", shard_dispatcher)
    g.add_node("company", company)
    g.add_node("shard_commit", shard_commit)
    g.add_node("finalize_map", finalize_map)
    g.add_node("excel_writer", write_excel)
    g.add_edge(START, "ingest")
    g.add_edge("ingest", "shard_dispatcher")
    g.add_conditional_edges("shard_dispatcher", route_shard, ["company", "finalize_map"])
    g.add_edge("company", "shard_commit")
    g.add_edge("shard_commit", "shard_dispatcher")
    g.add_node("analysis_start", lambda state: {})  # join point: taxonomy QA loop exits here
    reduce_taxonomy.add_to_graph(g, ctx, "finalize_map", "analysis_start")
    reduce_analysis.add_to_graph(g, ctx, "analysis_start", "reviewer")
    review.add_to_graph(g, ctx)
    g.add_edge("excel_writer", END)
    return g.compile(checkpointer=checkpointer)


def run_level_check(ctx: RunContext) -> str | None:
    """Budget stop, provider outage and garbage-input gates between shards."""
    if ctx.budget.stopped:
        ctx.event("RUN_ABORT", "run budget exhausted", level="warning")
        return "budget"
    comps = ctx.ledger.companies(ctx.run_id)
    done = [c for c in comps if c["status"] in TERMINAL and c["status"] != "skipped_invalid"]
    fl = load_settings().fallbacks.run_level
    tail = 0
    for c in sorted(done, key=lambda c: c["updated_at"]):
        tail = tail + 1 if c["status"] == "failed" else 0
    if tail >= fl["max_consecutive_failed_companies"]:
        ctx.event("RUN_ABORT", f"{tail} consecutive failed companies (provider outage)", level="error")
        return "provider_outage"
    gate = ctx.settings.guardrails.run_gate
    if ctx.extras.get("quality_gate", True) and len(done) >= gate["min_sample_size_for_gate"]:
        frac = sum(1 for c in done if c["status"] == "unresolvable") / len(done)
        if frac > gate["max_unresolvable_fraction"]:
            ctx.event(
                "RUN_ABORT", f"unresolvable fraction {frac:.2f} > {gate['max_unresolvable_fraction']}", level="error"
            )
            return "quality_gate"
    return None


def make_context(
    *,
    mode: str,
    run_id: str,
    ledger: Ledger,
    max_cost: float | None = None,
    eval_mode: bool = False,
    cassette: str | Path | None = None,
    record: bool = False,
    outage: set[str] | None = None,
    use_cache: bool = True,
) -> RunContext:
    spent = ledger.total_spend(run_id)["cost_usd"] if ledger.get_run(run_id) else 0.0
    calls = {c: (v["output"] or {}).get("calls", {}) for c, v in ledger.outputs(run_id, "company_done").items()}
    budget = Budget(
        max_cost_usd=max_cost,
        spent_cost=spent,
        spent_by_company=ledger.spend_by_company(run_id),
        calls_by_company=calls,
        run_calls=ledger.run_calls(run_id),
        on_reserve=lambda kind: ledger.add_run_call(run_id, kind),
    )
    ctx = RunContext(run_id=run_id, ledger=ledger, budget=budget, mode=mode, eval_mode=eval_mode, use_cache=use_cache)
    if mode == "live":
        ctx.settings = ctx.settings.for_live()  # OpenAI, or Groq when OPENAI_API_KEY is missing
    replay.wire(ctx, cassette=cassette, record=record, outage=outage)
    return ctx


def new_run_id(input_path: str | Path) -> str:
    h = hashlib.sha256(Path(input_path).read_bytes()).hexdigest()[:6]
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{h}"


def run_pipeline(
    input_path: str | Path,
    out_path: str | Path,
    *,
    mode: str = "mock",
    ledger_path: str | Path | None = None,
    run_id: str | None = None,
    resume: str | None = None,
    max_cost: float | None = None,
    eval_mode: bool = False,
    cassette: str | Path | None = None,
    record: bool = False,
    outage: set[str] | None = None,
    use_cache: bool = True,
    quality_gate: bool = True,
    checkpointer: Any = None,
    review_taxonomy: bool = False,
    taxonomy_decision: dict[str, Any] | None = None,
    review_queue: bool = False,
    review_decision: dict[str, Any] | None = None,
    corrections_path: str | Path | None = None,
) -> str:
    """Run the full graph; returns the run_id. The workbook is always written (partial on abort).

    review_taxonomy: pause at taxonomy_review (LangGraph interrupt, SQLite checkpointer next to the ledger);
    the run ends with status `awaiting_taxonomy_review`. Resume it with resume=RUN_ID and
    taxonomy_decision={"nodes": [...]} (edited tree) or {} (approve as proposed).
    review_queue: also pause at human_review (status `awaiting_review`); resume with
    review_decision={"corrections": [...]} ({} to finish). Corrections persist in corrections.json next to the ledger.
    """
    if mode == "live":
        load_settings().for_live().pricing("live")  # refuses to start while pricing is null
    ledger = Ledger(ledger_path or DEFAULT_LEDGER)
    rid = resume or run_id or new_run_id(input_path)
    if resume and ledger.get_run(resume) is None:
        raise ValueError(f"unknown run {resume}")
    in_hash = hashlib.sha256(Path(input_path).read_bytes()).hexdigest()[:16]
    ledger.create_run(rid, in_hash, load_settings().config_hash, mode, {"max_cost_usd": max_cost})
    ledger.set_run(rid, status="running", meta={"input": str(input_path), "out": str(out_path), "pid": _pid()})
    ctx = make_context(
        mode=mode,
        run_id=rid,
        ledger=ledger,
        max_cost=max_cost,
        eval_mode=eval_mode,
        cassette=cassette,
        record=record,
        outage=outage,
        use_cache=use_cache,
    )
    ctx.extras["quality_gate"] = quality_gate
    ctx.extras["review_taxonomy"] = review_taxonomy or taxonomy_decision is not None
    ctx.extras["review_queue"] = review_queue or review_decision is not None
    if review_queue:
        ledger.set_run(rid, meta={"review_queue": True})  # a later resume (e.g. after taxonomy review) keeps it
    if ledger.path != ":memory:":
        from sector_analyst.store.corrections import Corrections

        ctx.corrections = Corrections(corrections_path or Path(ledger.path).with_name("corrections.json"), ctx.settings)
    conn = None
    if (ctx.extras["review_taxonomy"] or ctx.extras["review_queue"]) and checkpointer is None:
        import sqlite3

        from langgraph.checkpoint.sqlite import SqliteSaver

        conn = sqlite3.connect(str(Path(ledger.path).with_name("checkpoints.db")), check_same_thread=False)
        checkpointer = SqliteSaver(conn)
    graph = build_graph(ctx, input_path, out_path, checkpointer=checkpointer)
    n_work = len(read_input(input_path))
    s = ctx.settings.guardrails
    limit = (
        s.loops["recursion_limit_base"]
        + s.loops["recursion_limit_per_shard"] * math.ceil(max(n_work, 1) / s.scale["shard_size"] + 1) * 2
    )
    config = {
        "recursion_limit": max(limit, 200),
        "max_concurrency": s.scale["max_concurrent_companies"],
        "configurable": {"thread_id": rid},
    }
    try:
        decision = taxonomy_decision if taxonomy_decision is not None else review_decision
        # an empty dict would be read by LangGraph as an (empty) interrupt-id -> value map and resume nothing
        start: Any = Command(resume=decision or {"approve": True}) if decision is not None else {"run_id": rid}
        final = graph.invoke(start, config)
        if final.get("__interrupt__"):
            req = final["__interrupt__"][0].value
            kind = req.get("kind")
            body = req.get("proposed") if kind == "taxonomy_review" else {"queue": req.get("queue", [])}
            path = tax_store.run_dir(ctx) / (
                "taxonomy_proposed.json" if kind == "taxonomy_review" else "review_queue.json"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(body, indent=2))
            status = "awaiting_taxonomy_review" if kind == "taxonomy_review" else "awaiting_review"
            ledger.set_run(
                rid,
                status=status,
                meta={
                    "interrupt": kind,
                    "interrupt_file": str(path),
                    **({"proposed_taxonomy": str(path)} if kind == "taxonomy_review" else {}),
                },
            )
            return rid
        status = "aborted" if final.get("aborted") else "completed"
        ledger.set_run(
            rid,
            status=status,
            meta={
                "aborted": final.get("aborted"),
                "workbook": final.get("workbook"),
                "cassette_misses": getattr(ctx.extras.get("cassette"), "misses", 0),
                "faults_injected": dict(getattr(ctx.extras.get("faults"), "injected", {})),
            },
        )
    except Exception as e:
        ledger.set_run(rid, status="error", meta={"error": f"{type(e).__name__}: {e}"})
        excel_writer.run(ctx, out_path=out_path, extra={"error": str(e)})  # partial output even on crash
        raise
    finally:
        ledger.close()
        if conn is not None:
            conn.close()
    return rid


def _pid() -> int:
    import os

    return os.getpid()
