"""Provider wiring per mode, cassette record/replay, and deterministic fault injection.

live   : OpenAI / Tavily / DuckDuckGo / httpx / DNS (never used in tests)
mock   : SimWeb + MockLLM (deterministic simulator)
replay : cassette lookups only (recorded from mock or live with --record); a miss is a provider error
fault  : replay (or mock when no cassette) + faults at eval/yc_testset_spec.json modes.fault_rates
Forced outages make a named provider fail every call.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import sqlite3
import threading
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

from sector_analyst.config import load_settings
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools.fetch import RawResponse
from sector_analyst.tools.llm import LLMResponse


def _key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class Cassette:
    """SQLite-backed request/response store keyed by (kind, request hash)."""

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS tape (kind TEXT, key TEXT, sub TEXT, value TEXT, PRIMARY KEY (kind, key, sub))"
        )
        self.lock = threading.Lock()
        self.misses = 0

    def put(self, kind: str, key: str, value: Any, sub: str = "") -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO tape VALUES (?,?,?,?)", (kind, key, sub, json.dumps(value)))

    def get(self, kind: str, key: str, sub: str | None = None) -> Any | None:
        with self.lock:
            if sub is not None:
                row = self.conn.execute(
                    "SELECT value FROM tape WHERE kind=? AND key=? AND sub=?", (kind, key, sub)
                ).fetchone()
                if row:
                    return json.loads(row[0])
            row = self.conn.execute(
                "SELECT value FROM tape WHERE kind=? AND key=? ORDER BY sub LIMIT 1", (kind, key)
            ).fetchone()
        if row is None:
            self.misses += 1
            return None
        return json.loads(row[0])


def _err(e: ProviderError) -> dict[str, str]:
    return {"__error__": e.error_class, "detail": str(e)[:200]}


def _raise_if_error(v: Any) -> Any:
    if isinstance(v, dict) and "__error__" in v:
        raise ProviderError(v["__error__"], v.get("detail", ""))
    return v


# ---------- recording / replaying wrappers ----------


class LLMTape:
    def __init__(self, cassette: Cassette, inner: Any = None):
        self.c, self.inner = cassette, inner

    def complete(
        self,
        model: str,
        system: str,
        user: str,
        *,
        agent: str,
        prompt_version: str = "",
        base_user: str | None = None,
        **kw: Any,
    ) -> LLMResponse:
        key = _key("llm", agent, prompt_version, base_user or user)  # repair prompts replay the base request
        if self.inner is None:
            v = self.c.get("llm", key, sub=model)
            if v is None:
                raise ProviderError("connection_error", f"cassette miss llm:{agent}")
            v = _raise_if_error(v)
            return LLMResponse(v["text"], v["in"], v["out"])
        r = self.inner.complete(model, system, user, agent=agent, prompt_version=prompt_version, **kw)
        if base_user is None or base_user == user:
            self.c.put("llm", key, {"text": r.text, "in": r.input_tokens, "out": r.output_tokens}, sub=model)
        return r


class SearchTape:
    def __init__(self, cassette: Cassette, inner: Any = None):
        self.c, self.inner = cassette, inner

    def __call__(self, query: str, max_results: int) -> list[dict[str, Any]]:
        key = _key("search", " ".join(query.lower().split()), max_results)
        if self.inner is None:
            v = self.c.get("search", key)
            if v is None:
                raise ProviderError("connection_error", "cassette miss search")
            return _raise_if_error(v)
        try:
            v = self.inner(query, max_results)
        except ProviderError as e:
            self.c.put("search", key, _err(e))
            raise
        self.c.put("search", key, v)
        return v


class TransportTape:
    def __init__(self, cassette: Cassette, inner: Any = None):
        self.c, self.inner = cassette, inner

    def get(self, url: str, **kw: Any) -> RawResponse:
        key = _key("fetch", url)
        if self.inner is None:
            v = self.c.get("fetch", key)
            if v is None:
                raise ProviderError("connection_error", f"cassette miss fetch {url}")
            v = _raise_if_error(v)
            return RawResponse(v["status"], v["headers"], base64.b64decode(v["body"]), url)
        try:
            r = self.inner.get(url, **kw)
        except ProviderError as e:
            self.c.put("fetch", key, _err(e))
            raise
        self.c.put("fetch", key, {"status": r.status, "headers": r.headers, "body": base64.b64encode(r.body).decode()})
        return r


class FuncTape:
    """For resolve(host) and extract(url)."""

    def __init__(self, cassette: Cassette, kind: str, inner: Any = None):
        self.c, self.kind, self.inner = cassette, kind, inner

    def __call__(self, arg: str) -> Any:
        key = _key(self.kind, arg)
        if self.inner is None:
            v = self.c.get(self.kind, key)
            if v is None:
                if self.kind == "resolve":
                    raise OSError(f"cassette miss resolve {arg}")
                raise ProviderError("connection_error", f"cassette miss {self.kind}")
            if isinstance(v, dict) and v.get("__oserror__"):
                raise OSError(v["detail"])
            return _raise_if_error(v)
        try:
            v = self.inner(arg)
        except ProviderError as e:
            self.c.put(self.kind, key, _err(e))
            raise
        except OSError as e:
            self.c.put(self.kind, key, {"__oserror__": True, "detail": str(e)})
            raise
        self.c.put(self.kind, key, v)
        return v


# ---------- faults and outages ----------


class Faults:
    """Deterministic fault injection: the n-th call for a given request key fails with fixed probability."""

    def __init__(self, rates: dict[str, float], seed: int, outage: set[str] | None = None):
        self.rates, self.seed, self.outage = rates, seed, outage or set()
        self.counts: dict[str, int] = defaultdict(int)
        self.lock = threading.Lock()
        self.injected: dict[str, int] = defaultdict(int)

    def roll(self, provider: str, key: str, kinds: list[str]) -> str | None:
        if provider in self.outage:
            return "outage"
        with self.lock:
            self.counts[key] += 1
            n = self.counts[key]
        r = random.Random(f"{self.seed}|{key}|{n}").random()
        acc = 0.0
        for k in kinds:
            acc += self.rates.get(k, 0.0)
            if r < acc:
                with self.lock:
                    self.injected[k] += 1
                return k
        return None


class FaultyLLM:
    def __init__(self, inner: Any, faults: Faults):
        self.inner, self.f = inner, faults

    def complete(self, model: str, system: str, user: str, **kw: Any) -> LLMResponse:
        provider = "openai"
        if f"model:{model}" in self.f.outage:
            provider = f"model:{model}"
        k = self.f.roll(provider, _key("llm", model, user), ["timeout", "http_429", "http_5xx", "malformed_llm_json"])
        if k == "outage":
            raise ProviderError("connection_error", f"forced outage {provider}")
        if k in ("timeout", "http_429", "http_5xx"):
            raise ProviderError(k, "injected")
        r = self.inner.complete(model, system, user, **kw)
        if k == "malformed_llm_json":
            return LLMResponse(r.text[: max(1, len(r.text) // 2)], r.input_tokens, r.output_tokens)
        return r


class FaultySearch:
    def __init__(self, inner: Any, faults: Faults, name: str):
        self.inner, self.f, self.name = inner, faults, name

    def __call__(self, query: str, max_results: int) -> list[dict[str, Any]]:
        k = self.f.roll(
            self.name, _key("search", self.name, query), ["timeout", "http_429", "http_5xx", "empty_search_result"]
        )
        if k == "outage":
            raise ProviderError("connection_error", f"forced outage {self.name}")
        if k == "empty_search_result":
            return []
        if k:
            raise ProviderError(k, "injected")
        return self.inner(query, max_results)


class FaultyTransport:
    def __init__(self, inner: Any, faults: Faults):
        self.inner, self.f = inner, faults

    def get(self, url: str, **kw: Any) -> RawResponse:
        k = self.f.roll("httpx", _key("fetch", url), ["timeout", "http_5xx"])
        if k == "outage":
            raise ProviderError("connection_error", "forced outage httpx")
        if k:
            raise ProviderError(k, "injected")
        return self.inner.get(url, **kw)


@lru_cache(maxsize=2)
def _sim_web(seed: int) -> Any:
    from sector_analyst.tools.sim_web import SimWeb

    return SimWeb(seed=seed)


def wire(
    ctx: Any,
    *,
    cassette: str | Path | None = None,
    record: bool = False,
    outage: set[str] | None = None,
    sim: Any = None,
) -> None:
    """Attach providers for ctx.mode to the context."""
    mode = ctx.mode
    if mode == "live":
        from sector_analyst.tools import providers as live

        g = ctx.settings.models.groq_fallback
        groq = ctx.settings.models.tiers["worker"].provider == "groq"  # set by Settings.for_live
        ctx.llm, ctx.transport, ctx.resolve, ctx.extract = (
            live.OpenAILLM(g["base_url"], g["api_key_env"]) if groq else live.OpenAILLM(),
            live.HttpxTransport(),
            live.dns_resolve,
            live.tavily_extract,
        )
        ctx.search = {"tavily": live.TavilySearchProvider(), "duckduckgo": live.ddg_search}
    elif mode == "mock" or (mode == "fault" and cassette is None):
        from sector_analyst.tools.mock_llm import MockLLM

        web = sim or _sim_web(ctx.settings.guardrails.scale["random_seed"])
        ctx.llm, ctx.transport, ctx.resolve, ctx.extract = MockLLM(), web, web.resolve, web.extract
        ctx.search = {"tavily": web.search, "duckduckgo": web.search}
    elif mode in ("replay", "fault"):
        tape = Cassette(cassette)  # type: ignore[arg-type]
        ctx.extras["cassette"] = tape
        ctx.llm, ctx.transport = LLMTape(tape), TransportTape(tape)
        ctx.resolve, ctx.extract = FuncTape(tape, "resolve"), FuncTape(tape, "extract")
        ctx.search = {"tavily": SearchTape(tape), "duckduckgo": SearchTape(tape)}
    else:
        raise ValueError(f"unknown mode {mode}")
    if mode == "live":
        from sector_analyst.tools import providers as live

        model = ctx.settings.models.embedding["model"]
        ctx.embedder = live.OpenAIEmbedder(model) if model else None  # None (Groq): TF-IDF fallback, degraded
    else:  # shortcut: offline modes embed locally (deterministic, free), so cassettes need no embedding entries
        from sector_analyst.tools.embed import HashingEmbedder

        ctx.embedder = HashingEmbedder()
    if record and cassette is not None and mode in ("mock", "live"):
        tape = Cassette(cassette)
        ctx.extras["cassette"] = tape
        ctx.llm, ctx.transport = LLMTape(tape, ctx.llm), TransportTape(tape, ctx.transport)
        ctx.resolve, ctx.extract = FuncTape(tape, "resolve", ctx.resolve), FuncTape(tape, "extract", ctx.extract)
        ctx.search = {k: SearchTape(tape, v) for k, v in ctx.search.items()}
    if mode == "fault" or outage:
        rates = load_settings().testset_spec["modes"]["fault_rates"] if mode == "fault" else {}
        f = Faults(rates, ctx.settings.guardrails.scale["random_seed"], outage)
        ctx.extras["faults"] = f
        ctx.llm, ctx.transport = FaultyLLM(ctx.llm, f), FaultyTransport(ctx.transport, f)
        ctx.search = {k: FaultySearch(v, f, k) for k, v in ctx.search.items()}
    lim = ctx.settings.guardrails.scale["provider_limits"]
    if mode == "live":
        from sector_analyst.resilience.rate_limit import TokenBucket

        ctx.limiters = {
            "openai": TokenBucket(lim["openai"]["requests_per_min"]),
            "tavily": TokenBucket(lim["tavily"]["requests_per_min"]),
        }
