import json

import pytest
from pydantic import ValidationError

from sector_analyst import config
from sector_analyst.models.schemas import (
    CompanyProfile,
    CustomerType,
    Evidence,
    Grounded,
    InputRow,
    leaf_choice_model,
)
from sector_analyst.store.ledger import Ledger


def test_settings_load_and_hash():
    s = config.load_settings()
    assert s.guardrails.identity.min_confidence_ok > s.guardrails.identity.min_confidence_review
    assert len(s.config_hash) == 16


def test_live_refuses_null_pricing():
    s = config.load_settings()
    assert s.pricing_ready() is False  # pricing is user-supplied and still null
    with pytest.raises(RuntimeError):
        s.pricing("live")
    tokens, search = s.pricing("mock")
    assert tokens["gpt-4o-mini"]["input"] > 0 and search["tavily"] > 0


def test_invalid_config_fails_fast(tmp_path, monkeypatch):
    for f in config.CONFIG_DIR.glob("*.json"):
        (tmp_path / f.name).write_text(f.read_text())
    bad = json.loads((tmp_path / "guardrails.json").read_text())
    bad["identity"]["min_confidence_review"] = 0.9
    (tmp_path / "guardrails.json").write_text(json.dumps(bad))
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            config.load_settings()
    finally:
        monkeypatch.undo()
        config.load_settings.cache_clear()


def test_schemas_enums_and_leaf_enum():
    p = CompanyProfile(company_id="c1", input_name="X")
    assert p.summary.status == "unknown" and p.summary.value is None
    g = Grounded[CustomerType](value="B2B", status="grounded", evidence=[Evidence(url="u", quote="q")])
    assert g.value == CustomerType.B2B
    with pytest.raises(ValidationError):
        Grounded[CustomerType](value="B2X")
    M = leaf_choice_model(["a.x", "b.y"])
    assert M(leaf_id="a.x", confidence=0.9, rationale="r").leaf_id == "a.x"
    with pytest.raises(ValidationError):
        M(leaf_id="free text label", confidence=0.9, rationale="r")


def test_ledger_roundtrip(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.create_run("r", "ih", "ch", "mock", {"max": 1})
    led.add_company("r", InputRow(company_id="c", row_index=0, raw_name="A", norm_name="A"))
    led.set_company("r", "c", status="ok", stage="validate", reason_codes=["LOW_EVIDENCE", "LOW_EVIDENCE"])
    assert led.companies("r")[0]["reason_codes"] == ["LOW_EVIDENCE"]
    led.put_output("r", "c", "profile", "h1", {"a": 1})
    assert led.get_output("r", "c", "profile", "h1") == {"a": 1}
    assert led.get_output("r", "c", "profile", "h2") is None  # idempotency key includes input_hash
    led.add_spend("r", "c", "llm", 0.5, 10)
    assert led.total_spend("r")["cost_usd"] == 0.5
    led.cache_put("k", "search", [1], ttl_s=100)
    assert led.cache_get("k") == [1]
    assert led.cache_get("k", max_age_s=-1) is None
    led.event("r", "X", "d")
    assert led.events("r", "X")[0]["detail"] == "d"


def test_live_models_switch_to_groq_without_openai_key(monkeypatch):
    from sector_analyst.agents.reviewer import judge_model

    s = config.load_settings()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    assert s.for_live() is s  # OpenAI key present: OpenAI models

    monkeypatch.delenv("OPENAI_API_KEY")
    g = s.for_live()
    m = s.models.groq_fallback["model_map"]
    assert g.models.tiers["worker"].model == m["gpt-4o-mini"] and g.models.tiers["reasoner"].model == m["gpt-4o"]
    assert g.models.tiers["worker"].fallback_models == [m["gpt-4o"]]
    assert g.models.embedding["model"] is None  # Groq has no embeddings: TF-IDF fallback
    assert judge_model(type("C", (), {"settings": g})()) != g.models.tiers["reasoner"].model
    assert s.models.tiers["worker"].model == "gpt-4o-mini"  # cached settings untouched

    monkeypatch.delenv("GROQ_API_KEY")
    assert s.for_live() is s  # no key at all: unchanged (live run then fails with "OPENAI_API_KEY is not set")


def test_live_context_wires_groq_without_openai_key(monkeypatch, tmp_path):
    from sector_analyst.graph.build import make_context
    from sector_analyst.store.ledger import Ledger

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    ctx = make_context(mode="live", run_id="r", ledger=Ledger(tmp_path / "l.db"))  # no network at construction
    g = ctx.settings.models.groq_fallback
    assert ctx.llm._conn == {"base_url": g["base_url"], "api_key": "gsk-test"}
    assert ctx.embedder is None and ctx.settings.models.tiers["worker"].model == g["model_map"]["gpt-4o-mini"]
