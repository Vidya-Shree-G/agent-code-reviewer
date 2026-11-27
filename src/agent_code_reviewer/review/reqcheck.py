"""Step 2: run the team's requirement checker (requirements.py, PR #1) on one PR.

requirements.py rejects a whole reply when one citation is wrong. This adapter
fixes what can be fixed before it validates: it moves a line number to where
the quoted code really is, downgrades unsupported judgments to ``unclear`` and
drops requirements whose quote is not in the source text. It also trims file
contents so large PRs fit the model's context.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..requirement_input import build_requirement_input
from ..requirements import check_requirements, extract_requirements
from ..defects.diff import is_python_path, is_test_path
from .context import ReviewContext, safe_path
from .findings import norm

FILE_CHARS, TOTAL_CHARS = 9_000, 40_000


class RepairingClient:
    def __init__(self, client):
        self.client = client
        self.repairs = 0

    def ask(self, name: str, instructions: str, payload: Any) -> Any:
        reply = self.client.ask(name, instructions, payload)
        if not isinstance(reply, dict):
            return {"requirements": [], "assessments": []}
        fix = self._requirements if name == "extract_requirements" else self._assessments
        return fix(reply, payload)

    def _requirements(self, reply: dict, sources: dict) -> dict:
        good = []
        for r in reply.get("requirements") or []:
            if not isinstance(r, dict) or not all(isinstance(r.get(k), str) for k in ("text", "source", "quote")):
                self.repairs += 1
                continue
            if r["quote"].strip() and r["text"].strip() and r["quote"] in sources.get(r["source"], ""):
                good.append(r)
            else:
                self.repairs += 1
        return {"requirements": good[:8]}

    def _assessments(self, reply: dict, payload: dict) -> dict:
        files = {f["path"]: f["after"].splitlines() for f in payload["files"]}
        by_id = {}
        for a in reply.get("assessments") or []:
            if isinstance(a, dict) and type(a.get("id")) is int:
                by_id.setdefault(a["id"], a)
        out = []
        for r in payload["requirements"]:
            a = by_id.get(r["id"], {})
            status = a.get("status") if a.get("status") in ("satisfied", "violated", "unclear") else "unclear"
            reason = a["reason"] if isinstance(a.get("reason"), str) and a["reason"].strip() else "No judgment given."
            ev = self._evidence(a.get("evidence"), files)
            if ev is None and status != "unclear":
                status = "unclear"
                self.repairs += 1
            out.append({"id": r["id"], "status": status, "reason": reason, "evidence": ev if status != "unclear" else None})
        return {"assessments": out}

    @staticmethod
    def _evidence(ev: Any, files: dict[str, list[str]]) -> dict | None:
        if not isinstance(ev, dict) or not isinstance(ev.get("quote"), str) or not ev["quote"].strip():
            return None
        lines = files.get(ev.get("path"), [])
        quote = ev["quote"].strip().splitlines()[0].strip()
        want = ev.get("line") if type(ev.get("line")) is int else 1
        hits = [i for i, ln in enumerate(lines, 1) if norm(quote) and norm(quote) in norm(ln)]
        if not hits:
            return None
        line = min(hits, key=lambda i: abs(i - want))
        text = lines[line - 1].strip()
        return {"path": ev["path"], "line": line, "quote": quote if quote in lines[line - 1] else text}


def changed_sources(ctx: ReviewContext, head: Path, base: Path) -> list[dict[str, str]]:
    def read(root: Path, rel: str | None) -> str:
        p = safe_path(root, rel) if rel else None
        return p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() else ""

    files, used = [], 0
    for fd in ctx.files:
        if not fd.new_path or not is_python_path(fd.new_path) or is_test_path(fd.new_path):
            continue
        after = read(head, fd.new_path)
        before = read(base, fd.old_path)
        if len(after) > FILE_CHARS:  # keep the head intact so line numbers hold; drop the base copy
            before = "(omitted for length)"
            last = max(fd.added_lines or {1})
            after = "\n".join(after.splitlines()[:last + 20])
            after = after[:2 * FILE_CHARS]
        size = len(after) + len(before)
        if used + size > TOTAL_CHARS:
            continue
        used += size
        files.append({"path": fd.new_path, "before": before[:FILE_CHARS], "after": after})
    return files


def review(ctx: ReviewContext, head: Path, base: Path, client) -> dict[str, Any]:
    rc = RepairingClient(client)
    data = build_requirement_input(ctx.pr)
    data = {k: v[:6000] for k, v in data.items()}
    data["files"] = changed_sources(ctx, head, base)
    reqs = extract_requirements(data, rc)
    checks = check_requirements(data, reqs, rc) if data["files"] else []
    return {"requirements": reqs, "repairs": rc.repairs,
            "assessments": [{"requirement": reqs[a["id"] - 1], **a} for a in checks]}


def to_findings(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "requirement_mismatch", "file": a["evidence"]["path"], "line": a["evidence"]["line"],
             "quote": a["evidence"]["quote"], "severity": "medium", "confidence": 60,
             "title": f"Requirement not met: {a['requirement']['text'][:100]}", "explanation": a["reason"],
             "sources": ["requirement_check"], "evidence_verified": True}
            for a in result["assessments"] if a["status"] == "violated" and a["evidence"]]
