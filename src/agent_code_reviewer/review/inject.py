"""Injected-fault experiment: recall on defects whose location is known by construction.

One small fault is placed on a line the PR added, and each review system reviews the
altered PR. A system *locates* the fault if it reports a defect in that file within
``NEAR`` lines. Systems that report a lot would do so by chance, so the same location
is also checked in that system's review of the unaltered PR (the control, run 1 with the
same seed). ``detected`` means located in the altered PR but not in the control.

Faults are synthetic and some may not change behaviour, so this complements human labels
and does not replace them. It measures recall only.
"""

from __future__ import annotations

import ast
import collections
import json
import math
import random
import subprocess
import time
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..defects.diff import is_python_path, is_test_path, parse_diff
from ..defects.static_analysis import introduced_findings
from ..defects.workspace import WorkspaceError
from .context import build_context
from .evaluate import STATIC_TOOLS
from .findings import NEAR, from_detector, rank
from .llm import ChatClient, LLMError
from .runner import _finished, _write, detector_findings, load_diff, load_prs, prepare
from .systems import SYSTEMS, review_pr

COMPARE = {ast.Lt: ("<", "<="), ast.LtE: ("<=", "<"), ast.Gt: (">", ">="), ast.GtE: (">=", ">"),
           ast.Eq: ("==", "!="), ast.NotEq: ("!=", "=="), ast.Is: ("is", "is not"), ast.IsNot: ("is not", "is"),
           ast.In: ("in", "not in"), ast.NotIn: ("not in", "in")}
BOUNDARY = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
GAP = 2 * NEAR + 1  # faults in one PR are far enough apart not to share a match window


@dataclass(frozen=True)
class Fault:
    file: str
    line: int
    operator: str
    before: str  # full original line
    after: str   # full altered line


def _between(line: bytes, start: int, end: int, old: str, new: str) -> bytes | None:
    """Replace ``old`` in line[start:end], only if it is the only thing there besides spaces and parentheses."""
    gap = line[start:end].decode("utf-8")
    if gap.strip(" ()") != old:
        return None
    at = start + len(gap[:gap.index(old)].encode())
    return line[:at] + new.encode() + line[at + len(old):]


def candidates(source: str, rel: str, allowed: set[int]) -> list[Fault]:
    """Every single-line fault that can be placed on an allowed line."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    raw = source.encode("utf-8").split(b"\n")
    skip: set[int] = set()  # nodes inside type annotations or `if __name__ == ...` tests
    for node in ast.walk(tree):
        parts = [getattr(node, "annotation", None), getattr(node, "returns", None)]
        if isinstance(node, ast.If) and "__name__" in ast.dump(node.test):
            parts.append(node.test)
        skip |= {id(n) for p in parts if isinstance(p, ast.AST) for n in ast.walk(p)}
    found: list[tuple[int, str, bytes]] = []

    def add(node: ast.AST, op: str, new: bytes | None) -> None:
        if new is not None:
            found.append((node.lineno, op, new))

    for node in ast.walk(tree):
        if id(node) in skip or getattr(node, "lineno", None) not in allowed or node.lineno != node.end_lineno:
            continue
        line = raw[node.lineno - 1]
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            old, new = COMPARE[type(node.ops[0])]
            op = "boundary" if isinstance(node.ops[0], BOUNDARY) else "negate_comparison"
            add(node, op, _between(line, node.left.end_col_offset, node.comparators[0].col_offset, old, new))
        elif isinstance(node, ast.BoolOp):
            old, new = ("and", "or") if isinstance(node.op, ast.And) else ("or", "and")
            add(node, "and_or", _between(line, node.values[0].end_col_offset, node.values[1].col_offset, old, new))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            if any(isinstance(n, (ast.JoinedStr, ast.List)) or isinstance(n, ast.Constant) and isinstance(n.value, str)
                   for n in ast.walk(node)):
                continue  # string or list concatenation: the altered code would just crash
            old, new = ("+", "-") if isinstance(node.op, ast.Add) else ("-", "+")
            add(node, "arithmetic", _between(line, node.left.end_col_offset, node.right.col_offset, old, new))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            add(node, "drop_not", line[:node.col_offset] + line[node.operand.col_offset:]
                if line[node.col_offset:node.operand.col_offset].strip() == b"not" else None)
        elif isinstance(node, ast.Await):
            add(node, "drop_await", line[:node.col_offset] + line[node.value.col_offset:]
                if line[node.col_offset:node.value.col_offset].strip() == b"await" else None)
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and type(node.slice.value) is int:
            s = node.slice
            add(node, "off_by_one", line[:s.col_offset] + str(s.value + 1).encode() + line[s.end_col_offset:])
        elif isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            add(node, "return_none", line[:node.value.col_offset] + b"None" + line[node.value.end_col_offset:])
    out = []
    for ln, op, new in found:
        lines = list(raw)
        lines[ln - 1] = new
        try:
            altered = ast.parse(b"\n".join(lines).decode("utf-8"))
        except (SyntaxError, ValueError):
            continue
        if ast.dump(altered) != ast.dump(tree):
            out.append(Fault(rel, ln, op, raw[ln - 1].decode(), new.decode()))
    return out


def alter_diff(diff: str, fault: Fault) -> str:
    """The PR diff as it would look had the PR contained the faulty line."""
    from .context import _HUNK

    out, path, ln, in_hunk, done = [], None, 0, False, 0
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif not in_hunk and line.startswith("+++ "):
            path = line[4:].strip()
            path = path.removeprefix("b/")
        m = _HUNK.match(line)
        if m:
            ln, in_hunk = int(m.group(1)), True
        elif in_hunk and line[:1] in ("+", " "):
            if path == fault.file and ln == fault.line and line.startswith("+"):
                cr = "\r" if line.endswith("\r") else ""
                if line[1:].rstrip("\r") != fault.before.rstrip("\r"):
                    raise ValueError("diff line does not match the checkout")
                line = "+" + fault.after.rstrip("\r") + cr
                done += 1
            ln += 1
        out.append(line)
    if done != 1:
        raise ValueError(f"fault line found {done} times in the diff")
    return "\n".join(out)


def choose(head: Path, diff: str, pr: dict[str, Any], per_pr: int, seed: int) -> list[Fault]:
    """Seeded choice of faults: operators are drawn evenly, and the faults in one file are kept apart.

    A fault must be visible in the (possibly shortened) diff that every system is shown.
    """
    pool: list[Fault] = []
    shown = build_context(pr, diff).diff_text
    for fd in parse_diff(diff):
        if fd.binary or not fd.new_path or not is_python_path(fd.new_path) or is_test_path(fd.new_path):
            continue
        p = head / fd.new_path
        if not p.is_file() or p.is_symlink():
            continue
        try:
            source = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        if f"### {fd.new_path} (" in shown:
            pool += [f for f in candidates(source, fd.new_path, fd.added_lines)
                     if f"{f.line:5d} +{f.before}".rstrip("\r") in shown]
    rng = random.Random(f"{seed}:{pr['pr_id']}")
    by_op: dict[str, list[Fault]] = collections.defaultdict(list)
    for f in pool:
        by_op[f.operator].append(f)
    for fs in by_op.values():
        rng.shuffle(fs)
    ops, picked = sorted(by_op), []
    rng.shuffle(ops)
    while len(picked) < per_pr and any(by_op.values()):
        for op in ops:
            while by_op[op]:
                f = by_op[op].pop()
                if all(f.file != g.file or abs(f.line - g.line) >= GAP for g in picked):
                    picked.append(f)
                    break
            if len(picked) == per_pr:
                break
    return picked


def run_injected(*, data: Path, cache: Path, defects: Path, work: Path, out: Path, base_url: str, model: str,
                 systems: list[str], per_pr: int = 3, seed: int = 572, temperature: float = 0.3,
                 ids: list[int] | None = None) -> dict[str, int]:
    """Review every altered PR with every system. Resumable; faults are fixed on first use."""
    shared = work / "_shared_cache"
    shared.mkdir(parents=True, exist_ok=True)
    counts = {"done": 0, "failed": 0, "skipped": 0, "no_candidates": 0}
    for pr in load_prs(data, "evaluation", ids, None):
        pid, plan = pr["pr_id"], out / "faults" / f"{pr['pr_id']}.json"
        if plan.is_file():
            saved = json.loads(plan.read_text())
            left = [1 for i in range(len(saved["faults"])) for s in systems if not _finished(out / s / f"{pid}-{i}.json")]
            if not left:
                counts["skipped"] += len(saved["faults"]) * len(systems)
                continue
        try:
            diff = load_diff(cache, pr)
            ws, executor, env_status = prepare(pr, diff, work / str(pid), shared, any(SYSTEMS[s].execution for s in systems))
        except (WorkspaceError, OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            print(f"{pr['repository']}: checkout failed: {str(e)[-200:]}", flush=True)
            counts["failed"] += 1
            continue
        if plan.is_file():
            faults = [Fault(**f) for f in json.loads(plan.read_text())["faults"]]
        else:
            faults = choose(ws.head, diff, pr, per_pr, seed)
            _write(plan, {"pr_id": pid, "repository": pr["repository"], "seed": seed, "faults": [asdict(f) for f in faults]})
        counts["no_candidates"] += not faults
        stored, _ = detector_findings(defects, pid)
        test_findings = [f for f in stored if f["tool"] not in STATIC_TOOLS]  # not recomputed
        for i, fault in enumerate(faults):
            altered = alter_diff(diff, fault)
            target = ws.head / fault.file
            original = target.read_bytes()
            lines = original.split(b"\n")
            if lines[fault.line - 1].decode() != fault.before:
                raise ValueError(f"{fault.file}:{fault.line} does not match the saved fault")
            lines[fault.line - 1] = fault.after.encode()
            target.write_bytes(b"\n".join(lines))
            try:
                static = [f.to_dict() for f in introduced_findings(ws.head, ws.base, parse_diff(altered)).findings]
                ctx = build_context(pr, altered)
                static_hits = rank([from_detector(f) for f in static if f["severity"] != "low" and f.get("file")])
                _write(out / "b1_static" / f"{pid}-{i}.json", {"pr_id": pid, "fault": i, "system": "b1_static",
                                                               "status": "ok", "findings": static_hits})
                for s in systems:
                    path = out / s / f"{pid}-{i}.json"
                    if _finished(path):
                        counts["skipped"] += 1
                        continue
                    client = ChatClient(base_url, model, temperature=temperature, seed=seed + 1)
                    t0 = time.monotonic()
                    rec: dict[str, Any] = {"pr_id": pid, "fault": i, "system": s, "model": model, "seed": seed + 1,
                                           "temperature": temperature, "env_status": env_status,
                                           "executor_available": executor is not None}
                    try:
                        rec.update(review_pr(SYSTEMS[s], ctx, ws.head, ws.base, static + test_findings, client, executor))
                        rec["status"] = "ok"
                        counts["done"] += 1
                    except LLMError as e:
                        rec.update(status="llm_error", error=str(e)[:500], findings=[])
                        counts["failed"] += 1
                    except Exception:  # noqa: BLE001 - record and continue with the next review
                        rec.update(status="crashed", error=traceback.format_exc()[-1500:], findings=[])
                        counts["failed"] += 1
                    rec["usage"], rec["seconds"] = asdict(client.usage), round(time.monotonic() - t0, 1)
                    _write(path, rec)
                    print(f"{pr['repository']}#{pr['pr_number']} fault{i} {fault.operator} {s}: {rec['status']}, "
                          f"{len(rec['findings'])} findings, {rec['seconds']}s", flush=True)
            finally:
                target.write_bytes(original)
    return counts


def locates(findings: list[dict[str, Any]], fault: Fault, any_type: bool = False) -> bool:
    return any((any_type or f["type"] == "defect") and f["file"] == fault.file and f.get("line") is not None
               and abs(f["line"] - fault.line) <= NEAR for f in findings)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value from the two discordant counts."""
    n, k = b + c, min(b, c)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def evaluate_injected(root: Path, results: Path, defects: Path, *, boot: int = 5000, seed: int = 572) -> dict[str, Any]:
    faults: list[tuple[int, int, Fault]] = []
    for p in sorted((root / "faults").glob("*.json")):
        d = json.loads(p.read_text())
        faults += [(d["pr_id"], i, Fault(**f)) for i, f in enumerate(d["faults"])]
    names = [s for s in ("b1_static", *SYSTEMS) if (root / s).is_dir()]
    if "full" in names:
        names.append("no_ranking")

    def load(system: str, pid: int, i: int | None) -> list[dict[str, Any]] | None:
        """Findings of a system on an altered PR (fault i) or on the unaltered PR (i is None)."""
        real = "full" if system == "no_ranking" else system
        if i is None and system == "b1_static":
            p = defects / "prs" / f"{pid}.json"
            if not p.is_file():
                return None
            d = json.loads(p.read_text())
            return rank([from_detector(f) for f in d["findings"] if f["tool"] in STATIC_TOOLS
                         and f["severity"] != "low" and f.get("file")]) if d["status"] == "ok" else None
        p = root / real / f"{pid}-{i}.json" if i is not None else results / real / "run1" / f"{pid}.json"
        if not p.is_file():
            return None
        d = json.loads(p.read_text())
        return None if d["status"] != "ok" else d["raw_findings" if system == "no_ranking" else "findings"]

    rows: list[dict[str, Any]] = []
    dropped = 0
    for pid, i, fault in faults:
        pairs = {s: (load(s, pid, i), load(s, pid, None)) for s in names}
        if any(a is None or c is None for a, c in pairs.values()):
            dropped += 1  # paired comparison: only faults every system finished
            continue
        row: dict[str, Any] = {"pr_id": pid, "fault": i, "operator": fault.operator}
        for s, (a, c) in pairs.items():
            row[s] = {"located": locates(a, fault), "control": locates(c, fault),
                      "any_type": locates(a, fault, True) and not locates(c, fault, True), "n": len(a)}
            row[s]["detected"] = row[s]["located"] and not row[s]["control"]
        rows.append(row)
    n, rng = len(rows), random.Random(seed)
    by_pr: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in rows:
        by_pr[r["pr_id"]].append(r)
    draws = [[r for p in rng.choices(sorted(by_pr), k=len(by_pr)) for r in by_pr[p]] for _ in range(boot)] if rows else []
    out: dict[str, Any] = {"faults": n, "faults_planned": len(faults), "faults_dropped": dropped, "prs": len(by_pr),
                           "by_operator": dict(sorted(collections.Counter(r["operator"] for r in rows).items())),
                           "near_lines": NEAR, "systems": {}, "mcnemar_full_vs": {}}
    for s in names if n else []:
        rates = sorted(sum(r[s]["detected"] for r in d) / len(d) for d in draws)
        out["systems"][s] = {
            "located": sum(r[s]["located"] for r in rows), "control": sum(r[s]["control"] for r in rows),
            "detected": sum(r[s]["detected"] for r in rows), "recall": round(sum(r[s]["detected"] for r in rows) / n, 3),
            "recall_ci95": [round(rates[int(.025 * boot)], 3), round(rates[int(.975 * boot) - 1], 3)],
            "recall_any_type": round(sum(r[s]["any_type"] for r in rows) / n, 3),
            "findings_per_review": round(sum(r[s]["n"] for r in rows) / n, 2),
            "by_operator": {op: [sum(r[s]["detected"] for r in rows if r["operator"] == op), k]
                            for op, k in out["by_operator"].items()}}
        if s != "full" and "full" in names:
            b = sum(r["full"]["detected"] and not r[s]["detected"] for r in rows)
            c = sum(r[s]["detected"] and not r["full"]["detected"] for r in rows)
            out["mcnemar_full_vs"][s] = {"full_only": b, "other_only": c, "p": round(mcnemar_exact(b, c), 4)}
    out["rows"] = rows
    return out


def markdown_injected(s: dict[str, Any]) -> str:
    out = ["# Injected-fault results", "", "Generated by `agent-code-reviewer review inject-evaluate`. Do not edit by hand.", "",
           f"{s['faults']} faults in {s['prs']} evaluation PRs ({s['faults_dropped']} of {s['faults_planned']} planned faults "
           "dropped because a system or its control did not finish). One review per system and fault.", "",
           f"*Located*: a defect finding in the faulty file within {s['near_lines']} lines. *Control*: the same location was "
           "already flagged on the unaltered PR. *Detected*: located and not in the control. Recall = detected / faults; "
           "the interval is a bootstrap over PRs.", "",
           "| System | Located | Control | Detected | Recall | 95% CI | Recall, any finding type | Findings per review | p vs full |",
           "|---|---|---|---|---|---|---|---|---|"]
    for n, x in s["systems"].items():
        p = s["mcnemar_full_vs"].get(n)
        out.append(f"| {n} | {x['located']} | {x['control']} | {x['detected']} | {x['recall']:.3f} | {x['recall_ci95'][0]:.3f} "
                   f"to {x['recall_ci95'][1]:.3f} | {x['recall_any_type']:.3f} | {x['findings_per_review']} | "
                   f"{'' if p is None else p['p']} |")
    ops = s["by_operator"]
    out += ["", "`p vs full` is the exact McNemar test on detected faults. It treats faults as independent, although up to "
            "three share a PR, and is not corrected for multiple comparisons.", "", "## Detected by fault type", "",
            "| System | " + " | ".join(f"{o} (n={k})" for o, k in ops.items()) + " |", "|---|" + "---|" * len(ops)]
    for n, x in s["systems"].items():
        out.append(f"| {n} | " + " | ".join(str(x["by_operator"][o][0]) for o in ops) + " |")
    return "\n".join(out) + "\n"
