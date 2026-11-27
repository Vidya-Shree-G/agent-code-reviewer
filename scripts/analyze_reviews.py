"""Label-free analyses of the evaluation-split reviews, for the final report.

Usage: python scripts/analyze_reviews.py [--results results/review] [--out results/analysis]

Writes analysis.json and ANALYSIS.md:
  * run-to-run stability: mean pairwise Jaccard of findings across the three runs
  * cross-system agreement: share of full-agent findings that a baseline also reported
  * the ranking funnel of the full agent (evidence check, verifier verdicts, merging)
  * requirement-check verdicts and model maintainability ratings vs. measured size and complexity
  * file-level overlap with historical human inline review comments (a sparse, noisy signal)
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import statistics as st
from pathlib import Path

from agent_code_reviewer.review.findings import same_spot

SYSTEMS = ("b3_diff_llm", "b4_context_llm", "full", "no_requirements", "no_execution")


def load(results: Path) -> dict[str, dict[int, dict[int, dict]]]:
    """system -> run -> pr_id -> record (successful reviews only)."""
    out: dict[str, dict[int, dict[int, dict]]] = collections.defaultdict(lambda: collections.defaultdict(dict))
    for p in sorted(results.glob("*/run*/*.json")):
        d = json.loads(p.read_text())
        if d["status"] == "ok":
            out[d["system"]][d["run"]][d["pr_id"]] = d
    return out


def jaccard(a: list[dict], b: list[dict]) -> float | None:
    if not a and not b:
        return None  # both empty: agreement, but carries no information about findings
    matched = sum(any(same_spot(x, y) for y in b) for x in a)
    return matched / (len(a) + len(b) - matched)


def rank_corr(x: list[float], y: list[float]) -> float | None:
    """Spearman correlation with average ranks for ties."""
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    if len(x) < 3:
        return None
    rx, ry = ranks(x), ranks(y)
    try:
        return round(st.correlation(rx, ry), 3)
    except st.StatisticsError:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, default=Path("results/review"))
    ap.add_argument("--data", type=Path, default=Path("data/clean"))
    ap.add_argument("--out", type=Path, default=Path("results/analysis"))
    a = ap.parse_args()
    recs = load(a.results)
    prs = {json.loads(ln)["pr_id"]: json.loads(ln) for ln in (a.data / "prs.jsonl").open()}
    evidence = {json.loads(ln)["pr_id"]: json.loads(ln) for ln in (a.data / "review_evidence.jsonl").open()}
    ids = sorted(set.intersection(*(set(r) for s in SYSTEMS for r in recs[s].values())))
    res: dict = {"prs": len(ids), "stability": {}, "agreement_with_full": {}, "type_mix": {}}

    for s in SYSTEMS:
        vals = [v for pid in ids for r1, r2 in itertools.combinations(sorted(recs[s]), 2)
                if (v := jaccard(recs[s][r1][pid]["findings"], recs[s][r2][pid]["findings"])) is not None]
        empty = sum(not recs[s][r][pid]["findings"] for r in recs[s] for pid in ids)
        res["stability"][s] = {"mean_jaccard": round(st.mean(vals), 3) if vals else None, "pairs": len(vals),
                               "empty_reviews": empty, "reviews": len(recs[s]) * len(ids)}
        res["type_mix"][s] = dict(collections.Counter(f["type"] for r in recs[s].values()
                                                      for pid in ids for f in r[pid]["findings"]))
    for s in ("b3_diff_llm", "b4_context_llm"):
        tot = hit = 0
        for run in recs["full"]:
            for pid in ids:
                for f in recs["full"][run][pid]["findings"]:
                    tot += 1
                    hit += any(same_spot(f, g) for g in recs[s][run][pid]["findings"])
        res["agreement_with_full"][s] = round(hit / tot, 3) if tot else None

    funnel = collections.Counter()
    by_source = collections.Counter()
    for run in recs["full"].values():
        for pid in ids:
            d = run[pid]
            for f in d["raw_findings"]:
                src = "tools" if set(f["sources"]) <= {"ruff", "bandit", "py_compile", "pytest", "import_check"} \
                    else "+".join(sorted(f["sources"]))
                by_source[src] += 1
                funnel["raw"] += 1
                funnel["evidence_verified"] += bool(f.get("evidence_verified"))
                funnel["verdict_" + (f.get("verdict") or ("tool" if src == "tools" else "none"))] += 1
            funnel["final"] += len(d["findings"])
    res["full_funnel"] = dict(funnel)
    res["full_raw_by_source"] = dict(by_source)

    statuses = collections.Counter()
    reqs = []
    for run in recs["full"].values():
        for pid in ids:
            r = run[pid].get("requirements") or {}
            reqs.append(len(r.get("requirements") or []))
            for x in r.get("assessments") or []:
                statuses[x.get("status")] += 1
    res["requirements"] = {"verdicts": dict(statuses), "mean_requirements_per_pr": round(st.mean(reqs), 2) if reqs else None}

    ratings, cc, size = [], [], []
    for pid in ids:
        rs = [recs["full"][r][pid].get("complexity", {}).get("maintainability") for r in recs["full"]]
        rs = [x for x in rs if isinstance(x, int)]
        c = recs["full"][1][pid].get("complexity", {})
        if rs and "cc_delta" in c:
            ratings.append(st.mean(rs))
            cc.append(c["cc_delta"])
            size.append(prs[pid]["changed_lines"])
    res["complexity"] = {"prs": len(ratings), "rating_mean": round(st.mean(ratings), 2) if ratings else None,
                         "rating_counts": dict(collections.Counter(round(x) for x in ratings)),
                         "spearman_rating_vs_cc_delta": rank_corr(ratings, cc),
                         "spearman_rating_vs_changed_lines": rank_corr(ratings, size),
                         "spearman_cc_delta_vs_changed_lines": rank_corr(cc, size)}

    human = {}
    with_inline = [pid for pid in ids if evidence[pid]["n_human_inline_comments"]]
    for s in SYSTEMS:
        flagged = commented = 0
        for pid in with_inline:
            files = {c["path"] for c in evidence[pid]["inline_comments"] if not c.get("is_bot")}
            for run in recs[s].values():
                fs = {f["file"] for f in run[pid]["findings"]}
                flagged += bool(fs)
                commented += bool(fs & files)
        human[s] = {"reviews_with_findings": flagged, "of_which_flag_a_human_commented_file": commented}
    res["human_inline_overlap"] = {"prs_with_inline_comments": len(with_inline), "systems": human}

    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "analysis.json").write_text(json.dumps(res, indent=2) + "\n")
    md = ["# Label-free analyses of the evaluation reviews", "",
          "Generated by `scripts/analyze_reviews.py`. Do not edit by hand.", "",
          f"PRs: {res['prs']} (all systems finished all three runs).", "",
          "| System | Mean Jaccard across runs | Run pairs with findings | Empty reviews | Finding types |",
          "|---|---|---|---|---|"]
    for s in SYSTEMS:
        x = res["stability"][s]
        md.append(f"| {s} | {x['mean_jaccard']} | {x['pairs']} | {x['empty_reviews']} / {x['reviews']} | {res['type_mix'][s]} |")
    md += ["", f"Share of full-agent findings also reported by B3 (same run): {res['agreement_with_full']['b3_diff_llm']}; "
           f"by B4: {res['agreement_with_full']['b4_context_llm']}.", "",
           f"Full-agent ranking funnel (3 runs): {res['full_funnel']}.", "",
           f"Raw full-agent findings by source: {res['full_raw_by_source']}.", "",
           f"Requirement verdicts: {res['requirements']}.", "", f"Complexity: {res['complexity']}.", "",
           f"Human inline comments: {res['human_inline_overlap']}."]
    (a.out / "ANALYSIS.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
