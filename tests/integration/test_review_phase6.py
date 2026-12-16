import json

from openpyxl import load_workbook

from sector_analyst.graph.build import run_pipeline
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import excel_io
from sector_analyst.tools.sim_web import SimWeb

WEB = SimWeb()


def _input(tmp_path, n=30, start=400):
    p = tmp_path / "in.xlsx"
    excel_io.write_names(p, [r["name"] for r in WEB.recs[start : start + n]])
    return p


def test_review_queue_interrupt_corrections_loop_and_all_sheets(tmp_path):
    inp, lp = _input(tmp_path), tmp_path / "l.db"
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=lp, run_id="r", review_queue=True)
    led = Ledger(lp)
    assert led.get_run(rid)["status"] == "awaiting_review"
    queue = json.loads((tmp_path / rid / "review_queue.json").read_text())["queue"]
    cls = {c: v["output"] for c, v in led.outputs(rid, "classify").items()}
    led.close()
    cid = sorted(c for c, r in cls.items() if r["leaf_id"] != "unclassified")[0]
    other = next(
        lf for lf in sorted({r["leaf_id"] for r in cls.values()}) if lf not in (cls[cid]["leaf_id"], "unclassified")
    )
    decision = {"corrections": [{"company_id": cid, "field": "leaf_id", "old": cls[cid]["leaf_id"], "new": other}]}
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=lp, resume=rid, review_decision=decision)
    led = Ledger(lp)
    assert led.get_run(rid)["status"] == "awaiting_review"  # loops back to the manager after applying corrections
    assert led.get_output(rid, cid, "classify")["leaf_id"] == other
    assert led.get_output(rid, cid, "opinion")  # analyses recomputed for the corrected company
    led.close()
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=lp, resume=rid, review_decision={})
    led = Ledger(lp)
    assert led.get_run(rid)["status"] == "completed" and isinstance(queue, list)
    wb = load_workbook(tmp_path / "o.xlsx", read_only=True)
    assert wb.sheetnames == [
        "Companies",
        "Taxonomy",
        "Landscape",
        "Business Models",
        "Competitors",
        "Review Queue",
        "Run Report",
        "Corrections Log",
    ]
    log = list(wb["Corrections Log"].iter_rows(values_only=True))
    assert len(log) == 2 and log[1][1] == cid
