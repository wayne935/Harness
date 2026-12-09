"""Settings, read from environment variables so nothing secret lives in the repo."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    # Orchestrator (Claude)
    model: str = "claude-opus-5-5"
    effort: str = "high"  # low | medium | high | xhigh | max

    # Level 1 recursion limits
    max_depth: int = 2          # how many times a goal may be split into sub-goals
    max_attempts: int = 3       # probe retries per atomic step before giving up
    max_subtasks: int = 5       # cap on sub-goals per split

    # Level 2 learning loop
    learn: bool = True          # reflect and update the playbook after each task
    recall_limit: int = 8       # max lessons shown to Claude per Propose

    # Executor (Antigravity via agy-bridge MCP server, launched over stdio)
    agy_command: list[str] = field(default_factory=list)
    agy_model: str | None = None

    # Where the event log lives
    db_path: Path = Path("harness.db")
    # Practice rounds get a fresh folder per task here
    workspace_root: Path = Path(".harness/workspaces")
    grade_timeout: int = 300    # seconds for a practice task's grading command

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        s.model = os.environ.get("HARNESS_MODEL", s.model)
        s.effort = os.environ.get("HARNESS_EFFORT", s.effort)
        s.max_depth = int(os.environ.get("HARNESS_MAX_DEPTH", s.max_depth))
        s.max_attempts = int(os.environ.get("HARNESS_MAX_ATTEMPTS", s.max_attempts))
        s.max_subtasks = int(os.environ.get("HARNESS_MAX_SUBTASKS", s.max_subtasks))
        s.learn = os.environ.get("HARNESS_LEARN", "1").lower() not in ("0", "false", "no", "off")
        s.recall_limit = int(os.environ.get("HARNESS_RECALL_LIMIT", s.recall_limit))
        cmd = os.environ.get("AGY_BRIDGE_COMMAND", "")
        s.agy_command = shlex.split(cmd) if cmd else []
        s.agy_model = os.environ.get("AGY_MODEL") or None
        s.db_path = Path(os.environ.get("HARNESS_DB", s.db_path))
        s.workspace_root = Path(os.environ.get("HARNESS_WORKSPACES", s.workspace_root))
        s.grade_timeout = int(os.environ.get("HARNESS_GRADE_TIMEOUT", s.grade_timeout))
        return s
