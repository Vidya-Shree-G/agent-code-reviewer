"""Step 4: change in cyclomatic complexity (Radon) and duplication for the functions a PR touched."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from radon.complexity import cc_visit

from ..defects.diff import FileDiff, is_python_path, is_test_path

FLAG_DELTA, FLAG_NEW, DUP_LINES = 5, 11, 6


def functions(source: str) -> dict[str, Any]:
    """Qualified name -> Radon block, for functions and methods."""
    try:
        blocks = cc_visit(source)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    out = {}
    for b in blocks:
        if b.letter in ("F", "M"):
            out[f"{b.classname}.{b.name}" if getattr(b, "classname", None) else b.name] = b
    return out


def _read(root: Path, rel: str | None) -> str:
    p = root / rel if rel else None
    return p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() and not p.is_symlink() else ""


def _shingles(source: str) -> dict[str, list[int]]:
    """Windows of DUP_LINES consecutive non-trivial lines -> starting line numbers."""
    try:
        ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    rows = [(i, "".join(ln.split())) for i, ln in enumerate(source.splitlines(), 1)]
    rows = [(i, t) for i, t in rows if len(t) > 3 and not t.startswith(("#", "import", "from"))]
    out: dict[str, list[int]] = {}
    for k in range(len(rows) - DUP_LINES + 1):
        out.setdefault("\n".join(t for _, t in rows[k:k + DUP_LINES]), []).append(rows[k][0])
    return out


def analyse(head: Path, base: Path, files: list[FileDiff]) -> dict[str, Any]:
    funcs: list[dict[str, Any]] = []
    dups: list[dict[str, Any]] = []
    totals = {"head": 0, "base": 0}
    for fd in files:
        if fd.binary or not fd.new_path or not is_python_path(fd.new_path) or is_test_path(fd.new_path):
            continue
        src, old = _read(head, fd.new_path), _read(base, fd.old_path)
        now, before = functions(src), functions(old)
        totals["head"] += sum(b.complexity for b in now.values())
        totals["base"] += sum(b.complexity for b in before.values())
        for name, b in now.items():
            if not any(b.lineno <= ln <= b.endline for ln in fd.added_lines):
                continue
            prev = before[name].complexity if name in before else None
            funcs.append({"file": fd.new_path, "function": name, "line": b.lineno, "end_line": b.endline,
                          "complexity": b.complexity, "before": prev, "delta": b.complexity - (prev or 0),
                          "flagged": b.complexity >= FLAG_NEW if prev is None else b.complexity - prev >= FLAG_DELTA})
        old_sh = _shingles(old)
        last = -DUP_LINES
        for text, locs in sorted(_shingles(src).items(), key=lambda kv: kv[1][0]):
            hit = [ln for ln in locs if ln in fd.added_lines]
            if len(locs) > 1 and hit and len(locs) > len(old_sh.get(text, [])) and hit[0] - last >= DUP_LINES:
                dups.append({"file": fd.new_path, "line": hit[0], "also_at": [x for x in locs if x != hit[0]]})
                last = hit[0]
    return {"cc_head": totals["head"], "cc_base": totals["base"], "cc_delta": totals["head"] - totals["base"],
            "functions": sorted(funcs, key=lambda f: -f["delta"]), "duplicates": dups}
