import pytest

from sector_analyst.config import load_settings
from sector_analyst.resilience.circuit_breaker import CircuitBreaker
from sector_analyst.resilience.fallback import run_chain
from sector_analyst.resilience.rate_limit import TokenBucket
from sector_analyst.resilience.retry import ProviderError, retry_call


def test_retry_then_success_and_non_retryable():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ProviderError("timeout")
        return "ok"

    assert retry_call(flaky, {"max_attempts": 3, "backoff_s": [1, 2]}, ["timeout"], sleep=lambda s: None) == "ok"
    with pytest.raises(ProviderError):
        retry_call(
            lambda: (_ for _ in ()).throw(ProviderError("http_5xx")),
            {"max_attempts": 3},
            ["timeout"],
            sleep=lambda s: None,
        )


def test_circuit_breaker_cycle():
    t = [0.0]
    br = CircuitBreaker("p", clock=lambda: t[0])
    for _ in range(10):
        br.record(False)
    assert not br.allow() and br.state == "open"
    t[0] = 61
    assert br.allow() and br.state == "half_open"
    br.record(True)
    br.record(True)
    assert br.state == "closed"


def test_token_bucket_waits():
    t = [0.0]

    def sleep(s):
        t[0] += s

    tb = TokenBucket(60, clock=lambda: t[0], sleep=sleep)
    for _ in range(60):
        tb.acquire()
    assert tb.acquire() == pytest.approx(1.0, abs=1e-6)


CHAINS = load_settings().fallbacks.chains


@pytest.mark.parametrize("chain", sorted(CHAINS))
def test_failure_at_each_step_reaches_next_and_flags(chain):
    """Fallback runner gate: failing steps 0..k-1 reaches step k; degraded/reason follow fallbacks.json."""
    spec = CHAINS[chain]
    for k, step in enumerate(spec):
        if step.get("status") and k == len(spec) - 1 and step["name"] == "fail":
            continue  # terminal "fail" step is tested below
        calls = []

        def make(i, name):
            def fn():
                calls.append(name)
                if i < k:
                    raise ProviderError("timeout" if i % 2 == 0 else "http_5xx", name)
                return name

            return fn

        steps = {s["name"]: make(i, s["name"]) for i, s in enumerate(spec)}
        res = run_chain(chain, steps, sleep=lambda s: None)
        assert res.ok and res.step == step["name"], (chain, k)
        assert res.degraded == bool(step.get("degraded")), (chain, step["name"])
        if step.get("degraded"):
            assert step["reason_code"] in res.reason_codes
        for prev in spec[:k]:
            assert prev["name"] in calls  # every earlier step was attempted


def test_llm_chain_all_fail_terminal():
    steps = {
        s["name"]: (lambda: (_ for _ in ()).throw(ProviderError("timeout")))
        for s in CHAINS["llm_structured"]
        if s["name"] != "fail"
    }
    res = run_chain("llm_structured", steps, sleep=lambda s: None)
    assert not res.ok and res.status == "failed" and "PROVIDER_FAILURE" in res.reason_codes


def test_breaker_open_skips_step():
    br = CircuitBreaker("tavily")
    for _ in range(10):
        br.record(False)
    res = run_chain(
        "search", {"tavily": lambda: 1 / 0, "duckduckgo": lambda: ["r"]}, breakers={"tavily": br}, sleep=lambda s: None
    )
    assert res.step == "duckduckgo" and res.degraded and ("tavily", "circuit_open") in res.errors
