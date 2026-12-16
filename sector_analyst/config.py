"""Load and validate config/*.json and eval/*.json. Fail fast on missing or invalid values."""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
EVAL_DIR = ROOT / "eval"
PROMPTS_DIR = ROOT / "prompts"


class _Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class InputCfg(_Loose):
    allowed_extensions: list[str]
    max_file_mb: float
    max_rows_default: int
    max_rows_hard: int
    max_name_length: int
    name_column_candidates: list[str]
    hint_columns: dict[str, list[str]]
    strip_control_chars: bool
    normalize_unicode: str


class InjectionCfg(_Loose):
    wrap_tag: str
    max_page_chars: int
    max_pages_per_company: int
    patterns: list[str]
    strip_html_elements: list[str]
    strip_hidden_text: bool
    reason_code: str


class SsrfCfg(_Loose):
    allowed_schemes: list[str]
    block_private_ranges: bool
    blocked_hosts: list[str]
    max_redirects: int
    timeout_s: float
    max_bytes: int
    allowed_content_types: list[str]
    respect_robots_txt: bool
    user_agent: str


class IdentityCfg(_Loose):
    min_confidence_ok: float
    min_confidence_review: float
    ambiguity_margin: float


class GroundingCfg(_Loose):
    quote_match_min_ratio: float
    min_independent_domains: int
    min_evidence_per_field: int
    inferable_fields: list[str]
    founded_year_min: int
    funding_min_usd: float
    confidence_weights: dict[str, float]
    min_confidence_ok: float


class ScoresCfg(_Loose):
    min_evidence_items: dict[str, int]
    min_subscores_for_composite: int


class BudgetLimits(_Loose):
    max_cost_usd: float
    max_llm_calls: int
    max_searches: int
    max_fetches: int | None = None
    max_wall_minutes: float | None = None
    max_wall_seconds: float | None = None


class BudgetCfg(_Loose):
    per_run: BudgetLimits
    per_company: BudgetLimits
    warn_at_fraction: float
    require_confirmation_above_estimated_usd: float
    estimate_tolerance_fraction: float


class GuardrailsCfg(_Loose):
    input: InputCfg
    dedupe: dict[str, float]
    injection: InjectionCfg
    ssrf: SsrfCfg
    identity: IdentityCfg
    grounding: GroundingCfg
    scores: ScoresCfg
    budget: BudgetCfg
    loops: dict[str, int]
    scale: dict[str, Any]
    run_gate: dict[str, Any]
    cache: dict[str, Any]
    taxonomy: dict[str, Any]
    classification: dict[str, Any]
    excel: dict[str, Any]
    privacy: dict[str, Any]

    @field_validator("identity")
    @classmethod
    def _ordered(cls, v: IdentityCfg) -> IdentityCfg:
        if not v.min_confidence_review < v.min_confidence_ok:
            raise ValueError("identity.min_confidence_review must be < min_confidence_ok")
        return v


class TierCfg(_Loose):
    provider: str
    model: str | None = None
    candidates: list[str] | None = None
    temperature: float
    max_output_tokens: int
    timeout_s: float
    max_retries: int
    fallback_models: list[str] = Field(default_factory=list)


class ModelsCfg(_Loose):
    tiers: dict[str, TierCfg]
    embedding: dict[str, Any]
    pricing_usd_per_1m_tokens: dict[str, dict[str, float | None]]
    search_pricing_usd_per_request: dict[str, float | None]
    estimator_defaults: dict[str, Any]


class FallbacksCfg(_Loose):
    error_classes: list[str]
    chains: dict[str, list[dict[str, Any]]]
    circuit_breaker: dict[str, Any]
    run_level: dict[str, Any]


class RubricsCfg(_Loose):
    enums: dict[str, list[str]]
    subscores: dict[str, dict[str, Any]]
    composite: dict[str, Any]

    @field_validator("composite")
    @classmethod
    def _weights(cls, v: dict[str, Any]) -> dict[str, Any]:
        if abs(sum(v["weights"].values()) - 1.0) > 1e-6:
            raise ValueError("rubrics.composite.weights must sum to 1")
        return v


class Settings(BaseModel):
    guardrails: GuardrailsCfg
    models: ModelsCfg
    fallbacks: FallbacksCfg
    rubrics: RubricsCfg
    taxonomy_seed: dict[str, Any]
    mock_pricing: dict[str, Any]
    scoring: dict[str, Any]
    metrics: dict[str, Any]
    testset_spec: dict[str, Any]
    config_hash: str

    def pricing_ready(self) -> bool:
        """Live runs refuse to start while any used model or search provider has null pricing."""
        used = {t.model for t in self.models.tiers.values() if t.model}
        used |= {m for t in self.models.tiers.values() for m in (t.candidates or [])}
        if self.models.embedding.get("model"):
            used.add(self.models.embedding["model"])
        p = self.models.pricing_usd_per_1m_tokens
        tokens_ok = all(m in p and None not in p[m].values() for m in used)
        return tokens_ok and None not in self.models.search_pricing_usd_per_request.values()

    def for_live(self) -> Settings:
        """Live provider choice: OpenAI when OPENAI_API_KEY is set, else the Groq models in models.json groq_fallback
        when its key is set. Returns a copy; the cached settings (mock/replay/tests) never switch."""
        g = getattr(self.models, "groq_fallback", None)
        if os.environ.get("OPENAI_API_KEY") or not g or not os.environ.get(g["api_key_env"]):
            return self
        m = g["model_map"]
        tiers = {
            name: t.model_copy(
                update={
                    "provider": "groq",
                    "model": m.get(t.model, t.model) if t.model else None,
                    "candidates": [m.get(c, c) for c in t.candidates] if t.candidates else None,
                    "fallback_models": [m.get(x, x) for x in t.fallback_models],
                }
            )
            for name, t in self.models.tiers.items()
        }
        emb = {**self.models.embedding, "provider": "none", "model": None}
        return self.model_copy(update={"models": self.models.model_copy(update={"tiers": tiers, "embedding": emb})})

    def pricing(self, mode: str) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
        """Token and search pricing. Non-live modes use the clearly-labelled mock pricing file."""
        if mode == "live":
            if not self.pricing_ready():
                raise RuntimeError("config/models.json pricing is null; live runs refuse to start")
            return self.models.pricing_usd_per_1m_tokens, self.models.search_pricing_usd_per_request  # type: ignore[return-value]
        return self.mock_pricing["tokens_usd_per_1m"], self.mock_pricing["search_usd_per_request"]


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"missing config file: {path}")
    return json.loads(path.read_text())


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    files = {
        "guardrails": CONFIG_DIR / "guardrails.json",
        "models": CONFIG_DIR / "models.json",
        "fallbacks": CONFIG_DIR / "fallbacks.json",
        "rubrics": CONFIG_DIR / "rubrics.json",
        "taxonomy_seed": CONFIG_DIR / "taxonomy_seed.json",
        "mock_pricing": CONFIG_DIR / "mock_pricing.json",
        "scoring": CONFIG_DIR / "scoring.json",
        "metrics": EVAL_DIR / "metrics.json",
        "testset_spec": EVAL_DIR / "yc_testset_spec.json",
    }
    raw = {k: _read(p) for k, p in files.items()}
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16]
    return Settings(**raw, config_hash=digest)
