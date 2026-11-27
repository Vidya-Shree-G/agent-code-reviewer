"""Step 1: build what the reviewer sees, within a fixed character budget."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..defects.diff import FileDiff, is_python_path, parse_diff

DIFF_CHARS = 36_000
REQUIREMENT_CHARS = 6_000
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def clip(text: str, limit: int, label: str = "text") -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[... {label} truncated: {len(text) - limit} more characters]"


def number_diff(fd: FileDiff) -> str:
    """Render a file's diff with new-file line numbers, so findings can cite exact lines."""
    out, ln, in_hunk = [f"### {fd.path} ({fd.status})"], 0, False
    for line in fd.text.splitlines():
        m = _HUNK.match(line)
        if m:
            ln, in_hunk = int(m.group(1)), True
            out.append(line)
        elif in_hunk and line.startswith("-"):
            out.append(f"      {line}")
        elif in_hunk and line[:1] in ("+", " "):
            out.append(f"{ln:5d} {line}")
            ln += 1
    return "\n".join(out)


@dataclass
class ReviewContext:
    pr: dict[str, Any]
    files: list[FileDiff]
    diff_text: str
    requirement: str
    diff_truncated: bool
    omitted_files: list[str] = field(default_factory=list)

    @property
    def changed(self) -> dict[str, set[int]]:
        return {f.new_path: f.added_lines for f in self.files if f.new_path}

    def prompt(self) -> str:
        note = f"\nFiles left out of the diff below for length: {', '.join(self.omitted_files)}" \
            if self.omitted_files else ""
        return (f"Repository: {self.pr['repository']}\n\n## Stated requirement\n{self.requirement}\n\n"
                f"## Changed files\n" + "\n".join(f"- {f.path} ({f.status}, +{len(f.added_lines)} "
                                                 f"-{len(f.removed_lines)})" for f in self.files)
                + note + f"\n\n## Diff (left column = line number in the new file)\n{self.diff_text}")


def build_context(pr: dict[str, Any], diff: str, limit: int = DIFF_CHARS) -> ReviewContext:
    """Python files first, then the rest; whole files are dropped before any is cut mid-way."""
    files = [f for f in parse_diff(diff) if not f.binary]
    order = sorted(files, key=lambda f: (not is_python_path(f.path), len(f.text)))
    parts, used, omitted, truncated = [], 0, [], False
    for f in order:
        text = number_diff(f)
        if used + len(text) <= limit:
            parts.append(text)
            used += len(text)
        elif is_python_path(f.path) and limit - used > 2000:
            parts.append(clip(text, limit - used, f.path))
            used, truncated = limit, True
        else:
            omitted.append(f.path)
            truncated = True
    return ReviewContext(pr, files, "\n\n".join(parts),
                         clip(pr.get("requirement_text") or pr.get("title") or "", REQUIREMENT_CHARS, "requirement"),
                         truncated, omitted)


def safe_path(root: Path, rel: str) -> Path | None:
    """Resolve a repository-relative path, refusing anything (including symlinks) outside the root."""
    root = root.resolve()
    try:
        p = (root / str(rel).lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    return p if p.is_relative_to(root) and ".git" not in p.relative_to(root).parts else None
