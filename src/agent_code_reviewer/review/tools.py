"""Repository tools the agent may call. Reads are confined to the head checkout; execution is sandboxed."""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..defects.sandbox import Sandbox
from ..defects.test_runner import run_pytest
from .context import clip, safe_path

OUTPUT_CHARS = 6_000
GENERATED = "_acr_generated_tests"
SKIP_DIRS = {".git", "node_modules", "__pycache__", GENERATED}


@dataclass
class Executor:
    """Runs agent-written tests at head and base in the PR's prepared environment."""
    head: Path
    base: Path
    venv: Path
    home: Path
    sandbox: Sandbox
    timeout: int = 180

    def run_test(self, code: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        rel = f"{GENERATED}/test_agent.py"
        for tag, root in (("head", self.head), ("base", self.base)):
            (root / GENERATED).mkdir(exist_ok=True)
            (root / rel).write_text(code, encoding="utf-8")
            try:
                r = run_pytest(root, self.venv, [rel], self.sandbox, self.home, self.timeout, f"agent-{tag}")
            finally:
                shutil.rmtree(root / GENERATED, ignore_errors=True)
            out[tag] = {"status": r["status"], "counts": r.get("counts", {}),
                        "failures": [{"test": t, "outcome": v["outcome"], "detail": v["detail"][-700:]}
                                     for t, v in r["tests"].items() if v["outcome"] in ("failed", "error")][:5],
                        "log": r.get("log_tail", "")[-800:]}
        return out


class RepoTools:
    def __init__(self, head: Path, executor: Executor | None = None):
        self.head = head.resolve()
        self.executor = executor
        self.log: list[dict[str, Any]] = []

    @property
    def names(self) -> list[str]:
        return ["read_file", "search", "list_files"] + (["run_test"] if self.executor else [])

    def describe(self) -> str:
        lines = ['read_file {"path": "pkg/mod.py", "start": 1, "end": 120}: show numbered lines at the PR head',
                 'search {"pattern": "regex", "path": "optional/dir"}: grep the repository',
                 'list_files {"path": "dir"}: list a directory']
        if self.executor:
            lines.append('run_test {"code": "full pytest file"}: run your test at the PR head AND at the base '
                         '(the code before the PR) and see both outcomes. No network.')
        return "\n".join(f"- {x}" for x in lines)

    def call(self, name: str, args: dict[str, Any]) -> str:
        if name not in self.names:
            result = f"error: unknown tool {name!r}"
        else:
            try:
                result = getattr(self, "_" + name)(**args)
            except TypeError as e:
                result = f"error: bad arguments ({e})"
            except Exception as e:  # noqa: BLE001 - a tool failure is information for the agent
                result = f"error: {type(e).__name__}: {e}"
        result = clip(result, OUTPUT_CHARS, "output")
        self.log.append({"tool": name, "args": args, "result": result})
        return result

    def _read_file(self, path: str, start: int = 1, end: int | None = None) -> str:
        p = safe_path(self.head, path)
        if p is None or not p.is_file():
            return f"error: no such file {path}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(start))
        end = min(len(lines), int(end) if end else start + 119, start + 199)
        body = "\n".join(f"{i:5d} {lines[i - 1]}" for i in range(start, end + 1))
        return f"{path} lines {start}-{end} of {len(lines)}\n{body}"

    def _files(self, root: Path):
        for p in sorted(root.rglob("*")):
            if not SKIP_DIRS & set(p.relative_to(self.head).parts) and p.is_file() and not p.is_symlink():
                yield p

    def _search(self, pattern: str, path: str = "") -> str:
        root = safe_path(self.head, path)
        if root is None or not root.exists():
            return f"error: no such path {path}"
        rx, hits = re.compile(pattern), []
        for p in (self._files(root) if root.is_dir() else [root]):
            if p.suffix not in (".py", ".pyi", ".toml", ".cfg", ".md", ".txt", ".yml", ".yaml", ".json", ".ini"):
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line[:500]):
                    hits.append(f"{p.relative_to(self.head)}:{i}: {line.strip()[:160]}")
                    if len(hits) >= 60:
                        return "\n".join(hits) + "\n[60 matches shown]"
        return "\n".join(hits) or "no matches"

    def _list_files(self, path: str = "") -> str:
        root = safe_path(self.head, path)
        if root is None or not root.is_dir():
            return f"error: no such directory {path}"
        return "\n".join(sorted(c.name + ("/" if c.is_dir() else "") for c in root.iterdir()
                                if c.name not in SKIP_DIRS)[:200])

    def _run_test(self, code: str) -> str:
        r = self.executor.run_test(code)
        lines = []
        for tag in ("head", "base"):
            x = r[tag]
            lines.append(f"{tag.upper()}: {x['status']} {x['counts']}")
            lines += [f"  {f['outcome']} {f['test']}\n{f['detail']}" for f in x["failures"]]
            if x["log"]:
                lines.append(x["log"])
        return "\n".join(lines)
