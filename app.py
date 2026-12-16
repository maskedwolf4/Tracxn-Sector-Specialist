"""Streamlit UI: upload -> estimate -> background run -> live progress -> taxonomy review -> review queue -> download.

The pipeline always runs in a separate process (sector_analyst.worker); this page only reads the ledger, so it
never blocks and a browser refresh re-attaches through the `run` query parameter.
Run: streamlit run app.py
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

from sector_analyst import worker
from sector_analyst.cli import _estimate
from sector_analyst.config import ROOT, load_settings
from sector_analyst.guardrails.input import read_input
from sector_analyst.store.ledger import Ledger

load_dotenv(ROOT / ".env")  # API keys for live runs (worker processes inherit them); exported variables win

UI_DIR = Path(os.environ.get("SECTOR_ANALYST_UI_DIR") or ROOT / "runs" / "ui")  # env override: tests
LEDGER = UI_DIR / "ledger.db"
S = load_settings()
UNC = S.guardrails.classification["unclassified_leaf_id"]

st.set_page_config(page_title="Sector Analyst Agent", page_icon="📊", layout="wide")


# ---------------- helpers ----------------
def _ledger() -> Ledger:
    UI_DIR.mkdir(parents=True, exist_ok=True)
    return Ledger(LEDGER)


def _flatten(nodes: list[dict[str, Any]], parent: str = "", depth: int = 1) -> list[dict[str, Any]]:
    rows = []
    for n in nodes:
        rows.append(
            {
                "id": n["id"],
                "parent": parent,
                "level": depth,
                "name": n.get("name", ""),
                "definition": n.get("definition", ""),
                "inclusion_rule": n.get("inclusion_rule", ""),
            }
        )
        rows += _flatten(n.get("children") or [], n["id"], depth + 1)
    return rows


def _rebuild(nodes: list[dict[str, Any]], edits: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply text edits from the table back onto the tree (ids and structure are kept)."""
    out = []
    for n in nodes:
        e = edits.get(n["id"], {})
        m = {**n, **{k: e[k] for k in ("name", "definition", "inclusion_rule") if k in e and e[k] is not None}}
        if n.get("children"):
            m["children"] = _rebuild(n["children"], edits)
        out.append(m)
    return out


def _sunburst(nodes: list[dict[str, Any]], counts: dict[str, int]) -> go.Figure:
    rows = _flatten(nodes)
    kids = {r["parent"] for r in rows}
    vals = {r["id"]: counts.get(r["id"], 0) if r["id"] not in kids else 0 for r in rows}
    fig = go.Figure(
        go.Sunburst(
            ids=[r["id"] for r in rows],
            labels=[r["name"] for r in rows],
            parents=[r["parent"] for r in rows],
            values=[vals[r["id"]] or (0.0001 if r["id"] not in kids else 0) for r in rows],
            branchvalues="remainder",
            hovertext=[r["definition"] for r in rows],
        )
    )
    fig.update_layout(margin={"t": 10, "l": 10, "r": 10, "b": 10}, height=460)
    return fig


def _set_run(run_id: str | None) -> None:
    if run_id:
        st.query_params["run"] = run_id
    else:
        st.query_params.clear()
    st.rerun()


# ---------------- sidebar ----------------
with st.sidebar:
    st.header("Runs")
    led = _ledger()
    runs = list(reversed(led.list_runs()))[:20]
    led.close()
    ids = [r["run_id"] for r in runs]
    current = st.query_params.get("run")
    options = ["(new run)", *ids] + ([current] if current and current not in ids else [])

    def _on_pick() -> None:  # only an explicit choice changes the run; a just-started run may not be listed yet
        v = st.session_state["pick"]
        if v == "(new run)":
            st.query_params.clear()
        elif v in options:
            st.query_params["run"] = v

    # labels must stay stable: Streamlit matches the selected value by its displayed label
    st.selectbox("Open a run", options, index=options.index(current) if current else 0, key="pick", on_change=_on_pick)
    st.caption(f"Ledger: `{LEDGER}`")

st.title("Sector Analyst Agent")
st.caption("Startup names in → researched, classified, rated workbook out. Every score cites its evidence.")

run_id = st.query_params.get("run")

# ---------------- new run ----------------
if not run_id:
    up = st.file_uploader("Spreadsheet with startup names (.xlsx or .csv)", type=["xlsx", "csv"])
    c1, c2, c3 = st.columns(3)
    mode = c1.selectbox("Mode", ["mock", "live"], help="mock = offline simulator; live = OpenAI + Tavily (costs money)")
    max_cost = c2.number_input("Max cost (USD)", min_value=0.5, value=float(S.guardrails.budget.per_run.max_cost_usd))
    review = c3.checkbox("Pause for taxonomy + review queue", value=True)
    if up is not None:
        if up.size > S.guardrails.input.max_file_mb * 1024 * 1024:
            st.error(f"File larger than {S.guardrails.input.max_file_mb} MB")
            st.stop()
        data = up.getvalue()
        path = UI_DIR / "uploads" / f"{hashlib.sha256(data).hexdigest()[:12]}{Path(up.name).suffix.lower()}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        try:
            rows = read_input(path)
        except Exception as e:  # noqa: BLE001 - show the validation error instead of a traceback
            st.error(f"Could not read the sheet: {e}")
            st.stop()
        valid = [r for r in rows if not r.status]
        st.write(f"**{len(rows)}** rows · **{len(valid)}** to research · {len(rows) - len(valid)} invalid/duplicate")
        st.dataframe(
            pd.DataFrame([{"name": r.raw_name, "status": r.status or "queued"} for r in rows[:200]]),
            height=200,
            use_container_width=True,
        )
        est = _estimate(str(path), assume_pricing=True, mode=mode, ledger_path=str(LEDGER))
        st.info(f"Estimated cost **${est['estimated_cost_usd']:.2f}** ({est.get('pricing_basis', '')})")
        over = est["estimated_cost_usd"] > S.guardrails.budget.require_confirmation_above_estimated_usd
        ok = st.checkbox("I confirm this cost", value=not over) if over else True
        if st.button("Start run", type="primary", disabled=not ok):
            rid = f"ui-{time.strftime('%Y%m%d-%H%M%S')}-{path.stem[:6]}"
            out = UI_DIR / f"{rid}.xlsx"
            extra = ["--review-taxonomy", "--review"] if review else []
            worker.start_run(path, out, rid, ledger_path=LEDGER, mode=mode, max_cost=max_cost, extra_args=extra)
            _set_run(rid)
    st.stop()


# ---------------- existing run ----------------
@st.fragment(run_every=2)
def progress() -> None:
    s = worker.run_status(LEDGER, run_id)
    if not s.get("exists"):
        st.warning("Starting…")
        return
    st.session_state["status"] = s["status"]
    c = st.columns(4)
    c[0].metric("Status", s["status"])
    c[1].metric("Rows done", f"{s['done']}/{s['total']}")
    c[2].metric("Spend (USD)", f"{s['spend']['cost_usd']:.2f}")
    c[3].metric("Taxonomy version", s.get("taxonomy_version") or "—")
    st.progress(s["progress"])
    if s["in_flight"]:
        st.caption("In flight: " + ", ".join(f"{k}: {v}" for k, v in s["in_flight"].items()))
    with st.expander("Recent events"):
        st.dataframe(pd.DataFrame(s["recent_events"]), use_container_width=True)
    if s["status"] == "running" and not s["pid_alive"]:
        st.error("The worker process is not running (crashed or killed). Resume continues where it stopped.")
        if st.button("Resume run"):
            meta = s["meta"]
            worker.start_run(meta["input"], meta["out"], run_id, ledger_path=LEDGER, mode=s["mode"], resume=True)
    if s.get("resuming"):
        st.info("Resuming with your decision…")
    elif s["status"] != st.session_state.get("shown_status"):
        st.session_state["shown_status"] = s["status"]
        st.rerun()  # status changed: redraw the page section below


progress()
status = st.session_state.get("status")
led = _ledger()
run = led.get_run(run_id) or {}
meta = json.loads(run.get("meta_json") or "{}")
resuming = worker.is_alive(meta.get("resume_pid")) and str(run.get("status", "")).startswith("awaiting")

if status == "awaiting_taxonomy_review" and not resuming:
    st.subheader("Review the proposed taxonomy")
    prop = json.loads(Path(meta["interrupt_file"]).read_text())
    st.plotly_chart(_sunburst(prop["nodes"], {}), use_container_width=True)
    table = pd.DataFrame(_flatten(prop["nodes"]))
    edited = st.data_editor(table, disabled=["id", "parent", "level"], use_container_width=True, hide_index=True)
    with st.expander("Advanced: edit the full tree as JSON (structure changes)"):
        raw = st.text_area("Taxonomy JSON", json.dumps({"nodes": prop["nodes"]}, indent=2), height=300)
    if st.button("Freeze taxonomy and classify", type="primary"):
        try:
            nodes = json.loads(raw)["nodes"]
        except (ValueError, KeyError):
            st.error("Invalid JSON")
            st.stop()
        edits = {r["id"]: r for r in edited.to_dict("records")}
        worker.resume_review(run_id, ledger_path=LEDGER, decision={"nodes": _rebuild(nodes, edits)})
        st.rerun()

elif status == "awaiting_review" and not resuming:
    st.subheader("Manager review queue")
    queue = json.loads(Path(meta["interrupt_file"]).read_text()).get("queue", [])
    tax = led.get_output(run_id, "__run__", "taxonomy") or {"nodes": []}
    leaves = [r["id"] for r in _flatten(tax["nodes"]) if r["id"] not in {x["parent"] for x in _flatten(tax["nodes"])}]
    cls = {c: v["output"] for c, v in led.outputs(run_id, "classify").items()}
    names = {c["company_id"]: c["raw_name"] for c in led.companies(run_id)}
    df = pd.DataFrame(
        [
            {
                **q,
                "company": names.get(q["company_id"], ""),
                "current_leaf": (cls.get(q["company_id"]) or {}).get("leaf_id"),
                "correct_leaf": None,
            }
            for q in queue
        ]
    )
    if df.empty:
        st.success("Nothing to review.")
    else:
        cols = ["company", "correct_leaf", "current_leaf", "reason_code", "field", "detail"]
        edited = st.data_editor(
            df[cols],
            use_container_width=True,
            hide_index=True,
            disabled=[c for c in cols if c != "correct_leaf"],
            column_config={"correct_leaf": st.column_config.SelectboxColumn(options=leaves)},
        )
        df["correct_leaf"] = edited["correct_leaf"]
    c1, c2 = st.columns(2)
    if c1.button("Apply corrections and re-check", type="primary", disabled=df.empty):
        corr = [
            {
                "company_id": r["company_id"],
                "field": "leaf_id",
                "old": r["current_leaf"],
                "new": r["correct_leaf"],
                "note": f"ui: {r['reason_code']}",
            }
            for r in df.to_dict("records")
            if r.get("correct_leaf") and r["correct_leaf"] != r["current_leaf"]
        ]
        worker.resume_review(run_id, ledger_path=LEDGER, decision={"corrections": corr})
        st.rerun()
    if c2.button("Approve and write workbook"):
        worker.resume_review(run_id, ledger_path=LEDGER, decision=None)
        st.rerun()

elif status in ("completed", "aborted", "error"):
    tax = led.get_output(run_id, "__run__", "taxonomy")
    if tax:
        counts: dict[str, int] = {}
        for v in led.outputs(run_id, "classify").values():
            counts[v["output"]["leaf_id"]] = counts.get(v["output"]["leaf_id"], 0) + 1
        st.subheader("Market landscape")
        st.plotly_chart(_sunburst(tax["nodes"], counts), use_container_width=True)
    out = Path(meta.get("workbook") or meta.get("out") or "")
    if out.is_file():
        st.download_button(
            "Download workbook",
            out.read_bytes(),
            file_name=out.name,
            type="primary",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    comps = led.companies(run_id)
    ops = {c: v["output"] for c, v in led.outputs(run_id, "opinion").items()}
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "company": c["raw_name"],
                    "status": c["status"],
                    "leaf": (led.get_output(run_id, c["company_id"], "classify") or {}).get("leaf_id"),
                    "vc_score": (ops.get(c["company_id"]) or {}).get("vc_score"),
                }
                for c in comps
            ]
        ),
        use_container_width=True,
        height=320,
    )
    st.caption(S.guardrails.excel["opinion_label"])
led.close()
