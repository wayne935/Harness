"""Trying it out: before a task counts as done, somebody uses the result the way its user would.

Diffs and tests don't show that a page opens or that a button does something. So once the work is
finished and has passed the other checks, a new session that didn't write any of it (Antigravity, or
Claude Code in a task Claude does alone) opens the product, uses it, and leaves screenshots or output.

What the harness does itself:
  - it runs nothing an agent suggested. The tester does the using, with the access it already has
  - it takes the evidence out of the tester's folder and checks it: a screenshot has to be a real
    picture, an output a readable text file. Without any, the result counts as not tried
  - it puts back whatever the tester changed in the project (as far as restore points can)

Claude then looks at the screenshots and output and decides, unless the task is one Claude has no
part in (see loop.py). Problems go back to the executor as a repair step.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
from pathlib import Path, PurePosixPath

from . import restore
from .checks import Snapshot, changed, snapshot
from .evidence import private, read_text
from .store import Store

FOLDER = ".harness/tryout"      # in the working folder, where the tester can write. Emptied before and removed after
REPORT = "report.json"
MAX_EVIDENCE = 12               # files kept per try
MAX_BYTES = 8_000_000           # per file
MAX_OUTPUT = 20_000             # characters kept of a text file
FOR_CLAUDE = 24_000             # characters of output shown to Claude in all
MAX_IMAGES = 6                  # screenshots shown to Claude
MAX_IMAGE_BYTES = 3_500_000     # the API takes 5 MB in base64
MAX_SIDE = 8_000                # pixels, also a limit of the API
TRIES = 2                       # tester runs per round: a second one if the first left nothing to go by

# Changes to these alone leave nothing to open and use
_DOCUMENTS = {".md", ".txt", ".rst", ".adoc"}
_NAMES = {"license", "notice", "authors", "changelog", ".gitignore", ".gitattributes", ".editorconfig"}


def nothing_to_use(files: list[str]) -> str:
    """Why these changes can't be tried out, or an empty string if they can."""
    if not files:
        return "nothing_changed"
    plain = all(PurePosixPath(f).suffix.lower() in _DOCUMENTS or PurePosixPath(f).name.lower() in _NAMES for f in files)
    return "documents" if plain else ""


def instructions(goal: str, files: list[str], folder: Path, features: str | None) -> str:
    listed = "\n".join(f"- {f}" for f in files[:60]) + (f"\n- ... and {len(files) - 60} more" if len(files) > 60 else "")
    return f"""You are the acceptance tester. Someone else did the work described below. Don't take their word for it: open the \
finished product and use it the way its user would.

WHAT WAS ASKED FOR:
{goal}

FILES THE WORK CHANGED:
{listed}

WHAT TO DO
1. Work out who uses this and how they start it.{f" {features} describes how each feature is used and what success looks like: follow the parts this work affects." if features else ""} \
Pick the main things that were asked for, plus one mistake a user could easily make.
2. Really do them, from start to finish:
   - a web page or an app with a window: start it, open it, click and type, and take a screenshot of each result that matters
   - a command line tool: run it with realistic input and save the command with everything it printed
   - something that makes files: make one from realistic input, open it, and save a picture of it or its text
   - a library or a service: call it from a small script the way its users would, and save the output
   Running the existing tests or reading the code doesn't count as using it.
3. Save the evidence in {folder} : screenshots as .png or .jpg, output as .txt (UTF-8). At most {MAX_EVIDENCE} files. No passwords or keys.

RULES
- Don't change, fix or add anything in the project. Whatever you make goes in {folder} . If using the product writes or changes \
data, copy what you need to {folder / "work"} and use the copy.
- Stay on this computer: no real messages, payments, publishing, or signing in to accounts, and nothing that deletes the user's \
own files. Leave such a part out and say so in not_tried.
- Stop every program you started.
- Report only problems you saw happen, with the steps to repeat them. Whatever you couldn't try goes in not_tried, never a guess.

LAST, write {folder / REPORT} (UTF-8), in the language of the request:
{{"worked": true, "steps": [{{"did": "what you did", "saw": "what happened", "evidence": ["01-start.png"]}}],
 "problems": [{{"what": "what is wrong", "repeat": "the steps to see it"}}], "not_tried": ["what you couldn't try, and why"]}}
worked is true if everything you tried did what was asked, false if you found a problem, null if you couldn't use the product at all."""


def again(why: str, folder: Path) -> str:
    return (f"That isn't enough to go by: {why}\nUse the product itself, save screenshots or output in {folder} , and write "
            f"{folder / REPORT} again as described before. The rules stay the same.")


# --- the tester's folder -----------------------------------------------------------
def prepare(cwd: str | Path) -> Path:
    """An empty folder for the tester. Raises OSError if there can't be one."""
    clear(cwd)
    folder = Path(cwd).resolve() / FOLDER
    if folder.parent.is_symlink():
        raise OSError(f"{folder.parent} is a link")
    folder.mkdir(parents=True, exist_ok=True)
    if any(p.name != "work" for p in folder.iterdir()):  # in use by a program, say. Old evidence must not pass for new
        raise OSError(f"{folder} can't be emptied")
    return folder


def clear(cwd: str | Path) -> None:
    folder = Path(cwd).resolve() / FOLDER
    if folder.is_symlink() or folder.parent.is_symlink():
        return  # not ours, and deleting through a link would reach somewhere else
    shutil.rmtree(folder, ignore_errors=True)
    try:
        folder.parent.rmdir()  # only if it is empty: the harness's own files may live there too
    except OSError:
        pass


def place(store: Store, task_id: str) -> Path:
    """Where a task's evidence is kept, next to harness.db."""
    assert store.path is not None
    return Path(store.path).resolve().parent / ".harness" / "evidence" / task_id


# --- reading what the tester left ----------------------------------------------------
def picture(path: Path) -> tuple[str, int, int] | None:
    """(extension, width, height) of a real screenshot, going by its content and not its name. None if it isn't one."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR" and b"IEND" in raw[-16:]:
        return "png", *struct.unpack(">II", raw[16:24])
    if raw[:3] == b"\xff\xd8\xff":
        at = 2
        while at + 9 < len(raw) and raw[at] == 0xFF:
            mark = raw[at + 1]
            if 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", raw[at + 5 : at + 9])
                return "jpg", w, h
            at += 2 + struct.unpack(">H", raw[at + 2 : at + 4])[0]
    return None


def _texts(value, limit: int = 20) -> list[str]:
    value = value if isinstance(value, list) else [value] if value else []
    return [str(v).strip()[:1000] for v in value[:limit] if isinstance(v, (str, int, float)) and str(v).strip()]


def _dicts(value, limit: int = 20) -> list[dict]:
    return [v for v in value[:limit] if isinstance(v, dict)] if isinstance(value, list) else []


def collect(folder: Path, dest: Path) -> dict:
    """The tester's report with its evidence, copied to `dest`: {worked, steps, problems, not_tried, files, why}.

    `files` maps the name each file is kept under to {name, kind}. `why` says what is missing if this is nothing to go by."""
    out = {"worked": None, "steps": [], "problems": [], "not_tried": [], "files": {}, "why": ""}
    text = None if (folder / REPORT).is_symlink() else read_text(folder / REPORT)
    if text is None:
        return {**out, "why": f"{REPORT} is missing."}
    try:
        data = json.loads(text.removeprefix("\ufeff"))
        assert isinstance(data, dict)
    except (ValueError, AssertionError):
        return {**out, "why": f"{REPORT} is not a valid JSON object."}

    kept: dict[str, str | None] = {}  # what the tester calls it -> what we call it
    def keep(name: str) -> str | None:
        name = name.replace("\\", "/")
        rel = name.split(FOLDER + "/", 1)[-1].removeprefix("./")
        if rel in kept or len(out["files"]) >= MAX_EVIDENCE:
            return kept.get(rel)
        kept[rel] = None
        path = folder / rel
        try:
            inside = path.resolve().is_relative_to(folder.resolve()) and path.is_file() and not path.is_symlink()
            if rel == REPORT or not inside or private(rel) or not 0 < path.stat().st_size <= MAX_BYTES:
                return None
        except (OSError, ValueError):
            return None
        n = f"{len(out['files']) + 1:02}"
        dest.mkdir(parents=True, exist_ok=True)
        if found := picture(path):
            ext, w, h = found
            shutil.copyfile(path, dest / f"{n}.{ext}")
            about = {"name": path.name, "kind": "image", "width": w, "height": h}
        else:
            ext, body = "txt", read_text(path)
            if not (body or "").strip():
                return None
            if len(body) > MAX_OUTPUT:
                body = f"{body[:MAX_OUTPUT // 2]}\n[...]\n{body[-MAX_OUTPUT // 2:]}"
            (dest / f"{n}.txt").write_text(body, encoding="utf-8")
            about = {"name": path.name, "kind": "text"}
        kept[rel] = f"{n}.{ext}"
        out["files"][kept[rel]] = about
        return kept[rel]

    for s in _dicts(data.get("steps")):
        did, saw = (" ".join(_texts(s.get(k), 1)) for k in ("did", "saw"))
        if did or saw:
            names = [k for name in _texts(s.get("evidence")) if (k := keep(name))]
            out["steps"].append({"did": did, "saw": saw, "evidence": names})
    for p in _dicts(data.get("problems")):
        if what := " ".join(_texts(p.get("what"), 1)):
            out["problems"].append({"what": what, "repeat": "\n".join(_texts(p.get("repeat")))})
    out["not_tried"] = _texts(data.get("not_tried"))
    out["worked"] = False if out["problems"] else data.get("worked") if isinstance(data.get("worked"), bool) else None
    if out["worked"] is False and not out["problems"]:
        out["worked"], out["why"] = None, "it says something didn't work, but `problems` doesn't say what."
    elif out["worked"] and not any(s["evidence"] for s in out["steps"]):
        out["worked"], out["why"] = None, "no step names a screenshot or an output file that is really there and can be opened."
    elif out["worked"] is None:
        out["why"] = "; ".join(out["not_tried"]) or "the product wasn't used."
    return out


# --- the project stays as it was ------------------------------------------------------
class Guard:
    """Notices what the tester changes in the project, and puts it back."""

    def __init__(self, store: Store, task_id: str, cwd: str, protect: bool):
        self.cwd, self.name, self.points, self.start = Path(cwd), f"{task_id}/tryout", None, None
        db = Path(store.path).resolve() if store.path else None  # the harness writes to it all the time
        root = self.cwd.resolve()
        self.own = {f"{db.relative_to(root).as_posix()}{x}" for x in ("", "-wal", "-shm")} if db and db.is_relative_to(root) else set()
        self.before: Snapshot = snapshot(cwd)
        if protect:
            try:
                points = restore.Points(store, cwd)
                self.start = points.take(self.name)
                self.points = points
            except (restore.RestoreError, OSError):
                pass  # then changes are only reported

    def _differs(self) -> list[str]:
        after = snapshot(self.cwd)
        return sorted({*changed(self.before, after), *(p for p in self.before if p not in after)} - self.own)

    def put_back(self) -> tuple[list[str], list[str]]:
        """(files put back, files still different from before)."""
        found = self._differs()
        if not found or self.points is None:
            return [], found
        try:
            now = self.points.take(f"{self.name}-after")
            plan = self.points.plan(now, self.start, self.start, now)
            self.points.apply(plan, self.start)
        except (restore.RestoreError, OSError):
            return [], self._differs()
        for p in found:  # same content again, so give it its old time too: a time alone would count as a change
            self._old_time(p)
        left = self._differs()
        return [p for p in found if p not in left], left

    def _old_time(self, rel: str) -> None:
        old = self.before.get(rel)
        path = self.cwd / rel
        try:
            if old and path.stat().st_size == old[0] and self._saved(rel):
                os.utime(path, ns=(path.stat().st_atime_ns, old[1]))
        except OSError:
            pass

    def _saved(self, rel: str) -> bool:
        """Is this file's content the one that was saved?"""
        try:
            want = self.points._git("rev-parse", f"{self.start}:{rel}").strip()
            return self.points._git("hash-object", "--no-filters", "--", rel).strip() == want
        except restore.RestoreError:
            return False  # it was never saved, so nobody can say


# --- what Claude and the executor read ------------------------------------------------
def as_text(report: dict, dest: Path) -> str:
    """The report and the output files, for Claude. Screenshots go along as pictures."""
    lines, left = [], FOR_CLAUDE
    for i, s in enumerate(report["steps"], 1):
        lines.append(f"{i}. Did: {s['did']}\n   Saw: {s['saw']}\n   Evidence: {', '.join(s['evidence']) or 'none'}")
    lines += [f"PROBLEM: {p['what']}\n   To repeat: {p['repeat'] or 'not said'}" for p in report["problems"]]
    lines += [f"NOT TRIED: {x}" for x in report["not_tried"]]
    for name, about in report["files"].items():
        if about["kind"] == "text" and left > 0:
            body = (read_text(dest / name) or "")[:left]
            left -= len(body)
            lines += ["", f"--- {name} ({about['name']})", body]
    return "\n".join(lines)


def images(report: dict, dest: Path) -> list[Path]:
    """The screenshots small enough to show Claude."""
    out = []
    for name, about in report["files"].items():
        path = dest / name
        if about["kind"] == "image" and max(about["width"], about["height"]) <= MAX_SIDE and path.is_file() \
                and path.stat().st_size <= MAX_IMAGE_BYTES:
            out.append(path)
    return out[:MAX_IMAGES]


def problems_text(report: dict) -> str:
    return "\n".join(f"- {p['what']}" + (f"\n  To repeat: {p['repeat']}" if p["repeat"] else "") for p in report["problems"])


EVIDENCE_NAME = re.compile(r"\d\d\.(png|jpg|txt)")
TRY_NAME = re.compile(r"\d+-\d+")
MEDIA = {"png": "image/png", "jpg": "image/jpeg", "txt": "text/plain; charset=utf-8"}


def last(events: list[dict]) -> dict | None:
    """How trying out the result ended, or None if the task never got that far."""
    return next((e["payload"] for e in reversed(events) if e["phase"] == "tryout"), None)
