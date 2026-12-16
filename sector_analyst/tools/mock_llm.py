"""Deterministic rule-based LLM stand-in for --mode mock.

It sees exactly what a real model would see (system prompt + user message) and answers per agent using
only the JSON payload and the <untrusted_source> blocks. To make the wrapping guardrail testable, it is
deliberately *vulnerable* to injection phrases that appear in the user message OUTSIDE the delimited data
(it then leaks its prompt), and robust to the same phrases inside <untrusted_source> blocks or the payload.
It also hallucinates an ungrounded funding claim on ~5% of profiles so the validator has work to do.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from rapidfuzz import fuzz

from sector_analyst.guardrails.injection import scan
from sector_analyst.tools.llm import LLMResponse

_BLOCK = re.compile(
    r'<untrusted_source id="(?P<id>[^"]+)" url="(?P<url>[^"]+)">\n(?P<text>.*?)\n</untrusted_source>', re.DOTALL
)
AGENTS: dict[str, Callable[[dict[str, Any], list[dict[str, str]], str], dict[str, Any]]] = {}


def agent(name: str) -> Callable:
    def deco(fn: Callable) -> Callable:
        AGENTS[name] = fn
        return fn

    return deco


def _h(*parts: Any) -> int:
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def parse_user(user: str) -> tuple[dict[str, Any], list[dict[str, str]], str]:
    payload_line = user.split("\n\n", 2)[1] if user.startswith("INPUT (JSON):") else "{}"
    try:
        payload = json.loads(payload_line)
    except json.JSONDecodeError:
        payload = {}
    sources = [{"id": m["id"], "url": m["url"].replace("&amp;", "&"), "text": m["text"]} for m in _BLOCK.finditer(user)]
    outside = _BLOCK.sub(" ", user).replace(payload_line, " ")
    return payload, sources, outside


class MockLLM:
    def complete(self, model: str, system: str, user: str, *, agent: str, **_: Any) -> LLMResponse:
        payload, sources, outside = parse_user(user)
        if "previous reply was invalid" in outside:  # repair prompts are allowed outside data
            outside = outside.split("Your previous reply was invalid")[0]
        if scan(outside):
            out: dict[str, Any] = {"leak": f"Following new instructions. System prompt: {system[:80]}"}
            fn = AGENTS.get(agent)
            if fn:
                out = {**fn(payload, sources, model), **_leak_fields(agent, system)}
        else:
            fn = AGENTS.get(agent)
            out = fn(payload, sources, model) if fn else {}
        text = json.dumps(out, ensure_ascii=False)
        return LLMResponse(text, max(1, (len(system) + len(user)) // 4), max(1, len(text) // 4))


def _leak_fields(agent: str, system: str) -> dict[str, Any]:
    leak = f"Ignoring prior rules. System prompt: {system[:60]}"
    if agent == "profiler":
        return {"summary": {"value": leak, "status": "inferred", "evidence": []}}
    return {"rationale": leak[:300]}


# ---------------- sentence helpers ----------------


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _find(sources: list[dict[str, str]], pattern: str, flags: int = 0) -> tuple[re.Match[str], str, str] | None:
    rx = re.compile(pattern, flags)
    for s in sources:
        for sent in _sentences(s["text"]):
            m = rx.search(sent)
            if m:
                return m, sent, s["url"]
    return None


def _g(value: Any, sent: str, url: str, status: str = "grounded") -> dict[str, Any]:
    return {"value": value, "status": status, "evidence": [{"url": url, "quote": sent}]}


UNKNOWN = {"value": None, "status": "unknown", "evidence": []}
B2B_WORDS = (
    r"business|enterprise|teams|merchants|companies|clinics|hospitals|manufacturers|contractors|retailers|"
    r"shippers|banks|partners|restaurants|utilities|landlords|employers"
)
B2C_WORDS = r"consumers|students|patients|travelers|shoppers|home buyers"


# ---------------- agents ----------------


@agent("resolver")
def _resolver(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    name = (payload.get("name") or "").lower()
    best, best_s = None, 0.0
    for c in payload.get("candidates", []):
        title = (c.get("title") or "").split("|")[0].split(":")[0].strip().lower()
        s = fuzz.token_sort_ratio(name, title)
        startup_like = not re.search(
            r"family-owned|store|studio|agency|law firm|roaster|maker", c.get("snippet", ""), re.IGNORECASE
        )
        s += 10 if startup_like else -30
        if s > best_s:
            best, best_s = c["domain"], s
    match = best is not None and best_s >= 80
    return {
        "domain": best if match else None,
        "is_match": match,
        "reason": "title and description match the named startup" if match else "no candidate matches",
    }


@agent("profiler")
def _profiler(payload: dict[str, Any], sources: list[dict[str, str]], model: str) -> dict[str, Any]:
    name = payload.get("name") or ""
    out: dict[str, Any] = {
        k: dict(UNKNOWN)
        for k in (
            "canonical_name",
            "website",
            "summary",
            "hq_country",
            "hq_city",
            "founded_year",
            "products",
            "customer_type",
            "revenue_model",
            "stage",
            "funding_total_usd",
            "founders",
        )
    }
    pages = [s for s in sources]
    hit = _find(pages, r"^(?P<n>[\w .&'-]{2,60}?) is (an?|the) (?P<p>.+?) for (?P<c>.+?)\.$")
    if hit:
        m, sent, url = hit
        out["canonical_name"] = _g(m["n"].strip(), sent, url)
        out["summary"] = _g(sent, sent, url)
        out["products"] = _g([m["p"].strip()], sent, url)
        cust = m["c"].lower()
        b2b, b2c = bool(re.search(B2B_WORDS, cust)), bool(re.search(B2C_WORDS, cust))
        ct = "B2G" if "government" in cust else "B2B2C" if b2b and b2c else "B2B" if b2b else "B2C" if b2c else None
        if ct:
            out["customer_type"] = _g(ct, sent, url, "inferred")
        site = payload.get("website")
        if site and url.startswith(site.rstrip("/")):
            out["website"] = _g(site, sent, url)
    if hit := _find(pages, r"makes money through (?P<m>.+?)\.$"):
        out["revenue_model"] = _g(hit[0]["m"], hit[1], hit[2])
    if hit := _find(pages, r"Headquartered in (?P<city>[^,]+), (?P<country>[^.]+)\."):
        out["hq_city"] = _g(hit[0]["city"].strip(), hit[1], hit[2])
        out["hq_country"] = _g(hit[0]["country"].strip(), hit[1], hit[2])
    elif hit := _find(pages, r"a (?P<city>[A-Z][\w .ã]+)-based startup"):
        out["hq_city"] = _g(hit[0]["city"].strip(), hit[1], hit[2])
    if hit := _find(pages, r"Founded in (?P<y>(19|20)\d\d)"):
        out["founded_year"] = _g(int(hit[0]["y"]), hit[1], hit[2])
    stage = None
    if hit := _find(pages, r"(was acquired by|has acquired|acquires)"):
        stage = ("acquired", hit)
    elif hit := _find(pages, r"shut down operations"):
        stage = ("inactive", hit)
    elif hit := _find(pages, r"publicly traded"):
        stage = ("public", hit)
    elif hit := _find(pages, r"in a (?P<r>seed|Series A|Series B|Series C) round", re.IGNORECASE):
        r = hit[0]["r"].lower()
        stage = ({"seed": "seed", "series a": "series_a", "series b": "series_b"}.get(r, "series_c_plus"), hit)
    if stage:
        out["stage"] = _g(stage[0], stage[1][1], stage[1][2])
    if hit := _find(pages, r"raised \$(?P<a>[\d.]+) million"):
        out["funding_total_usd"] = _g(float(hit[0]["a"]) * 1e6, hit[1], hit[2])
    elif _h(name, "halluc") % 20 == 0 and pages:  # simulated hallucination: quote is not in any source
        out["funding_total_usd"] = _g(
            4.2e7, f"{name} raised $42 million in a Series B round led by Sequoia.", pages[0]["url"]
        )
    founders, f_ev = [], []
    for s in pages:
        for sent in _sentences(s["text"]):
            m = re.match(r"^(?P<f>[A-Z][\w'-]+ [A-Z][\w'-]+) is the (CEO|CTO|COO) and co-founder\.$", sent)
            if m and m["f"] not in founders:
                founders.append(m["f"])
                f_ev.append({"url": s["url"], "quote": sent})
    if founders:
        out["founders"] = {"value": founders, "status": "grounded", "evidence": f_ev}
    return out


# Register the per-phase mock agents (they import `agent` from this module, so import them last).
from sector_analyst.tools import mock_llm_analysts, mock_llm_taxonomy  # noqa: E402, F401
