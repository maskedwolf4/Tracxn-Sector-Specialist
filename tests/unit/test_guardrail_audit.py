"""Static guardrail audit (.claude/commands/guardrail-audit.md). One test per check."""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "sector_analyst"
LIB_FILES = [p for p in PKG.rglob("*.py")]
NET_MODULES = {
    "openai",
    "langchain_openai",
    "tavily",
    "langchain_tavily",
    "ddgs",
    "duckduckgo_search",
    "httpx",
    "requests",
    "urllib.request",
    "socket",
    "aiohttp",
    "urllib3",
}
ALLOWED_NET_DIRS = ("tools", "resilience")


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def _rel(p: Path) -> str:
    return str(p.relative_to(PKG))


def _agent_modules() -> list[Path]:
    return [p for p in (PKG / "agents").glob("*.py") if p.name not in ("__init__.py", "base.py")]


def test_01_network_isolation():
    bad = []
    for p in LIB_FILES + [ROOT / "app.py"] * (ROOT / "app.py").exists():
        top = _rel(p).split("/")[0] if p.is_relative_to(PKG) else "app"
        for m in _imports(p):
            if any(m == n or m.startswith(n + ".") for n in NET_MODULES) and top not in ALLOWED_NET_DIRS:
                bad.append((str(p), m))
    assert bad == []


def test_02_llm_single_entry():
    bad = []
    for p in LIB_FILES:
        if _rel(p).startswith("tools/"):
            continue
        src = p.read_text()
        if re.search(r"\.complete\(|ChatOpenAI|\.invoke\(\[", src):
            bad.append(_rel(p))
    assert bad == []


def test_03_prompt_files():
    prompts = ROOT / "prompts"
    for agent in _agent_modules():
        if agent.name in ("excel_writer.py", "taxonomy_qa.py", "ingest.py"):
            continue  # deterministic agents, no LLM prompt
        src = agent.read_text()
        for name in set(re.findall(r'agent="([a-z_]+)"', src)):
            f = prompts / f"{name}.md"
            assert f.exists(), f"missing prompt file for {name}"
    for f in prompts.glob("*.md"):
        text = f.read_text()
        assert re.match(r"^version:\s*\S+", text), f
        assert "untrusted_source" in text and "never" in text.lower(), f"{f.name} lacks the untrusted-data rule"


def test_04_untrusted_wrapping():
    src = (PKG / "tools/llm.py").read_text()
    assert "wrap(" in src and "load_prompt(agent)" in src
    assert re.search(r"system = \(\s*f\"\{prompt\}", src), "system prompt must be built only from the prompt file"
    for p in LIB_FILES:
        if _rel(p) == "tools/llm.py":
            continue
        assert "system=" not in p.read_text() or _rel(p).startswith("tools/"), f"{_rel(p)} sets a system prompt"


def test_05_excel_sanitized():
    users = [_rel(p) for p in LIB_FILES if any(m.startswith("openpyxl") for m in _imports(p))]
    assert users == ["tools/excel_io.py"]
    src = (PKG / "tools/excel_io.py").read_text()
    writes = re.findall(r"ws\.append\((.*)\)", src)
    assert writes and all("sanitize_cell" in w or w.strip() == "cols" for w in writes)


def test_06_input_sanitized():
    for p in LIB_FILES:
        rel = _rel(p)
        if rel in ("guardrails/input.py", "tools/excel_io.py") or rel.startswith("eval/"):
            continue
        assert "read_table(" not in p.read_text(), f"{rel} reads input without guardrails.input"


def test_07_agents_never_raise():
    for p in _agent_modules():
        tree = ast.parse(p.read_text())
        runs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
        assert runs, f"{p.name} has no run()"
        decos = [ast.unparse(d) for d in runs[0].decorator_list]
        assert any(d.startswith("agent_guard") for d in decos), f"{p.name}.run lacks @agent_guard"


def test_08_budget_before_call():
    for name, kinds in {"llm.py": ['"llm"'], "search.py": ['"search"'], "fetch.py": ['"fetch"']}.items():
        src = (PKG / "tools" / name).read_text()
        for k in kinds:
            assert f"budget.reserve(company_id, {k}" in src, f"{name} must reserve budget before calls"
    src = (PKG / "tools/llm.py").read_text()
    assert src.index("budget.reserve") < src.index("ctx.llm.complete")
    emb = PKG / "tools/embeddings.py"
    if emb.exists():
        assert "budget.reserve" in emb.read_text()


def _config_floats() -> set[float]:
    vals: set[float] = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k not in ("pricing_usd_per_1m_tokens", "tokens_usd_per_1m", "weights"):
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, float) and o not in (0.0, 1.0, 0.5):
            vals.add(o)

    for f in ["guardrails.json", "fallbacks.json", "rubrics.json"]:
        walk(json.loads((ROOT / "config" / f).read_text()))
    walk(json.loads((ROOT / "eval/metrics.json").read_text()))
    return vals


def test_09_no_hardcoded_thresholds():
    floats = _config_floats()
    bad = []
    for p in LIB_FILES:
        if _rel(p).startswith(("tools/sim_", "tools/mock_")):
            continue  # simulator constants describe the fake world, not guardrail thresholds
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, float) and node.value in floats:
                bad.append((_rel(p), node.lineno, node.value))
    assert bad == []


def test_10_no_print_no_list_add():
    bad = []
    for p in LIB_FILES:
        if _rel(p) == "cli.py":
            continue  # the CLI writes to stdout by design
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "print":
                bad.append((_rel(p), node.lineno))
    assert bad == []
    for p in (PKG / "graph").glob("*.py"):
        assert "operator.add" not in p.read_text()


def test_11_eval_leakage():
    for p in LIB_FILES:
        rel = _rel(p)
        if rel.startswith("eval/"):
            continue
        src = p.read_text()
        assert "_truth.json" not in src and "yc_all" not in src, f"{rel} touches ground truth"
    assert "exclude_domains_in_eval_search" in (PKG / "tools/search.py").read_text()


def test_12_secrets_and_data_not_tracked():
    gi = (ROOT / ".gitignore").read_text().split()
    assert ".env" in gi and "eval/data/" in gi
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert not any(t == ".env" or t.startswith(".env.") and t != ".env.example" for t in tracked)
    assert not any(t.startswith("eval/data/") or t.endswith("_truth.json") for t in tracked)
