"""Hidden acceptance tests for the depot benchmark. `run.py` calls this after every round.

    python benchmarks/depot/grade.py <project folder> --round 2 [--prev <the project after round 1>]

Each test replays a list of commands and compares every answer with the expected one, so one wrong
number fails the test. The folder is copied first; grading never changes it. Error messages are not
compared, only error codes. Standard library only. Keep this file and its output away from the team.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE / "base"
GROUPS = {"old": "舊功能沒壞", "new": "新功能", "rules": "共同規則", "base": "從原始版本升級", "prev": "從上一輪升級"}
SKIP = shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", "*.db", "*.db-*", "*.sqlite*")


def replay(app: Path, db: Path, commands: list, tmp: Path) -> list:
    script = tmp / "commands.jsonl"
    script.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in commands), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8")}
    p = subprocess.run([sys.executable, "-m", "depot", "--db", str(db), "run", str(script)], cwd=app, env=env,
                       capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise RuntimeError("crashed: " + (p.stderr.decode("utf-8", "replace").strip().splitlines() or ["no output"])[-1][:300])
    return [json.loads(x) for x in p.stdout.decode("utf-8").splitlines() if x.strip()]


def same(got, want) -> bool:
    if not isinstance(got, dict) or want["ok"] is not got.get("ok"):
        return False
    if want["ok"]:
        # compared as JSON text, so true is not 1 and 1 is not 1.0
        return json.dumps(got.get("result"), sort_keys=True) == json.dumps(want["result"], sort_keys=True)
    error = got.get("error")
    return isinstance(error, dict) and all(error.get(k) == v for k, v in want["error"].items())


def run_test(test: dict, app: Path, prev: Path | None) -> tuple[str, int]:
    """Returns (why it failed or '', number of right answers)."""
    with tempfile.TemporaryDirectory(prefix="depot-test-", ignore_cleanup_errors=True) as t:
        tmp = Path(t)
        db, pre = tmp / "depot.db", test["pre"]
        try:
            if pre:
                old = BASE if test["group"] == "base" else prev
                if old is None:
                    return "no project from the round before", 0
                replay(old, db, test["cmds"][:pre], tmp)
            got = replay(app, db, test["cmds"][pre:], tmp)
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
            return f"{type(e).__name__}: {e}"[:400], 0
        right = sum(same(g, w) for g, w in zip(got, test["expect"]))
        for i, (command, want) in enumerate(zip(test["cmds"][pre:], test["expect"])):
            if i >= len(got):
                return f"stopped answering after {i} commands", right
            if not same(got[i], want):
                show = lambda x: json.dumps(x, ensure_ascii=False)[:600]  # noqa: E731
                return f"command {i + 1}: {show(command)}\n  expected {show(want)}\n  got      {show(got[i])}", right
        return "" if len(got) == len(test["expect"]) else "more answers than commands", right


def grade(folder: Path, round_no: int, prev: Path | None = None) -> dict:
    tests = [t for t in json.loads(gzip.decompress((HERE / "hidden.json.gz").read_bytes())) if t["round"] == round_no]
    with tempfile.TemporaryDirectory(prefix="depot-copy-", ignore_cleanup_errors=True) as tmp:
        app = Path(tmp, "app")
        shutil.copytree(folder, app, ignore=SKIP)
        old = None
        if prev:
            old = Path(tmp, "prev")
            shutil.copytree(prev, old, ignore=SKIP)
        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            done = list(pool.map(lambda t: run_test(t, app, old), tests))
    why = [w for w, _ in done]
    groups = {}
    for t, w in zip(tests, why):
        g = groups.setdefault(t["group"], [0, 0])
        g[0] += not w
        g[1] += 1
    return {"round": round_no, "passed": sum(not w for w in why), "total": len(tests), "groups": groups,
            "answers": [sum(n for _, n in done), sum(len(t["expect"]) for t in tests)],
            "failures": [{"group": t["group"], "why": w} for t, w in zip(tests, why) if w]}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Grade one round of the depot benchmark.")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--round", type=int, required=True, choices=[1, 2, 3, 4])
    ap.add_argument("--prev", type=Path, help="the project as it was after the round before (rounds 2 to 4)")
    a = ap.parse_args()
    r = grade(a.folder.resolve(), a.round, a.prev and a.prev.resolve())
    for g, (ok, n) in r["groups"].items():
        print(f"{GROUPS[g]}: {ok}/{n}")
    for f in r["failures"][:10]:
        print(f"\nFAIL {GROUPS[f['group']]}: {f['why']}")
    print(f"\n第 {a.round} 輪 {r['passed']}/{r['total']}（單一答案正確率 {r['answers'][0] / r['answers'][1]:.0%}）")
    return 0 if r["passed"] == r["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
