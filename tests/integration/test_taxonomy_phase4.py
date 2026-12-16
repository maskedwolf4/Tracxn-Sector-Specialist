import json

from openpyxl import load_workbook

from sector_analyst.graph.build import run_pipeline
from sector_analyst.models.schemas import FrozenTaxonomy
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import excel_io
from sector_analyst.tools.sim_web import SimWeb

WEB = SimWeb()


def _input(tmp_path, n=40, start=200):
    p = tmp_path / "in.xlsx"
    excel_io.write_names(p, [r["name"] for r in WEB.recs[start : start + n]])
    return p


def test_full_graph_writes_frozen_taxonomy_and_sheets(tmp_path):
    rid = run_pipeline(_input(tmp_path), tmp_path / "o.xlsx", mode="mock", ledger_path=tmp_path / "l.db", run_id="t")
    led = Ledger(tmp_path / "l.db")
    tax = FrozenTaxonomy.model_validate(led.get_output(rid, "__run__", "taxonomy"))
    leaves = set(tax.leaf_ids())
    cls = led.outputs(rid, "classify")
    assert cls and all(v["output"]["leaf_id"] in leaves for v in cls.values())  # enum-constrained, current tree
    assert led.get_run(rid)["taxonomy_version"] == tax.version
    assert (tmp_path / rid / f"taxonomy_v{tax.version}.json").exists()
    wb = load_workbook(tmp_path / "o.xlsx", read_only=True)
    assert {"Companies", "Taxonomy", "Landscape", "Run Report"} <= set(wb.sheetnames)
    land = list(wb["Landscape"].iter_rows(values_only=True))
    assert sum(r[4] for r in land[1:]) == len(cls)  # every classified company is on the landscape


def test_review_interrupt_then_approve_with_edit(tmp_path):
    inp, led_path = _input(tmp_path, 30), tmp_path / "l.db"
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, run_id="r", review_taxonomy=True)
    led = Ledger(led_path)
    run = led.get_run(rid)
    assert run["status"] == "awaiting_taxonomy_review" and not led.outputs(rid, "classify")
    proposed = json.loads((tmp_path / rid / "taxonomy_proposed.json").read_text())
    proposed["nodes"][0]["name"] = "Renamed By Analyst"
    led.close()
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, resume=rid, taxonomy_decision=proposed)
    led = Ledger(led_path)
    assert led.get_run(rid)["status"] == "completed"
    v1 = led.get_output(rid, "__run__", "taxonomy_v1")
    assert v1["nodes"][0]["name"] == "Renamed By Analyst" and led.outputs(rid, "classify")
    assert any(e["code"] == "TAXONOMY_EDITED" for e in led.events(rid))


def test_invalid_edit_is_rejected_and_proposal_kept(tmp_path):
    inp, led_path = _input(tmp_path, 30), tmp_path / "l.db"
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, run_id="r", review_taxonomy=True)
    bad = {"nodes": [{"id": "not_an_industry", "name": "X"}]}
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, resume=rid, taxonomy_decision=bad)
    led = Ledger(led_path)
    assert any(e["code"] == "TAXONOMY_EDIT_REJECTED" for e in led.events(rid))
    assert "not_an_industry" not in json.dumps(led.get_output(rid, "__run__", "taxonomy_v1"))


def test_resume_does_not_rebill_reduce_stages(tmp_path):
    inp, led_path = _input(tmp_path, 60, start=0), tmp_path / "l.db"
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, run_id="r")
    led = Ledger(led_path)
    spend, version = led.total_spend(rid)["cost_usd"], led.get_run(rid)["taxonomy_version"]
    assert version >= 2  # this batch triggers a QA refine, so resume must keep the refined line
    led.close()
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=led_path, resume=rid)
    led = Ledger(led_path)
    assert led.total_spend(rid)["cost_usd"] == spend and led.get_run(rid)["taxonomy_version"] == version
