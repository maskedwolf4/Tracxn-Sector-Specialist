"""Single entry point for embeddings (fallbacks.json `embeddings`: openai_embeddings -> tfidf_sklearn).

ctx.embedder is the primary provider: OpenAI in live mode, a deterministic hashing embedder offline.
Vectors are L2-normalised so a dot product is cosine similarity. Primary vectors are cached per text;
the TF-IDF fallback is batch-relative, so it is never cached or mixed with primary vectors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.retry import ProviderError
from sector_analyst.tools import cache


@dataclass
class EmbedResult:
    vectors: np.ndarray
    degraded: bool = False
    reason_codes: list[str] = field(default_factory=list)
    step: str | None = None


def _norm(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(n == 0, 1, n)


class HashingEmbedder:
    """Offline stand-in for the embedding model (mock/replay/fault): deterministic, no state, no network."""

    def __init__(self, n_features: int = 4096):
        from sklearn.feature_extraction.text import HashingVectorizer

        self._v = HashingVectorizer(n_features=n_features, alternate_sign=False, ngram_range=(1, 2), norm=None)

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return self._v.transform(texts).toarray().tolist()


def _tfidf(texts: list[str]) -> np.ndarray:
    from sklearn.feature_extraction.text import TfidfVectorizer

    try:
        return TfidfVectorizer(ngram_range=(1, 2), min_df=1).fit_transform(texts).toarray()
    except ValueError:  # empty vocabulary (all texts empty)
        return np.zeros((len(texts), 1))


def embed(ctx: Any, texts: list[str]) -> EmbedResult:
    if not texts:
        return EmbedResult(np.zeros((0, 1)))
    model = ctx.settings.models.embedding["model"]
    keys = [cache.make_key("embedding", t, "", model) for t in texts]

    def primary() -> np.ndarray:
        if ctx.embedder is None:
            raise ProviderError("connection_error", "no embedding provider")
        got: dict[int, list[float]] = {}
        for i, k in enumerate(keys):
            hit = cache.get(ctx, "embedding", k)
            if hit is not None:
                got[i] = hit
        missing = [i for i in range(len(texts)) if i not in got]
        bs = int(ctx.settings.models.embedding.get("batch_size", 100))
        for s in range(0, len(missing), bs):
            idx = missing[s : s + bs]
            batch = [texts[i] for i in idx]
            tokens = sum(max(1, len(t) // 4) for t in batch)
            price = ctx.settings.pricing(ctx.mode)[0].get(model, {"input": 0.0})["input"]
            cost = tokens * price / 1_000_000
            ctx.budget.reserve(None, "embedding", cost)
            vecs = ctx.embedder(batch)
            ctx.budget.charge(None, cost, tokens)
            ctx.ledger.add_spend(ctx.run_id, None, "embedding", cost, tokens)
            for i, v in zip(idx, vecs, strict=True):
                got[i] = list(v)
                cache.put(ctx, "embedding", keys[i], got[i])
        return np.array([got[i] for i in range(len(texts))], dtype=float)

    res = run_chain(
        "embeddings",
        {"openai_embeddings": primary, "tfidf_sklearn": lambda: _tfidf(texts)},
        breakers={"openai_embeddings": ctx.breaker("embeddings")},
        sleep=ctx.sleep,
        rng=ctx.rng,
        on_event=lambda code, d: ctx.event(code, d, stage="embed"),
    )
    if not res.ok:  # tf-idf cannot fail on text, but never raise to the caller
        return EmbedResult(np.zeros((len(texts), 1)), True, ["PROVIDER_FAILURE"], res.step)
    return EmbedResult(_norm(np.asarray(res.value, dtype=float)), res.degraded, list(res.reason_codes), res.step)
