"""Single entry point for page fetching.

Every hop (including redirects) passes the SSRF check; robots.txt is honoured; byte and content-type
caps apply; HTML is cleaned and injection-scanned. Chain: httpx -> tavily_extract -> snippets only.
An SSRF block stops the whole chain (no fallback may fetch a blocked URL).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import tldextract

from sector_analyst.guardrails.injection import clean_html, scan
from sector_analyst.guardrails.ssrf import SSRFBlocked, check_url
from sector_analyst.models.schemas import SourceDoc
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools import cache

BREAKER_ERRORS_FETCH = {"timeout", "http_429", "http_5xx"}  # one dead host must not open the shared breaker
_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)  # offline: bundled suffix list


def registered_domain(url_or_host: str) -> str:
    host = urlsplit(url_or_host).hostname if "://" in url_or_host else url_or_host
    ext = _extract(host or "")
    return ext.top_domain_under_public_suffix.lower() if ext.suffix else (host or "").lower()


class FetchRefused(Exception):
    """Definitive refusal (4xx, robots.txt, content type, size): no fallback may fetch this URL."""


@dataclass
class RawResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str = ""


@dataclass
class FetchResult:
    doc: SourceDoc | None
    ok: bool
    degraded: bool = False
    reason_codes: list[str] = field(default_factory=list)
    blocked: str | None = None
    step: str | None = None


def _get_checked(ctx: Any, url: str) -> RawResponse:
    """GET with manual redirects; SSRF check on every hop; content-type and size caps."""
    cfg = ctx.settings.guardrails.ssrf
    current = url
    for _hop in range(cfg.max_redirects + 1):
        check_url(current, ctx.resolve)
        resp: RawResponse = ctx.transport.get(
            current, timeout=cfg.timeout_s, max_bytes=cfg.max_bytes, user_agent=cfg.user_agent
        )
        if resp.status in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or resp.headers.get("Location")
            if not loc:
                raise ProviderError("http_5xx", "redirect without location")
            current = urljoin(current, loc)
            continue
        if resp.status == 429:
            raise ProviderError("http_429", current)
        if resp.status >= 500:
            raise ProviderError("http_5xx", f"{resp.status} {current}")
        if resp.status >= 400:
            raise FetchRefused(f"{resp.status} {current}")
        ctype = (resp.headers.get("content-type") or resp.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype and ctype.lower() not in cfg.allowed_content_types:
            raise FetchRefused(f"content-type {ctype}")
        if len(resp.body) > cfg.max_bytes:
            raise FetchRefused("page exceeds max_bytes")
        resp.url = current
        return resp
    raise SSRFBlocked(f"too many redirects (> {cfg.max_redirects})")


def domain_resolves(ctx: Any, host: str) -> bool:
    """DNS check used by the resolver/validator (network stays inside tools/)."""
    try:
        check_url(f"https://{host}/", ctx.resolve)
        return True
    except SSRFBlocked:
        return False


def robots_allowed(ctx: Any, url: str) -> bool:
    cfg = ctx.settings.guardrails.ssrf
    if not cfg.respect_robots_txt:
        return True
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    key = cache.make_key("fetch", robots_url)
    lines = cache.get(ctx, "fetch", key)
    if lines is None:
        try:
            r = _get_checked(ctx, robots_url)
            lines = r.body.decode("utf-8", "replace").splitlines()
        except (ProviderError, SSRFBlocked, FetchRefused):
            lines = []  # no robots.txt reachable: allowed (RFC 9309 treats unreachable 4xx as allow)
        cache.put(ctx, "fetch", key, lines)
    rp = RobotFileParser()
    rp.parse(lines)
    return rp.can_fetch(cfg.user_agent, url)


def fetch(ctx: Any, url: str, company_id: str | None = None, snippet: str | None = None) -> FetchResult:
    try:
        check_url(url, ctx.resolve)
    except SSRFBlocked as e:
        ctx.event("SSRF_BLOCKED", f"{url}: {e}", company_id=company_id, stage="fetch", level="warning")
        return FetchResult(None, False, blocked=str(e))

    key = cache.make_key("fetch", url)
    hit = cache.get(ctx, "fetch", key)
    # one page fetch, whatever serves it (cache or any chain step): a warm cache must not change call caps,
    # or a resumed run would take a different path than a cold one
    ctx.budget.reserve(company_id, "fetch", 0.0)
    if hit is not None:
        return FetchResult(
            SourceDoc.model_validate(hit["doc"]) if hit["doc"] else None,
            hit["doc"] is not None,
            hit["degraded"],
            hit["reason_codes"],
            step="cache",
        )

    def via_httpx() -> tuple[str, str]:
        if not robots_allowed(ctx, url):
            raise FetchRefused("disallowed by robots.txt")
        r = _get_checked(ctx, url)
        return r.body.decode("utf-8", "replace"), "html"

    def via_extract() -> tuple[str, str]:
        if ctx.extract is None:
            raise ProviderError("connection_error", "no extract provider")
        _, search_prices = ctx.settings.pricing(ctx.mode)
        price = search_prices.get("tavily") or 0.0
        ctx.budget.reserve(company_id, "extract", price)
        text = ctx.extract(url)
        ctx.budget.charge(company_id, price)
        ctx.ledger.add_spend(ctx.run_id, company_id, "extract", price)
        if not text:
            raise ProviderError("empty_result", "extract returned nothing")
        return text, "text"

    def via_snippet() -> tuple[str, str]:
        if not snippet:
            raise ProviderError("empty_result", "no snippet")
        return snippet, "snippet"

    try:
        steps = {"httpx": via_httpx, "tavily_extract": via_extract, "search_snippets_only": via_snippet}
        res = run_chain(
            "fetch",
            steps,
            breakers={"httpx": ctx.breaker("fetch:httpx"), "tavily_extract": ctx.breaker("tavily")},
            breaker_errors=BREAKER_ERRORS_FETCH,
            sleep=ctx.sleep,
            rng=ctx.rng,
            on_event=lambda code, d: ctx.event(code, d, company_id=company_id, stage="fetch"),
        )
    except SSRFBlocked as e:  # a redirect pointed somewhere private: stop, no fallback
        ctx.event("SSRF_BLOCKED", f"{url}: {e}", company_id=company_id, stage="fetch", level="warning")
        return FetchResult(None, False, blocked=str(e))
    except FetchRefused as e:
        ctx.event("FETCH_REFUSED", f"{url}: {e}", company_id=company_id, stage="fetch", level="debug")
        return FetchResult(None, False, blocked=str(e))
    if not res.ok:
        return FetchResult(None, False, True, res.reason_codes, step=res.step)
    body, kind = res.value
    if kind == "html":
        text, title, hits = clean_html(body)
    else:
        text, title, hits = body, "", scan(body)
    doc = SourceDoc(
        url=url,
        domain=registered_domain(url),
        text=text,
        title=title,
        kind="snippet" if kind == "snippet" else "page",
        injection_flag=bool(hits),
    )
    if hits:
        ctx.event("INJECTION_DETECTED", f"{url}: {hits[:3]}", company_id=company_id, stage="fetch", level="warning")
    out = FetchResult(doc, True, res.degraded, res.reason_codes, step=res.step)
    if res.step == "httpx":
        cache.put(ctx, "fetch", key, {"doc": doc.model_dump(mode="json"), "degraded": False, "reason_codes": []})
    return out
