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

from . import checks as checklib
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


def format_lessons(lessons: list[dict], checks: list[dict] | None = None) -> str:
    """Lessons as Claude sees them. With `checks`, each lesson says whether a check enforces it."""
    by_lesson: dict[str, list[dict]] = {}
    for c in checks or []:
        if c["lesson_id"]:
            by_lesson.setdefault(c["lesson_id"], []).append(c)
    out = []
    for les in lessons:
        line = (f"- [{les['id']}] {les['text']} (when: {les['applies_when']}; used {les['uses']}x, "
                f"success {round(win_rate(les) * 100)}%, reinforced {les['reinforced']}x)")
        for c in by_lesson.get(les["id"], []):
            line += f"\n    ENFORCED by check [{c['id']}] ({c['kind']}, ran {c['runs']}x, caught {c['catches']}x)"
        out.append(line)
    return "\n".join(out)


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
        elif ph == "answers":
            who = "ASSUMED (nobody was asked)" if p["assumed"] else "ANSWERED BY THE USER"
            lines += [f"{ind}{who}: {a['question']} -> {a['answer']}" for a in p["answers"]]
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
        elif ph == "evidence":
            lines.append(f"{ind}FILES CHANGED #{p['attempt']}: {len(p['added'])} added, {len(p['modified'])} modified, "
                         f"{len(p['deleted'])} deleted: {', '.join((p['added'] + p['modified'] + p['deleted'])[:15])}")
        elif ph == "sources":
            n = {v: sum(c["verdict"] == v for c in p["claims"]) for v in ("supported", "unsupported", "unverified")}
            lines.append(f"{ind}SOURCES #{p['attempt']}: " + ", ".join(f"{k} {v}" for v, k in n.items()))
        elif ph == "verify":
            lines.append(f"{ind}VERIFY COMMAND {p['command']}: {'PASS' if p['passed'] else 'FAIL - ' + p['output'][-500:]}")
        elif ph == "precheck":
            lines.append(f"{ind}WENT STRAIGHT TO THE EXECUTOR, without a plan. Verify command before the work: "
                         f"{'PASS' if p['passed'] else 'FAIL'}")
        elif ph == "takeover":
            lines.append(f"{ind}CLAUDE TOOK OVER ({p['why']}): {p['problem'][-500:]}")
        elif ph == "replan":
            lines.append(f"{ind}REPLAN ({p['action']}): {p['reason']} | because: {p['problem'][:300]}")
            lines += [f"{ind}  new sub-goal: {s}" for s in p["subgoals"]]
        elif ph == "repair":
            lines.append(f"REPAIR ROUND {p['round']}: {p['problem'][:500]}")
        elif ph == "tryout" and p["outcome"] != "skipped":
            lines.append(f"USED THE RESULT LIKE ITS USER WOULD: {p['outcome']} - {p['feedback'] or p['why'] or p['summary']}"[:1500])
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
            store.retire_checks_for_lesson(lid, task_id, "its lesson was auto-retired")
            retired.append(lid)
    return retired


def promotion_evidence(store: Store, task_id: str, les: dict, passed: bool) -> str | None:
    """Why this lesson has earned a check, or None if it hasn't (yet).

    A lesson is promoted only when words alone visibly failed to prevent a mistake:
      - it was recalled for this task, and the task still failed or needed retries, or
      - reflections have confirmed it at least twice (the mistake keeps coming up), or
      - the team thought it passed but the objective grade said FAIL.
    """
    events = store.events(task_id)
    if les["id"] in store.task_lesson_ids(task_id):
        retries = sum(1 for e in events if (e["phase"] in ("check", "gate") and not e["payload"]["passed"])
                      or (e["phase"] == "verify" and e["payload"]["feedback"]))
        if not passed:
            return "recalled on this task, and the task still failed"
        if retries:
            return f"recalled on this task, and it still needed {retries} retr{'y' if retries == 1 else 'ies'}"
    if les["reinforced"] >= 2:
        return f"reinforced {les['reinforced']} times"
    if any(e["phase"] == "grade" and e["payload"]["self_passed"] and not e["payload"]["passed"] for e in events):
        return "the team thought it passed, but the objective grade said FAIL"
    return None


def _promote(store: Store, task_id: str, op: LessonOp, les: dict, ctx: dict) -> tuple[str | None, str]:
    """Try to turn a lesson into a check. Returns (check_id, why) or (None, reason it was refused)."""
    if not op.check:
        return None, "promote without a check"
    if les["status"] != "active":
        return None, "lesson is retired"
    if any(c["lesson_id"] == les["id"] for c in store.checks("active")):
        return None, "lesson already has an active check"
    why = promotion_evidence(store, task_id, les, ctx.get("passed", False))
    if not why:
        return None, "not enough evidence yet: words have not visibly failed for this lesson"
    ch = op.check
    if not ch.bad_examples or not ch.good_examples:
        return None, "a promoted check needs at least one bad and one good example"
    cwd = ctx.get("cwd")
    if ch.scope == "project" and not cwd:
        return None, "project scope, but this task had no working folder"
    spec = {"pattern": ch.pattern, "glob": ch.glob, "path": ch.path, "contains": ch.contains,
            "examples": {"bad": ch.bad_examples, "good": ch.good_examples}}
    try:
        spec, stage, scope = checklib.normalize(ch.kind, spec, "", f"project:{cwd}" if ch.scope == "project" else "global")
    except checklib.CheckError as e:
        return None, str(e)
    # A check must not block work that was objectively fine: replay it on this task's result.
    if ctx.get("passed") and cwd and ctx.get("changed") is not None:
        probe = {"id": "new", "kind": ch.kind, "spec": spec, "message": ch.message}
        r = checklib.run_check(probe, cwd, ctx["changed"])
        if not r.passed:
            return None, "it would have failed this task, which passed: " + "; ".join(r.hits[:2])
    try:
        cid = checklib.create(store, ch.kind, spec, ch.message, scope, ch.applies_when, stage, les["id"], task_id,
                              f"promoted by reflection: {why}. {op.reason}")
    except checklib.CheckError as e:
        return None, str(e)
    store.update_lesson(les["id"], task_id, "promote", f"enforced by check {cid}: {why}")
    return cid, why


def _same(a: str, b: str) -> bool:
    """The same lesson, apart from case, spacing and punctuation."""
    return re.sub(r"[\W_]+", "", a).lower() == re.sub(r"[\W_]+", "", b).lower()


def apply_updates(store: Store, task_id: str, ops: list[LessonOp], max_new: int = 3, ctx: dict | None = None,
                  max_promote: int = 1) -> dict:
    """Apply Claude's playbook edits. Unknown ids are skipped, and new lessons are capped per task.

    `ctx` describes the finished task for promotions: {"passed", "cwd", "changed"}."""
    ctx = ctx or {}
    applied = {"add": [], "reinforce": [], "revise": [], "retire": [], "promote": [], "demote": [], "skipped": []}

    def skip(op, why):
        applied["skipped"].append({**op.model_dump(), "why": why})

    for op in ops:
        if op.action == "add":
            if len(applied["add"]) >= max_new or not op.text.strip():
                skip(op, "too many new lessons" if op.text.strip() else "empty text")
                continue
            same = next((x for x in store.lessons("active") if _same(x["text"], op.text)), None)
            if same:  # Claude only sees the lessons that seem related, so it can miss that this one exists
                store.update_lesson(same["id"], task_id, "reinforce", op.reason, reinforced=same["reinforced"] + 1)
                applied["reinforce"].append(same["id"])
                continue
            applied["add"].append(store.add_lesson(op.text.strip(), op.applies_when.strip(), task_id, op.reason))
            continue
        les = store.lesson(op.lesson_id)
        if not les:
            skip(op, "unknown lesson id")
            continue
        if op.action == "reinforce":
            store.update_lesson(les["id"], task_id, "reinforce", op.reason, reinforced=les["reinforced"] + 1)
        elif op.action == "revise" and op.text.strip():
            store.update_lesson(les["id"], task_id, "revise", f"was: {les['text']} | {op.reason}",
                                text=op.text.strip(), applies_when=op.applies_when.strip() or les["applies_when"])
        elif op.action == "retire" and les["status"] == "active":
            store.update_lesson(les["id"], task_id, "retire", op.reason, status="retired")
            store.retire_checks_for_lesson(les["id"], task_id, "its lesson was retired")
        elif op.action == "promote":
            if len(applied["promote"]) >= max_promote:
                skip(op, "one promotion per task")
                continue
            cid, why = _promote(store, task_id, op, les, ctx)
            if not cid:
                skip(op, why)
                continue
            applied["promote"].append(cid)
            continue
        elif op.action == "demote":
            ids = store.retire_checks_for_lesson(les["id"], task_id, f"demoted by reflection: {op.reason}")
            if not ids:
                skip(op, "lesson has no active check")
                continue
            store.update_lesson(les["id"], task_id, "demote", f"check {', '.join(ids)} retired: {op.reason}")
            applied["demote"].extend(ids)
            continue
        else:
            skip(op, "nothing to do")
            continue
        applied[op.action].append(les["id"])
    return applied


__all__ = [
    "Reflection", "tokens", "win_rate", "recall", "format_lessons", "build_trace", "score_recalled", "apply_updates",
    "promotion_evidence",
]
