"""Tests for the injected-fault experiment."""

import ast
import json

import pytest

from agent_code_reviewer.review import inject
from agent_code_reviewer.review.inject import (
    Fault,
    alter_diff,
    candidates,
    locates,
    mcnemar_exact,
)

SRC = '''def f(xs, n: int = 0):
    if n < 3 and xs:
        return xs[0] + n
    if not xs:
        return None
    é = "é"; y = n == 2
    name = "a" + str(n)
    return (n) >= (3)
'''
DIFF = """diff --git a/m.py b/m.py
index 1..2 100644
--- a/m.py
+++ b/m.py
@@ -1,2 +1,4 @@
 def total(xs):
+    if not xs:
+        return None
     return sum(xs)
diff --git a/n.py b/n.py
index 1..2 100644
--- a/n.py
+++ b/n.py
@@ -1,1 +1,2 @@
 x = 1
+y = x < 2
"""


def by_op(source=SRC):
    out = {}
    for f in candidates(source, "m.py", set(range(1, 20))):
        out.setdefault(f.operator, []).append(f)
    return out


def test_candidates_change_exactly_one_line_and_still_parse():
    lines = SRC.split("\n")
    fs = candidates(SRC, "m.py", set(range(1, 20)))
    assert fs
    for f in fs:
        assert lines[f.line - 1] == f.before and f.after != f.before
        ast.parse("\n".join(f.after if i == f.line else ln for i, ln in enumerate(lines, 1)))


def test_candidate_operators():
    ops = by_op()
    assert [f.after.strip() for f in ops["drop_not"]] == ["if xs:"]
    assert [f.after.strip() for f in ops["off_by_one"]] == ["return xs[1] + n"]
    assert [f.after.strip() for f in ops["and_or"]] == ["if n < 3 or xs:"]
    assert "    é = \"é\"; y = n != 2" in [f.after for f in ops["negate_comparison"]]  # byte offsets
    assert "return (n) > (3)" in [f.after.strip() for f in ops["boundary"]]


def test_candidates_skip_string_concatenation_none_returns_and_other_lines():
    assert not [f for f in by_op()["arithmetic"] if f.line == 7]
    assert not [f for f in by_op()["return_none"] if f.line == 5]
    assert {f.line for f in candidates(SRC, "m.py", {2})} == {2}
    assert candidates("def (", "m.py", {1}) == []


def test_alter_diff_changes_only_the_fault_line():
    new = alter_diff(DIFF, Fault("n.py", 2, "boundary", "y = x < 2", "y = x <= 2"))
    changed = [(a, b) for a, b in zip(DIFF.split("\n"), new.split("\n"), strict=True) if a != b]
    assert changed == [("+y = x < 2", "+y = x <= 2")]


def test_alter_diff_refuses_a_mismatch():
    with pytest.raises(ValueError):
        alter_diff(DIFF, Fault("n.py", 2, "boundary", "something else", "y"))
    with pytest.raises(ValueError):
        alter_diff(DIFF, Fault("n.py", 1, "boundary", "x = 1", "x = 2"))  # context line, not added


def test_locates_needs_type_file_and_distance():
    fault = Fault("m.py", 20, "boundary", "", "")
    f = {"type": "defect", "file": "m.py", "line": 25}
    assert locates([f], fault)
    assert not locates([{**f, "line": 26}], fault)
    assert not locates([{**f, "file": "n.py"}], fault)
    assert not locates([{**f, "type": "complexity"}], fault)
    assert locates([{**f, "type": "complexity"}], fault, any_type=True)


def test_mcnemar_exact():
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(5, 5) == 1.0
    assert mcnemar_exact(6, 0) == pytest.approx(2 / 64)


def test_evaluation_subtracts_the_control(tmp_path):
    root, results, defects = tmp_path / "inj", tmp_path / "res", tmp_path / "def"
    hit = {"type": "defect", "file": "m.py", "line": 5}

    def put(path, **d):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(d))

    for pid, control in ((1, []), (2, [hit])):  # PR 2 was flagged at the same place before the fault
        put(root / "faults" / f"{pid}.json", pr_id=pid, faults=[
            {"file": "m.py", "line": 5, "operator": "boundary", "before": "a", "after": "b"}])
        put(root / "b3_diff_llm" / f"{pid}-0.json", status="ok", findings=[hit])
        put(results / "b3_diff_llm" / "run1" / f"{pid}.json", status="ok", findings=control)
    put(root / "faults" / "3.json", pr_id=3, faults=[
        {"file": "m.py", "line": 5, "operator": "boundary", "before": "a", "after": "b"}])
    s = inject.evaluate_injected(root, results, defects, boot=200)
    x = s["systems"]["b3_diff_llm"]
    assert (s["faults"], s["faults_dropped"]) == (2, 1)
    assert (x["located"], x["control"], x["detected"], x["recall"]) == (2, 1, 1, 0.5)
    assert "b3_diff_llm" in inject.markdown_injected(s)
