"""Tests for the review agent, run against a mock model server (no network, no GPU)."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_code_reviewer.review import complexity, evaluate, reqcheck, runner
from agent_code_reviewer.review.context import build_context, safe_path
from agent_code_reviewer.review.findings import check_evidence, from_detector, rank
from agent_code_reviewer.review.llm import ChatClient, ContextOverflow, LLMError, extract_json
from agent_code_reviewer.review.systems import SYSTEMS, review_pr, step_schema
from agent_code_reviewer.review.tools import RepoTools

BASE = "def total(xs):\n    return sum(xs)\n"
HEAD = "def total(xs):\n    if not xs:\n        return None\n    return sum(xs)\n"
DIFF = """diff --git a/pkg/mod.py b/pkg/mod.py
index 1..2 100644
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -1,2 +1,4 @@
 def total(xs):
+    if not xs:
+        return None
     return sum(xs)
"""
PR = {"pr_id": 1, "repository": "o/r", "pr_number": 7, "title": "Return 0 for empty input", "agent": "X",
      "pr_description": "total must return 0 for an empty list.", "linked_issues": [], "split": "development",
      "requirement_text": "total must return 0 for an empty list."}
FINDING = {"type": "defect", "file": "pkg/mod.py", "line": 1, "quote": "return None", "severity": "high",
           "confidence": 80, "title": "None for empty", "explanation": "total([]) returns None, not 0"}


@pytest.fixture
def repo(tmp_path):
    for name, text in (("head", HEAD), ("base", BASE)):
        (tmp_path / name / "pkg").mkdir(parents=True)
        (tmp_path / name / "pkg/mod.py").write_text(text)
    return tmp_path / "head", tmp_path / "base"


class Mock:
    """Answers by looking at the prompt and schema, like a well-behaved model."""

    def __init__(self):
        self.requests, self.force = [], []
        self.investigated = False

    def reply(self, body):
        self.requests.append(body)
        if self.force:
            return self.force.pop(0)
        schema = body.get("response_format", {}).get("json_schema", {}).get("schema", {})
        props = schema.get("properties", {})
        text = body["messages"][-1]["content"]
        if "action" in props:
            if self.investigated:
                return json.dumps({"thought": "done", "action": "finish", "args": {}})
            self.investigated = True
            return json.dumps({"thought": "look", "action": "read_file", "args": {"path": "pkg/mod.py"}})
        if "verdict" in props:
            return json.dumps({"trace": "real", "verdict": "claim_is_true", "certainty": "likely"})
        if "maintainability" in props:
            return json.dumps({"maintainability": 4, "findings": []})
        if "findings" in props:
            return json.dumps({"findings": [FINDING]})
        if "Extract explicit" in text:
            return json.dumps({"requirements": [
                {"text": "return 0 for empty", "source": "body", "quote": "must return 0 for an empty list"},
                {"text": "made up", "source": "body", "quote": "not in the text"}]})
        return json.dumps({"assessments": [{"id": 1, "status": "violated", "reason": "returns None",
                                            "evidence": {"path": "pkg/mod.py", "line": 99, "quote": "return None"}}]})


@pytest.fixture
def server():
    mock = Mock()

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            r = mock.reply(body)
            code, payload = r if isinstance(r, tuple) else (200, {
                "choices": [{"message": {"content": r}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mock.client = ChatClient(f"http://127.0.0.1:{srv.server_port}/v1", "mock", retries=0)
    yield mock
    srv.shutdown()


def test_extract_json_tolerates_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure: {"a": {"b": 2}} done') == {"a": {"b": 2}}
    with pytest.raises(LLMError):
        extract_json("no json")


def test_client_retries_bad_json_once_and_counts_tokens(server):
    server.force = ["not json", '{"ok": true}']
    assert server.client.json([{"role": "user", "content": "x"}]) == {"ok": True}
    assert server.client.usage.parse_failures == 1
    assert server.client.usage.prompt_tokens == 20


def test_client_maps_context_errors(server):
    server.force = [(400, {"error": {"message": "the request exceeds the available context size"}})]
    with pytest.raises(ContextOverflow):
        server.client.chat([{"role": "user", "content": "x"}])


def test_context_numbers_lines_and_respects_budget():
    ctx = build_context(PR, DIFF)
    assert "    3 +        return None" in ctx.diff_text
    small = build_context(PR, DIFF, limit=10)
    assert small.diff_truncated and small.omitted_files == ["pkg/mod.py"]


def test_safe_path_blocks_escape(repo):
    head, _ = repo
    (head / "link").symlink_to("/etc")
    assert safe_path(head, "../../etc/passwd") is None
    assert safe_path(head, "link/passwd") is None
    assert safe_path(head, ".git/config") is None
    assert safe_path(head, "pkg/mod.py").is_file()


def test_tools_read_search_and_hide_execution(repo):
    t = RepoTools(repo[0])
    assert "    3         return None" in t.call("read_file", {"path": "pkg/mod.py"})
    assert "pkg/mod.py:3" in t.call("search", {"pattern": "return None"})
    assert t.call("run_test", {"code": ""}).startswith("error")
    assert t.call("read_file", {"bogus": 1}).startswith("error")
    assert "run_test" not in step_schema(t.names)["properties"]["action"]["enum"]


def test_evidence_is_relocated_or_rejected(repo):
    ok = check_evidence(FINDING, repo[0])
    assert ok["evidence_verified"] and ok["line"] == 3 and ok["reported_line"] == 1
    assert not check_evidence({**FINDING, "quote": "return 12345"}, repo[0])["evidence_verified"]


def test_rank_filters_merges_and_sorts():
    f = {**FINDING, "sources": ["llm"], "evidence_verified": True, "line": 3}
    out = rank([{**f, "severity": "low", "line": 40}, f, {**f, "line": 4, "sources": ["pytest"]},
                {**f, "line": 60, "verdict": "reject"}, {**f, "line": 80, "evidence_verified": False}])
    assert [x["line"] for x in out] == [3, 40]
    assert out[0]["sources"] == ["llm", "pytest"]


def test_requirement_adapter_repairs_replies(repo, server):
    out = reqcheck.review(build_context(PR, DIFF), *repo, server.client)
    assert len(out["requirements"]) == 1 and out["repairs"] == 1  # invented quote dropped
    a = out["assessments"][0]
    assert a["status"] == "violated" and a["evidence"]["line"] == 3  # wrong line fixed
    assert reqcheck.to_findings(out)[0]["type"] == "requirement_mismatch"


def test_requirement_adapter_downgrades_unsupported():
    class C:
        def ask(self, *a):
            return {"assessments": [{"id": 1, "status": "violated", "reason": "x",
                                     "evidence": {"path": "a.py", "line": 1, "quote": "nope"}}]}
    r = reqcheck.RepairingClient(C()).ask("check_requirements", "", {
        "requirements": [{"id": 1}], "files": [{"path": "a.py", "after": "x = 1\n"}]})
    assert r["assessments"][0]["status"] == "unclear"


def test_complexity_delta(repo):
    m = complexity.analyse(*repo, build_context(PR, DIFF).files)
    assert m["cc_delta"] == 1
    assert m["functions"][0]["before"] == 1 and m["functions"][0]["complexity"] == 2


def test_full_agent_end_to_end(repo, server):
    detector = [{"tool": "ruff", "rule": "F401", "severity": "low", "confidence": "high", "message": "unused",
                 "file": "pkg/mod.py", "line": 1}]
    out = review_pr(SYSTEMS["full"], build_context(PR, DIFF), *repo, detector, server.client, None)
    kinds = {f["type"] for f in out["findings"]}
    assert kinds == {"defect", "requirement_mismatch"}  # low-severity lint left out
    assert out["complexity"]["maintainability"] == 4
    assert out["tool_calls"][0]["tool"] == "read_file"
    assert all(f["verdict"] == "keep" for f in out["findings"])


@pytest.mark.parametrize("name", ["b3_diff_llm", "b4_context_llm", "no_requirements", "no_execution"])
def test_other_systems(name, repo, server):
    out = review_pr(SYSTEMS[name], build_context(PR, DIFF), *repo, [], server.client, None)
    assert [f["line"] for f in out["findings"] if f["type"] == "defect"] == [3]
    assert ("requirements" in out) == SYSTEMS[name].requirements


def test_execution_findings_are_withheld_without_execution(repo, server):
    det = [{"tool": "pytest", "rule": "test-regression", "severity": "high", "confidence": "high", "message": "m",
            "file": "pkg/mod.py", "line": 50}]
    ctx = build_context(PR, DIFF)
    srcs = [s for f in review_pr(SYSTEMS["no_execution"], ctx, *repo, det, server.client, None)["findings"]
            for s in f["sources"]]
    assert "pytest" not in srcs
    server.investigated = False
    srcs = [s for f in review_pr(SYSTEMS["full"], ctx, *repo, det, server.client, None)["findings"]
            for s in f["sources"]]
    assert "pytest" in srcs


def test_runner_resumes_and_retries_failures(tmp_path, repo, server, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "prs.jsonl").write_text(json.dumps(PR) + "\n")
    monkeypatch.setattr(runner, "load_diff", lambda *a: DIFF)

    class WS:
        head, base, base_mode = repo[0], repo[1], "test"
    monkeypatch.setattr(runner, "prepare", lambda *a: (WS, None, "failed"))
    kw = dict(data=data, cache=tmp_path, defects=tmp_path, work=tmp_path / "w", out=tmp_path / "out",
              base_url=server.client.base_url, model="mock", systems=["b3_diff_llm"], runs=2, split="all")
    monkeypatch.setattr(ChatClient, "retries", 0)
    server.force = [(401, {"error": "bad key"})]
    assert runner.run_reviews(**kw) == {"done": 1, "skipped": 0, "failed": 1}
    assert runner.run_reviews(**kw) == {"done": 1, "skipped": 1, "failed": 0}  # only the failure is retried
    assert runner.run_reviews(**kw) == {"done": 0, "skipped": 2, "failed": 0}


def test_runner_records_a_fetch_timeout_as_checkout_failed(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "prs.jsonl").write_text(json.dumps(PR) + "\n")
    monkeypatch.setattr(runner, "load_diff", lambda *a: DIFF)

    def slow(*a):
        raise subprocess.TimeoutExpired(["git", "fetch"], 900)
    monkeypatch.setattr(runner, "prepare", slow)
    out = tmp_path / "out"
    kw = dict(data=data, cache=tmp_path, defects=tmp_path, work=tmp_path / "w", out=out,
              base_url="http://127.0.0.1:9/v1", model="mock", systems=["b3_diff_llm"], runs=1, split="all")
    assert runner.run_reviews(**kw) == {"done": 0, "skipped": 0, "failed": 1}
    assert json.loads((out / "b3_diff_llm/run1/1.json").read_text())["status"] == "checkout_failed"
    assert runner.run_reviews(**kw)["skipped"] == 1  # not retried


def _rec(system, pid, findings, run=1):
    return {"system": system, "run": run, "pr_id": pid, "status": "ok", "findings": findings,
            "raw_findings": findings, "usage": {}, "seconds": 1.0}


def test_evaluate_with_labels(tmp_path):
    f = {**FINDING, "line": 3, "evidence_verified": True, "sources": ["llm"]}
    for pid, fs in ((1, [f, {**f, "line": 90}]), (2, [])):
        d = tmp_path / "full" / "run1"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{pid}.json").write_text(json.dumps(_rec("full", pid, fs)))
    for pid in (1, 2):
        (tmp_path / "prs").mkdir(exist_ok=True)
        (tmp_path / "prs" / f"{pid}.json").write_text(json.dumps(
            {"pr_id": pid, "repository": "o/r", "status": "ok", "findings": []}))
    labels = tmp_path / "l.csv"
    labels.write_text("pr_id,type,file,line,severity,note\n1,defect,pkg/mod.py,5,high,\n2,,,,,none\n")
    s = evaluate.evaluate(tmp_path, tmp_path, labels, boot=200)
    o = s["systems"]["full"]["overall"]
    assert (o["tp"], o["predicted"], o["labels"]) == (1, 2, 1)
    assert o["precision"] == 0.5 and o["recall"] == 1.0
    assert "no_ranking" in s["systems"] and "b1_static" in s["systems"]
    assert "No reference labels" in evaluate.markdown(evaluate.evaluate(tmp_path, tmp_path, None))


def test_match_is_one_to_one_and_kappa():
    f = {"type": "defect", "file": "a.py", "line": 10}
    assert evaluate.match([f, f], [f]) == 1
    assert evaluate.match([{**f, "line": 30}], [f]) == 0
    a = {1: [f], 2: [], 3: [f], 4: []}
    assert evaluate.cohen_kappa(a, a, "defect") == 1.0
    assert evaluate.cohen_kappa(a, {1: [f], 2: [], 3: [], 4: [f]}, "defect") == 0.0


def test_detector_conversion():
    g = from_detector({"tool": "bandit", "rule": "B602", "severity": "high", "confidence": "medium",
                       "message": "shell", "file": "a.py", "line": 4, "evidence": {"source_line": "x"}})
    assert g["type"] == "defect" and g["confidence"] == 70 and g["evidence_verified"]
