"""Run one team through the four rounds of the depot benchmark, and compare teams.

    python benchmarks/depot/run.py solo    C:\\bench\\depot-solo       # Antigravity alone
    python benchmarks/depot/run.py harness C:\\bench\\depot-harness    # Claude + Antigravity
    python benchmarks/depot/run.py report  C:\\bench\\depot-solo C:\\bench\\depot-harness

Run it in the Harness folder, for harness.toml. If it stops (usage limit, Ctrl+C), run the same command
again: finished rounds are kept. The team works in <folder>; snapshots and scores go to <folder>-results.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from grade import GROUPS, SKIP, grade  # noqa: E402

from harness.config import Settings  # noqa: E402
from harness.executor import AgyBridgeExecutor  # noqa: E402
from harness.loop import Harness, claim  # noqa: E402
from harness.orchestrator import make_orchestrator  # noqa: E402
from harness.store import Store  # noqa: E402

HERE = Path(__file__).resolve().parent
ROUNDS = (1, 2, 3, 4)
VERIFY = "{python} -m unittest discover -s tests"
CLAUDE_PHASES = {"propose", "check", "replan", "compose", "reflect"}


class Stopped(Exception):
    """This run can't go on now. The message tells the person what to do."""


def results_dir(folder: Path) -> Path:
    return folder.with_name(folder.name + "-results")


def load(folder: Path) -> dict:
    f = results_dir(folder) / "state.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


def save(folder: Path, state: dict) -> None:
    f = results_dir(folder) / "state.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def snapshot(folder: Path, n: int) -> Path:
    return HERE / "base" if n == 0 else results_dir(folder) / f"round-{n}"


def remove(folder: Path) -> None:
    def writable(fn, path, _):  # Windows won't delete read-only files, such as those in .git
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    if folder.exists():
        shutil.rmtree(folder, onerror=writable)


def reset(folder: Path, n: int) -> None:
    """Put the team's folder back to how it was after round n. Only ever called on a folder this script made."""
    remove(folder)
    shutil.copytree(snapshot(folder, n), folder, ignore=SKIP)


async def solo_round(s: Settings, folder: Path, goal: str) -> dict:
    async with AgyBridgeExecutor(s.agy_command, s.agy_model, s.agy_timeout) as ex:
        out = await ex.run(goal + "\n\n請直接在工作資料夾裡完成，結束前自己測試過。", str(folder))
    if out.is_error:
        raise Stopped(f"Antigravity 回報錯誤：{out.output[:500]}\n再執行一次同樣的指令，會從這一輪重新開始。")
    return {"runs": 1, "claude_calls": 0, "team_says": None}


async def harness_round(s: Settings, folder: Path, goal: str, state: dict) -> dict:
    store = Store(s.db_path)
    orch = make_orchestrator(s)
    task_id = state.get("task_id")
    async with AgyBridgeExecutor(s.agy_command, s.agy_model, s.agy_timeout) as ex:
        h = Harness(s, store, orch, ex)
        task = store.task(task_id) if task_id else None
        if task is None:
            task_id = store.create_task(goal, str(folder), {"verify": VERIFY})
            state["task_id"] = task_id
            save(folder, state)
            print(f"  任務 {task_id}，可在儀表板觀看")
            work = h.run_task(goal, str(folder), task_id=task_id)
        elif task["status"] in ("paused", "running"):  # "running": the last window was closed without warning
            claim(store, task_id, force=True)
            work = h.resume_task(task_id, claimed=True)
        else:  # it finished, but the script stopped before writing that down
            work = None
        if work:
            try:
                await work
            except Exception as e:
                raise Stopped(f"任務暫停：{e}\n等額度恢復或問題排除後，再執行一次同樣的指令就會續跑。") from e
    events = store.events(task_id)
    return {"runs": sum(e["phase"] == "probe_result" for e in events),
            "claude_calls": sum(e["phase"] in CLAUDE_PHASES and e["actor"] == "orchestrator" for e in events),
            "team_says": store.task(task_id)["status"] == "succeeded"}


async def play(team: str, folder: Path) -> None:
    state = load(folder)
    if not state:
        if folder.exists():
            raise Stopped(f"{folder} 已經存在。請換一個還不存在的資料夾，讓每隊都從同樣的起點開始。")
        reset(folder, 0)
        state = {"team": team, "rounds": [], "seconds": 0}
        save(folder, state)
    elif state["team"] != team:
        raise Stopped(f"這個資料夾是 {state['team']} 隊的，請換一個。")
    s = Settings.from_env()

    for n in ROUNDS[len(state["rounds"]):]:
        print(f"第 {n} 輪開始…", flush=True)
        goal = (HERE / "requests" / f"{n}.md").read_text(encoding="utf-8")
        if team == "solo" and state.get("started"):
            reset(folder, n - 1)  # the last try broke off half way
            state["seconds"] = 0
        state["started"] = True
        save(folder, state)
        began = time.time()
        try:
            info = await (solo_round(s, folder, goal) if team == "solo" else harness_round(s, folder, goal, state))
        finally:
            state["seconds"] += time.time() - began
            save(folder, state)
        snap = snapshot(folder, n)
        remove(snap)
        shutil.copytree(folder, snap, ignore=SKIP)
        r = grade(snap, n, snapshot(folder, n - 1) if n > 1 else None)
        state["rounds"].append({**r, **info, "minutes": round(state["seconds"] / 60, 1)})
        state["seconds"] = 0
        state.pop("started", None)
        state.pop("task_id", None)
        save(folder, state)
        print(f"  {r['passed']}/{r['total']}，{state['rounds'][-1]['minutes']} 分鐘", flush=True)


def report(folders: list[Path]) -> str:
    out = []
    for folder in folders:
        state = load(folder)
        if not state.get("rounds"):
            out.append(f"{folder}：還沒有完成任何一輪")
            continue
        rounds = state["rounds"]
        out.append(f"{state['team']} 隊（{folder.name}）")
        for r in rounds:
            says = {None: "", True: "，自認完成", False: "，自認沒完成"}[r["team_says"]]
            detail = "、".join(f"{GROUPS[g]} {ok}/{n}" for g, (ok, n) in r["groups"].items())
            out.append(f"  第 {r['round']} 輪 {r['passed']:>2}/{r['total']}  {r['minutes']} 分鐘，Antigravity {r['runs']} 次，"
                       f"Claude {r['claude_calls']} 次{says}\n        {detail}、單一答案正確率 {r['answers'][0] / r['answers'][1]:.0%}")
        got, total = sum(r["passed"] for r in rounds), sum(r["total"] for r in rounds)
        out.append(f"  合計 {got}/{total}（{got / total:.0%}），{sum(r['minutes'] for r in rounds):.0f} 分鐘"
                   + ("" if len(rounds) == len(ROUNDS) else f"，只完成 {len(rounds)} 輪"))
        if state["team"] == "solo" and len(rounds) == len(ROUNDS):
            out.append("  → 題目還是太簡單，先不用跑 harness 隊" if got / total >= 0.95 else "  → 有進步空間，值得跑 harness 隊來比較")
        out.append("")
    return "\n".join(out).rstrip()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["solo", "harness", "report"])
    ap.add_argument("folder", type=Path, nargs="+")
    a = ap.parse_args()
    folders = [f.resolve() for f in a.folder]
    if a.what != "report":
        if len(folders) != 1:
            ap.error("give one folder")
        if HERE.parents[1] in folders[0].parents:
            ap.error("choose a folder outside Harness, so the team can't find the hidden tests")
        try:
            asyncio.run(play(a.what, folders[0]))
        except Stopped as e:
            print(f"\n{e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\n已停止。再執行一次同樣的指令就會繼續。", file=sys.stderr)
            return 1
    print("\n" + report(folders))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
