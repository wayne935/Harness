"""Automatic checks: the engine, and the gate they put on every Probe."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness import checks as checklib
from harness.config import Settings
from harness.executor import ExecResult
from harness.learning import build_trace
from harness.loop import Harness
from harness.server import create_app
from harness.store import Store
from test_loop import ScriptedOrchestrator

BARE_EXCEPT = dict(kind="forbid", message="Don't swallow errors with a bare except",
                   spec={"pattern": r"^\s*except\s*:", "glob": ["*.py"],
                         "examples": {"bad": ["try:\n    x()\nexcept:\n    pass"], "good": ["except ValueError:"]}})


class FileExecutor:
    """Fake Antigravity that edits files: each step is {relative path: new content}."""

    def __init__(self, steps: list[dict[str, str]]):
        self.steps = list(steps)
        self.calls: list[tuple[str, str]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    def _do(self, cwd):
        for rel, content in (self.steps.pop(0) if self.steps else {}).items():
            p = Path(cwd, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return ExecResult(output=f"edited files (step {len(self.calls)})", session_id="s1")

    async def run(self, prompt, cwd):
        self.calls.append(("run", prompt))
        return self._do(cwd)

    async def follow_up(self, session_id, question, cwd):
        self.calls.append(("follow_up", question))
        return self._do(cwd)


def setup(tmp_path, steps, checks_ok=None, **kw):
    s = Settings(db_path=tmp_path / "h.db", learn=False, **kw)
    store = Store(s.db_path)
    orch = ScriptedOrchestrator(checks_ok or [True] * 10)
    ex = FileExecutor(steps)
    ws = tmp_path / "ws"
    ws.mkdir()
    return Harness(s, store, orch, ex), store, orch, ex, ws


# --- engine ---------------------------------------------------------------------
def test_self_test_rejects_a_pattern_that_misses_its_bad_example():
    with pytest.raises(checklib.CheckError, match="does not catch"):
        checklib.normalize("forbid", {"pattern": "foo", "examples": {"bad": ["bar"]}})
    with pytest.raises(checklib.CheckError, match="wrongly flags"):
        checklib.normalize("forbid", {"pattern": "except", "examples": {"good": ["except ValueError:"]}})
    with pytest.raises(checklib.CheckError, match="regular expression"):
        checklib.normalize("forbid", {"pattern": "("})
    with pytest.raises(checklib.CheckError, match="relative path"):
        checklib.normalize("require", {"path": "../x.md"})


def test_forbid_only_looks_at_changed_files(tmp_path):
    (tmp_path / "old.py").write_text("try:\n    1\nexcept:\n    pass\n")
    before = checklib.snapshot(tmp_path)
    (tmp_path / "new.py").write_text("x = 1\ntry:\n    x()\nexcept:\n    pass\n")
    (tmp_path / "notes.txt").write_text("except:")
    files = checklib.changed(before, checklib.snapshot(tmp_path))
    assert files == ["new.py", "notes.txt"]
    spec, stage, scope = checklib.normalize("forbid", BARE_EXCEPT["spec"])
    r = checklib.run_check({"id": "c1", "kind": "forbid", "spec": spec, "message": "m"}, tmp_path, files)
    assert not r.passed and r.hits == ["new.py:4: except:"]  # old.py and notes.txt are not flagged


def test_require_file_and_content(tmp_path):
    spec, stage, _ = checklib.normalize("require", {"path": "answer.md", "contains": ["http"]})
    assert stage == "final"
    c = {"id": "c1", "kind": "require", "spec": spec, "message": "m"}
    assert not checklib.run_check(c, tmp_path, []).passed
    (tmp_path / "answer.md").write_text("no links")
    assert not checklib.run_check(c, tmp_path, []).passed
    (tmp_path / "answer.md").write_text("see https://example.com")
    assert checklib.run_check(c, tmp_path, []).passed


def test_scope_and_applies_when(tmp_path):
    store = Store(tmp_path / "h.db")
    a = checklib.create(store, **BARE_EXCEPT)
    b = checklib.create(store, **BARE_EXCEPT, scope=f"project:{tmp_path / 'repo'}")
    c = checklib.create(store, **BARE_EXCEPT, applies_when="research report")
    all_ = store.checks("active")
    ids = lambda goal, cwd: {x["id"] for x in checklib.applicable(all_, goal, cwd)}  # noqa: E731
    assert ids("fix a bug", str(tmp_path / "repo" / "sub")) == {a, b}
    assert ids("write a research report", str(tmp_path / "other")) == {a, c}
    assert ids("fix a bug", None) == set()  # no folder, nothing to check


# --- the gate in the loop -----------------------------------------------------------
def test_gate_sends_violation_back_to_executor_without_asking_claude(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [
        {"app.py": "try:\n    run()\nexcept:\n    pass\n"},              # attempt 1 breaks the rule
        {"app.py": "try:\n    run()\nexcept OSError:\n    pass\n"},      # attempt 2 fixes it
    ])
    cid = checklib.create(store, **BARE_EXCEPT)
    task_id, res = asyncio.run(h.run_task("write app.py", str(ws)))
    assert res.passed
    assert [c[0] for c in ex.calls] == ["run", "follow_up"]
    assert "bare except" in ex.calls[1][1] and "app.py:3" in ex.calls[1][1]
    phases = [e["phase"] for e in store.events(task_id)]
    # Claude's check ran once (attempt 2); attempt 1 was stopped by the gate
    assert phases.count("check") == 1
    assert phases == ["task_start", "propose", "restore_point", "probe_send", "probe_result", "gate",
                      "probe_send", "probe_result", "gate", "evidence", "check", "gate", "task_end"]
    c = store.check(cid)
    assert c["runs"] == 3 and c["catches"] == 1
    trace = build_trace(store, task_id)
    assert "AUTO-CHECKS #1: FAIL" in trace and "AUTO-CHECKS #2: PASS" in trace


def test_checks_are_shown_to_propose(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{"a.py": "x = 1\n"}])
    checklib.create(store, **BARE_EXCEPT)
    asyncio.run(h.run_task("write a.py", str(ws)))
    assert "enforced by automatic checks" in orch.seen_lessons[0]
    assert "bare except" in orch.seen_lessons[0]


def test_task_fails_if_the_rule_is_never_fixed(tmp_path):
    bad = {"app.py": "try:\n    run()\nexcept:\n    pass\n"}
    h, store, orch, ex, ws = setup(tmp_path, [bad, bad, bad], max_attempts=3)
    checklib.create(store, **BARE_EXCEPT)
    task_id, res = asyncio.run(h.run_task("write app.py", str(ws)))
    assert not res.passed
    assert sum(e["phase"] == "check" for e in store.events(task_id)) == 0


def test_final_require_check_on_a_split_task(tmp_path):
    # parts A and B both "pass", but nobody wrote answer.md: the final gate fails the task
    h, store, orch, ex, ws = setup(tmp_path, [{"a.txt": "a"}, {"b.txt": "b"}])
    checklib.create(store, "require", {"path": "answer.md"}, "Put the answer in answer.md")
    task_id, res = asyncio.run(h.run_task("SPLIT research it", str(ws)))
    assert not res.passed
    final = [e["payload"] for e in store.events(task_id) if e["phase"] == "gate"][-1]
    assert final["stage"] == "final" and not final["passed"]
    assert store.task(task_id)["status"] == "failed"


def test_no_checks_means_no_gate_events(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{"a.py": "except:\n"}])
    task_id, res = asyncio.run(h.run_task("write a.py", str(ws)))
    assert res.passed and not any(e["phase"] == "gate" for e in store.events(task_id))


def test_retired_check_is_not_enforced(tmp_path):
    h, store, orch, ex, ws = setup(tmp_path, [{"a.py": "except:\n"}])
    cid = checklib.create(store, **BARE_EXCEPT)
    store.set_check_status(cid, "retired")
    _, res = asyncio.run(h.run_task("write a.py", str(ws)))
    assert res.passed


# --- dashboard API -------------------------------------------------------------------
def test_api_add_list_retire(tmp_path):
    s = Settings(db_path=tmp_path / "h.db")
    client = TestClient(create_app(s, Store(s.db_path), orchestrator_factory=lambda: ScriptedOrchestrator([])))
    hdr = {"content-type": "application/json"}
    r = client.post("/api/checks", headers=hdr, json={"kind": "forbid", "message": "m", "pattern": "foo",
                                                      "bad_examples": ["bar"]})
    assert r.status_code == 400 and "self-test" in r.json()["detail"]
    r = client.post("/api/checks", headers=hdr, json={"kind": "forbid", "message": "no foo", "pattern": "foo",
                                                      "glob": ["*.py"], "bad_examples": ["foo()"]})
    assert r.status_code == 201
    cid = r.json()["id"]
    assert [c["id"] for c in client.get("/api/checks").json()] == [cid]
    assert client.post(f"/api/checks/{cid}/retire", headers=hdr, json={}).json()["status"] == "retired"
    assert client.get("/api/checks?status=active").json() == []
    assert client.post("/api/checks", headers={**hdr, "origin": "https://evil.example"},
                       json={"kind": "forbid", "message": "m", "pattern": "x"}).status_code == 403
