import asyncio
import re

import pytest

from harness.config import Settings
from harness.executor import ExecResult
from harness.orchestrator import Grade
from harness.practice import PracticeTask, format_report, grade, load_suite, prepare_workspace, run_round, scorecard
from harness.store import Store
from test_loop import ScriptedOrchestrator

# Reference solutions: prove every built-in coding task is solvable and its grader is real.
SOLUTIONS = {
    "fizzbuzz": {"fizzbuzz.py": '''
import sys

def fizzbuzz(n):
    out = []
    for i in range(1, n + 1):
        out.append("FizzBuzz" if i % 15 == 0 else "Fizz" if i % 3 == 0 else "Buzz" if i % 5 == 0 else str(i))
    return out

if __name__ == "__main__":
    print("\\n".join(fizzbuzz(int(sys.argv[1]))))
'''},
    "fix-median": {"stats.py": '''
def mean(xs):
    return sum(xs) / len(xs)

def median(xs):
    if not xs:
        raise ValueError("empty")
    s = sorted(xs)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2

def mode(xs):
    counts = {}
    for x in xs:
        counts[x] = counts.get(x, 0) + 1
    best = max(counts.values())
    return min(x for x, c in counts.items() if c == best)
'''},
    "word-count-unicode": {"wc.py": '''
import re, sys
from collections import Counter

def count_words(path):
    with open(path, encoding="utf-8") as f:
        return dict(Counter(re.findall(r"\\w+", f.read().lower())))

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for w, c in Counter(count_words(sys.argv[1])).most_common(3):
        print(w, c)
'''},
}


def write(ws, files):
    for rel, text in files.items():
        (ws / rel).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("task", [t for t in load_suite() if t.category == "coding"], ids=lambda t: t.id)
def test_builtin_coding_tasks_fail_before_and_pass_with_reference_solution(tmp_path, task):
    ws = prepare_workspace(tmp_path, "r", task)
    ok, notes = asyncio.run(grade(task, ws, None, 60))
    assert not ok, notes
    write(ws, SOLUTIONS[task.id])
    ok, notes = asyncio.run(grade(task, ws, None, 60))
    assert ok, notes


def test_research_grade_uses_contains_and_rubric(tmp_path):
    task = next(t for t in load_suite() if t.id == "sqlite-wal")
    ws = prepare_workspace(tmp_path, "r", task)

    class Judge:
        async def grade(self, goal, rubric, answer):
            return Grade(passed="checkpoint" in answer, notes="judged")

    (ws / "answer.md").write_text("WAL lets a reader and a writer work at once.", encoding="utf-8")
    ok, notes = asyncio.run(grade(task, ws, Judge(), 60))
    assert not ok and "does not mention: checkpoint" in notes
    (ws / "answer.md").write_text("WAL: reader, writer, checkpoint. Use WAL.", encoding="utf-8")
    ok, notes = asyncio.run(grade(task, ws, Judge(), 60))
    assert ok and "rubric: pass" in notes


def test_setup_files_cannot_escape_workspace(tmp_path):
    bad = PracticeTask(id="x", category="coding", title="x", goal="x", files={"../evil.txt": "hi"})
    with pytest.raises(ValueError):
        prepare_workspace(tmp_path, "r", bad)


class SolvingExecutor:
    """Writes the reference solution for whichever practice task it is given (except `skip`)."""

    def __init__(self, skip=()):
        self.skip = set(skip)

    async def run(self, prompt, cwd):
        pid = re.search(r"\[practice: ([\w-]+)\]", prompt).group(1)
        if pid not in self.skip:
            from pathlib import Path
            write(Path(cwd), SOLUTIONS[pid])
        return ExecResult(output=f"wrote solution for {pid}", session_id="s")

    async def follow_up(self, session_id, question, cwd):
        return ExecResult(output="tried again", session_id=session_id)


def test_round_grades_objectively_and_feeds_learning(tmp_path):
    s = Settings(db_path=tmp_path / "h.db", workspace_root=tmp_path / "ws", max_attempts=1)
    store = Store(s.db_path)
    tasks = load_suite(only=["fizzbuzz", "fix-median"])
    orchs = []

    def make_orch():
        orchs.append(ScriptedOrchestrator([True]))  # the team always believes it passed
        return orchs[-1]

    # Round 1: executor "forgets" fix-median -> team says pass, grader says fail
    r1 = asyncio.run(run_round(s, store, make_orch, SolvingExecutor(skip={"fix-median"}), tasks))
    res = {x["practice_id"]: x for x in store.round_results(r1)}
    assert res["fizzbuzz"]["passed"] == 1
    assert res["fix-median"]["passed"] == 0 and res["fix-median"]["self_passed"] == 1
    assert "exit 1" in res["fix-median"]["notes"]
    assert store.task(res["fix-median"]["task_id"])["status"] == "failed"
    # the reflection saw the objective grade
    trace = next(o.reflect_inputs[0][0] for o in orchs if "fix-median" in o.reflect_inputs[0][0])
    assert "OBJECTIVE GRADE: FAIL (team thought: pass)" in trace

    # Round 2: everything solved
    asyncio.run(run_round(s, store, make_orch, SolvingExecutor(), tasks, label="second"))
    card = scorecard(store)
    assert [r["pass_rate"] for r in card["rounds"]] == [0.5, 1.0]
    assert [r["overconfident"] for r in card["rounds"]] == [1, 0]
    assert card["practice_ids"] == ["fix-median", "fizzbuzz"]
    report = format_report(card)
    assert "pass rate 50% -> 100%" in report and "FAIL" in report


def test_unknown_practice_id_is_an_error():
    with pytest.raises(ValueError):
        load_suite(only=["nope"])
