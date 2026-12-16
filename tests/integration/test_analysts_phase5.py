from openpyxl import load_workbook

from sector_analyst.config import load_settings
from sector_analyst.graph.build import build_graph, make_context, run_pipeline
from sector_analyst.models.schemas import SubScore
from sector_analyst.scoring import vc_score
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import excel_io
from sector_analyst.tools.sim_web import SimWeb

WEB = SimWeb()
S = load_settings()


def _input(tmp_path, n=40, start=300):
    p = tmp_path / "in.xlsx"
    excel_io.write_names(p, [r["name"] for r in WEB.recs[start : start + n]])
    return p


def test_analysts_run_in_parallel_superstep(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.create_run("r", "h", "c", "mock", {})
    g = build_graph(make_context(mode="mock", run_id="r", ledger=led), _input(tmp_path, 20), tmp_path / "o.xlsx")
    steps: dict[str, int] = {}
    for ev in g.stream({"run_id": "r"}, {"recursion_limit": 500}, stream_mode="debug"):
        if ev.get("type") == "task" and ev["payload"]["name"] in ("business_model", "competitors", "opinion"):
            steps[ev["payload"]["name"]] = ev["step"]
    assert steps["business_model"] == steps["competitors"] < steps["opinion"]


def test_every_score_grounded_vc_in_code_and_sheets(tmp_path):
    rid = run_pipeline(_input(tmp_path), tmp_path / "o.xlsx", mode="mock", ledger_path=tmp_path / "l.db", run_id="a")
    led = Ledger(tmp_path / "l.db")
    ops = led.outputs(rid, "opinion")
    assert ops
    for v in ops.values():
        o = v["output"]
        subs = {k: SubScore.model_validate(s) for k, s in o["sub_scores"].items()}
        assert o["vc_score"] == vc_score(S, subs)  # composite is recomputable from sub-scores
        for k, s in subs.items():
            need = S.guardrails.scores.min_evidence_items[
                {"model": "sustainability", "market": "market_size"}.get(k, k)
            ]
            assert s.score is None or len(s.evidence) >= need
        assert all(c["evidence"] for key in ("bull_points", "bear_points", "risks") for c in o[key])
    wb = load_workbook(tmp_path / "o.xlsx", read_only=True)
    assert {"Business Models", "Competitors"} <= set(wb.sheetnames)
    head = next(wb["Companies"].iter_rows(values_only=True))
    assert "vc_score" in head and "score_market" in head and "opinion_label" in head


def test_analysis_reused_on_resume(tmp_path):
    inp, lp = _input(tmp_path, 25), tmp_path / "l.db"
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=lp, run_id="r")
    led = Ledger(lp)
    spend = led.total_spend(rid)["cost_usd"]
    led.close()
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=lp, resume=rid)
    assert Ledger(lp).total_spend(rid)["cost_usd"] == spend
