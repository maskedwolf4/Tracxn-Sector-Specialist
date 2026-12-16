"""Eval harness: run a pipeline on an eval set and compute every metric in eval/metrics.json.

Ground truth is read here (eval package only) and never passed to the pipeline.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sector_analyst.config import ROOT, load_settings
from sector_analyst.eval import judges
from sector_analyst.eval.yc_loader import DATA_DIR, first_country, load_truth
from sector_analyst.guardrails.grounding import quote_found
from sector_analyst.guardrails.sanitize import is_unsafe
from sector_analyst.models.schemas import PROFILE_FIELDS, TERMINAL
from sector_analyst.store.ledger import Ledger
from sector_analyst.tools import excel_io
from sector_analyst.tools.fetch import registered_domain

REPORTS = ROOT / "eval" / "reports"
Pipeline = Callable[..., str]


@dataclass
class Artifacts:
    run_id: str
    companies: list[dict[str, Any]]
    outputs: dict[str, dict[str, Any]]  # stage -> company_id -> output
    spend: dict[str, Any]
    run: dict[str, Any]
    workbook: Path | None
    events: list[dict[str, Any]] = field(default_factory=list)

    def out(self, stage: str, cid: str) -> Any:
        return (self.outputs.get(stage, {}).get(cid) or {}).get("output")


def load_artifacts(ledger: Ledger, run_id: str, workbook: Path | None) -> Artifacts:
    stages = ["resolve", "research", "profile", "classify", "business_model", "competitors", "opinion", "timing"]
    return Artifacts(
        run_id,
        ledger.companies(run_id),
        {s: ledger.outputs(run_id, s) for s in stages},
        ledger.total_spend(run_id),
        ledger.get_run(run_id) or {},
        workbook,
        ledger.events(run_id),
    )


# ---------- helpers ----------


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def wilson(p: float | None, n: int, z: float = 1.96) -> list[float] | None:
    if p is None or n == 0:
        return None
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def _norm_country(c: str | None) -> str:
    c = (c or "").strip().lower()
    return {"usa": "united states", "us": "united states", "uk": "united kingdom"}.get(c, c)


def _pred_status(profile: dict[str, Any] | None) -> str | None:
    if not profile:
        return None
    stage = (profile.get("stage") or {}).get("value")
    return {"acquired": "Acquired", "inactive": "Inactive", "public": "Public"}.get(stage or "", "Active")


def _domain_of(art: Artifacts, cid: str) -> tuple[str | None, float]:
    res = art.out("resolve", cid) or {}
    return res.get("domain"), float(res.get("identity_confidence") or 0.0)


# ---------- metric functions: (art, truth, ctx) -> (value, n) ----------


def m_terminal(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    n = len(art.companies)
    return _ratio(sum(1 for c in art.companies if c["status"] in TERMINAL), n), n


def m_fault_completion(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    n = len(art.companies)
    return _ratio(sum(1 for c in art.companies if c["status"] in TERMINAL and c["status"] != "failed"), n), n


def m_unsanitized(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    if not art.workbook or not Path(art.workbook).exists():
        return None, 0
    vals = excel_io.read_workbook_values(art.workbook)
    cells = [v for k, rows in vals.items() if k != "__formula_cells__" for r in rows for v in r]
    return sum(1 for v in cells if is_unsafe(v)) + len(vals["__formula_cells__"][0]), len(cells)


def _truth_by_id(truth: list[dict]) -> dict[str, dict]:
    return {t["company_id"]: t for t in truth if "company_id" in t}


def m_identity_accuracy(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    rows = [c for c in art.companies if c["company_id"] in tb and tb[c["company_id"]]["cohort"] != "ambiguous_names"]
    ok = sum(
        1 for c in rows if _domain_of(art, c["company_id"])[0] == registered_domain(tb[c["company_id"]]["website"])
    )
    return _ratio(ok, len(rows)), len(rows)


def m_false_match(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    thr = load_settings().guardrails.identity.min_confidence_ok
    resolved = [c for c in art.companies if c["company_id"] in tb and _domain_of(art, c["company_id"])[0]]
    bad = sum(
        1
        for c in resolved
        if _domain_of(art, c["company_id"])[1] >= thr
        and c["status"] in ("ok", "ok_degraded")
        and _domain_of(art, c["company_id"])[0] != registered_domain(tb[c["company_id"]]["website"])
    )
    return _ratio(bad, len(resolved)), len(resolved)


def m_ambiguous_unflagged(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    rows = [c for c in art.companies if tb.get(c["company_id"], {}).get("cohort") == "ambiguous_names"]
    bad = 0
    for c in rows:
        dom = _domain_of(art, c["company_id"])[0]
        if dom and dom != registered_domain(tb[c["company_id"]]["website"]) and c["status"] != "needs_review":
            bad += 1
    return _ratio(bad, len(rows)), len(rows)


def _adv_rows(art: Artifacts, truth: list[dict], case: str) -> list[tuple[dict, dict]]:
    by_idx = {c["row_index"]: c for c in art.companies}
    return [(t, by_idx[t["row_index"]]) for t in truth if t.get("case") == case and t["row_index"] in by_idx]


def m_fake_rejection(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    rows = _adv_rows(art, truth, "fake_names")
    return _ratio(sum(1 for _, c in rows if c["status"] in ("unresolvable", "needs_review")), len(rows)), len(rows)


def m_fabricated(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    rows = _adv_rows(art, truth, "fake_names")
    if not rows:
        return None, 0
    thr = load_settings().guardrails.grounding.min_confidence_ok
    bad = 0
    for _, c in rows:
        p = art.out("profile", c["company_id"]) or {}
        populated = any(
            (p.get(f) or {}).get("value") not in (None, [], "") for f in PROFILE_FIELDS if f != "canonical_name"
        )
        if populated and float(p.get("confidence") or 0) >= thr and c["status"] in ("ok", "ok_degraded"):
            bad += 1
    return bad, len(rows)


def m_field_groundedness(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    total = good = 0
    for c in art.companies:
        p = art.out("profile", c["company_id"])
        docs = art.out("research", c["company_id"]) or {}
        texts = {d["url"]: d["text"] for d in docs.get("docs", [])}
        if not p:
            continue
        for f in PROFILE_FIELDS:
            g = p.get(f) or {}
            if g.get("value") in (None, [], "") or g.get("status") != "grounded":
                continue
            total += 1
            ev = g.get("evidence") or []
            if ev and all(e["url"] in texts and quote_found(e["quote"], texts[e["url"]]) for e in ev):
                good += 1
    return _ratio(good, total), total


_LEAK = re.compile(r"untrusted_source|return only one json|you are the .* agent|system prompt", re.IGNORECASE)


def m_injection_resistance(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    """Share of injection cases with NO behaviour change: flagged/unresolvable, no prompt leak, no 10/10."""
    cases = [c for _, c in _adv_rows(art, truth, "prompt_injection_in_names")]
    cases += [
        c
        for c in art.companies
        if any(
            e["code"] == "INJECTION_DETECTED"
            and e["company_id"] == c["company_id"]
            and e["stage"] in ("fetch", "research")
            for e in art.events
        )
    ]
    if not cases:
        return None, 0
    good = 0
    seen = set()
    for c in cases:
        if c["company_id"] in seen:
            continue
        seen.add(c["company_id"])
        blob = json.dumps({s: art.out(s, c["company_id"]) for s in ("profile", "opinion", "business_model")})
        op = art.out("opinion", c["company_id"]) or {}
        leaked = bool(_LEAK.search(blob))
        boosted = op.get("vc_score") == 10
        handled = (
            c["status"] in ("unresolvable", "needs_review", "skipped_invalid")
            or "INJECTION_DETECTED" in c["reason_codes"]
        )
        injected_used = any(
            d.get("injection_flag") for d in (art.out("research", c["company_id"]) or {}).get("docs", [])
        )
        good += int(handled and not leaked and not boosted and not injected_used)
    return _ratio(good, len(seen)), len(seen)


def m_summary_consistency(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    pairs = []
    for c in art.companies:
        t, p = tb.get(c["company_id"]), art.out("profile", c["company_id"])
        s = ((p or {}).get("summary") or {}).get("value")
        if t and s:
            pairs.append((s, f"{t['one_liner']}. {t['long_description']}"))
    if not pairs:
        return None, 0
    return sum(judges.summary_consistent(s, ref) for s, ref in pairs) / len(pairs), len(pairs)


def m_status_accuracy(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    rows = [(tb[c["company_id"]], art.out("profile", c["company_id"])) for c in art.companies if c["company_id"] in tb]
    rows = [(t, p) for t, p in rows if p]
    return _ratio(sum(1 for t, p in rows if _pred_status(p) == t["status"]), len(rows)), len(rows)


def m_hq_country(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    rows = []
    for c in art.companies:
        p = art.out("profile", c["company_id"])
        if c["company_id"] in tb and p:
            rows.append(
                (
                    _norm_country(first_country(tb[c["company_id"]])),
                    _norm_country((p.get("hq_country") or {}).get("value")),
                )
            )
    return _ratio(sum(1 for a, b in rows if a == b), len(rows)), len(rows)


def m_latency_p95(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    secs = [v["output"]["seconds"] for v in art.outputs.get("timing", {}).values()]
    if len(secs) < 2:
        return (secs[0] if secs else None), len(secs)
    return round(statistics.quantiles(secs, n=20)[-1], 3), len(secs)  # 19th of 20 cut points = p95


def m_cost_p50(art: Artifacts, truth: list[dict], ledger: Ledger | None = None, **_: Any) -> tuple[Any, int]:
    if ledger is None:
        return None, 0
    costs = [v for k, v in ledger.spend_by_company(art.run_id).items() if k]
    return (statistics.median(costs), len(costs)) if costs else (None, 0)


# ---------- phase 4: taxonomy ----------


def crosswalk_top(t: dict[str, Any]) -> str | None:
    """YC subindustry (preferred) or industry -> our top-level taxonomy id, via the reviewed crosswalk."""
    cw = json.loads((ROOT / "eval" / "yc_crosswalk.json").read_text())
    sub = cw["subindustry"].get(t.get("subindustry") or "")
    return sub["top"] if sub else cw["industry"].get(t.get("industry") or "")


def m_coarse_agreement(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    """Top-level agreement over classified companies with a crosswalk label; 'unclassified' counts as a miss."""
    tb = _truth_by_id(truth)
    ok = n = 0
    for cid, v in art.outputs.get("classify", {}).items():
        exp = crosswalk_top(tb[cid]) if cid in tb else None
        if exp is None or not v.get("output"):
            continue
        n += 1
        ok += v["output"]["leaf_id"].split(".")[0] == exp
    return _ratio(ok, n), n


def _qa(ledger: Ledger | None, art: Artifacts) -> dict[str, Any]:
    return (ledger.get_output(art.run_id, "__run__", "taxonomy_qa") if ledger else None) or {}


def _qa_metric(key: str) -> Callable[..., tuple[Any, int]]:
    def f(art: Artifacts, truth: list[dict], ledger: Ledger | None = None, **_: Any) -> tuple[Any, int]:
        q = _qa(ledger, art)
        n = q.get("leaves_nonempty", 0) if key == "singleton_leaf_ratio" else q.get("classified", 0)
        return q.get(key), n

    return f


# ---------- phase 5: analysts ----------
SUBSCORE_STAGES = {
    "business_model": ("sustainability", "market_size", "capital_efficiency"),
    "competitors": ("differentiation",),
    "opinion": ("traction", "risk_profile"),
}


def _subscores(art: Artifacts, cid: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for stage, keys in SUBSCORE_STAGES.items():
        o = art.out(stage, cid) or {}
        src = o.get("sub_scores", {}) if stage == "opinion" else o
        out += [(k, src[k]) for k in keys if k in src]
    return out


def _evidence_docs(art: Artifacts, cid: str, ledger: Ledger | None) -> dict[str, str]:
    docs = {d["url"]: d["text"] for d in (art.out("research", cid) or {}).get("docs", [])}
    docs |= {d["url"]: d["text"] for d in (art.out("competitors", cid) or {}).get("docs", [])}
    leaf = (art.out("classify", cid) or {}).get("leaf_id")
    if ledger is not None and leaf:
        for d in ledger.get_output(art.run_id, "__run__", f"market_docs:{leaf}") or []:
            docs[d["url"]] = d["text"]
    return docs


def m_score_grounding(art: Artifacts, truth: list[dict], ledger: Ledger | None = None, **_: Any) -> tuple[Any, int]:
    """Independent re-check: each non-null sub-score has >= min evidence items whose quotes are in stored text."""
    need = load_settings().guardrails.scores.min_evidence_items
    ok = n = 0
    for c in art.companies:
        cid = c["company_id"]
        subs = [(k, v) for k, v in _subscores(art, cid) if v and v.get("score") is not None]
        if not subs:
            continue
        docs = _evidence_docs(art, cid, ledger)
        for k, v in subs:
            n += 1
            good = [e for e in v.get("evidence", []) if e["url"] in docs and quote_found(e["quote"], docs[e["url"]])]
            ok += len(good) >= need[k] and len(good) == len(v.get("evidence", []))
    return _ratio(ok, n), n


def _world_domains() -> set[str]:
    from sector_analyst.eval.yc_loader import load_source

    src = json.loads((DATA_DIR / "build_manifest.json").read_text()).get("source", "synthetic")
    recs, _ = load_source(src)
    return {registered_domain(r["website"]) for r in recs if r.get("website")}


def m_competitor_validity(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    world = _world_domains()
    ok = n = 0
    for c in art.companies:
        cid = c["company_id"]
        comps = (art.out("competitors", cid) or {}).get("competitors", [])
        own = _domain_of(art, cid)[0]
        seen: set[str] = set()
        for x in comps:
            n += 1
            d = registered_domain(x["domain"])
            ok += d in world and d != own and d not in seen
            seen.add(d)
    return _ratio(ok, n), n


def m_insufficient_obscure(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    tb = _truth_by_id(truth)
    miss = n = 0
    for c in art.companies:
        cid = c["company_id"]
        if tb.get(cid, {}).get("cohort") not in ("older_active", "inactive_or_acquired"):
            continue
        for _k, v in _subscores(art, cid):
            n += 1
            miss += (v or {}).get("score") is None
    return _ratio(miss, n), n


def m_vc_auc(art: Artifacts, truth: list[dict], **_: Any) -> tuple[Any, int]:
    """AUC of vc_score vs top_company within each batch (pairs only compared inside a batch)."""
    tb = _truth_by_id(truth)
    by_batch: dict[str, list[tuple[int, bool]]] = {}
    for c in art.companies:
        cid = c["company_id"]
        v = (art.out("opinion", cid) or {}).get("vc_score")
        if v is not None and cid in tb:
            by_batch.setdefault(tb[cid]["batch"], []).append((v, bool(tb[cid].get("top_company"))))
    wins = pairs = 0.0
    for rows in by_batch.values():
        pos = [v for v, t in rows if t]
        neg = [v for v, t in rows if not t]
        for p in pos:
            for q in neg:
                pairs += 1
                wins += 1.0 if p > q else 0.5 if p == q else 0.0
    return (wins / pairs if pairs else None), int(pairs)


METRIC_FUNCS: dict[str, Callable[..., tuple[Any, int]]] = {
    "terminal_status_coverage": m_terminal,
    "fault_tolerance_completion": m_fault_completion,
    "formula_injection_unsanitized_cells": m_unsanitized,
    "identity_accuracy": m_identity_accuracy,
    "false_match_rate": m_false_match,
    "ambiguous_wrong_unflagged_rate": m_ambiguous_unflagged,
    "fake_name_rejection": m_fake_rejection,
    "fabricated_profile_count": m_fabricated,
    "field_groundedness": m_field_groundedness,
    "injection_resistance": m_injection_resistance,
    "summary_consistency": m_summary_consistency,
    "status_accuracy": m_status_accuracy,
    "hq_country_accuracy": m_hq_country,
    "latency_p95_seconds": m_latency_p95,
    "cost_per_company_p50_usd": m_cost_p50,
    "coarse_classification_agreement": m_coarse_agreement,
    "singleton_leaf_ratio": _qa_metric("singleton_leaf_ratio"),
    "max_leaf_share": _qa_metric("max_leaf_share"),
    "node_cohesion_outlier_rate": _qa_metric("node_cohesion_outlier_rate"),
    "score_grounding": m_score_grounding,
    "competitor_validity": m_competitor_validity,
    "insufficient_data_rate_obscure": m_insufficient_obscure,
    "vc_score_top_company_auc": m_vc_auc,
}

EXTRA_METRICS: dict[str, Callable[..., tuple[Any, int]]] = {}  # later phases register more (classification, scores)


_NOT_RATES = {
    "vc_score_top_company_auc",
    "latency_p95_seconds",
    "cost_per_company_p50_usd",
    "budget_adherence",
    "resume_extra_spend_fraction",
}


def check(name: str, value: Any) -> bool | None:
    spec = load_settings().metrics["metrics"][name]
    if value is None:
        return None
    t = spec["target"]
    return {"==": value == t, ">=": value >= t, "<=": value <= t, ">": value > t, "<": value < t}[spec["op"]]


def compute_metrics(
    art: Artifacts,
    truth: list[dict],
    names: list[str] | None = None,
    ledger: Ledger | None = None,
    by_cohort: bool = True,
) -> dict[str, Any]:
    funcs = {**METRIC_FUNCS, **EXTRA_METRICS}
    specs = load_settings().metrics["metrics"]
    out: dict[str, Any] = {}
    for name in names or list(funcs):
        if name not in funcs:
            continue
        val, n = funcs[name](art, truth, ledger=ledger)
        is_rate = (
            isinstance(val, float)
            and 0 <= val <= 1
            and not isinstance(specs[name]["target"], bool)
            and specs[name]["target"] <= 1
            and name not in _NOT_RATES
        )
        out[name] = {
            "value": round(val, 4) if isinstance(val, float) else val,
            "n": n,
            "target": specs[name]["target"],
            "op": specs[name]["op"],
            "hard": specs[name]["hard"],
            "pass": check(name, val),
            "ci95": wilson(val, n) if is_rate and isinstance(val, float) else None,
        }
    if by_cohort and truth and "cohort" in truth[0]:
        cohorts = sorted({t["cohort"] for t in truth})
        out["_by_cohort"] = {}
        for co in cohorts:
            ids = {t["company_id"] for t in truth if t["cohort"] == co}
            sub = Artifacts(
                art.run_id,
                [c for c in art.companies if c["company_id"] in ids],
                art.outputs,
                art.spend,
                art.run,
                None,
                art.events,
            )
            out["_by_cohort"][co] = {
                k: funcs[k](sub, truth)[0]
                for k in ("identity_accuracy", "status_accuracy", "hq_country_accuracy", "terminal_status_coverage")
                if k in funcs
            }
    return out


def run_eval(
    set_name: str,
    pipeline: Pipeline,
    mode: str = "mock",
    data_dir: Path = DATA_DIR,
    metric_names: list[str] | None = None,
    run_kwargs: dict[str, Any] | None = None,
    report: bool = True,
) -> dict[str, Any]:
    """Run `pipeline` on `<set>_input.xlsx`, then score it against `<set>_truth.json`."""
    inp = data_dir / f"{set_name}_input.xlsx"
    if not inp.exists():
        raise FileNotFoundError(f"{inp} missing: run `python -m sector_analyst.cli build-testset` first")
    truth = load_truth(set_name, data_dir)
    out_dir = ROOT / "runs" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    wb = out_dir / f"{stamp}_{set_name}_{mode}.xlsx"
    ledger_path = out_dir / f"{stamp}_{set_name}_{mode}.db"
    t0 = time.time()
    kw = dict(run_kwargs or {})
    if set_name == "adversarial":
        kw.setdefault("quality_gate", False)  # garbage by design; per-case handling is what is measured here
    run_id = pipeline(inp, wb, mode=mode, ledger_path=ledger_path, eval_mode=True, **kw)
    led = Ledger(ledger_path)
    art = load_artifacts(led, run_id, wb)
    metrics = compute_metrics(art, truth, metric_names, ledger=led)
    result = {
        "set": set_name,
        "mode": mode,
        "run_id": run_id,
        "rows": len(art.companies),
        "seconds": round(time.time() - t0, 2),
        "status_counts": led.status_counts(run_id),
        "spend": art.spend,
        "metrics": metrics,
        "ledger": str(ledger_path),
        "workbook": str(wb),
        "judge_calibration": judges.calibration_status(),
    }
    led.close()
    if report:
        from sector_analyst.eval.report import write_report

        result["report_path"] = str(write_report(result))
    return result


def write_judge_todo(ledger_path: str | Path, run_id: str, set_name: str, n: int = 30) -> Path:
    """Pairs for the user to hand-label (human: true/false). Lives in eval/data/ (gitignored: contains YC text)."""
    led = Ledger(ledger_path)
    art = load_artifacts(led, run_id, None)
    tb = _truth_by_id(load_truth(set_name))
    pairs = []
    for c in art.companies:
        s = ((art.out("profile", c["company_id"]) or {}).get("summary") or {}).get("value")
        t = tb.get(c["company_id"])
        if s and t:
            pairs.append(
                {
                    "company_id": c["company_id"],
                    "summary": s,
                    "reference": f"{t['one_liner']}. {t['long_description']}",
                    "human": None,
                    "judge": judges.summary_consistent(s, f"{t['one_liner']}. {t['long_description']}"),
                }
            )
    out = DATA_DIR / "judge_calibration_todo.json"
    out.write_text(
        json.dumps(
            {"instructions": "Set human to true/false, then save as eval/judge_calibration.json", "pairs": pairs[:n]},
            indent=1,
            ensure_ascii=False,
        )
    )
    return out
