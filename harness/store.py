"""SQLite event log. Every step of every task is recorded here.

The dashboard (step 2) reads this, and the learning loop (step 3) mines it.

Tables:
  tasks  - one row per top-level task you give the harness
  nodes  - the Propose/Probe/Compose tree; each node is one goal at some depth
  events - an append-only timeline of everything that happened, per node
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    cwd TEXT,
    status TEXT NOT NULL,          -- running | waiting (for answers) | paused | succeeded | failed
    result TEXT,
    created_at REAL NOT NULL,
    finished_at REAL,
    options TEXT NOT NULL DEFAULT '{}',  -- JSON: verify command, mock executor
    pid INTEGER,                   -- the process running it, to notice when that is gone
    resume_at REAL,                -- paused by a usage limit: when the dashboard carries on by itself
    undoing INTEGER                -- the process putting this task's folder back right now
);
-- What the working folder looked like when a step began, so a resumed step can still tell
-- what changed. node_id '' is the whole task. Deleted when the task finishes.
CREATE TABLE IF NOT EXISTS snapshots (
    task_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (task_id, node_id)
);
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    parent_id TEXT REFERENCES nodes(id),
    depth INTEGER NOT NULL,
    goal TEXT NOT NULL,
    kind TEXT,                     -- atomic | split | repair
    status TEXT NOT NULL,          -- running | succeeded | failed
    result TEXT,
    created_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    node_id TEXT REFERENCES nodes(id),
    ts REAL NOT NULL,
    actor TEXT NOT NULL,           -- orchestrator | executor | harness
    phase TEXT NOT NULL,           -- propose | probe | check | compose | error | ...
    payload TEXT NOT NULL          -- JSON
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);

-- Level 2 (Reflect -> Update): the team's playbook of lessons
CREATE TABLE IF NOT EXISTS lessons (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,            -- the actionable rule
    applies_when TEXT NOT NULL,    -- situations / keywords where it helps
    status TEXT NOT NULL,          -- active | retired
    uses INTEGER NOT NULL DEFAULT 0,     -- tasks where it was recalled
    wins INTEGER NOT NULL DEFAULT 0,     -- ...and the task succeeded
    reinforced INTEGER NOT NULL DEFAULT 0,  -- times a reflection confirmed it
    source_task_id TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS lesson_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id TEXT NOT NULL REFERENCES lessons(id),
    task_id TEXT,
    ts REAL NOT NULL,
    action TEXT NOT NULL,          -- add | reinforce | revise | retire | restore | used
    detail TEXT
);
-- Step 4: practice rounds and their objective results
CREATE TABLE IF NOT EXISTS practice_rounds (
    id TEXT PRIMARY KEY,
    label TEXT,
    status TEXT NOT NULL,          -- running | finished
    lessons_active INTEGER NOT NULL,  -- size of the playbook when the round started
    started_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS practice_results (
    round_id TEXT NOT NULL REFERENCES practice_rounds(id),
    practice_id TEXT NOT NULL,
    category TEXT NOT NULL,
    task_id TEXT,
    passed INTEGER NOT NULL,       -- objective grade
    self_passed INTEGER,           -- what the team itself concluded
    runs INTEGER NOT NULL,         -- executor runs used
    seconds REAL NOT NULL,
    notes TEXT,
    PRIMARY KEY (round_id, practice_id)
);
CREATE TABLE IF NOT EXISTS task_lessons (
    task_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    PRIMARY KEY (task_id, lesson_id)
);
-- Every call to Claude, Antigravity run and verify command of a task, with how long it took
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    who TEXT NOT NULL,             -- claude | antigravity | mock | verify
    what TEXT NOT NULL,            -- propose | check | replan | compose | reflect | grade | work | verify
    seconds REAL NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calls_task ON calls(task_id);
CREATE INDEX IF NOT EXISTS idx_nodes_task ON nodes(task_id);
-- Lessons promoted into automatic checks (see checks.py)
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY,
    lesson_id TEXT REFERENCES lessons(id),   -- the lesson it enforces, if any
    kind TEXT NOT NULL,            -- forbid | require
    spec TEXT NOT NULL,            -- JSON, see checks.py
    message TEXT NOT NULL,         -- what the executor is told when it fails
    scope TEXT NOT NULL,           -- global | project:<folder>
    applies_when TEXT NOT NULL,    -- keywords; empty = every task in scope
    stage TEXT NOT NULL,           -- probe | final
    status TEXT NOT NULL,          -- active | retired
    runs INTEGER NOT NULL DEFAULT 0,      -- times it was run
    catches INTEGER NOT NULL DEFAULT 0,   -- ...and failed (blocked a result)
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS check_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL REFERENCES checks(id),
    task_id TEXT,
    ts REAL NOT NULL,
    action TEXT NOT NULL,          -- add | retire | restore
    detail TEXT
);
"""


def _id() -> str:
    return uuid.uuid4().hex[:12]


def process_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if os.name == "nt":  # os.kill(pid, 0) would end the process on Windows
        import ctypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists, but isn't ours
        try:
            return k.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            k.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class FolderBusy(ValueError):
    """Another task is working in the folder."""


def real(folder: str | Path) -> str:
    """One spelling per folder: links resolved, and no upper or lower case on Windows."""
    return os.path.normcase(os.path.realpath(folder))


def overlap(a: str, b: str) -> bool:
    """Do tasks in these two folders see the same files? True if one is the other or lies inside it,
    unless it lies in a part the harness never looks at (practice folders in .harness, for example)."""
    from .checks import SKIP_DIRS

    a, b = sorted((real(a), real(b)), key=len)
    if a == b:
        return True
    if not b.startswith(a.rstrip(os.sep) + os.sep):
        return False
    return not SKIP_DIRS & set(b[len(a):].split(os.sep))


class Store:
    def __init__(self, path: Path | str = "harness.db"):
        self.path = None if str(path) == ":memory:" else Path(path)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # WAL lets the dashboard read while a `harness run` in another process writes.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        # columns added after the first version, for a harness.db from before
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(tasks)")}
        for name, kind in (("options", "TEXT NOT NULL DEFAULT '{}'"), ("pid", "INTEGER"), ("resume_at", "REAL"), ("undoing", "INTEGER")):
            if name not in have:
                self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {kind}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # --- tasks -------------------------------------------------------------
    def create_task(self, goal: str, cwd: str | None, options: dict | None = None) -> str:
        """Raises FolderBusy if another task is working in the folder."""
        tid = _id()
        self._take_folder(cwd, tid)
        self.conn.execute(
            "INSERT INTO tasks (id, goal, cwd, status, created_at, options, pid) VALUES (?, ?, ?, 'running', ?, ?, ?)",
            (tid, goal, cwd, time.time(), json.dumps(options or {}, ensure_ascii=False), os.getpid()),
        )
        self.conn.commit()
        return tid

    def folder_user(self, cwd: str | None, task_id: str | None = None) -> dict | None:
        """The task (other than `task_id`) that is working in this folder now, if any."""
        if not cwd:
            return None
        for r in self.conn.execute("SELECT id, goal, cwd, status, pid, undoing FROM tasks WHERE cwd IS NOT NULL AND id != ? "
                                   "AND (status = 'running' OR undoing IS NOT NULL)", (task_id or "",)).fetchall():
            alive = (r["status"] == "running" and (r["pid"] is None or process_alive(r["pid"]))) \
                or (r["undoing"] is not None and process_alive(r["undoing"]))
            if alive and overlap(cwd, r["cwd"]):
                return dict(r)
        return None

    def _take_folder(self, cwd: str | None, task_id: str) -> None:
        """Open a write transaction in which the folder is free, or raise FolderBusy. Looking and taking
        happen in one transaction, so two windows can't both find it free."""
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            user = self.folder_user(cwd, task_id)
        except BaseException:
            self.conn.rollback()
            raise
        if user:
            self.conn.rollback()
            raise FolderBusy(f"Another task is working in this folder: {' '.join(user['goal'].split())[:80]} ({user['id']}). "
                             "Wait for it to finish, stop it, or choose another folder.")

    def hold_folder(self, task_id: str) -> None:
        """Keep other tasks out of a task's folder while its changes are undone."""
        self._take_folder(self.task(task_id)["cwd"], task_id)
        cur = self.conn.execute("SELECT undoing, status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if cur["status"] == "running" or (cur["undoing"] is not None and process_alive(cur["undoing"])):
            self.conn.rollback()
            raise FolderBusy("This task's folder is being worked on right now.")
        self.conn.execute("UPDATE tasks SET undoing = ? WHERE id = ?", (os.getpid(), task_id))
        self.conn.commit()

    def release_folder(self, task_id: str) -> None:
        self.conn.execute("UPDATE tasks SET undoing = NULL WHERE id = ?", (task_id,))
        self.conn.commit()

    def finish_task(self, task_id: str, status: str, result: str | None) -> None:
        self.conn.execute(
            "UPDATE tasks SET status = ?, result = ?, finished_at = ? WHERE id = ?",
            (status, result, time.time(), task_id),
        )
        if status not in ("paused", "waiting"):
            self.conn.execute("DELETE FROM snapshots WHERE task_id = ?", (task_id,))
        self.conn.commit()

    def claim_paused(self, task_id: str, force: bool = False, status: str = "paused") -> bool:
        """Mark a paused (or waiting) task as running again. False if it isn't (so two resumes can't both start).
        `force` also takes over a task still marked running, left behind by a crash or a closed window.
        Raises FolderBusy if another task is working in its folder, or this one is being undone."""
        row = self.conn.execute("SELECT cwd FROM tasks WHERE id = ?", (task_id,)).fetchone()
        self._take_folder(row["cwd"] if row else None, task_id)
        undoing = self.conn.execute("SELECT undoing FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if undoing and undoing[0] is not None and process_alive(undoing[0]):
            self.conn.rollback()
            raise FolderBusy("This task's folder is being worked on right now.")
        cur = self.conn.execute(
            "UPDATE tasks SET status = 'running', result = NULL, finished_at = NULL, resume_at = NULL, pid = ? WHERE id = ? AND "
            + ("status IN ('paused', 'running')" if force else "status = ?"),
            (os.getpid(), task_id) if force else (os.getpid(), task_id, status))
        self.conn.commit()
        return cur.rowcount == 1

    def set_option(self, task_id: str, name: str, value) -> None:
        options = {**self.task(task_id)["options"], name: value}
        self.conn.execute("UPDATE tasks SET options = ? WHERE id = ?", (json.dumps(options, ensure_ascii=False), task_id))
        self.conn.commit()

    def set_resume_at(self, task_id: str, at: float | None) -> None:
        self.conn.execute("UPDATE tasks SET resume_at = ? WHERE id = ? AND status = 'paused'", (at, task_id))
        self.conn.commit()

    def due(self, now: float) -> list[str]:
        """Tasks paused by a usage limit that is over by now, oldest first."""
        return [r["id"] for r in self.conn.execute(
            "SELECT id FROM tasks WHERE status = 'paused' AND resume_at <= ? ORDER BY created_at", (now,))]

    def save_snapshot(self, task_id: str, node_id: str, snap: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?)", (task_id, node_id, json.dumps(snap)))
        self.conn.commit()

    def load_snapshot(self, task_id: str, node_id: str) -> dict | None:
        row = self.conn.execute("SELECT data FROM snapshots WHERE task_id = ? AND node_id = ?",
                                (task_id, node_id)).fetchone()
        return {k: tuple(v) for k, v in json.loads(row[0]).items()} if row else None

    def orphans(self) -> list[str]:
        """Tasks still marked running whose process is gone (window closed, crash, power cut)."""
        rows = self.conn.execute("SELECT id, pid FROM tasks WHERE status = 'running' AND pid IS NOT NULL").fetchall()
        return [r["id"] for r in rows if not process_alive(r["pid"])]

    # --- nodes -------------------------------------------------------------
    def create_node(self, task_id: str, parent_id: str | None, depth: int, goal: str) -> str:
        nid = _id()
        self.conn.execute(
            "INSERT INTO nodes (id, task_id, parent_id, depth, goal, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'running', ?)",
            (nid, task_id, parent_id, depth, goal, time.time()),
        )
        self.conn.commit()
        return nid

    def set_node_kind(self, node_id: str, kind: str) -> None:
        self.conn.execute("UPDATE nodes SET kind = ? WHERE id = ?", (kind, node_id))
        self.conn.commit()

    def finish_node(self, node_id: str, status: str, result: str | None) -> None:
        self.conn.execute(
            "UPDATE nodes SET status = ?, result = ?, finished_at = ? WHERE id = ?",
            (status, result, time.time(), node_id),
        )
        self.conn.commit()

    # --- events ------------------------------------------------------------
    def log(self, task_id: str, node_id: str | None, actor: str, phase: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO events (task_id, node_id, ts, actor, phase, payload) VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, node_id, time.time(), actor, phase, json.dumps(payload, ensure_ascii=False, default=str)),
        )
        self.conn.commit()

    def add_call(self, task_id: str, who: str, what: str, seconds: float) -> None:
        self.conn.execute("INSERT INTO calls (task_id, who, what, seconds, ts) VALUES (?, ?, ?, ?, ?)",
                          (task_id, who, what, seconds, time.time()))
        self.conn.commit()

    def usage(self, task_id: str) -> dict:
        """What a task used so far: {who: {calls, seconds, by: {what: calls}}}. Empty for tasks from before this was counted."""
        out: dict = {}
        for r in self.conn.execute("SELECT who, what, COUNT(*) AS n, SUM(seconds) AS s FROM calls WHERE task_id = ? "
                                   "GROUP BY who, what ORDER BY MIN(id)", (task_id,)):
            u = out.setdefault(r["who"], {"calls": 0, "seconds": 0.0, "by": {}})
            u["calls"] += r["n"]
            u["seconds"] = round(u["seconds"] + r["s"], 1)
            u["by"][r["what"]] = r["n"]
        return out

    # --- reads (used by the CLI now, the dashboard later) -------------------
    def task(self, task_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._task_row(row) if row else None

    def _task_row(self, row) -> dict:
        d = dict(row)
        d["options"] = json.loads(d["options"])
        return d

    def tasks(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT t.*,
                   (SELECT COUNT(*) FROM nodes n WHERE n.task_id = t.id) AS node_count,
                   (SELECT COUNT(*) FROM events e WHERE e.task_id = t.id AND e.phase = 'probe_result') AS probe_count
            FROM tasks t ORDER BY t.created_at DESC LIMIT ?
            """,
            (limit,),
        )
        return [self._task_row(r) for r in rows]

    def nodes(self, task_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM nodes WHERE task_id = ? ORDER BY created_at, rowid", (task_id,))
        return [dict(r) for r in rows]

    def events(self, task_id: str, after_id: int = 0) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE task_id = ? AND id > ? ORDER BY id", (task_id, after_id)
        )
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    # --- lessons (Level 2) ---------------------------------------------------
    def add_lesson(self, text: str, applies_when: str, task_id: str | None, reason: str = "") -> str:
        lid = _id()
        now = time.time()
        self.conn.execute(
            "INSERT INTO lessons (id, text, applies_when, status, source_task_id, created_at, updated_at)"
            " VALUES (?, ?, ?, 'active', ?, ?, ?)",
            (lid, text, applies_when, task_id, now, now),
        )
        self._history(lid, task_id, "add", reason)
        return lid

    def lesson(self, lesson_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        return dict(row) if row else None

    def lessons(self, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM lessons" + (" WHERE status = ?" if status else "") + " ORDER BY updated_at DESC"
        return [dict(r) for r in self.conn.execute(q, (status,) if status else ())]

    def update_lesson(self, lesson_id: str, task_id: str | None, action: str, reason: str = "", **fields) -> None:
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE lessons SET {sets + ', ' if sets else ''}updated_at = ? WHERE id = ?",
            (*fields.values(), time.time(), lesson_id),
        )
        self._history(lesson_id, task_id, action, reason)

    def record_lesson_use(self, task_id: str, lesson_id: str) -> bool:
        """Remember that a lesson was recalled for a task. Returns False if already recorded."""
        cur = self.conn.execute("INSERT OR IGNORE INTO task_lessons VALUES (?, ?)", (task_id, lesson_id))
        self.conn.commit()
        return cur.rowcount == 1

    def task_lesson_ids(self, task_id: str) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT lesson_id FROM task_lessons WHERE task_id = ?", (task_id,))]

    def lesson_history(self, lesson_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM lesson_history WHERE lesson_id = ? ORDER BY id", (lesson_id,))
        return [dict(r) for r in rows]

    def _history(self, lesson_id: str, task_id: str | None, action: str, detail: str) -> None:
        self.conn.execute(
            "INSERT INTO lesson_history (lesson_id, task_id, ts, action, detail) VALUES (?, ?, ?, ?, ?)",
            (lesson_id, task_id, time.time(), action, detail),
        )
        self.conn.commit()

    # --- automatic checks -------------------------------------------------------
    def add_check(self, kind: str, spec: dict, message: str, scope: str, applies_when: str, stage: str,
                  lesson_id: str | None = None, task_id: str | None = None, reason: str = "") -> str:
        cid = _id()
        now = time.time()
        self.conn.execute(
            "INSERT INTO checks (id, lesson_id, kind, spec, message, scope, applies_when, stage, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (cid, lesson_id, kind, json.dumps(spec, ensure_ascii=False), message, scope, applies_when, stage, now, now),
        )
        self._check_history(cid, task_id, "add", reason)
        return cid

    def check(self, check_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
        return self._check_row(row) if row else None

    def checks(self, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM checks" + (" WHERE status = ?" if status else "") + " ORDER BY created_at"
        return [self._check_row(r) for r in self.conn.execute(q, (status,) if status else ())]

    def set_check_status(self, check_id: str, status: str, task_id: str | None = None, reason: str = "") -> None:
        self.conn.execute("UPDATE checks SET status = ?, updated_at = ? WHERE id = ?", (status, time.time(), check_id))
        self._check_history(check_id, task_id, "retire" if status == "retired" else "restore", reason)

    def retire_checks_for_lesson(self, lesson_id: str, task_id: str | None, reason: str) -> list[str]:
        ids = [c["id"] for c in self.checks("active") if c["lesson_id"] == lesson_id]
        for cid in ids:
            self.set_check_status(cid, "retired", task_id, reason)
        return ids

    def count_check_runs(self, results: list[tuple[str, bool]]) -> None:
        """Bump run/catch counters for (check_id, passed) pairs."""
        for cid, passed in results:
            self.conn.execute("UPDATE checks SET runs = runs + 1, catches = catches + ? WHERE id = ?",
                              (0 if passed else 1, cid))
        self.conn.commit()

    def check_history(self, check_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM check_history WHERE check_id = ? ORDER BY id", (check_id,))
        return [dict(r) for r in rows]

    def _check_row(self, row) -> dict:
        d = dict(row)
        d["spec"] = json.loads(d["spec"])
        return d

    def _check_history(self, check_id: str, task_id: str | None, action: str, detail: str) -> None:
        self.conn.execute(
            "INSERT INTO check_history (check_id, task_id, ts, action, detail) VALUES (?, ?, ?, ?, ?)",
            (check_id, task_id, time.time(), action, detail),
        )
        self.conn.commit()

    # --- practice rounds (step 4) ---------------------------------------------
    def create_round(self, label: str) -> str:
        rid = _id()
        n = self.conn.execute("SELECT COUNT(*) FROM lessons WHERE status = 'active'").fetchone()[0]
        self.conn.execute(
            "INSERT INTO practice_rounds (id, label, status, lessons_active, started_at) VALUES (?, ?, 'running', ?, ?)",
            (rid, label, n, time.time()),
        )
        self.conn.commit()
        return rid

    def finish_round(self, round_id: str, status: str = "finished") -> None:
        """`stopped`: it ended early, so its numbers can't be compared with a full round."""
        self.conn.execute("UPDATE practice_rounds SET status = ?, finished_at = ? WHERE id = ?",
                          (status, time.time(), round_id))
        self.conn.commit()

    def add_result(self, round_id: str, practice_id: str, category: str, task_id: str | None, passed: bool,
                   self_passed: bool | None, runs: int, seconds: float, notes: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO practice_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (round_id, practice_id, category, task_id, int(passed),
             None if self_passed is None else int(self_passed), runs, seconds, notes),
        )
        self.conn.commit()

    def rounds(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM practice_rounds ORDER BY started_at")]

    def round_results(self, round_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM practice_results WHERE round_id = ? ORDER BY practice_id", (round_id,))
        return [dict(r) for r in rows]
