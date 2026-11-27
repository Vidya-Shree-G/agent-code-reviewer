# Review agent, baselines and evaluation

Code: [`src/agent_code_reviewer/review/`](../src/agent_code_reviewer/review/). Results: `results/review/`.

## Systems

| Name | Reads repo | Runs tests | Static findings | Requirement check | Complexity | Ranking |
|---|---|---|---|---|---|---|
| `b1_static` (B1, no LLM) | | | yes | | | |
| `b3_diff_llm` (B3) | | | | | | |
| `b4_context_llm` (B4) | yes | | | | | |
| `full` | yes | yes | yes | yes | yes | yes |
| `no_requirements` | yes | yes | yes | | yes | yes |
| `no_execution` | yes | | yes | yes | yes | yes |
| `no_ranking` | derived from `full`: the same reviews before step 5 | | | | | |

B2 (CodeReviewer) was not implemented. Every LLM system uses the same model and sampling settings.

## Steps of the full agent

1. **Context** (`context.py`): requirement text and the diff with new-file line numbers. Python files come
   first; what does not fit is listed as omitted and recorded in the result.
2. **Requirement check** (`reqcheck.py`): runs the team's `requirements.py` (PR #1). The adapter corrects
   wrong line numbers and drops or downgrades judgments whose quotes do not exist.
3. **Defects** (`systems.py`, `tools.py`): up to 10 tool calls (read, search, list, run a pytest file at head
   and base in the bubblewrap sandbox without network), starting from the stored `results/defects` findings
   of medium or high severity.
4. **Complexity** (`complexity.py`): change in Radon cyclomatic complexity, new duplication, and a 1-5
   maintainability rating by the model (for H3).
5. **Ranking** (`findings.py`): drop findings whose quoted code does not exist, have the model re-check each
   LLM finding, drop the ones it judges false, merge duplicates, sort by severity x confidence.

## Running it

```bash
pip install -e ".[analysis,review,dev]"
# any OpenAI-compatible server works; this is the one we used (RTX 4090, 24 GB)
llama-server -m Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf --host 127.0.0.1 --port 8080 -c 32768 -ngl 99 -fa on -np 1 --jinja --alias qwen3-coder-30b-q4_k_m
agent-code-reviewer review run --cache CACHE --work WORK --split evaluation --runs 3
agent-code-reviewer review evaluate                       # cost and volume only
agent-code-reviewer review evaluate --labels labels.csv   # adds precision, recall, F1
```

`CACHE/diffs/<pr_id>.diff` must match `diff_sha256`; mismatches are refused. `review run` is resumable:
rerun the same command and only missing or failed reviews are repeated. For a hosted API, pass `--base-url`
and `--model` and set `ACR_API_KEY`.

## Injected faults (recall without human labels)

`review/inject.py` places one small fault on a line the PR added and has every system review the altered
PR. Operators: flip a comparison or boundary (`<` to `<=`), swap `and`/`or`, drop `not` or `await`, flip
`+`/`-` on non-strings, shift an integer index by one, replace a returned value with `None`. A fault must
parse, change the AST, sit in a non-test Python file and be visible in the diff that the systems are shown.
Up to five faults per PR are drawn with a fixed seed, at least 11 lines apart.

Altered code is written into the head checkout and restored afterwards, so `read_file`, `run_test` and
static analysis all see the fault. Static findings are recomputed. Stored test findings are not.

A system *locates* a fault when it reports a defect in that file within 5 lines. Because a system may
have flagged that spot anyway, each fault is paired with the same system's run-1 review of the unaltered
PR (the control). *Detected* = located and not in the control. Recall is detected / faults, with a
bootstrap interval over PRs. Systems are compared with the exact McNemar test.

```bash
agent-code-reviewer review inject-run --cache CACHE --work WORK --per-pr 5   # resumable
agent-code-reviewer review inject-evaluate                                    # results/injected/SUMMARY.md
python scripts/analyze_reviews.py                                             # results/analysis/ANALYSIS.md
```

Some faults may not change behaviour (equivalent mutants), so recall is a lower bound. Faults are
synthetic, and they say nothing about precision.

## Labels

CSV columns `pr_id,type,file,line,severity,note`, where `type` is `defect`, `requirement_mismatch` or
`complexity`. A row with an empty `type` records a PR that was labelled and has no problems. A finding
matches a label when PR, type and file agree and lines differ by at most 5; each label is matched once.

## Limitations

- The model is a 4-bit quantisation of Qwen3-Coder-30B; a larger model may score differently.
- Prompts were checked on 3 development PRs and on synthetic claims (`scripts/probe_verifier.py`), which is
  a small basis. In that probe the verifier accepted 17 of 20 true claims and rejected 18 of 20 false ones;
  these are short snippets, so expect worse on real code.
- 5 of the 20 evaluation PRs have limited or no test evidence in `results/defects`: two with import checks
  only, one where pytest rejected the configuration, one with no executable checks and one whose checkout
  failed. The agent builds its
  own environment for `run_test`; `env_status` in each result says whether that worked.
- `results/defects` came from an earlier run. Test findings are reused, not recomputed.
- 19 of the 20 evaluation PRs are compared. axinc-ai/ailia-models could not be fetched within 900 s,
  here as in `results/defects`, and is recorded as `checkout_failed`. pytorch/pytorch was reviewed without
  `run_test` because its editable install timed out.
- The evaluation was resumed after the model server stopped. One fix was made mid-run: see `amendments`
  in `results/review/run_config.json`.
