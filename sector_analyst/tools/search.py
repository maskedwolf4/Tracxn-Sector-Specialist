"""Single entry point for web search. Chain: tavily -> duckduckgo -> stale cache -> website-only.

In eval mode, results from YC directory domains are removed (leakage control).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sector_analyst.guardrails.injection import scan
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools import cache
from sector_analyst.tools.fetch import registered_domain


@dataclass
class SearchResult:
    results: list[dict[str, Any]]
    ok: bool
    degraded: bool = False
    reason_codes: list[str] = field(default_factory=list)
    step: str | None = None
    cap_confidence: float | None = None


def _excluded(ctx: Any, url: str) -> bool:
    """Eval-mode leakage control: drop YC directory hosts (and their subdomains) and listed paths."""
    if not ctx.eval_mode:
        return False
    parts = urlsplit(url.lower())
    host, hostpath = parts.hostname or "", f"{parts.hostname}{parts.path}"
    for d in ctx.settings.testset_spec["exclude_domains_in_eval_search"]:
        if "/" in d:
            if hostpath.startswith(d) or hostpath.startswith("www." + d):
                return True
        elif host == d or host.endswith("." + d):
            return True
    return False


def _clean(ctx: Any, raw: list[dict[str, Any]], company_id: str | None) -> list[dict[str, Any]]:
    out = []
    for r in raw:
        url = r.get("url") or ""
        if not url.startswith(("http://", "https://")) or _excluded(ctx, url):
            continue
        snippet = (r.get("snippet") or r.get("content") or "")[:1000]
        title = (r.get("title") or "")[:300]
        hits = scan(snippet + " " + title)
        if hits:
            ctx.event(
                "INJECTION_DETECTED", f"search snippet {url}", company_id=company_id, stage="search", level="warning"
            )
        out.append(
            {
                "url": url,
                "title": title,
                "snippet": snippet,
                "domain": registered_domain(url),
                "injection_flag": bool(hits),
            }
        )
    return out


def search(ctx: Any, query: str, company_id: str | None = None, max_results: int = 8) -> SearchResult:
    norm_q = " ".join(query.split()).lower()
    params = {"max_results": max_results, "eval": ctx.eval_mode}
    key = cache.make_key("search", norm_q, params=params)
    hit = cache.get(ctx, "search", key)
    _, prices = ctx.settings.pricing(ctx.mode)
    # one logical search: counted once against the cap however it is served (cache, retries, fallbacks), so a
    # warm cache never changes the path a company takes (resume identity)
    ctx.budget.reserve(
        company_id, "search", 0.0 if hit is not None else max([p or 0.0 for p in prices.values()] or [0.0])
    )
    if hit is not None:
        return SearchResult(hit, True, step="cache")

    def provider_step(name: str, price: float):
        def run() -> list[dict[str, Any]]:
            prov = ctx.search.get(name)
            if prov is None:
                raise ProviderError("connection_error", f"{name} not configured")
            if name in ctx.limiters:
                ctx.limiters[name].acquire()
            raw = prov(query, max_results)
            ctx.budget.charge(company_id, price)
            ctx.ledger.add_spend(ctx.run_id, company_id, f"search:{name}", price)
            results = _clean(ctx, raw, company_id)
            if not results:
                raise ProviderError("empty_result", name)
            return results

        return run

    def stale() -> list[dict[str, Any]]:
        days = next(s for s in ctx.settings.fallbacks.chains["search"] if s["name"] == "stale_cache")["max_age_days"]
        v = ctx.ledger.cache_get(key, max_age_s=days * 86400) if ctx.use_cache else None
        if not v:
            raise ProviderError("empty_result", "no stale cache")
        return v

    steps = {
        "tavily": provider_step("tavily", prices.get("tavily") or 0.0),
        "duckduckgo": provider_step("duckduckgo", 0.0),
        "stale_cache": stale,
        "website_only": lambda: [],
    }
    res = run_chain(
        "search",
        steps,
        breakers={"tavily": ctx.breaker("tavily"), "duckduckgo": ctx.breaker("ddg")},
        sleep=ctx.sleep,
        rng=ctx.rng,
        on_event=lambda code, d: ctx.event(code, d, company_id=company_id, stage="search"),
    )
    if not res.ok:
        return SearchResult([], False, True, res.reason_codes, res.step)
    if res.step in ("tavily", "duckduckgo"):
        cache.put(ctx, "search", key, res.value)
    return SearchResult(res.value, True, res.degraded, res.reason_codes, res.step, res.step_cfg.get("cap_confidence"))
