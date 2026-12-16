"""Cache keys and TTL-aware get/put on the ledger `cache` table.

Key = hash(kind, normalized input, prompt version, model ID, params) per guardrails.cache.key_includes.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

_TTL_KEY = {
    "search": "search_ttl_days",
    "fetch": "fetch_ttl_days",
    "llm": "llm_ttl_days",
    "embedding": "embedding_ttl_days",
}


def make_key(
    kind: str, normalized_input: Any, prompt_version: str = "", model_id: str = "", params: dict[str, Any] | None = None
) -> str:
    blob = json.dumps([kind, normalized_input, prompt_version, model_id, params or {}], sort_keys=True, default=str)
    return f"{kind}:{hashlib.sha256(blob.encode()).hexdigest()}"


def ttl_seconds(ctx: Any, kind: str) -> float:
    return float(ctx.settings.guardrails.cache[_TTL_KEY[kind]]) * 86400


def get(ctx: Any, kind: str, key: str, max_age_s: float | None = None) -> Any | None:
    if not ctx.use_cache:
        return None
    v = ctx.ledger.cache_get(key, max_age_s=max_age_s)
    if v is not None:
        ctx.event("CACHE_HIT", key[:40], stage=kind, level="debug")
    return v


def put(ctx: Any, kind: str, key: str, value: Any) -> None:
    if ctx.use_cache:
        ctx.ledger.cache_put(key, kind, value, ttl_seconds(ctx, kind))
