"""Automatic checks: lessons promoted into rules a program enforces.

A lesson is advice in words: it only helps if Claude remembers to pass it on and
Antigravity follows it. A check is the same rule made mechanical. After every
executor run (Probe) the harness runs the checks that apply, in a second or two
and without any Claude call. If one fails, the run goes straight back to the
executor with the failure, and Claude never has to read output that breaks a
known rule.

Two kinds so far, both pure Python (no shell commands run):

    forbid   files changed in this task must not match a regex
             {"pattern": "time\\.sleep\\(", "glob": ["*.py"]}
    require  a file must exist, optionally containing words or a regex
             {"path": "answer.md", "contains": ["http"], "pattern": ""}

`forbid` only looks at files the executor added or changed, so an old bad
pattern elsewhere in a repo doesn't fail the task, but a new copy of it does.

Every check may carry self-test examples, {"bad": [...], "good": [...]}: a
forbid pattern must match every bad example and none of the good ones, or the
check is rejected when it is added. That catches a mistyped regex before it
starts blocking real work.

Where checks apply:
    scope         "global", or "project:<folder>" for tasks working in that folder
    applies_when  keywords; if set, the task's goal must share one (same matching as lessons)
    stage         "probe": after every executor run (default for forbid)
                  "final": on the whole task's changes, at the end (default for require);
                  also after each run when one run is the whole task
"""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("forbid", "require")
STAGES = ("probe", "final")
DEFAULT_STAGE = {"forbid": "probe", "require": "final"}

# folders never worth scanning for changes
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", ".harness", ".tox", "dist", "build", ".idea", ".vscode"}
MAX_FILES = 20000          # stop walking huge trees
MAX_READ = 2_000_000       # bytes; bigger files are not searched
MAX_HITS = 5               # matches reported per check


class CheckError(ValueError):
    """A check spec that can't be used. The message says why."""


@dataclass
class Result:
    check_id: str
    passed: bool
    message: str
    hits: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"check_id": self.check_id, "passed": self.passed, "message": self.message, "hits": self.hits}


# --- validating a new check --------------------------------------------------
def normalize(kind: str, spec: dict, stage: str = "", scope: str = "global") -> tuple[dict, str, str]:
    """Clean up and validate a spec. Returns (spec, stage, scope) or raises CheckError."""
    if kind not in KINDS:
        raise CheckError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    stage = stage or DEFAULT_STAGE[kind]
    if stage not in STAGES:
        raise CheckError(f"stage must be one of {', '.join(STAGES)}, not {stage!r}")
    scope = (scope or "global").strip()
    if scope != "global":
        if not scope.startswith("project:") or not scope[len("project:"):].strip():
            raise CheckError("scope must be 'global' or 'project:<folder>'")
        scope = "project:" + os.path.abspath(os.path.expanduser(scope[len("project:"):].strip()))

    out: dict = {}
    if kind == "forbid":
        pattern = (spec.get("pattern") or "").strip()
        if not pattern:
            raise CheckError("forbid needs a pattern (a regular expression)")
        out["pattern"] = pattern
        globs = spec.get("glob") or ["*"]
        out["glob"] = [globs] if isinstance(globs, str) else [g for g in globs if g]
    else:
        path = (spec.get("path") or "").strip().replace("\\", "/")
        if not path or path.startswith("/") or ".." in path.split("/") or re.match(r"^[A-Za-z]:", path):
            raise CheckError("require needs a relative path inside the working folder")
        out["path"] = path
        out["contains"] = [w for w in spec.get("contains") or [] if w.strip()]
        out["pattern"] = (spec.get("pattern") or "").strip()
    for key in ("pattern",):
        if out.get(key):
            try:
                re.compile(out[key], re.MULTILINE)
            except re.error as e:
                raise CheckError(f"pattern is not a valid regular expression: {e}")

    ex = spec.get("examples") or {}
    out["examples"] = {"bad": list(ex.get("bad") or []), "good": list(ex.get("good") or [])}
    _self_test(kind, out)
    return out, stage, scope


def _self_test(kind: str, spec: dict) -> None:
    ex = spec["examples"]
    if kind == "forbid":
        rx = re.compile(spec["pattern"], re.MULTILINE)
        missed = [b for b in ex["bad"] if not rx.search(b)]
        wrong = [g for g in ex["good"] if rx.search(g)]
    else:
        missed = [b for b in ex["bad"] if _content_ok(spec, b)]
        wrong = [g for g in ex["good"] if not _content_ok(spec, g)]
    problems = [f"does not catch bad example: {b[:80]!r}" for b in missed]
    problems += [f"wrongly flags good example: {g[:80]!r}" for g in wrong]
    if problems:
        raise CheckError("self-test failed: " + "; ".join(problems))


# --- which checks apply --------------------------------------------------------
def in_scope(check: dict, cwd: str | None) -> bool:
    scope = check["scope"]
    if scope == "global":
        return True
    if not cwd:
        return False
    root = os.path.normcase(os.path.abspath(scope[len("project:"):]))
    here = os.path.normcase(os.path.abspath(cwd))
    return here == root or here.startswith(root.rstrip(os.sep) + os.sep)


def applicable(checks: list[dict], goal: str, cwd: str | None) -> list[dict]:
    """Active checks that apply to a task. File checks need a working folder."""
    from .learning import tokens

    if not cwd:
        return []
    g = tokens(goal)
    out = []
    for c in checks:
        if c["status"] != "active" or not in_scope(c, cwd):
            continue
        if c["applies_when"].strip() and not (g & tokens(c["applies_when"])):
            continue
        out.append(c)
    return out


# --- seeing what the executor changed ----------------------------------------
Snapshot = dict[str, tuple[int, int]]


def snapshot(root: str | Path) -> Snapshot:
    """Size and modification time of every file under root (relative, '/'-separated)."""
    root = Path(root)
    snap: Snapshot = {}
    if not root.is_dir():
        return snap
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath, name)
            try:
                st = p.stat()
            except OSError:
                continue
            snap[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
            if len(snap) >= MAX_FILES:
                return snap
    return snap


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    """Files added or modified between two snapshots."""
    return sorted(p for p, sig in after.items() if before.get(p) != sig)


# --- running checks -------------------------------------------------------------
def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_READ:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _content_ok(spec: dict, text: str) -> bool:
    low = text.lower()
    if any(w.lower() not in low for w in spec.get("contains", [])):
        return False
    if spec.get("pattern") and not re.search(spec["pattern"], text, re.MULTILINE):
        return False
    return True


def _matches_glob(rel: str, globs: list[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    # "**/" also stands for no folder at all, so "**/*.py" covers a.py and "src/**/*.py" covers src/a.py
    globs = [g.replace("\\", "/") for g in globs]
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in globs + [g.replace("**/", "") for g in globs])


def run_check(check: dict, root: str | Path, changed_files: list[str]) -> Result:
    root = Path(root)
    spec, msg = check["spec"], check["message"]
    if check["kind"] == "forbid":
        rx = re.compile(spec["pattern"], re.MULTILINE)
        hits = []
        for rel in changed_files:
            if not _matches_glob(rel, spec["glob"]):
                continue
            text = _read(root / rel)
            if text is None:
                continue
            for m in rx.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                line = text.split("\n")[line_no - 1]
                hits.append(f"{rel}:{line_no}: {line.strip()[:160]}")
                if len(hits) >= MAX_HITS:
                    break
            if len(hits) >= MAX_HITS:
                break
        return Result(check["id"], not hits, msg, hits)

    target = root / spec["path"]
    if not target.is_file():
        return Result(check["id"], False, msg, [f"missing file: {spec['path']}"])
    text = _read(target) or ""
    if not _content_ok(spec, text):
        want = [f"mentions {w!r}" for w in spec["contains"]] + ([f"matches /{spec['pattern']}/"] if spec["pattern"] else [])
        return Result(check["id"], False, msg, [f"{spec['path']} should: " + ", ".join(want)])
    return Result(check["id"], True, msg)


def run_checks(checks: list[dict], root: str | Path, changed_files: list[str]) -> list[Result]:
    out = []
    for c in checks:
        try:
            out.append(run_check(c, root, changed_files))
        except Exception as e:  # a broken check must not break the task; report it as passing
            out.append(Result(c["id"], True, f"check crashed and was skipped: {type(e).__name__}: {e}"))
    return out


def feedback(results: list[Result]) -> str:
    """What the executor is told when checks fail."""
    lines = ["The harness ran automatic checks on your changes and some failed. Fix these, then report again:"]
    for r in results:
        if r.passed:
            continue
        lines.append(f"- {r.message}")
        lines += [f"    {h}" for h in r.hits]
    return "\n".join(lines)


def describe(checks: list[dict]) -> str:
    """For Propose: the rules that will be enforced, so Claude can pass them on."""
    return "\n".join(f"- [{c['id']}] {c['message']}" for c in checks)


def create(store, kind: str, spec: dict, message: str, scope: str = "global", applies_when: str = "",
           stage: str = "", lesson_id: str | None = None, task_id: str | None = None, reason: str = "") -> str:
    """Validate and save a new check. Raises CheckError with a readable reason."""
    message = (message or "").strip()
    if not message:
        raise CheckError("a check needs a message: the rule in words, shown to the executor when it fails")
    if lesson_id and not store.lesson(lesson_id):
        raise CheckError(f"no lesson {lesson_id!r}")
    spec, stage, scope = normalize(kind, spec, stage, scope)
    return store.add_check(kind, spec, message, scope, (applies_when or "").strip(), stage,
                           lesson_id or None, task_id, reason)
