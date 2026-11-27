# agent-code-reviewer

CSE 572 Group 31 is building an automated, tool-using review agent for pull requests written by AI
coding agents. It checks those PRs for defects, requirement mismatches and unnecessary complexity.
The data comes from the AIDev-pop subset of AIDev.

## Layout

| Path | What it holds |
|---|---|
| `data/pilot/` | The original 5-PR pilot and its preprocessing script |
| `data/clean/` | The **cleaned dataset** (100 PRs), a datasheet and statistics. See [`data/clean/README.md`](data/clean/README.md) and [`STATS.md`](data/clean/STATS.md) |
| `src/agent_code_reviewer/dataset/` | **Preprocessing:** filtering, text cleaning, GitHub enrichment, splits, statistics |
| `src/agent_code_reviewer/defects/` | **Defect detection:** diff-aware static analysis (ruff, bandit), sandboxed test execution, ranked findings |
| `results/defects/` | **Defect detection results** for the 100 PRs. See [`SUMMARY.md`](results/defects/SUMMARY.md) |
| `docs/defect_detection.md` | How the defect module works and how to run it |
| `src/agent_code_reviewer/requirements.py` | **Requirement checking** (PR #1): requirement extraction and satisfied / violated / unclear verdicts |
| `src/agent_code_reviewer/review/` | **Review agent:** the full agent, LLM baselines B3 and B4, ablations, evaluation and the injected-fault experiment |
| `results/review/` | Reviews of the 20 evaluation PRs, 3 runs per system. See [`SUMMARY.md`](results/review/SUMMARY.md) and [`run_config.json`](results/review/run_config.json) |
| `results/injected/` | Injected-fault recall. See [`SUMMARY.md`](results/injected/SUMMARY.md) |
| `results/analysis/` | Label-free analyses (stability, ranking funnel, complexity). See [`ANALYSIS.md`](results/analysis/ANALYSIS.md) |
| `docs/review_agent.md` | How the review agent and the evaluation work and how to run them |
| `slides/` | Final presentation, generated from the result files by `slides/make_deck.py` (`pip install -e ".[slides]"`) |
| `tests/` | Unit tests, including an injected-fault check for the static analyser |

## Quick start

```bash
python -m pip install -e ".[data,analysis,review,dev]"
pytest
agent-code-reviewer dataset build --raw RAW --cache CACHE --out data/clean --target 100
agent-code-reviewer defects run --cache CACHE --work WORK --out results/defects --jobs 8
agent-code-reviewer review run --cache CACHE --work WORK --split evaluation --runs 3   # needs an LLM server
agent-code-reviewer review evaluate
agent-code-reviewer review inject-run --cache CACHE --work WORK --per-pr 5
agent-code-reviewer review inject-evaluate
```

See [`docs/review_agent.md`](docs/review_agent.md) for the model server we used.

Test execution needs [bubblewrap](https://github.com/containers/bubblewrap) (`apt install bubblewrap`)
on Linux, or a disposable VM with `--no-sandbox`.
