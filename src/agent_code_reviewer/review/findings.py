"""Finding schema shared by all LLM systems, evidence checks, merging and ranking (step 5)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .context import safe_path

TYPES = ("defect", "requirement_mismatch", "complexity")
LEVELS = ("high", "medium", "low")
SEVERITY = {"high": 3, "medium": 2, "low": 1}
NEAR = 5  # lines

FINDING_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["type", "file", "line", "quote", "severity", "confidence", "title", "explanation"],
    "properties": {
        "type": {"enum": list(TYPES)}, "file": {"type": "string"}, "line": {"type": "integer"},
        "quote": {"type": "string"}, "severity": {"enum": list(LEVELS)},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "title": {"type": "string"}, "explanation": {"type": "string"},
    },
}
FINDINGS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["findings"],
                   "properties": {"findings": {"type": "array", "maxItems": 12, "items": FINDING_SCHEMA}}}

FINDING_RULES = """Report only problems this PR introduces:
- defect: wrong behaviour, crash, security, concurrency or error-handling problem
- requirement_mismatch: the stated requirement is not met, or is contradicted
- complexity: code that is needlessly complex, duplicated or not needed for the requirement
Do not report style, naming, missing docs or missing tests. An empty list is a valid answer.
For each finding give: file (path from the diff), line (number in the new file), quote (exact text of
that line or a fragment of it), severity, confidence (0-100), a short title, and an explanation that
says what input or situation goes wrong."""


def norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _lines(root: Path, rel: str) -> list[str]:
    p = safe_path(root, rel)
    if p is None or not p.is_file():
        return []
    return p.read_text(encoding="utf-8", errors="replace").splitlines()


def check_evidence(f: dict[str, Any], head: Path) -> dict[str, Any]:
    """Mark whether the quoted code exists, and move the line number to where it really is."""
    f = dict(f)
    lines = _lines(head, f.get("file", ""))
    quote = norm(f.get("quote", "").splitlines()[0] if f.get("quote", "").strip() else "")
    hits = [i for i, ln in enumerate(lines, 1) if len(quote) >= 4 and quote in norm(ln)]
    f["evidence_verified"] = bool(hits)
    if hits:
        f["reported_line"], f["line"] = f["line"], min(hits, key=lambda i: abs(i - f["line"]))
    return f


def same_spot(a: dict[str, Any], b: dict[str, Any], near: int = NEAR) -> bool:
    return (a["type"] == b["type"] and a["file"] == b["file"]
            and a.get("line") is not None and b.get("line") is not None and abs(a["line"] - b["line"]) <= near)


def score(f: dict[str, Any]) -> float:
    return SEVERITY[f["severity"]] * f["confidence"] / 100


def rank(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop findings without verified evidence or rejected on review, merge duplicates, sort."""
    kept: list[dict[str, Any]] = []
    usable = [f for f in findings if f.get("evidence_verified") and f.get("verdict") != "reject"]
    for f in sorted(usable, key=score, reverse=True):
        dup = next((k for k in kept if same_spot(k, f, 3)), None)
        if dup:
            dup["sources"] = sorted(set(dup["sources"]) | set(f["sources"]))
        else:
            kept.append(dict(f))
    return kept


def from_detector(d: dict[str, Any]) -> dict[str, Any]:
    """Convert a static-analysis or test finding. Severity 'low' lint is kept out by the caller."""
    conf = {"high": 90, "medium": 70, "low": 40}[d["confidence"]]
    ev = d.get("evidence") or {}
    return {"type": "defect", "file": d.get("file") or "", "line": d.get("line"), "quote": ev.get("source_line", ""),
            "severity": d["severity"], "confidence": conf, "title": f"{d['tool']}:{d['rule']}",
            "explanation": d["message"], "sources": [d["tool"]],
            "evidence_verified": True}  # tool output or a failing test is the evidence
