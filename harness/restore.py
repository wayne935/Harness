"""Restore points: put a folder back to how it was before a task worked in it.

Just before Antigravity's first run in a folder, and again when the task ends, the harness saves
the folder's files. It uses git for that, but in a repository of its own (.harness/checkpoints,
next to harness.db). Your project needs no git, and if it has a repository, its commits, branches
and staged changes are never touched.

    start  the folder before the task's first executor run
    end    the folder when the task finished (or when a paused task is undone)

Undo goes back from `end` to `start`, redo the other way. Both only touch files that differ between
the two AND still are as the task left them: a file somebody edited afterwards is kept and reported.

Not covered, and so never restored or deleted: files your .gitignore leaves out, LEFT_OUT below,
and git repositories inside the folder.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
import time
from hashlib import sha256
from pathlib import Path

from .checks import MAX_FILES, snapshot
from .store import FolderBusy, Store, real

LEFT_OUT = ("node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            ".tox", ".harness", ".hg", ".svn")
MAX_BYTES = 1_000_000_000  # folders with more than this get no restore point
GIT_TIMEOUT = 300          # seconds for one git command
KEEP = 30                  # tasks per folder whose restore points are kept

_locks: dict[str, threading.Lock] = {}


class RestoreError(ValueError):
    """No restore point, or it can't be used. The message says why."""


def _posix(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


class Points:
    """The saved states of one folder."""

    def __init__(self, store: Store, folder: str | Path):
        self.folder = Path(folder)
        if store.path is None:
            raise RestoreError("there is no place to keep restore points")
        db = Path(store.path).resolve()
        self.dir = db.parent / ".harness" / "checkpoints" / f"{sha256(real(folder).encode('utf-8', 'surrogateescape')).hexdigest()[:16]}.git"
        self.lock = _locks.setdefault(str(self.dir), threading.Lock())
        # the harness's own log may live in this folder; going back in time there would corrupt it
        root = self.folder.resolve()
        self.own = [f"{db.relative_to(root).as_posix()}{x}" for x in ("", "-wal", "-shm")] if db.is_relative_to(root) else []

    def _git(self, *args: str, data: bytes = b"", index: Path | None = None) -> bytes:
        exe = shutil.which("git")
        if not exe:
            raise RestoreError("git is not installed")
        # none of the person's git settings: no hooks, signing, filters or line-ending changes
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env |= {"GIT_DIR": str(self.dir), "GIT_WORK_TREE": str(self.folder), "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(self.dir / "no-settings"), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
                "GIT_AUTHOR_NAME": "harness", "GIT_AUTHOR_EMAIL": "harness@localhost",
                "GIT_COMMITTER_NAME": "harness", "GIT_COMMITTER_EMAIL": "harness@localhost"}
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        try:
            p = subprocess.run([exe, *args], cwd=self.folder, env=env, input=data, capture_output=True, timeout=GIT_TIMEOUT,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise RestoreError(f"saving the folder took longer than {GIT_TIMEOUT}s")
        except OSError as e:
            raise RestoreError(f"git could not be started: {e}")
        if p.returncode:
            raise RestoreError(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()[-400:]}")
        return p.stdout

    def _setup(self, nested: list[str]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "no-settings").touch()
        if not (self.dir / "HEAD").exists():
            self._git("init", "-q", "--template=")
            for name, value in (("core.autocrlf", "false"), ("core.longpaths", "true"), ("core.fsmonitor", "false")):
                self._git("config", name, value)
        info = self.dir / "info"
        info.mkdir(exist_ok=True)
        # bytes in, bytes out, whatever the project's .gitattributes say
        (info / "attributes").write_text("* -text -filter -ident -working-tree-encoding\n", encoding="utf-8")
        quoted = ["/" + "".join("\\" + ch if ch in "\\*?[]!# " else ch for ch in p) + "/" for p in nested]
        (info / "exclude").write_text("\n".join([f"{d}/" for d in LEFT_OUT] + quoted) + "\n", encoding="utf-8", errors="surrogateescape")
        stuck = self.dir / "index.lock"  # left by a git that was killed; no git of ours runs this long
        try:
            if time.time() - stuck.stat().st_mtime > 2 * GIT_TIMEOUT:
                stuck.unlink()
        except OSError:
            pass

    def _nested(self) -> list[str]:
        """Git repositories inside the folder. Git would save only their commit id, not their files."""
        out = []
        for dirpath, dirs, files in os.walk(self.folder):
            if Path(dirpath) != self.folder and (".git" in dirs or ".git" in files):
                out.append(Path(dirpath).relative_to(self.folder).as_posix())
                dirs[:] = []
            dirs[:] = [d for d in dirs if d not in LEFT_OUT and d != ".git"]
        return out

    def take(self, name: str) -> str:
        """Save the folder as it is now, under refs/points/<name>. Returns the commit id."""
        if len(snapshot(self.folder)) >= MAX_FILES:
            raise RestoreError(f"the folder has more than {MAX_FILES} files")
        nested = self._nested()
        with self.lock:
            self._setup(nested)
            size = 0
            for rel in self._git("ls-files", "-z", "-c", "-o", "--exclude-standard").split(b"\0"):
                try:
                    size += os.lstat(self.folder / _posix(rel)).st_size if rel else 0
                except OSError:
                    pass
            if size > MAX_BYTES:
                raise RestoreError(f"the folder holds more than {MAX_BYTES // 1_000_000} MB")
            # A file that can't be read makes this fail as a whole. It has to: a file missing here
            # would look as if the task had created it, and undo would delete it.
            self._git("add", "-A", "--", ".", *(f":(exclude,top,literal){p}" for p in self.own))
            ignored = self._git("ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory").split(b"\0")
            about = {"ignored": [_posix(p) for p in ignored if p], "nested": nested}
            tree = self._git("write-tree").decode().strip()
            commit = self._git("commit-tree", tree, data=json.dumps(about).encode()).decode().strip()
            self._git("update-ref", f"refs/points/{name}", commit)
            return commit

    def get(self, name: str) -> str | None:
        if not (self.dir / "HEAD").exists():
            return None
        return self._git("for-each-ref", "--format=%(objectname)", f"refs/points/{name}").decode().strip() or None

    def about(self, commit: str) -> dict:
        return json.loads(self._git("log", "-1", "--format=%B", commit))

    def prune(self) -> None:
        with self.lock:
            refs = self._git("for-each-ref", "--sort=-creatordate", "--format=%(refname)", "refs/points/*/start").decode().split()
            for ref in refs[KEEP:]:
                for r in self._git("for-each-ref", "--format=%(refname)", ref.rsplit("/", 1)[0]).decode().split():
                    self._git("update-ref", "-d", r)
            self._git("gc", "--auto", "--quiet")

    def diff(self, a: str, b: str) -> dict[str, tuple[str, str]]:
        """{path: (mode in a, mode in b)} for every file that differs. Mode 000000: it isn't there."""
        raw = self._git("diff-tree", "-r", "-z", "--raw", "--no-renames", a, b).split(b"\0")
        return {_posix(path): (m[1:7].decode(), m[8:14].decode()) for m, path in zip(raw[::2], raw[1::2])}

    def plan(self, frm: str, to: str, start: str, now: str) -> dict:
        """What going from `frm` to `to` means for the folder, which is in state `now`."""
        ignored = {p.casefold() for p in self.about(start)["ignored"] + self.own}
        want, drift, off = self.diff(frm, to), self.diff(frm, now), self.diff(now, to)
        going = {p.casefold() for p, (_, new) in want.items() if new == "000000"}
        out = {"write": [], "delete": [], "kept": []}
        for path, (old, new) in sorted(want.items()):
            parts = path.casefold().split("/")
            if "160000" in (old, new) or path.casefold() in ignored \
                    or any("/".join(parts[:i]) + "/" in ignored for i in range(1, len(parts))):
                continue  # there before the task, but never saved
            if path in drift:
                if path in off:
                    out["kept"].append(path)  # changed again since; not ours to overwrite
            elif new == "000000":
                out["delete"].append(path)
            elif old == "000000" and not any("/".join(parts[:i]) in going for i in range(1, len(parts) + 1)) \
                    and os.path.lexists(self.folder / path):
                out["kept"].append(path)  # something unsaved (now ignored, say) is in its place
            else:
                out["write"].append(path)
        return out

    def apply(self, plan: dict, to: str) -> None:
        for path in plan["delete"]:
            p = self.folder / path
            try:
                p.unlink()
            except PermissionError:  # read-only files can't be deleted on Windows
                try:
                    os.chmod(p, stat.S_IWRITE)
                    p.unlink()
                except OSError:
                    continue
            except OSError:
                continue
            for parent in p.parents:  # folders that this emptied
                if parent == self.folder:
                    break
                try:
                    parent.rmdir()
                except OSError:
                    break
        write = [p for p in plan["write"] if self._clear(p)]
        if write:
            index = self.dir / "undo-index"
            try:
                self._git("read-tree", to, index=index)
                self._git("checkout-index", "-f", "-z", "--stdin", index=index,
                          data=b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in write))
            except RestoreError:
                pass  # a file in use, for example: the caller compares and reports
            finally:
                index.unlink(missing_ok=True)

    def _clear(self, path: str) -> bool:
        """May git write here? With -f it would replace a folder, or follow nothing but remove a link, in the way."""
        p = self.folder / path
        if p.is_dir() and not p.is_symlink():
            return False
        for parent in p.parents:
            if parent == self.folder:
                return True
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                return False
        return False


def save_start(store: Store, task_id: str, cwd: str) -> dict:
    """Take the restore point a task can be undone to. Returns the event to log; never raises."""
    try:
        points = Points(store, cwd)
        points.take(f"{task_id}/start")
    except (RestoreError, OSError) as e:
        return {"ok": False, "why": str(e)}
    try:
        points.prune()
    except (RestoreError, OSError):
        pass
    return {"ok": True}


def save_end(store: Store, task_id: str, cwd: str) -> None:
    """Remember how the task left the folder. If that fails, undo compares with the folder as it is then."""
    try:
        Points(store, cwd).take(f"{task_id}/end")
    except (RestoreError, OSError):
        pass


def has_point(store: Store, task_id: str) -> bool:
    return any(e["phase"] == "restore_point" and e["payload"]["ok"] for e in store.events(task_id))


def is_undone(store: Store, task_id: str) -> bool:
    last = next((e for e in reversed(store.events(task_id)) if e["phase"] in ("undo", "redo")), None)
    return bool(last) and last["phase"] == "undo"


def undo(store: Store, task_id: str, redo: bool = False, preview: bool = False) -> dict:
    """Take back what a task did to its folder, or (redo) bring it back.

    Returns {write, delete, kept, nested} and, unless it is a preview, `failed`. Raises RestoreError."""
    task = store.task(task_id)
    if not task:
        raise RestoreError(f"No task {task_id}")
    if task["status"] in ("running", "waiting"):
        raise RestoreError("Stop the task before undoing its changes.")
    if not task["cwd"] or not has_point(store, task_id):
        raise RestoreError("This task has no restore point.")
    if not os.path.isdir(task["cwd"]):
        raise RestoreError(f"The task's working folder is gone: {task['cwd']}")
    if is_undone(store, task_id) != redo:
        raise RestoreError("There is nothing to bring back." if redo else "This task's changes are already undone.")
    try:
        store.hold_folder(task_id)
    except FolderBusy as e:
        raise RestoreError(str(e))
    try:
        points = Points(store, task["cwd"])
        start, end = points.get(f"{task_id}/start"), points.get(f"{task_id}/end")
        if not start:
            raise RestoreError("The restore point is no longer there. The harness keeps the last "
                               f"{KEEP} for each folder.")
        now = points.take(f"{task_id}/now")
        if not redo and (not end or task["status"] == "paused"):  # nobody saved how the task left things
            end = now
            if not preview:
                points._git("update-ref", f"refs/points/{task_id}/end", now)
        if not end:
            raise RestoreError("There is nothing to bring back.")
        frm, to = (start, end) if redo else (end, start)
        plan = points.plan(frm, to, start, now)
        plan["nested"] = sorted({*points.about(start)["nested"], *points.about(now)["nested"]})
        if preview:
            return plan
        touched = plan["write"] + plan["delete"]
        if not touched:
            raise RestoreError("There is nothing to put back.")
        points.apply(plan, to)
        left = points.diff(to, points.take(f"{task_id}/now"))
        plan["failed"] = [p for p in touched if p in left]
        if len(plan["failed"]) == len(touched):
            raise RestoreError(f"No file could be put back. Is one open in another program? ({touched[0]})")
        store.log(task_id, None, "harness", "redo" if redo else "undo", {k: v[:200] for k, v in plan.items()} | {
            "files": len(touched) - len(plan["failed"])})
        return plan
    finally:
        store.release_folder(task_id)
