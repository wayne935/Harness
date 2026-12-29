"""Evidence: what the harness itself observed after an executor run.

The executor's report is only a claim. Before Claude judges a run, the harness looks at
the working folder and collects facts the executor can't make up:

  - which files were added, modified or deleted since the step began, with diffs
  - the result of the task's verify command (for example `python -m pytest -q`), if you gave one

The verify command always comes from you (`harness run --verify`, or the dashboard form).
The harness never runs a command that Claude or Antigravity suggested.
"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import locale
import os
import re
import shlex
import signal
import subprocess
import sys
from pathlib import Path

from .checks import MAX_FILES, SKIP_DIRS, Snapshot

MAX_TEXT = 200_000          # bytes; larger files are listed but not shown
MAX_BASELINE = 20_000_000   # bytes of "before" text kept in memory for diffs
PER_FILE = 12_000           # characters of diff shown per file
TOTAL = 48_000              # characters of diffs in all, shared so that no file crowds out the others
ON_REQUEST = 100_000        # characters of whole files, when Claude asks to read what was cut
MAX_LISTED = 100

# Named in the evidence, but their content is never sent to Claude or written to the log.
PRIVATE = (".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*", "id_ed25519*", "*credential*", "*secret*")


# On POSIX a subprocess gets its own process group, so kill_tree can end everything it started.
NEW_GROUP = {} if os.name == "nt" else {"start_new_session": True}


def private(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatch(name, p) for p in PRIVATE)


def read_text(path: Path) -> str | None:
    """A file's text, or None if it is binary, too big, unreadable or a link."""
    try:
        if path.is_symlink() or path.stat().st_size > MAX_TEXT:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in raw else raw.decode("utf-8", "replace")


def read_texts(root: str | Path, snap: Snapshot) -> dict[str, str]:
    """Text of the files in a snapshot, so later changes can be shown as diffs."""
    out, used = {}, 0
    for rel, (size, _) in snap.items():
        if size > MAX_TEXT or private(rel):
            continue
        if used + size > MAX_BASELINE:
            break
        text = read_text(Path(root, rel))
        if text is not None:
            out[rel] = text
            used += size
    return out


def collect(root: str | Path, before: Snapshot, after: Snapshot, texts: dict[str, str]) -> dict:
    """Compare two snapshots. Returns {added, modified, deleted, text}; `text` is what Claude reads."""
    added = sorted(set(after) - set(before))
    deleted = sorted(set(before) - set(after))
    modified = sorted(p for p in after if p in before and after[p] != before[p])
    lines = ["Files changed in the working folder since this step began (observed by the harness):"]
    if not (added or modified or deleted):
        lines.append("NONE. No file was added, modified or deleted.")
    listed = [("added", p) for p in added] + [("modified", p) for p in modified] + [("deleted", p) for p in deleted]
    for what, p in listed[:MAX_LISTED]:
        lines.append(f"- {what}: {p}" + (f" ({after[p][0]} bytes)" if p in after else ""))
    if len(listed) > MAX_LISTED:
        lines.append(f"- ... and {len(listed) - MAX_LISTED} more")
    if len(before) >= MAX_FILES or len(after) >= MAX_FILES:
        lines.append(f"(The folder has more than {MAX_FILES} files, so this list may be incomplete.)")
    lines.append(f"(Not looked at: {', '.join(sorted(SKIP_DIRS))}.)")

    unshown, shown = [], []
    for p in added + modified:
        body = None if private(p) else read_text(Path(root, p))
        if body is None:
            unshown.append(p)
            continue
        if p in before and p in texts:
            diff = "\n".join(difflib.unified_diff(texts[p].splitlines(), body.splitlines(), "before", "after", lineterm=""))
            head, body = f"--- diff of {p}", diff or "(only whitespace at line ends or the timestamp changed)"
        else:
            head = f"--- content of {p}"
        shown.append((head, body))
    cap = _share([len(body) for _, body in shown])
    for head, body in shown:
        if len(body) > cap:
            body = body[:cap] + f"\n[cut: {len(body) - cap} more characters]"
        lines += ["", head, body]
    if unshown:
        lines += ["", "Content not shown (binary, private or too large): " + ", ".join(unshown[:MAX_LISTED])]
    return {"added": added, "modified": modified, "deleted": deleted, "text": "\n".join(lines)}


# Files that decide whether a verify command passes: tests, their data and the settings of test tools.
_TEST_DIRS = {"test", "tests", "testing", "spec", "specs", "__tests__", "__snapshots__", "fixtures", "testdata"}
_TEST_FILES = ("test_*", "*_test.*", "*.test.*", "*.spec.*", "*_spec.*", "*tests.*", "*test.java", "*test.kt", "*test.cs", "test.*",
               "tests.*", "conftest.py", "pytest.ini", "tox.ini", "noxfile.py", "setup.cfg", "pyproject.toml", "package.json",
               "makefile", "*.mk", "justfile", "cmakelists.txt", "jest.config.*", "vitest.config.*", "playwright.config.*",
               "karma.conf.*", ".mocharc*", "sitecustomize.py")


def judges(files: list[str], command: str) -> list[str]:
    """Those of `files` that have a say in whether the verify command passes. Whoever changed one of
    them has marked their own work. Errs on the side of naming too many."""
    named = command.replace("\\", "/").lower()
    out = []
    for f in files:
        *dirs, name = f.lower().split("/")
        if _TEST_DIRS & set(dirs) or any(fnmatch.fnmatch(name, p) for p in _TEST_FILES) \
                or re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", named) \
                or (name.endswith(".py") and re.search(rf"-m\s+([\w.]+\.)?{re.escape(name[:-3])}(?![\w-])", named)):
            out.append(f)
    return out


def _share(sizes: list[int]) -> int:
    """The most characters any one file may use so that all of them fit in TOTAL. What small files
    leave over goes to the big ones."""
    left = TOTAL
    for i, size in enumerate(sorted(sizes)):
        cap = left // (len(sizes) - i)
        if size > cap:
            return min(PER_FILE, cap)
        left -= size
    return PER_FILE


def whole(root: str | Path, changed: list[str], wanted: list[str]) -> tuple[list[str], str]:
    """The files Claude asked to read in full: (names, text). Only files this step changed, never private ones."""
    names, lines, left = [], [], ON_REQUEST
    for p in dict.fromkeys(w.strip().replace("\\", "/") for w in wanted):
        body = read_text(Path(root, p)) if p in changed and not private(p) else None
        if body is None or left <= 0:
            continue
        if len(body) > left:
            body = body[:left] + f"\n[cut: {len(body) - left} more characters]"
        left -= len(body)
        names.append(p)
        lines += ["", f"--- whole content of {p}", body]
    return names, "\n".join(["Files you asked to see in full:", *lines]) if names else ""


def decode(raw: bytes) -> str:
    """Output of a program: UTF-8, or else the system code page (cmd.exe's own messages on Windows)."""
    for enc in ("utf-8", locale.getencoding()):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("utf-8", "replace")


async def run_command(command: str, cwd: str | Path, timeout: float) -> tuple[int | None, str]:
    """Run a shell command. Returns (exit code, output); the code is None if it timed out.

    `{python}` in the command stands for the harness's own interpreter."""
    py = subprocess.list2cmdline([sys.executable]) if os.name == "nt" else shlex.quote(sys.executable)
    # On Windows a Python program writing to a pipe uses the system code page, so printing a character
    # outside it (a check mark, say) would crash the program and look like a failed check.
    env = {"PYTHONIOENCODING": "utf-8", **os.environ}
    proc = await asyncio.create_subprocess_shell(
        command.replace("{python}", py), cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **NEW_GROUP,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        await kill_tree(proc)
        return None, f"timed out after {timeout:g}s"
    except BaseException:
        await kill_tree(proc)
        raise
    return proc.returncode, decode(out)


async def kill_tree(proc) -> None:
    """Stop a process and whatever it started. On Windows `claude` is a .cmd that starts node, and
    a verify command is a shell, so ending only the direct child would leave the real work running."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        pass
