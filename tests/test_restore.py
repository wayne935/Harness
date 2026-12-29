"""One task per folder, and putting a folder back to how it was before a task."""

import asyncio
import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

import harness.restore as restore
import harness.server as srv
from harness.cli import main
from harness.config import Settings
from harness.executor import ExecResult, MockExecutor
from harness.loop import CannotResume, Harness, claim, pause
from harness.restore import RestoreError, undo
from harness.store import FolderBusy, Store, overlap
from test_loop import ScriptedOrchestrator


class Editor(MockExecutor):
    """Fake Antigravity: does `edit(folder)` once."""

    def __init__(self, folder, edit):
        super().__init__()
        self.folder, self.edit = folder, edit

    async def run(self, prompt, cwd):
        self.edit(self.folder)
        return ExecResult("done", "s1")


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    (d / "src").mkdir(parents=True)
    (d / "keep.txt").write_bytes(b"one\r\ntwo\n")
    (d / "src" / "gone.py").write_bytes(b"x = 1\n")
    return d


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "h.db")


def work(store, ws, edit, goal="one thing"):
    h = Harness(Settings(learn=False), store, ScriptedOrchestrator([True]), Editor(ws, edit))
    return asyncio.run(h.run_task(goal, str(ws)))[0]


def files(d):
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file() and ".git" not in p.parts}


def mess(d):
    (d / "keep.txt").write_bytes(b"changed\n")
    (d / "src" / "gone.py").unlink()
    (d / "new").mkdir()
    (d / "new" / "檔 案.txt").write_bytes(b"new\n")


def git(d, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=d, check=True,
                          capture_output=True, text=True).stdout


# --- undo and redo ----------------------------------------------------------------
def test_undo_and_redo_are_exact(store, ws):
    (ws / ".gitattributes").write_bytes(b"* text=auto eol=crlf\n")  # must not change a byte
    before = files(ws)
    tid = work(store, ws, mess)
    after = files(ws)
    plan = undo(store, tid, preview=True)
    assert files(ws) == after  # a preview only looks
    assert (plan["write"], plan["delete"], plan["kept"]) == (["keep.txt", "src/gone.py"], ["new/檔 案.txt"], [])
    assert undo(store, tid)["failed"] == []
    assert files(ws) == before and not (ws / "new").exists()
    with pytest.raises(RestoreError, match="already undone"):
        undo(store, tid)
    undo(store, tid, redo=True)
    assert files(ws) == after
    undo(store, tid)
    assert files(ws) == before


def test_later_edits_are_kept(store, ws):
    tid = work(store, ws, mess)
    (ws / "keep.txt").write_bytes(b"mine\n")
    (ws / "later.txt").write_bytes(b"mine too\n")
    done = undo(store, tid)
    assert done["kept"] == ["keep.txt"]
    assert (ws / "keep.txt").read_bytes() == b"mine\n" and (ws / "later.txt").exists() and (ws / "src" / "gone.py").exists()


def test_an_older_task_can_be_undone_after_a_newer_one(store, ws):
    first = work(store, ws, lambda d: (d / "a.txt").write_bytes(b"a"))
    work(store, ws, lambda d: (d / "b.txt").write_bytes(b"b"))
    undo(store, first)
    assert not (ws / "a.txt").exists() and (ws / "b.txt").exists()


def test_files_that_were_ignored_before_the_task_are_never_deleted(store, ws):
    (ws / ".gitignore").write_text(".env\ndata/\n")
    (ws / ".env").write_text("KEY=1")
    (ws / "data").mkdir()
    (ws / "data" / "big.bin").write_text("mine")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "a.js").write_text("1")
    tid = work(store, ws, lambda d: (d / ".gitignore").write_text(""))  # now they look like new files
    assert undo(store, tid)["delete"] == []
    assert (ws / ".env").read_text() == "KEY=1" and (ws / "data" / "big.bin").exists() and (ws / "node_modules" / "a.js").exists()
    assert (ws / ".gitignore").read_text().startswith(".env")


def test_a_file_the_task_hid_behind_gitignore_is_not_overwritten(store, ws):
    def hide(d):
        (d / "src" / "gone.py").unlink()
        (d / "src" / "gone.py").mkdir()
        (d / "src" / "gone.py" / "x.log").write_text("log")
        (d / ".gitignore").write_text("*.log\n")

    tid = work(store, ws, hide)
    assert undo(store, tid)["kept"] == ["src/gone.py"]
    assert (ws / "src" / "gone.py" / "x.log").read_text() == "log"


def test_your_own_git_repository_is_not_touched(store, ws):
    git(ws, "init", "-q")
    git(ws, "add", "keep.txt")
    git(ws, "commit", "-qm", "mine")
    git(ws, "add", "src")  # staged, not committed

    def state():
        return git(ws, "log", "--all", "--format=%H"), git(ws, "status", "--porcelain"), (ws / ".git" / "index").read_bytes()

    before = state()
    tid = work(store, ws, mess)
    undo(store, tid)
    assert state()[:2] == before[:2]
    assert not [p for p in (ws / ".git" / "refs").rglob("*") if "points" in str(p)]


def test_a_repository_inside_the_folder_is_left_alone_and_named(store, ws):
    for name in ("empty", "sub"):  # one without any commit makes a plain `git add` fail
        (ws / name).mkdir()
        git(ws / name, "init", "-q")
        (ws / name / "f.txt").write_text("1")
    git(ws / "sub", "add", ".")
    git(ws / "sub", "commit", "-qm", "x")

    def edit(d):
        mess(d)
        (d / "sub" / "f.txt").write_text("2")

    tid = work(store, ws, edit)
    assert undo(store, tid)["nested"] == ["empty", "sub"]
    assert (ws / "sub" / "f.txt").read_text() == "2" and (ws / "keep.txt").read_bytes() == b"one\r\ntwo\n"


def test_the_harness_log_in_the_folder_is_never_restored(ws):
    store = Store(ws / "harness.db")
    tid = work(store, ws, mess)
    plan = undo(store, tid)
    assert not any("harness.db" in p or ".harness" in p for k in plan for p in plan[k])
    assert store.task(tid)["status"] == "succeeded"


@pytest.mark.skipif(os.name == "nt", reason="links need special rights on Windows")
def test_links_are_restored_as_links_and_never_followed(store, ws, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "gone.py").write_text("not yours")
    (ws / "link").symlink_to("keep.txt")

    def edit(d):
        (d / "link").unlink()
        (d / "src" / "gone.py").unlink()
        (d / "src").rmdir()
        (d / "src").symlink_to(outside, target_is_directory=True)

    tid = work(store, ws, edit)
    undo(store, tid)
    assert (outside / "gone.py").read_text() == "not yours"
    assert os.readlink(ws / "link") == "keep.txt"
    assert not (ws / "src").is_symlink() and (ws / "src" / "gone.py").read_text() == "x = 1\n"


# --- when there is no restore point ---------------------------------------------------
@pytest.mark.parametrize("breakage, why", [
    (lambda m: m.setattr(restore.shutil, "which", lambda _: None), "git is not installed"),
    (lambda m: m.setattr(restore, "MAX_BYTES", 3), "more than"),
    (lambda m: m.setattr(restore, "MAX_FILES", 1), "more than 1 files"),
])
def test_work_goes_on_without_a_restore_point_and_says_so(store, ws, monkeypatch, breakage, why):
    breakage(monkeypatch)
    tid = work(store, ws, mess)
    assert store.task(tid)["status"] == "succeeded"
    point = next(e["payload"] for e in store.events(tid) if e["phase"] == "restore_point")
    assert not point["ok"] and why in point["why"]
    with pytest.raises(RestoreError, match="no restore point"):
        undo(store, tid)


def test_it_can_be_turned_off(store, ws, tmp_path):
    h = Harness(Settings(learn=False, restore_points=False), store, ScriptedOrchestrator([True]), Editor(ws, mess))
    asyncio.run(h.run_task("x", str(ws)))
    assert not (tmp_path / ".harness").exists()


def test_old_restore_points_are_dropped(store, ws, monkeypatch):
    monkeypatch.setattr(restore, "KEEP", 1)
    old = work(store, ws, lambda d: (d / "a.txt").write_bytes(b"a"))
    monkeypatch.setattr(restore.Points, "prune", _older_first(restore.Points.prune))
    new = work(store, ws, lambda d: (d / "b.txt").write_bytes(b"b"))
    with pytest.raises(RestoreError, match="no longer there"):
        undo(store, old)
    undo(store, new)
    assert (ws / "a.txt").exists() and not (ws / "b.txt").exists()


def _older_first(prune):
    """Dates have one-second steps, so let the second task be a second later."""
    def later(self):
        time.sleep(1.1)
        ref = self._git("for-each-ref", "--sort=refname", "--format=%(refname) %(objectname)", "refs/points/*/start").decode().split("\n")
        newest = max((r for r in ref if r), key=lambda r: (self.dir / r.split()[0]).stat().st_mtime_ns)
        tree = self._git("rev-parse", newest.split()[1] + "^{tree}").decode().strip()
        about = self._git("log", "-1", "--format=%B", newest.split()[1])
        self._git("update-ref", newest.split()[0], self._git("commit-tree", tree, data=about).decode().strip())
        prune(self)
    return later


# --- paused tasks ---------------------------------------------------------------------
def test_a_paused_task_can_be_undone_and_must_be_redone_before_it_resumes(store, ws):
    class Dies(Editor):
        async def run(self, prompt, cwd):
            mess(ws)
            raise KeyboardInterrupt

    before = files(ws)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(Harness(Settings(learn=False), store, ScriptedOrchestrator([True]), Dies(ws, mess)).run_task("x", str(ws)))
    tid = store.tasks()[0]["id"]
    assert store.task(tid)["status"] == "paused"
    after = files(ws)
    undo(store, tid)
    assert files(ws) == before
    with pytest.raises(CannotResume, match="were undone"):
        claim(store, tid)
    undo(store, tid, redo=True)
    assert files(ws) == after
    claim(store, tid)
    with pytest.raises(RestoreError, match="Stop the task"):
        undo(store, tid)


# --- one task per folder ----------------------------------------------------------------
def test_overlap(tmp_path):
    a = tmp_path / "a"
    (a / "b").mkdir(parents=True)
    (tmp_path / "ab").mkdir()
    assert overlap(a, a) and overlap(a, a / "b") and overlap(a / "b", a) and overlap(a, a / "b" / "..")
    assert not overlap(a, tmp_path / "ab") and not overlap(a, a / ".harness" / "workspaces" / "r")
    assert overlap(str(a).upper(), a) == (os.name == "nt")


def test_a_second_task_in_the_same_folder_is_refused(store, ws):
    tid = store.create_task("first", str(ws))
    for folder in (ws, ws / "src"):
        with pytest.raises(FolderBusy, match="first"):
            store.create_task("second", str(folder))
    assert len(store.tasks()) == 1
    store.create_task("no folder", None)
    pause(store, tid, KeyboardInterrupt())
    other = store.create_task("second", str(ws))  # a paused task doesn't hold the folder
    with pytest.raises(CannotResume, match="second"):
        claim(store, tid)
    store.finish_task(other, "succeeded", "")
    claim(store, tid)


def test_a_task_whose_window_was_closed_does_not_hold_the_folder(store, ws, tmp_path):
    make = f"from harness.store import Store; Store({str(tmp_path / 'h.db')!r}).create_task('lost', {str(ws)!r})"
    subprocess.run([sys.executable, "-c", make], check=True)
    store.create_task("next", str(ws))


def test_two_windows_starting_at_once_cannot_both_get_the_folder(store, ws, tmp_path):
    code = ("import sys, time\nfrom harness.store import FolderBusy, Store\n"
            f"s = Store({str(tmp_path / 'h.db')!r})\nprint('ready', flush=True)\nsys.stdin.readline()\n"
            f"try:\n    s.create_task('x', {str(ws)!r}); print('got it', flush=True)\n"
            "except FolderBusy:\n    print('busy', flush=True)\nsys.stdin.readline()\n")
    procs = [subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(4)]
    for p in procs:
        assert p.stdout.readline() == "ready\n"
    for p in procs:
        p.stdin.write("\n")
        p.stdin.flush()
    said = sorted(p.stdout.readline().strip() for p in procs)
    for p in procs:
        p.communicate("\n")
    assert said == ["busy", "busy", "busy", "got it"]


def test_undo_needs_the_folder_to_itself(store, ws):
    tid = work(store, ws, mess)
    other = store.create_task("busy here", str(ws))
    with pytest.raises(RestoreError, match="busy here"):
        undo(store, tid)
    store.finish_task(other, "succeeded", "")
    store.hold_folder(tid)
    with pytest.raises(FolderBusy):
        store.create_task("z", str(ws))
    store.release_folder(tid)
    store.create_task("z", str(ws))


# --- the ways to reach it ------------------------------------------------------------------
def test_from_the_dashboard(tmp_path, ws, monkeypatch):
    s = Settings(db_path=tmp_path / "h.db", learn=False)
    monkeypatch.setattr("harness.executor.MockExecutor", lambda: Editor(ws, mess))
    before = files(ws)
    with TestClient(srv.create_app(s, Store(s.db_path), lambda: ScriptedOrchestrator([True]))) as c:
        hold = c.app.state.store.create_task("in the way", str(ws))
        r = c.post("/api/tasks", json={"goal": "x", "cwd": str(ws), "mock": True})
        assert r.status_code == 409 and "in the way" in r.json()["detail"]
        c.app.state.store.finish_task(hold, "succeeded", "")

        tid = c.post("/api/tasks", json={"goal": "x", "cwd": str(ws), "mock": True}).json()["task_id"]
        for _ in range(200):
            if c.get(f"/api/tasks/{tid}").json()["task"]["status"] == "succeeded":
                break
            time.sleep(0.05)
        url = f"/api/tasks/{tid}/undo"
        assert c.post(url, json={"preview": True}).json()["delete"] == ["new/檔 案.txt"]
        assert files(ws) != before
        assert c.post(url, json={}).status_code == 200 and files(ws) == before
        assert c.post(url, json={}).status_code == 409
        assert c.post(url, json={"redo": True}).status_code == 200 and files(ws) != before
        assert c.post(url, json={}, headers={"origin": "http://evil.example"}).status_code == 403


def test_from_the_command_line(tmp_path, store, ws, monkeypatch, capsys):
    before = files(ws)
    tid = work(store, ws, mess)
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "h.db"))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert main(["undo", tid]) == 1 and files(ws) != before
    assert main(["undo", tid, "--yes"]) == 0 and files(ws) == before
    assert "delete: new/" in capsys.readouterr().out
    assert main(["redo", tid, "--yes"]) == 0 and files(ws) != before
    assert main(["undo", "nope"]) == 1
