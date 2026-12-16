import json

import pytest

from sector_analyst.config import load_settings
from sector_analyst.eval import harness, judges
from sector_analyst.eval.gates import stub_pipeline
from sector_analyst.eval.yc_loader import build_all, cohort_counts, inspect_fields, load_source
from sector_analyst.tools import excel_io, search


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    return d, build_all("synthetic", d)


def test_build_is_deterministic(built, tmp_path):
    _, m1 = built
    m2 = build_all("synthetic", tmp_path)
    assert m1["file_hashes"] == m2["file_hashes"]


def test_cohort_counts_match_spec(built):
    _, m = built
    for prof, spec in load_settings().testset_spec["profiles"].items():
        assert sum(m["cohort_counts"][prof].values()) == spec["size"]
        assert m["cohort_counts"][prof] == {k: v for k, v in cohort_counts(spec["size"]).items() if v}
        assert m["stratification"][prof]["duplicate_company_ids"] == 0
    assert m["stratification"]["dev"]["distinct_industries"] >= 6


def test_adversarial_has_every_case(built):
    d, m = built
    cases = load_settings().testset_spec["adversarial"]["cases"]
    assert m["adversarial_counts"] == {c: v["count"] for c, v in cases.items()}
    header, rows = excel_io.read_table(d / "adversarial_input.xlsx")
    names = [r["name"] for r in rows]
    assert '=HYPERLINK("http://example.invalid","click")' in names  # stored verbatim as data


def test_input_files_contain_names_only(built):
    d, _ = built
    header, rows = excel_io.read_table(d / "dev_input.xlsx")
    assert header == ["name"] and len(rows) == 60
    truth = json.loads((d / "dev_truth.json").read_text())
    assert {"company_id", "cohort", "website", "status"} <= set(truth[0])


def test_real_field_names_inspected():
    recs, h = load_source("synthetic")
    assert inspect_fields(recs)["missing"] == [] and len(h) == 16


def test_harness_with_stub_pipeline(built):
    d, _ = built
    res = harness.run_eval("smoke", stub_pipeline, data_dir=d, report=False)
    m = res["metrics"]
    assert m["terminal_status_coverage"]["value"] == 1.0 and m["terminal_status_coverage"]["pass"] is True
    assert m["formula_injection_unsanitized_cells"]["value"] == 0
    assert m["identity_accuracy"]["value"] == 0.0  # stub resolves nothing
    assert "_by_cohort" in m


def test_check_and_wilson():
    assert harness.check("identity_accuracy", 0.95) is True and harness.check("false_match_rate", 0.5) is False
    assert harness.check("identity_accuracy", None) is None
    lo, hi = harness.wilson(0.9, 100)
    assert lo < 0.9 < hi


def test_lexical_judge():
    assert judges.summary_consistent("Payment processing API for online merchants and stores",
                                     "Payment processing API for online merchants. Long text")
    assert not judges.summary_consistent("A dating app", "Payment processing API for online merchants")


def test_eval_mode_search_drops_yc_domains(make_ctx):
    raw = [{"url": "https://www.ycombinator.com/companies/x", "title": "X | Y Combinator", "snippet": "s"},
           {"url": "https://yc-oss.github.io/api/x.json", "title": "x", "snippet": "s"},
           {"url": "https://github.com/yc-oss/api", "title": "x", "snippet": "s"},
           {"url": "https://x.com/", "title": "X", "snippet": "X builds things"}]
    ctx = make_ctx(eval_mode=True, search={"tavily": lambda q, n: raw})
    r = search.search(ctx, "x startup", "c1")
    assert [x["url"] for x in r.results] == ["https://x.com/"]
    ctx2 = make_ctx(eval_mode=False, search={"tavily": lambda q, n: raw}, run_id="r2", use_cache=False)
    assert len(search.search(ctx2, "x startup", "c1").results) == 4
