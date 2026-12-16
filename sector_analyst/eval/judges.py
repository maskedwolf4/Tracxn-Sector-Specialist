"""Summary-consistency judging for evaluation.

Offline (mock/replay) uses a deterministic lexical judge: content-word recall of the reference's key terms.
Live eval can swap in the LLM judge tier (different model from the generator) via tools/llm.
Judge-vs-human agreement is reported from eval/judge_calibration.json once the user has labelled it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sector_analyst.config import ROOT, load_settings

_STOP = set(
    "a an the and or for of to in on with by is are was be as at from that this it its their our we "
    "company makes money through builds build".split()
)


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9-]{2,}", (text or "").lower()) if w not in _STOP}


def summary_consistent(summary: str, reference: str, min_recall: float = 0.5) -> bool:
    """Consistent if the summary covers at least half of the reference one-liner's key terms."""
    ref = _terms(reference.split(".")[0])
    if not ref:
        return False
    return len(ref & _terms(summary)) / len(ref) >= min_recall


def calibration_status() -> dict[str, Any]:
    spec = load_settings().testset_spec["judge"]
    path = ROOT / spec["calibration_file"]
    if not path.exists():
        return {"status": "uncalibrated", "note": "no human labels yet; summary_consistency is informational only"}
    labels = json.loads(path.read_text()).get("pairs", [])
    labelled = [p for p in labels if p.get("human") in (True, False)]
    if not labelled:
        return {"status": "uncalibrated", "n": 0}
    agree = sum(summary_consistent(p["summary"], p["reference"]) == p["human"] for p in labelled) / len(labelled)
    return {
        "status": "calibrated" if agree >= spec["min_agreement_with_human"] else "below_min_agreement",
        "agreement": round(agree, 3),
        "n": len(labelled),
    }
