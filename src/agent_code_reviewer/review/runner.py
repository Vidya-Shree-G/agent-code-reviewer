"""Run review systems over PRs. Resumable: one JSON file per system, run and PR."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
import traceback
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..dataset.pipeline import read_jsonl
from ..defects.detector import dependency_cutoff
from ..defects.sandbox import Sandbox
from ..defects.test_runner import setup_environment, uv_binary
from ..defects.workspace import Workspace, WorkspaceError, prepare_workspace
from .context import build_context
from .llm import ChatClient, LLMError
from .systems import SYSTEMS, review_pr
from .tools import Executor


def load_prs(data: Path, split: str, ids: list[int] | None, limit: int | None) -> list[dict[str, Any]]:
    prs = [p for p in read_jsonl(data / "prs.jsonl") if split == "all" or p["split"] == split]
    if ids:
        prs = [p for p in prs if p["pr_id"] in set(ids)]
    return prs[:limit] if limit else prs


def load_diff(cache: Path, pr: dict[str, Any]) -> str:
    text = (cache / "diffs" / f"{pr['pr_id']}.diff").read_bytes().decode("utf-8", errors="replace")
    if hashlib.sha256(text.encode()).hexdigest() != pr["diff_sha256"]:
        raise ValueError("diff does not match diff_sha256 in the dataset")
    return text


def detector_findings(defects: Path, pr_id: int) -> tuple[list[dict[str, Any]], str]:
    path = defects / "prs" / f"{pr_id}.json"
    if not path.is_file():
        return [], "missing"
    d = json.loads(path.read_text())
    return d["findings"], d["status"]


def prepare(pr: dict[str, Any], diff: str, work: Path, shared: Path, execution: bool
            ) -> tuple[Workspace, Executor | None, str]:
    """Check out head and base, and (once per PR) build the sandboxed environment."""
    ws = prepare_workspace(pr, diff, work / "src")
    if not execution:
        return ws, None, "not_requested"
    home, venv = work / "home", work / "venv"
    home.mkdir(parents=True, exist_ok=True)
    env = {"HOME": str(home), "UV_TORCH_BACKEND": "cpu", "UV_NO_PROGRESS": "1",
           "UV_CACHE_DIR": str(shared / "uv"), "UV_PYTHON_INSTALL_DIR": str(shared / "python")}
    cutoff = dependency_cutoff(pr)
    if cutoff:
        env["UV_EXCLUDE_NEWER"] = cutoff
    sandbox = Sandbox([work, shared], env=env, readonly=[Path(uv_binary()).parent])
    result = setup_environment(ws.head, venv, sandbox, 900)
    ok = result.usable
    return ws, Executor(ws.head, ws.base, venv, home, sandbox) if ok else None, result.status


def run_reviews(*, data: Path, cache: Path, defects: Path, work: Path, out: Path, base_url: str, model: str,
                systems: list[str], runs: int, split: str = "evaluation", ids: list[int] | None = None,
                limit: int | None = None, seed: int = 572, temperature: float = 0.3) -> dict[str, int]:
    prs = load_prs(data, split, ids, limit)
    shared = work / "_shared_cache"
    shared.mkdir(parents=True, exist_ok=True)
    counts = {"done": 0, "skipped": 0, "failed": 0}
    todo_all = len(prs) * len(systems) * runs
    for pr in prs:
        # All systems and runs for one PR share a checkout and environment.
        todo = [(r, s) for r in range(1, runs + 1) for s in systems
                if not _finished(out / s / f"run{r}" / f"{pr['pr_id']}.json")]
        counts["skipped"] += len(systems) * runs - len(todo)
        if not todo:
            continue
        try:
            diff = load_diff(cache, pr)
            ws, executor, env_status = prepare(pr, diff, work / str(pr["pr_id"]), shared,
                                               any(SYSTEMS[s].execution for _, s in todo))
        except (WorkspaceError, OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            for r, s in todo:
                _write(out / s / f"run{r}" / f"{pr['pr_id']}.json",
                       {"pr_id": pr["pr_id"], "system": s, "run": r, "status": "checkout_failed", "error": str(e)[-300:],
                        "findings": []})
            counts["failed"] += len(todo)
            continue
        found, det_status = detector_findings(defects, pr["pr_id"])
        ctx = build_context(pr, diff)
        for r, s in todo:
            client = ChatClient(base_url, model, temperature=temperature, seed=seed + r)
            t0 = time.monotonic()
            rec: dict[str, Any] = {"pr_id": pr["pr_id"], "repository": pr["repository"], "split": pr["split"],
                                   "agent": pr["agent"], "system": s, "run": r, "model": model, "seed": seed + r,
                                   "temperature": temperature, "base_mode": ws.base_mode, "env_status": env_status,
                                   "executor_available": executor is not None, "detector_status": det_status,
                                   "diff_truncated": ctx.diff_truncated, "omitted_files": ctx.omitted_files}
            try:
                rec.update(review_pr(SYSTEMS[s], ctx, ws.head, ws.base, found, client, executor))
                rec["status"] = "ok"
                counts["done"] += 1
            except LLMError as e:
                rec.update(status="llm_error", error=str(e)[:500], findings=[])
                counts["failed"] += 1
            except Exception:  # noqa: BLE001 - record and continue with the next review
                rec.update(status="crashed", error=traceback.format_exc()[-1500:], findings=[])
                counts["failed"] += 1
            rec["usage"] = asdict(client.usage)
            rec["seconds"] = round(time.monotonic() - t0, 1)
            _write(out / s / f"run{r}" / f"{pr['pr_id']}.json", rec)
            n = counts["done"] + counts["failed"] + counts["skipped"]
            print(f"[{n}/{todo_all}] {pr['repository']}#{pr['pr_number']} {s} run{r}: {rec['status']}, "
                  f"{len(rec['findings'])} findings, {rec['seconds']}s", flush=True)
    return counts


def _finished(path: Path) -> bool:
    """Only successful reviews and failed checkouts count; LLM errors and crashes are retried."""
    try:
        return json.loads(path.read_text()).get("status") in ("ok", "checkout_failed")
    except (OSError, json.JSONDecodeError):
        return False


def _write(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
