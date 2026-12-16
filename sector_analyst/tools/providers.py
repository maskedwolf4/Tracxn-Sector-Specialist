"""Live provider adapters (OpenAI, Tavily, DuckDuckGo, httpx, DNS). Used only in --mode live.

Each adapter maps library exceptions onto fallbacks.json error classes via ProviderError.
"""

from __future__ import annotations

import os
import socket
from typing import Any

import httpx

from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools.fetch import RawResponse
from sector_analyst.tools.llm import LLMResponse


def _classify(e: Exception) -> ProviderError:
    name = type(e).__name__.lower()
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    if "timeout" in name:
        return ProviderError("timeout", str(e)[:200])
    if status == 429 or "ratelimit" in name:
        return ProviderError("http_429", str(e)[:200])
    if isinstance(status, int) and status >= 500:
        return ProviderError("http_5xx", str(e)[:200])
    return ProviderError("connection_error", f"{type(e).__name__}: {str(e)[:200]}")


class OpenAILLM:
    """OpenAI, or any OpenAI-compatible API (Groq) given its base_url and key variable."""

    def __init__(self, base_url: str | None = None, api_key_env: str = "OPENAI_API_KEY") -> None:
        if not os.environ.get(api_key_env):
            raise RuntimeError(f"{api_key_env} is not set")
        self._conn = {"base_url": base_url, "api_key": os.environ[api_key_env]} if base_url else {}
        self._clients: dict[tuple[str, float, int, float], Any] = {}

    def complete(
        self, model: str, system: str, user: str, *, temperature: float, max_tokens: int, timeout: float, **_: Any
    ) -> LLMResponse:
        from langchain_openai import ChatOpenAI

        k = (model, temperature, max_tokens, timeout)
        if k not in self._clients:
            self._clients[k] = ChatOpenAI(
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                max_retries=0,
                model_kwargs={"response_format": {"type": "json_object"}},
                **self._conn,
            )
        try:
            msg = self._clients[k].invoke([("system", system), ("user", user)])
        except Exception as e:  # mapped to an error class for the fallback chain
            raise _classify(e) from e
        usage = getattr(msg, "usage_metadata", None) or {}
        return LLMResponse(str(msg.content), int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))


class TavilySearchProvider:
    def __init__(self) -> None:
        if not os.environ.get("TAVILY_API_KEY"):
            raise RuntimeError("TAVILY_API_KEY is not set")

    def __call__(self, query: str, max_results: int) -> list[dict[str, Any]]:
        from langchain_tavily import TavilySearch

        try:
            out = TavilySearch(max_results=max_results).invoke({"query": query})
        except Exception as e:
            raise _classify(e) from e
        return [
            {"url": r.get("url"), "title": r.get("title"), "snippet": r.get("content")}
            for r in (out or {}).get("results", [])
        ]


def tavily_extract(url: str) -> str:
    from langchain_tavily import TavilyExtract

    try:
        out = TavilyExtract().invoke({"urls": [url]})
    except Exception as e:
        raise _classify(e) from e
    res = (out or {}).get("results") or []
    return (res[0].get("raw_content") or "") if res else ""


def ddg_search(query: str, max_results: int) -> list[dict[str, Any]]:
    from ddgs import DDGS

    try:
        out = DDGS().text(query, max_results=max_results)
    except Exception as e:
        raise _classify(e) from e
    return [{"url": r.get("href"), "title": r.get("title"), "snippet": r.get("body")} for r in out or []]


def dns_resolve(host: str) -> list[str]:
    return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})


class HttpxTransport:
    """One request per call (redirects handled by tools/fetch.py so each hop is SSRF-checked)."""

    def __init__(self) -> None:
        self.client = httpx.Client(follow_redirects=False)

    def get(self, url: str, *, timeout: float, max_bytes: int, user_agent: str) -> RawResponse:
        try:
            with self.client.stream("GET", url, timeout=timeout, headers={"User-Agent": user_agent}) as r:
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        break
                return RawResponse(r.status_code, dict(r.headers), body, url)
        except httpx.TimeoutException as e:
            raise ProviderError("timeout", url) from e
        except httpx.TransportError as e:
            raise ProviderError("connection_error", f"{url}: {e}") from e


class OpenAIEmbedder:
    """Embedding provider for tools/embed.py (model from config/models.json `embedding`)."""

    def __init__(self, model: str) -> None:
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError("OPENAI_API_KEY is not set")
        self.model = model

    def __call__(self, texts: list[str]) -> list[list[float]]:
        from langchain_openai import OpenAIEmbeddings

        try:
            return OpenAIEmbeddings(model=self.model, max_retries=0).embed_documents(texts)
        except Exception as e:  # mapped to an error class for the fallback chain
            raise _classify(e) from e
