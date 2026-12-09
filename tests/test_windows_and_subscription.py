import asyncio
import json
import sys
from pathlib import Path

import pytest

from harness import config
from harness.cli import main
from harness.config import Settings, split_command
from harness.orchestrator import Check, ClaudeCodeOrchestrator, Proposal, make_orchestrator

HERE = Path(__file__).parent


def test_harness_toml_then_env_overrides(tmp_path, monkeypatch):
    (tmp_path / "harness.toml").write_text(
        'backend = "claude-code"\nmodel = "claude-sonnet-5-5"\nmax_attempts = 5\nlearn = false\n'
        'agy_bridge_command = ["node", "C:\\\\Users\\\\me\\\\agy bridge\\\\index.js"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_MAX_ATTEMPTS", "2")
    s = Settings.from_env()
    assert s.model == "claude-sonnet-5-5" and s.max_attempts == 2 and s.learn is False
    assert s.agy_command == ["node", "C:\\Users\\me\\agy bridge\\index.js"]
    assert s.config_file == (tmp_path / "harness.toml").resolve()


def test_bad_backend_is_rejected(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_BACKEND", "gpt")
    with pytest.raises(ValueError):
        Settings.from_env()


def test_split_command_keeps_windows_backslashes(monkeypatch):
    monkeypatch.setattr(config.os, "name", "nt")
    assert split_command(r'node "C:\Program Files\agy-bridge\index.js" --x') == [
        "node", r"C:\Program Files\agy-bridge\index.js", "--x"]
    monkeypatch.setattr(config.os, "name", "posix")
    assert split_command("node '/opt/agy bridge/index.js'") == ["node", "/opt/agy bridge/index.js"]


def fake_settings(tmp_path):
    return Settings(db_path=tmp_path / "h.db", claude_command=[sys.executable, str(HERE / "fake_claude.py")])


def test_claude_code_backend_uses_subscription_not_api_key(tmp_path, monkeypatch):
    log = tmp_path / "call.json"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-be-used")
    orch = make_orchestrator(fake_settings(tmp_path))
    assert isinstance(orch, ClaudeCodeOrchestrator)
    prop = Proposal(approach="a", kind="atomic", instructions="i", success_criteria=["c"], subgoals=[])
    check = asyncio.run(orch.check("goal ✓ 中文", prop, "output"))
    assert isinstance(check, Check) and check.passed
    call = json.loads(log.read_text(encoding="utf-8"))
    assert call["api_key"] is None  # hidden, so Claude Code uses the logged-in subscription
    assert "goal ✓ 中文" in call["prompt"]  # prompt goes over stdin, unicode intact
    a = call["args"]
    assert a[0] == "-p" and a[a.index("--tools") + 1] == "" and "--strict-mcp-config" in a
    assert json.loads(a[a.index("--json-schema") + 1])["title"] == "Check"


def test_claude_code_errors_are_reported(tmp_path):
    orch = ClaudeCodeOrchestrator(fake_settings(tmp_path))
    prop = Proposal(approach="a", kind="atomic", instructions="i", success_criteria=["c"], subgoals=[])
    with pytest.raises(RuntimeError, match="Not logged in"):
        asyncio.run(orch.check("FAIL", prop, "x"))


def test_missing_claude_cli_gives_a_clear_message(tmp_path):
    with pytest.raises(RuntimeError, match="Claude Code CLI"):
        ClaudeCodeOrchestrator(Settings(claude_command=["definitely-not-claude-xyz"]))


def test_doctor_checks_both_sides(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "harness.toml").write_text(
        f"claude_command = {json.dumps([sys.executable, str(HERE / 'fake_claude.py')])}\n"
        f"agy_bridge_command = {json.dumps([sys.executable, str(HERE / 'fake_agy_bridge.py')])}\n",
        encoding="utf-8")
    code = main(["doctor"])
    out = capsys.readouterr().out
    assert "[OK  ] Claude answers through your subscription" in out
    assert "[OK  ] agy-bridge MCP server starts and offers delegate + follow_up" in out
    assert code == 0, out
