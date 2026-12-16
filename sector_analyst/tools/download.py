"""Download a public JSON file (yc-oss dataset for build-testset --source url). Free, no API key."""

from __future__ import annotations

from typing import Any

import httpx

from sector_analyst.config import load_settings


def download_json(url: str) -> Any:
    ua = load_settings().guardrails.ssrf.user_agent
    r = httpx.get(url, timeout=60, headers={"User-Agent": ua}, follow_redirects=True)
    r.raise_for_status()
    return r.json()
