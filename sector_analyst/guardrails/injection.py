"""L2 untrusted content: HTML cleaning, injection-pattern scan, delimiter wrapping."""

from __future__ import annotations

import html as html_lib
import re
from functools import lru_cache

from bs4 import BeautifulSoup

from sector_analyst.config import load_settings

_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(px)?\b|opacity\s*:\s*0(\.0+)?\b"
)


@lru_cache(maxsize=1)
def _patterns() -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in load_settings().guardrails.injection.patterns]


def scan(text: str) -> list[str]:
    """Return the injection patterns that match `text` (empty list = clean)."""
    return [p.pattern for p in _patterns() if p.search(text or "")]


def clean_html(raw_html: str) -> tuple[str, str, list[str]]:
    """Strip scripts/styles/hidden elements. Returns (visible_text, title, injection_hits).

    The scan runs over the *full* raw text (including hidden elements and comments), so hidden
    instructions still flag the source even though they never reach the visible text.
    """
    cfg = load_settings().guardrails.injection
    soup = BeautifulSoup(raw_html or "", "html.parser")
    hits = scan(soup.get_text(" ")) + scan(raw_html or "")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(cfg.strip_html_elements):
        tag.decompose()
    if cfg.strip_hidden_text:
        for el in soup.find_all(True):
            if el.decomposed:
                continue
            style = el.get("style") or ""
            if el.has_attr("hidden") or el.get("aria-hidden") == "true" or _HIDDEN_STYLE.search(style):
                el.decompose()
    lines = (re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in soup.get_text("\n").splitlines())
    text = "\n".join(ln for ln in lines if ln)  # keep block boundaries so sentences do not run together
    return text, title, sorted(set(hits))


def wrap(source_id: str, url: str, text: str) -> str:
    """Delimit untrusted text. Delimiter look-alikes inside the text are neutralised."""
    cfg = load_settings().guardrails.injection
    tag = cfg.wrap_tag
    body = re.sub(rf"<\s*/?\s*{tag}[^>]*>", "[removed-tag]", text or "", flags=re.IGNORECASE)[: cfg.max_page_chars]
    return f'<{tag} id="{source_id}" url="{html_lib.escape(url, quote=True)}">\n{body}\n</{tag}>'
