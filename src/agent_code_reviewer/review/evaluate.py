"""Metrics for the review systems.

Cost and volume need no labels. Precision, recall and F1 need reference labels:
a CSV with columns pr_id,type,file,line,severity,note. A row with an empty
``type`` records that a PR was labelled and has no problems. Findings match a
label one-to-one when the PR, type and file agree and the lines are within
``NEAR`` (labels without a line match on the file).
"""

from __future__ import annotations

import collections
import csv
import json
import random
import statistics as st
from pathlib import Path
from typing import Any

from .findings import NEAR, TYPES, from_detector, rank

STATIC_TOOLS = ("ruff", "bandit", "py_compile")


def load_labels(path: Path) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            items = out.setdefault(int(row["pr_id"]), [])
            kind = (row.get("type") or "").strip()
            if kind:
                if kind not in TYPES:
                    raise ValueError(f"unknown label type {kind!r} for PR {row['pr_id']}")
                line = (row.get("line") or "").strip()
                items.append({"type": kind, "file": row["file"].strip(), "line": int(line) if line else None})
    return out


def match(findings: list[dict], labels: list[dict]) -> int:
    """Number of labels matched, each to at most one finding (findings in rank order)."""
    free = list(labels)
    hits = 0
    for f in findings:
        for lab in free:
            if f["type"] == lab["type"] and f["file"] == lab["file"] and (
                    lab["line"] is None or f.get("line") is not None and abs(f["line"] - lab["line"]) <= NEAR):
                free.remove(lab)
                hits += 1
                break
    return hits


def prf(tp: int, n_pred: int, n_true: int) -> dict[str, float | None]:
    p = tp / n_pred if n_pred else None
    r = tp / n_true if n_true else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if n_pred and n_true else None)
    return {"tp": tp, "predicted": n_pred, "labels": n_true, "precision": p, "recall": r, "f1": f}


def load_results(root: Path) -> dict[tuple[str, int], dict[int, dict]]:
    out: dict[tuple[str, int], dict[int, dict]] = collections.defaultdict(dict)
    for path in sorted(Path(root).glob("*/run*/*.json")):
        rec = json.loads(path.read_text())
        out[(rec["system"], rec["run"])][rec["pr_id"]] = rec
        if rec["system"] == "full" and rec["status"] == "ok":  # derived ablation: same reviews, step 5 removed
            out[("no_ranking", rec["run"])][rec["pr_id"]] = {**rec, "system": "no_ranking",
                                                             "findings": rec["raw_findings"]}
    return out


def add_static_baseline(results: dict, defects: Path, prs: list[int]) -> None:
    for pid in prs:
        path = Path(defects) / "prs" / f"{pid}.json"
        if not path.is_file():
            continue
        d = json.loads(path.read_text())
        found = [from_detector(f) for f in d["findings"] if f["tool"] in STATIC_TOOLS and f["severity"] != "low"]
        results[("b1_static", 1)][pid] = {"system": "b1_static", "run": 1, "pr_id": pid,
                                          "repository": d["repository"], "status": d["status"],
                                          "findings": rank(found), "usage": {}, "seconds": (d.get("static") or {}).get("seconds")}


def cohen_kappa(a: dict[int, list[dict]], b: dict[int, list[dict]], kind: str) -> float | None:
    """Agreement on whether a PR has any problem of this type."""
    ids = sorted(set(a) & set(b))
    if not ids:
        return None
    x = [any(i["type"] == kind for i in a[k]) for k in ids]
    y = [any(i["type"] == kind for i in b[k]) for k in ids]
    po = sum(i == j for i, j in zip(x, y, strict=True)) / len(ids)
    px, py = sum(x) / len(ids), sum(y) / len(ids)
    pe = px * py + (1 - px) * (1 - py)
    return None if pe == 1 else (po - pe) / (1 - pe)


def _counts(runs: list[dict[int, dict]], labels: dict[int, list[dict]], ids: list[int], kind: str | None) -> dict:
    tp = n_pred = n_true = 0
    for run in runs:
        for pid in ids:
            fs = [f for f in run[pid]["findings"] if kind is None or f["type"] == kind]
            ls = [x for x in labels[pid] if kind is None or x["type"] == kind]
            tp, n_pred, n_true = tp + match(fs, ls), n_pred + len(fs), n_true + len(ls)
    return prf(tp, n_pred, n_true)


def evaluate(results_dir: Path, defects: Path, labels_path: Path | None, *, boot: int = 2000, seed: int = 572) -> dict:
    results = load_results(results_dir)
    all_ids = sorted({pid for v in results.values() for pid in v})
    add_static_baseline(results, defects, all_ids)
    systems: dict[str, list[dict[int, dict]]] = collections.defaultdict(list)
    for (name, _), recs in sorted(results.items()):
        systems[name].append(recs)
    # Paired comparison: only PRs that every system finished in every run.
    common = [p for p in all_ids if all(p in run and run[p]["status"] == "ok" for runs in systems.values() for run in runs)]
    summary: dict[str, Any] = {"prs_seen": len(all_ids), "prs_compared": len(common), "excluded_prs":
                               sorted(set(all_ids) - set(common)), "systems": {}, "labels": None}
    for name, runs in systems.items():
        recs = [run[p] for run in runs for p in common]
        n = max(1, len(recs))
        summary["systems"][name] = {
            "runs": len(runs), "reviews_ok": sum(r["status"] == "ok" for run in runs for r in run.values()),
            "reviews_failed": sum(r["status"] not in ("ok", "checkout_failed") for run in runs for r in run.values()),
            "findings_per_pr": round(sum(len(r["findings"]) for r in recs) / n, 2),
            "by_type": dict(collections.Counter(f["type"] for r in recs for f in r["findings"])),
            "evidence_verified_rate": _rate([f["evidence_verified"] for r in recs for f in r["findings"]]),
            "tokens_per_pr": round(sum(r["usage"].get("prompt_tokens", 0) + r["usage"].get("completion_tokens", 0)
                                       for r in recs) / n) if name != "b1_static" else 0,
            "tool_calls_per_pr": round(sum(len(r.get("tool_calls") or []) for r in recs) / n, 1),
            "median_seconds": round(st.median(r["seconds"] for r in recs), 1) if recs and all(
                r["seconds"] is not None for r in recs) else None,
        }
    if labels_path:
        labels = load_labels(labels_path)
        ids = [p for p in common if p in labels]
        summary["labels"] = {"prs": len(ids), "by_type": dict(collections.Counter(
            x["type"] for p in ids for x in labels[p]))}
        rng = random.Random(seed)
        draws = [[rng.choice(ids) for _ in ids] for _ in range(boot)] if ids else []  # one PR per repository
        for name, runs in systems.items():
            s = summary["systems"][name]
            s["overall"] = _counts(runs, labels, ids, None)
            s["by_label_type"] = {k: _counts(runs, labels, ids, k) for k in TYPES}
            for metric in ("precision", "recall", "f1"):
                vals = sorted(v for d in draws if (v := _counts(runs, labels, d, None)[metric]) is not None)
                s["overall"][metric + "_ci95"] = [vals[int(.025 * len(vals))], vals[int(.975 * len(vals)) - 1]] \
                    if len(vals) >= 100 else None
    return summary


def _rate(xs: list[bool]) -> float | None:
    return round(sum(xs) / len(xs), 3) if xs else None


def markdown(s: dict) -> str:
    out = ["# Review results", "", "Generated by `agent-code-reviewer review evaluate`. Do not edit by hand.", "",
           f"PRs compared: {s['prs_compared']} of {s['prs_seen']} (PRs finished by every system in every run).", "",
           "| System | Runs | Reviews ok / failed | Findings per PR | Evidence verified | Tokens per PR | Tool calls | Median s |",
           "|---|---|---|---|---|---|---|---|"]
    for n, x in sorted(s["systems"].items()):
        out.append(f"| {n} | {x['runs']} | {x['reviews_ok']} / {x['reviews_failed']} | {x['findings_per_pr']} | "
                   f"{x['evidence_verified_rate']} | {x['tokens_per_pr']} | {x['tool_calls_per_pr']} | {x['median_seconds']} |")
    out.append("")
    if not s["labels"]:
        out.append("No reference labels were given, so precision, recall and F1 are not reported.")
    else:
        out += [f"Reference labels: {s['labels']['prs']} PRs, {s['labels']['by_type']}.", "",
                "| System | Precision | Recall | F1 | F1 95% CI |", "|---|---|---|---|---|"]
        for n, x in sorted(s["systems"].items()):
            o = x["overall"]
            fmt = lambda v: "n/a" if v is None else f"{v:.3f}"  # noqa: E731
            ci = o.get("f1_ci95")
            out.append(f"| {n} | {fmt(o['precision'])} | {fmt(o['recall'])} | {fmt(o['f1'])} | "
                       f"{'n/a' if not ci else f'{ci[0]:.3f} to {ci[1]:.3f}'} |")
    return "\n".join(out) + "\n"
