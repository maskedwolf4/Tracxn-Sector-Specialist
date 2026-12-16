import time
from collections import Counter

import pytest

from sector_analyst.config import load_settings
from sector_analyst.graph.build import build_graph, make_context, run_pipeline
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import cache, excel_io
from sector_analyst.tools.sim_web import SimWeb

WEB = SimWeb()


def _input(tmp_path, n, start=0):
    p = tmp_path / f"in{n}.xlsx"
    excel_io.write_names(p, [r["name"] for r in WEB.recs[start : start + n]])
    return p


def test_send_fanout_bounded_by_shard_size(tmp_path):
    n = 60
    led = Ledger(tmp_path / "l.db")
    led.create_run("r", "h", "c", "mock", {})
    ctx = make_context(mode="mock", run_id="r", ledger=led)
    g = build_graph(ctx, _input(tmp_path, n), tmp_path / "o.xlsx")
    per_step: Counter = Counter()
    for ev in g.stream({"run_id": "r"}, {"recursion_limit": 500, "max_concurrency": 8}, stream_mode="debug"):
        if ev.get("type") == "task" and ev["payload"]["name"] == "company":
            per_step[ev["step"]] += 1
    shard = load_settings().guardrails.scale["shard_size"]
    assert sum(per_step.values()) == n and max(per_step.values()) <= shard and len(per_step) >= n // shard


def test_resume_reuses_completed_rows_without_spend(tmp_path):
    inp = _input(tmp_path, 20)
    rid = run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=tmp_path / "l.db", run_id="r1")
    led = Ledger(tmp_path / "l.db")
    spend1 = led.total_spend(rid)["cost_usd"]
    led.close()
    run_pipeline(inp, tmp_path / "o.xlsx", mode="mock", ledger_path=tmp_path / "l.db", resume="r1")
    led = Ledger(tmp_path / "l.db")
    assert led.total_spend("r1")["cost_usd"] == spend1  # no duplicate spend
    assert len(led.events("r1", "RESUME_SKIP")) == 20
    assert len(led.companies("r1")) == 20  # no duplicate rows


def test_cache_key_includes_prompt_version_model_params():
    k = cache.make_key("llm", "u", "v1", "gpt-4o-mini", {"t": 0})
    assert k != cache.make_key("llm", "u", "v2", "gpt-4o-mini", {"t": 0})
    assert k != cache.make_key("llm", "u", "v1", "gpt-4o", {"t": 0})
    assert k != cache.make_key("llm", "u", "v1", "gpt-4o-mini", {"t": 1})
    assert k == cache.make_key("llm", "u", "v1", "gpt-4o-mini", {"t": 0})


def test_cache_ttl_respected(make_ctx):
    ctx = make_ctx()
    ctx.ledger.cache_put("k", "search", [1], ttl_s=-1)
    assert cache.get(ctx, "search", "k") is None
    ctx.use_cache = False
    ctx.ledger.cache_put("k2", "search", [1], ttl_s=100)
    assert cache.get(ctx, "search", "k2") is None


def test_worker_status_api(tmp_path):
    from sector_analyst import worker

    inp = _input(tmp_path, 10, start=100)
    pid = worker.start_run(inp, tmp_path / "o.xlsx", "w1", ledger_path=tmp_path / "l.db")
    deadline = time.time() + 120
    st = {}
    while time.time() < deadline:
        st = worker.run_status(tmp_path / "l.db", "w1")
        if st.get("exists") and st["status"] in ("completed", "aborted", "error") and not worker.is_alive(pid):
            break
        time.sleep(0.5)
    assert st["status"] == "completed" and st["done"] == st["total"] == 10 and st["progress"] == 1.0


@pytest.mark.slow
def test_kill_and_resume_dev(tmp_path):
    from sector_analyst.eval import gates
    from sector_analyst.eval.yc_loader import DATA_DIR, build_all

    if not (DATA_DIR / "dev_input.xlsx").exists():
        build_all("synthetic")
    cas = tmp_path / "dev.db"
    base = run_pipeline(
        DATA_DIR / "dev_input.xlsx",
        tmp_path / "b.xlsx",
        mode="mock",
        ledger_path=tmp_path / "b.db",
        cassette=cas,
        record=True,
        eval_mode=True,
    )
    kr = gates.kill_and_resume("dev", cas)
    assert kr["killed_at_rows"] is not None and kr["final_status"] == "completed"
    same, diffs = gates.compare_runs((str(tmp_path / "b.db"), base), (kr["ledger"], kr["run_id"]))
    assert same, diffs
    led = Ledger(tmp_path / "b.db")
    extra = (kr["spend_total"] - led.total_spend(base)["cost_usd"]) / led.total_spend(base)["cost_usd"]
    assert extra <= load_settings().metrics["metrics"]["resume_extra_spend_fraction"]["target"]


def test_warm_cache_takes_same_path_as_cold(tmp_path):
    """Regression: cache hits used to skip the per-company call caps, so a resumed (warm) company fetched more."""
    from sector_analyst.eval import gates

    inp = tmp_path / "kingrid.xlsx"  # hits the per-company fetch cap (404 page + decoy domains)
    excel_io.write_names(inp, ["Kingrid", *[r["name"] for r in WEB.recs[500:510]]])
    led = tmp_path / "l.db"
    run_pipeline(inp, tmp_path / "a.xlsx", mode="mock", ledger_path=led, run_id="cold")
    run_pipeline(inp, tmp_path / "b.xlsx", mode="mock", ledger_path=led, run_id="warm")  # same ledger cache
    same, diffs = gates.compare_runs((str(led), "cold"), (str(led), "warm"))
    assert same, diffs
    lg = Ledger(led)
    docs = {
        rid: {
            c["company_id"]: [d["url"] for d in (lg.get_output(rid, c["company_id"], "research") or {}).get("docs", [])]
            for c in lg.companies(rid)
        }
        for rid in ("cold", "warm")
    }
    assert docs["cold"] == docs["warm"]  # same sources fetched, not just the same profile
