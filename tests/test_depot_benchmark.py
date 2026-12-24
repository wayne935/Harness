"""The depot benchmark's own plumbing, with fake agents that change nothing."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.executor import MockExecutor
from test_loop import ScriptedOrchestrator

DEPOT = Path(__file__).parents[1] / "benchmarks" / "depot"


@pytest.fixture
def bench(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("depot_run", DEPOT / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "h.db"))
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setattr(run, "AgyBridgeExecutor", lambda *a: MockExecutor())
    monkeypatch.setattr(run, "ROUNDS", (1, 2))
    monkeypatch.setattr(sys, "path", sys.path[:])
    return run


def main(run, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["run.py", *map(str, args)])
    return run.main()


def test_base_project_passes_its_own_tests():
    p = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=DEPOT / "base", capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_solo_rounds_are_graded_and_restart_clean_after_an_error(bench, monkeypatch, tmp_path, capsys):
    team = tmp_path / "solo"
    ok_run = bench.solo_round

    async def breaks(s, folder, goal):
        if "需求 2" in goal:
            (folder / "half.py").write_text("half done")
            raise bench.Stopped("bridge died")
        return await ok_run(s, folder, goal)
    monkeypatch.setattr(bench, "solo_round", breaks)
    assert main(bench, monkeypatch, "solo", team) == 1
    assert len(bench.load(team)["rounds"]) == 1
    monkeypatch.setattr(bench, "solo_round", ok_run)
    assert main(bench, monkeypatch, "solo", team) == 0
    assert not (team / "half.py").exists()
    state = bench.load(team)
    assert [(r["passed"], r["total"]) for r in state["rounds"]] == [(0, 32), (0, 40)]  # nothing was built
    assert "合計 0/72" in capsys.readouterr().out
    assert main(bench, monkeypatch, "harness", team) == 1  # another team's folder


def test_harness_round_resumes_the_same_task(bench, monkeypatch, tmp_path, capsys):
    team, broken = tmp_path / "team", [True]

    class Orch(ScriptedOrchestrator):
        async def check(self, *a, **k):
            if broken[0]:
                raise RuntimeError("usage limit reached")
            return await super().check(*a, **k)
    monkeypatch.setattr(bench, "make_orchestrator", lambda s: Orch([]))
    assert main(bench, monkeypatch, "harness", team) == 1
    first = bench.load(team)["task_id"]
    broken[0] = False
    assert main(bench, monkeypatch, "harness", team) == 0
    store = bench.Store(tmp_path / "h.db")
    assert [t["status"] for t in store.tasks()] == ["succeeded"] * 2 and store.tasks()[-1]["id"] == first
    r = bench.load(team)["rounds"][0]
    assert r["team_says"] is True and r["runs"] == 1 and r["claude_calls"] >= 3
    assert main(bench, monkeypatch, "report", team, tmp_path / "nobody") == 0


def test_refuses_an_existing_folder_and_one_inside_the_repo(bench, monkeypatch, tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "keep.txt").write_text("x")
    assert main(bench, monkeypatch, "solo", tmp_path / "mine") == 1
    assert (tmp_path / "mine" / "keep.txt").exists()
    with pytest.raises(SystemExit):
        main(bench, monkeypatch, "solo", DEPOT / "x")


def test_hidden_file_is_complete():
    import gzip
    tests = json.loads(gzip.decompress((DEPOT / "hidden.json.gz").read_bytes()))
    assert len(tests) == 152 and all(len(t["cmds"]) - t["pre"] == len(t["expect"]) for t in tests)
