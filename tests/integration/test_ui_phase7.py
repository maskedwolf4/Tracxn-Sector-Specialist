import pytest
from streamlit.testing.v1 import AppTest

from sector_analyst.config import ROOT
from sector_analyst.graph.build import run_pipeline
from sector_analyst.tools import excel_io
from sector_analyst.tools.sim_web import SimWeb

WEB = SimWeb()
APP = ROOT / "app.py"


@pytest.fixture
def ui(tmp_path, monkeypatch):
    monkeypatch.setenv("SECTOR_ANALYST_UI_DIR", str(tmp_path))
    return tmp_path


def _run(ui, rid, **kw):
    inp = ui / f"{rid}.in.xlsx"
    excel_io.write_names(inp, [r["name"] for r in WEB.recs[700:715]])
    return run_pipeline(inp, ui / f"{rid}.xlsx", mode="mock", ledger_path=ui / "ledger.db", run_id=rid, **kw)


def _texts(at):
    return " ".join(str(getattr(e, "value", "")) for e in [*at.title, *at.subheader, *at.markdown, *at.caption])


def test_new_run_page_renders(ui):
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception and "Sector Analyst Agent" in _texts(at)


def test_paused_taxonomy_review_page(ui):
    rid = _run(ui, "paused", review_taxonomy=True)
    at = AppTest.from_file(str(APP), default_timeout=60)
    at.query_params["run"] = rid
    at.run()
    assert not at.exception and "Review the proposed taxonomy" in _texts(at)
    assert any(b.label == "Freeze taxonomy and classify" for b in at.button)


def test_completed_run_page(ui):
    rid = _run(ui, "done")
    at = AppTest.from_file(str(APP), default_timeout=60)
    at.query_params["run"] = rid
    at.run()
    assert not at.exception and "Market landscape" in _texts(at)
