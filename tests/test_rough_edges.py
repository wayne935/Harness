"""Things that go wrong on real computers, mostly Windows: encodings, quotes, proxies, killed windows."""

import asyncio
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from harness import checks, evidence, learning
from harness.config import Settings, clean_path
from harness.loop import CannotResume, claim
from harness.mcp_server import HarnessAPI
from harness.orchestrator import LessonOp
from harness.server import create_app, serve
from harness.store import Store, process_alive
from test_loop import ScriptedOrchestrator


def test_config_saved_with_a_bom(tmp_path, monkeypatch):
    (tmp_path / "harness.toml").write_text('effort = "low"\n', encoding="utf-8-sig")
    monkeypatch.chdir(tmp_path)
    assert Settings.from_env().effort == "low"


def test_folder_pasted_with_quotes(tmp_path):
    assert clean_path(f' "{tmp_path}" ') == str(tmp_path)
    app = create_app(Settings(db_path=tmp_path / "h.db"), orchestrator_factory=lambda: ScriptedOrchestrator([True]))
    with TestClient(app) as c:
        tid = c.post("/api/tasks", json={"goal": " x ", "cwd": f'"{tmp_path}"', "mock": True}).json()["task_id"]
        task = c.get(f"/api/tasks/{tid}").json()["task"]
        assert task["cwd"] == str(tmp_path) and task["goal"] == "x"
        assert c.post("/api/tasks", json={"goal": "  ", "mock": True}).status_code == 400


def test_command_output_in_the_system_code_page(monkeypatch):
    monkeypatch.setattr(evidence.locale, "getencoding", lambda: "cp950")
    assert evidence.decode("找不到檔案".encode("cp950")) == "找不到檔案"
    assert evidence.decode("完成 ✓".encode()) == "完成 ✓"
    assert evidence.decode(b"\xff\xff ok").endswith(" ok")  # neither: still readable


def test_python_can_print_any_character_to_the_harness(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    code, out = asyncio.run(evidence.run_command("{python} -c \"import sys; print(sys.stdout.encoding, chr(0x2713))\"", tmp_path, 30))
    assert code == 0 and out.split() == ["utf-8", "✓"]


@pytest.mark.parametrize("glob,rel,hit", [
    ("**/*.py", "a.py", True), ("**/*.py", "x/y/a.py", True), ("src/**/*.py", "src/a.py", True),
    ("src\\*.py", "src/a.py", True), ("src/**/*.py", "lib/a.py", False), ("*.py", "x/a.py", True), ("**/*.py", "a.pyc", False)])
def test_check_globs(glob, rel, hit):
    assert checks._matches_glob(rel, [glob]) is hit


def test_check_with_odd_line_breaks_does_not_crash(tmp_path):
    (tmp_path / "a.txt").write_text("one\x0ctwo\nbad\n", encoding="utf-8")
    c = {"id": "c", "kind": "forbid", "message": "m", "spec": {"pattern": r"bad|\n\Z", "glob": ["*"]}}
    r = checks.run_check(c, tmp_path, ["a.txt"])
    assert not r.passed and r.hits[0] == "a.txt:2: bad"


def test_the_same_lesson_is_not_added_twice(tmp_path):
    store = Store(tmp_path / "h.db")
    op = lambda t: LessonOp(action="add", lesson_id="", text=t, applies_when="python", reason="r")  # noqa: E731
    first = learning.apply_updates(store, "t1", [op("Open files with encoding='utf-8'.")])
    again = learning.apply_updates(store, "t2", [op("open files with  encoding=\"utf-8\""), op("Something else")])
    assert again["reinforce"] == first["add"] and len(again["add"]) == 1
    assert store.lesson(first["add"][0])["reinforced"] == 1 and len(store.lessons()) == 2
    assert not learning._same("開檔案要指定編碼", "先跑測試")


def test_mcp_ignores_the_system_proxy(monkeypatch):
    for k in ("http_proxy", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(k, "http://127.0.0.1:9")
    for k in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    api = HarnessAPI("http://127.0.0.1:1", autostart=False)
    handlers = [h for h in api._open.__self__.handlers if type(h).__name__ == "ProxyHandler"]
    assert not handlers  # an empty ProxyHandler is dropped, and the default one is not added


def test_a_task_whose_window_was_closed_can_be_resumed(tmp_path):
    db = tmp_path / "h.db"
    make = f"from harness.store import Store; print(Store({str(db)!r}).create_task('x', None, {{'mock': True}}))"
    tid = subprocess.run([sys.executable, "-c", make], capture_output=True, text=True, check=True).stdout.strip()
    store = Store(db)
    mine = store.create_task("still going", None)
    assert store.task(tid)["status"] == "running"
    app = create_app(Settings(db_path=db), store, lambda: ScriptedOrchestrator([True]))
    with TestClient(app) as c:
        by_id = {t["id"]: t for t in c.get("/api/tasks").json()}
        assert by_id[tid]["status"] == "paused" and "closed" in by_id[tid]["result"]
        assert by_id[mine]["status"] == "running"
        assert c.post(f"/api/tasks/{tid}/resume", json={}).status_code == 202
    with pytest.raises(CannotResume):
        claim(store, mine)


def test_process_alive():
    p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    assert process_alive(p.pid)
    p.communicate(b"\n")
    assert not process_alive(p.pid)


def test_port_in_use_is_explained():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with pytest.raises(SystemExit, match="already running"):
            serve(port=s.getsockname()[1])


def test_schemas_survive_the_windows_command_line():
    """They are passed as an argument to claude.cmd, where these characters mean something and 8191 is the limit."""
    import json

    from harness import orchestrator as o
    for schema in (o.Proposal, o.Check, o.SourcedCheck, o.Composition, o.Replan, o.Reflection, o.Grade):
        text = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        assert not set(text) & set("&|<>^%!\n") and text.isascii() and len(text) < 6000, schema.__name__


def test_a_missing_sign_in_says_what_to_do(tmp_path):
    from harness.loop import pause
    from harness.store import Store
    store = Store(tmp_path / "h.db")
    for error, starts in ((RuntimeError("Claude Code returned an error: Not logged in · Please run /login"), "Claude isn't signed in. Run"),
                          (RuntimeError("Claude Code did not answer within 9s"), "Claude Code did not"), (KeyError("x"), "KeyError")):
        tid = store.create_task("x", None)
        pause(store, tid, error)
        assert store.events(tid)[-1]["payload"]["error"].startswith(starts)
