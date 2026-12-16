"""Level 2, cross-task recursion: Reflect -> Update (and Recall).

    Recall  - before each Propose, pick the most relevant active lessons and
              hand them to Claude as advice from past tasks.
    Reflect - after a task finishes, Claude reads a compact trace of it and
              says what went well and what went wrong.
    Update  - in the same call, Claude edits the playbook: add new lessons,
              reinforce ones that proved right, revise ones that were half
              right, retire ones that misled.

On top of Claude's judgement there is a simple scoreboard: every lesson
recalled for a task gets a "use", and a "win" if the task succeeded. Lessons
that keep getting used on failing tasks are retired automatically.
"""

from __future__ import annotations

import re

from .orchestrator import LessonOp, Reflection
from .store import Store

_STOP = set(
    "the and for with that this from into your you are was were will have has had not but all any can "
    "its it's then than them they their there what when where which while who how why use using make "
    "made file files code task tasks should would could each also only more most some such".split()
)
_WORD = re.compile(r"[a-z0-9_]{3,}")
_CJK = re.compile(r"[㐀-鿿豈-﫿]+")


def tokens(text: str) -> set[str]:
    """Words for matching. English words of 3+ letters; Chinese/Japanese as character pairs."""
    text = text.lower()
    out = {w for w in _WORD.findall(text) if w not in _STOP}
    for run in _CJK.findall(text):
        out.update(run[i : i + 2] for i in range(max(1, len(run) - 1)))
    return out


def win_rate(lesson: dict) -> float:
    """Smoothed success rate, so a brand-new lesson starts at 0.5."""
    return (lesson["wins"] + 1) / (lesson["uses"] + 2)


def recall(store: Store, goal: str, limit: int) -> list[dict]:
    """The most relevant active lessons for a goal."""
    active = store.lessons("active")
    if len(active) <= limit:
        return active
    g = tokens(goal)
    scored = []
    for les in active:
        overlap = len(g & tokens(les["text"] + " " + les["applies_when"]))
        if overlap:
            scored.append((overlap + win_rate(les), les))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [les for _, les in scored[:limit]]


def format_lessons(lessons: list[dict]) -> str:
    return "\n".join(
        f"- [{les['id']}] {les['text']} (when: {les['applies_when']}; "
        f"used {les['uses']}x, success {round(win_rate(les) * 100)}%)"
        for les in lessons
    )


def build_trace(store: Store, task_id: str, max_chars: int = 30000, per_output: int = 1500) -> str:
    """A compact, readable account of one task for Claude to reflect on."""
    task = store.task(task_id)
    events = store.events(task_id)
    lines = [f"TASK: {task['goal']}", f"OUTCOME: {task['status']}", ""]
    depth = {n["id"]: n["depth"] for n in store.nodes(task_id)}
    for e in events:
        p, ind = e["payload"], "  " * (depth.get(e["node_id"], 0))
        ph = e["phase"]
        if ph == "propose":
            lines.append(f"{ind}PROPOSE ({p['kind']}): {p['approach']}")
            if p["kind"] == "split":
                lines += [f"{ind}  sub-goal: {s}" for s in p["subgoals"]]
            else:
                lines.append(f"{ind}  criteria: {'; '.join(p['success_criteria'])}")
        elif ph == "recall":
            lines.append(f"{ind}RECALLED LESSONS: {', '.join(x['id'] for x in p['lessons'])}")
        elif ph == "probe_send" and p.get("follow_up"):
            lines.append(f"{ind}FOLLOW-UP #{p['attempt']}: {p['follow_up'][:500]}")
        elif ph == "probe_result":
            out = p["output"]
            if len(out) > per_output:
                out = out[: per_output // 2] + "\n…\n" + out[-per_output // 2 :]
            lines.append(f"{ind}EXECUTOR #{p['attempt']}{' (error)' if p['is_error'] else ''}: {out}")
        elif ph == "check":
            lines.append(f"{ind}CHECK #{p['attempt']}: {'PASS' if p['passed'] else 'FAIL'} - {p['feedback'] or p['summary']}")
        elif ph == "compose":
            lines.append(f"{ind}COMPOSE: {'PASS' if p['passed'] else 'FAIL'} - {p['result'][:500]}"
                         + (f" | gaps: {p['gaps']}" if p["gaps"] else ""))
        elif ph == "gate":
            where = f"#{p['attempt']}" if p["attempt"] is not None else "(final, whole task)"
            fails = [r for r in p["results"] if not r["passed"]]
            lines.append(f"{ind}AUTO-CHECKS {where}: " + ("PASS" if p["passed"] else "FAIL - " + "; ".join(
                f"[{r['check_id']}] {r['message']} ({', '.join(r['hits'][:2])})" for r in fails)))
        elif ph == "error":
            lines.append(f"{ind}ERROR: {p['error']}")
        elif ph == "grade":
            lines.append(f"OBJECTIVE GRADE: {'PASS' if p['passed'] else 'FAIL'} (team thought: "
                         f"{'pass' if p['self_passed'] else 'fail'}) - {p['notes'][:1500]}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars // 2] + "\n…(trace shortened)…\n" + text[-max_chars // 2 :]
    return text


def score_recalled(store: Store, task_id: str, succeeded: bool, retire_after: int = 4, retire_below: float = 0.3) -> list[str]:
    """Update use/win counts for lessons recalled on this task. Returns ids auto-retired."""
    retired = []
    for lid in store.task_lesson_ids(task_id):
        les = store.lesson(lid)
        if not les:
            continue
        uses, wins = les["uses"] + 1, les["wins"] + int(succeeded)
        store.update_lesson(lid, task_id, "used", "task succeeded" if succeeded else "task failed", uses=uses, wins=wins)
        les.update(uses=uses, wins=wins)
        if les["status"] == "active" and uses >= retire_after and win_rate(les) < retire_below:
            store.update_lesson(lid, task_id, "retire", f"auto: success {round(win_rate(les) * 100)}% after {uses} uses",
                                status="retired")
            retired.append(lid)
    return retired


def apply_updates(store: Store, task_id: str, ops: list[LessonOp], max_new: int = 3) -> dict:
    """Apply Claude's playbook edits. Unknown ids are skipped, and new lessons are capped per task."""
    applied = {"add": [], "reinforce": [], "revise": [], "retire": [], "skipped": []}
    for op in ops:
        if op.action == "add":
            if len(applied["add"]) >= max_new or not op.text.strip():
                applied["skipped"].append(op.model_dump())
                continue
            applied["add"].append(store.add_lesson(op.text.strip(), op.applies_when.strip(), task_id, op.reason))
            continue
        les = store.lesson(op.lesson_id)
        if not les:
            applied["skipped"].append(op.model_dump())
            continue
        if op.action == "reinforce":
            store.update_lesson(les["id"], task_id, "reinforce", op.reason, reinforced=les["reinforced"] + 1)
        elif op.action == "revise" and op.text.strip():
            store.update_lesson(les["id"], task_id, "revise", f"was: {les['text']} | {op.reason}",
                                text=op.text.strip(), applies_when=op.applies_when.strip() or les["applies_when"])
        elif op.action == "retire" and les["status"] == "active":
            store.update_lesson(les["id"], task_id, "retire", op.reason, status="retired")
        else:
            applied["skipped"].append(op.model_dump())
            continue
        applied[op.action].append(les["id"])
    return applied


__all__ = [
    "Reflection", "tokens", "win_rate", "recall", "format_lessons", "build_trace", "score_recalled", "apply_updates",
]
