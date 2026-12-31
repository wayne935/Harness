"""Settings.

Read from `harness.toml` in the current folder (or the file named by
HARNESS_CONFIG), then overridden by environment variables. Nothing secret
lives here: Claude and Antigravity each use their own login.

Example harness.toml (see README):

    backend = "claude-code"                 # use your Claude subscription via Claude Code
    agy_bridge_command = ["node", "C:\\\\Users\\\\me\\\\agy-bridge\\\\index.js"]
"""

from __future__ import annotations

import os
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def split_command(cmd: str | list[str]) -> list[str]:
    """Accept a list (best, no quoting issues) or a command-line string.

    Windows paths have backslashes, which POSIX-style splitting would eat,
    so on Windows we split the Windows way and strip surrounding quotes.
    """
    if isinstance(cmd, list):
        return [str(c) for c in cmd]
    if not cmd.strip():
        return []
    if os.name == "nt":
        return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in shlex.split(cmd, posix=False)]
    return shlex.split(cmd)


def clean_path(path: str) -> str:
    """An absolute path from what someone typed. Explorer's "Copy as path" puts quotes around it."""
    return os.path.abspath(os.path.expanduser(path.strip().strip("\"'").strip()))


def _bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() not in ("0", "false", "no", "off", "")


@dataclass
class Settings:
    # Orchestrator (Claude)
    backend: str = "claude-code"  # "claude-code": your Claude subscription via the Claude Code CLI
                                  # "api": the Anthropic API with ANTHROPIC_API_KEY (pay per token)
    model: str = "claude-opus-5-5"
    effort: str = "high"  # low | medium | high | xhigh | max
    claude_command: list[str] = field(default_factory=lambda: ["claude"])
    claude_timeout: int = 900   # seconds per Claude call in claude-code mode

    # Level 1 recursion limits
    max_depth: int = 2          # how many times a goal may be split into sub-goals
    max_attempts: int = 3       # probe retries per atomic step before giving up
    max_subtasks: int = 5       # cap on sub-goals per split
    max_replans: int = 2        # new plans per split goal after a failure, and repair rounds at the end

    # When Claude itself errors: retry a little, then pause the task so it can be resumed
    claude_retries: int = 2
    retry_delay: float = 5      # seconds before the first retry; four times longer each time after
    check_sources: bool = True  # open the pages a research answer cites and check they say so
    verify_timeout: int = 600   # seconds one run of a task's verify command may take

    tryout: bool = True         # before a task counts as done, use the result like its user would (see tryout.py)
    direct_first: bool = True   # small tasks with a verify command go straight to Antigravity (see loop.py)
    restore_points: bool = True  # save the folder before a task changes it, so the task can be undone

    # Level 2 learning loop
    learn: bool = True          # reflect and update the playbook after each task
    recall_limit: int = 8       # max lessons shown to Claude per Propose

    # Executor (Antigravity via agy-bridge MCP server, launched over stdio)
    agy_command: list[str] = field(default_factory=list)
    agy_model: str | None = None
    agy_timeout: int = 1800     # seconds per Antigravity run

    # Where the event log lives
    db_path: Path = Path("harness.db")
    # Practice rounds get a fresh folder per task here
    workspace_root: Path = Path(".harness/workspaces")
    grade_timeout: int = 300    # seconds for a practice task's grading command

    config_file: Path | None = None  # which harness.toml was loaded, if any

    # (setting name, env var, toml key, converter)
    _FIELDS = [
        ("backend", "HARNESS_BACKEND", "backend", str),
        ("model", "HARNESS_MODEL", "model", str),
        ("effort", "HARNESS_EFFORT", "effort", str),
        ("claude_command", "CLAUDE_COMMAND", "claude_command", split_command),
        ("claude_timeout", "HARNESS_CLAUDE_TIMEOUT", "claude_timeout", int),
        ("max_depth", "HARNESS_MAX_DEPTH", "max_depth", int),
        ("max_attempts", "HARNESS_MAX_ATTEMPTS", "max_attempts", int),
        ("max_subtasks", "HARNESS_MAX_SUBTASKS", "max_subtasks", int),
        ("max_replans", "HARNESS_MAX_REPLANS", "max_replans", int),
        ("claude_retries", "HARNESS_CLAUDE_RETRIES", "claude_retries", int),
        ("check_sources", "HARNESS_CHECK_SOURCES", "check_sources", _bool),
        ("verify_timeout", "HARNESS_VERIFY_TIMEOUT", "verify_timeout", int),
        ("tryout", "HARNESS_TRYOUT", "tryout", _bool),
        ("direct_first", "HARNESS_DIRECT_FIRST", "direct_first", _bool),
        ("restore_points", "HARNESS_RESTORE_POINTS", "restore_points", _bool),
        ("learn", "HARNESS_LEARN", "learn", _bool),
        ("recall_limit", "HARNESS_RECALL_LIMIT", "recall_limit", int),
        ("agy_command", "AGY_BRIDGE_COMMAND", "agy_bridge_command", split_command),
        ("agy_model", "AGY_MODEL", "agy_model", lambda v: str(v) or None),
        ("agy_timeout", "AGY_TIMEOUT", "agy_timeout", int),
        ("db_path", "HARNESS_DB", "db", Path),
        ("workspace_root", "HARNESS_WORKSPACES", "workspaces", Path),
        ("grade_timeout", "HARNESS_GRADE_TIMEOUT", "grade_timeout", int),
    ]

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        path = Path(os.environ.get("HARNESS_CONFIG", "harness.toml"))
        data = {}
        if path.is_file():
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))  # Notepad and PowerShell may add a BOM
            s.config_file = path.resolve()
        for attr, env, key, conv in cls._FIELDS:
            if key in data:
                setattr(s, attr, conv(data[key]))
            if os.environ.get(env):
                setattr(s, attr, conv(os.environ[env]))
        if s.backend not in ("claude-code", "api"):
            raise ValueError(f"backend must be 'claude-code' or 'api', not {s.backend!r}")
        return s
