from sector_analyst.agents import reviewer
from sector_analyst.config import load_settings
from sector_analyst.models.schemas import FrozenTaxonomy
from sector_analyst.store.corrections import Corrections

S = load_settings()
TREE = [
    {
        "id": "fintech",
        "name": "F",
        "children": [{"id": "fintech.payments", "name": "Payments"}, {"id": "fintech.lending", "name": "Lending"}],
    },
]


def test_corrections_validate_and_latest_wins(tmp_path):
    c = Corrections(tmp_path / "corrections.json", S)
    ok = c.add(
        [
            {"company_id": "a", "field": "leaf_id", "new": "fintech.payments"},
            {"company_id": "a", "field": "leaf_id", "new": "fintech.lending"},  # later wins
            {"company_id": "b", "field": "summary", "new": "x"},  # unsupported field: rejected
            {"node_id": "fintech.lending", "field": "name", "new": "  Credit  "},
            {"node_id": "x", "field": "merge_into", "new": ""},  # empty: rejected
        ]
    )
    assert len(ok) == 3 and all("timestamp" in e for e in ok)
    assert c.leaf_overrides() == {"a": "fintech.lending"}
    nodes, applied = c.apply_nodes(TREE)
    assert nodes[0]["children"][1]["name"] == "Credit" and applied == ["name fintech.lending"]
    assert c.apply_nodes(nodes)[1] == []  # idempotent


def test_merge_into_removes_node(tmp_path):
    c = Corrections(tmp_path / "c.json", S)
    c.add([{"node_id": "fintech.lending", "field": "merge_into", "new": "fintech.payments"}])
    nodes, applied = c.apply_nodes(TREE)
    assert [n["id"] for n in nodes[0]["children"]] == ["fintech.payments"] and applied


def test_hints_reference_examples_by_id_not_text(tmp_path):
    c = Corrections(tmp_path / "c.json", S)
    c.add([{"company_id": "a", "field": "leaf_id", "new": "fintech.lending"}])
    card = "Name: A | Summary: A is a cloud kitchen brand for consumers. | Products: cloud kitchen brand"
    cards = {"a": card, "b": card.replace("A", "B"), "z": "Name: Z | Summary: unrelated freight software"}
    tax = FrozenTaxonomy(version=1, nodes=TREE)
    h = c.hints(cards, tax)
    assert set(h) == {"b"} and h["b"][0]["example_id"] == "a" and "example_card" not in h["b"][0]


def test_judge_model_differs_from_generator():
    assert reviewer.judge_model(_Ctx()) != S.models.tiers["reasoner"].model


class _Ctx:
    settings = S


def test_reviewer_flags_stale_and_ungrounded(make_ctx):
    ctx = make_ctx()
    led, rid = ctx.ledger, ctx.run_id

    class Row:
        company_id, row_index, raw_name, norm_name, hints, status, reason_codes, duplicate_of = (
            "c1",
            0,
            "Acme",
            "Acme",
            {},
            None,
            [],
            None,
        )

    led.add_company(rid, Row())
    led.set_company(rid, "c1", status="ok", reason_codes=["OUTLIER_IN_NODE"])
    led.put_output(rid, "c1", "classify", "h", {"leaf_id": "fintech.payments", "taxonomy_version": 2}, 2)
    for s in ("business_model", "competitors", "opinion"):
        led.put_output(rid, "c1", s, "h", {"sub_scores": {}}, taxonomy_version=1)  # older than classification
    out = reviewer.run(ctx, loops=0).output
    assert out["stale"] == ["c1"] and any(q["reason_code"] == "OUTLIER_IN_NODE" for q in out["queue"])
    for s in ("business_model", "competitors", "opinion"):
        led.put_output(rid, "c1", s, "h2", {}, taxonomy_version=2)
    bad = {"market_size": {"score": 4, "evidence": [{"url": "u", "quote": "a fabricated market quote here"}]}}
    led.put_output(rid, "c1", "business_model", "h3", bad, taxonomy_version=2)
    out = reviewer.run(ctx, loops=0).output
    assert out["stale"] == [] and any(
        q["field"] == "market_size" and q["reason_code"] == "UNGROUNDED_FIELD" for q in out["queue"]
    )
