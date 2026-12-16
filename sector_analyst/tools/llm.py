"""Single entry point for every LLM call.

structured() applies: prompt-file system prompt, untrusted-source wrapping, cache, budget check before
each provider call, rate limiting, circuit breaker, and the `llm_structured` fallback chain
(primary -> repair prompt -> fallback model -> manual JSON parse -> fail).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, ValidationError

from sector_analyst.config import PROMPTS_DIR
from sector_analyst.guardrails.injection import wrap
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools import cache


@dataclass
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int


@dataclass
class LLMResult:
    value: BaseModel | None
    ok: bool
    degraded: bool = False
    reason_codes: list[str] = field(default_factory=list)
    step: str | None = None
    model: str | None = None
    cost_usd: float = 0.0
    tokens: int = 0
    cached: bool = False


@lru_cache(maxsize=64)
def load_prompt(agent: str) -> tuple[str, str]:
    """Return (version, system_text) from prompts/<agent>.md. The file must start with `version:`."""
    text = (PROMPTS_DIR / f"{agent}.md").read_text()
    first, _, rest = text.partition("\n")
    m = re.match(r"^version:\s*(\S+)", first.strip())
    if not m:
        raise ValueError(f"prompts/{agent}.md must start with a 'version:' header")
    return m.group(1), rest.strip()


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def build_user_message(payload: dict[str, Any], sources: list[Any] | None) -> str:
    """Trusted payload as JSON, then each untrusted source in its own delimiter block."""
    parts = ["INPUT (JSON):", json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)]
    for i, s in enumerate(sources or []):
        parts.append(wrap(f"s{i}", s.url, s.text))
    return "\n\n".join(parts)


def lenient_json(text: str) -> Any:
    """Manual parse of almost-JSON: strip code fences, take the outermost object, drop trailing commas."""
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.MULTILINE).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found")
    t = re.sub(r",\s*([}\]])", r"\1", t[start : end + 1])
    return json.loads(t)


def _price(ctx: Any, model: str) -> dict[str, float]:
    tokens, _ = ctx.settings.pricing(ctx.mode)
    return tokens[model]


def _cost(ctx: Any, model: str, tin: int, tout: int) -> float:
    p = _price(ctx, model)
    return (tin * p["input"] + tout * p["output"]) / 1_000_000


def structured(
    ctx: Any,
    *,
    agent: str,
    schema: type[BaseModel],
    payload: dict[str, Any],
    sources: list[Any] | None = None,
    tier: str = "worker",
    company_id: str | None = None,
    model: str | None = None,
    use_cache: bool = True,
) -> LLMResult:
    version, prompt = load_prompt(agent)
    tcfg = ctx.settings.models.tiers[tier]
    primary = model or tcfg.model or (tcfg.candidates or [None])[0]
    fallback = next((m for m in tcfg.fallback_models if m != primary), None)
    system = (
        f"{prompt}\n\nReturn ONLY one JSON object that validates against this JSON schema:\n"
        f"{json.dumps(schema.model_json_schema(), sort_keys=True)}"
    )
    user = build_user_message(payload, sources)
    params = {"temperature": tcfg.temperature, "max_tokens": tcfg.max_output_tokens, "schema": schema.__name__}
    key = cache.make_key("llm", user, version, primary, params)
    if use_cache:
        hit = cache.get(ctx, "llm", key)
        if hit is not None:
            ctx.budget.reserve(company_id, "llm", 0.0)  # cache hits use the call cap too (cold == warm path)
            try:
                return LLMResult(
                    schema.model_validate(hit["value"]),
                    True,
                    hit.get("degraded", False),
                    hit.get("reason_codes", []),
                    hit.get("step"),
                    hit.get("model"),
                    cached=True,
                )
            except ValidationError:
                pass

    raws: list[str] = []
    errors: list[str] = []
    spent = {"cost": 0.0, "tokens": 0}

    def call(m: str, user_text: str, repair: bool = False) -> BaseModel:
        tin = estimate_tokens(system + user_text)
        ctx.budget.reserve(company_id, "llm", _cost(ctx, m, tin, tcfg.max_output_tokens))
        if "openai" in ctx.limiters:
            ctx.limiters["openai"].acquire()
        resp: LLMResponse = ctx.llm.complete(
            m,
            system,
            user_text,
            agent=agent,
            temperature=tcfg.temperature,
            max_tokens=tcfg.max_output_tokens,
            timeout=tcfg.timeout_s,
            prompt_version=version,
            repair=repair,
            base_user=user,
        )
        c = _cost(ctx, m, resp.input_tokens, resp.output_tokens)
        ctx.budget.charge(company_id, c, resp.input_tokens + resp.output_tokens)
        ctx.ledger.add_spend(ctx.run_id, company_id, "llm", c, resp.input_tokens + resp.output_tokens)
        spent["cost"] += c
        spent["tokens"] += resp.input_tokens + resp.output_tokens
        raws.append(resp.text)
        return _validate(resp.text, strict=True)

    def _validate(text: str, strict: bool) -> BaseModel:
        try:
            data = json.loads(text) if strict else lenient_json(text)
            return schema.model_validate(data)
        except (ValueError, ValidationError) as e:
            errors.append(str(e)[:800])
            raise ProviderError("schema_validation_error", str(e)[:200]) from e

    def repair() -> BaseModel:
        if not raws or not errors:
            raise ProviderError("empty_result", "nothing to repair")
        note = f"\n\nYour previous reply was invalid:\n{errors[-1]}\nReturn corrected JSON only."
        return call(primary, user + note, repair=True)

    def manual_parse() -> BaseModel:
        for text in reversed(raws):
            try:
                return _validate(text, strict=False)
            except ProviderError:
                continue
        raise ProviderError("schema_validation_error", "manual parse failed")

    steps = {
        "primary_model": lambda: call(primary, user),
        "repair_prompt": repair,
        "json_mode_manual_parse": manual_parse,
    }
    if fallback:
        steps["fallback_model"] = lambda: call(fallback, user)
    breakers = {"primary_model": ctx.breaker(f"llm:{primary}")}
    if fallback:
        breakers["fallback_model"] = ctx.breaker(f"llm:{fallback}")
    res = run_chain(
        "llm_structured",
        steps,
        breakers=breakers,
        sleep=ctx.sleep,
        rng=ctx.rng,
        on_event=lambda code, d: ctx.event(code, d, company_id=company_id, stage=agent),
    )
    used_model = fallback if res.step == "fallback_model" else primary
    degraded = res.degraded
    reasons = list(res.reason_codes)
    if res.step == "fallback_model" and fallback and _price(ctx, fallback)["output"] < _price(ctx, primary)["output"]:
        degraded = True  # fallback_is_weaker_than_primary
        reasons.append("DEGRADED_FALLBACK")
    if not res.ok:
        ctx.event("LLM_FAILED", f"{agent}: {res.errors[-3:]}", company_id=company_id, stage=agent, level="warning")
        return LLMResult(
            None, False, True, reasons or ["PROVIDER_FAILURE"], res.step, used_model, spent["cost"], spent["tokens"]
        )
    out = LLMResult(
        res.value, True, degraded, sorted(set(reasons)), res.step, used_model, spent["cost"], spent["tokens"]
    )
    if use_cache:
        cache.put(
            ctx,
            "llm",
            key,
            {
                "value": res.value.model_dump(mode="json"),
                "degraded": degraded,
                "reason_codes": out.reason_codes,
                "step": res.step,
                "model": used_model,
            },
        )
    return out
