"""Briefing: what each side is told before it works, so nobody starts blind.

Claude has no tools and remembers nothing between calls, and Antigravity starts every step in a
new session. What they know is what the harness hands them:

  - overview():  the files in the working folder, its rules, goals and trade-offs, for Claude's plans
  - handover():  what earlier steps found and which files they touched, for the next plan
  - criteria():  what the work will be judged by, for Antigravity
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .checks import MAX_FILES, snapshot
from .evidence import MAX_TEXT, private, read_text
from .store import Store

MAX_LISTED = 200          # files named in an overview
RULES = 20_000            # characters of each rules file; the user is told when one is longer
GOALS = 10_000            # ...and of each document on goals and trade-offs
README = 3_000
RESULT = 2_000            # characters of one earlier step's result
REPORT = 4_000            # ...and of Antigravity's own report on it
HANDOVER = 16_000         # characters of reports in all; the latest steps come first
FILES = 30                # changed files named per earlier step

# Antigravity loads the first four by itself; Claude only knows them if we show them.
RULE_FILES = ("AGENTS.md", "GEMINI.md", ".agents/AGENTS.md", ".agents/GEMINI.md", "CLAUDE.md")
# What the project is for, and how to choose when two ways would do. Looked for in docs/ and at the top.
GOAL_FILES = tuple(f"{d}{n}.md" for n in ("project-goals", "goals", "design-principles", "principles", "decisions") for d in ("docs/", ""))
_WHAT = {"rules": "Project rules the work must follow", "readme": "About the project",
         "goals": "The project's goals and trade-offs. Let them decide between ways that would both work"}


@dataclass
class Document:
    path: str
    kind: str    # rules | goals | readme
    text: str    # empty if the file is too big to read
    size: int    # characters, or bytes if it is too big to read
    limit: int

    @property
    def cut(self) -> bool:
        return self.size > min(self.limit, len(self.text))


def clip(text: str, limit: int) -> str:
    """The start and end of a long text: conclusions tend to be at the end."""
    if len(text) <= limit:
        return text
    return f"{text[: limit // 2]}\n[... {len(text) - limit} characters left out ...]\n{text[-(limit - limit // 2):]}"


def documents(cwd: str | Path, snap: dict | None = None) -> list[Document]:
    """The project's own words about itself: rules, goals and README, each text once."""
    names = {p.lower(): p for p in (snapshot(cwd) if snap is None else snap)}
    out: list[Document] = []
    for kind, wanted, limit in [("rules", r, RULES) for r in RULE_FILES] + [("goals", g, GOALS) for g in GOAL_FILES] \
            + [("readme", "README.md", README)]:
        p = names.get(wanted.lower())
        if not p or private(p):
            continue
        body = read_text(Path(cwd, p))
        if body is None and (size := _too_big(Path(cwd, p))):
            out.append(Document(p, kind, "", size, limit))
        elif body and body.strip() and body.strip() not in [d.text for d in out]:  # often the same rules under two names
            out.append(Document(p, kind, body.strip(), len(body.strip()), limit))
    return out


def _too_big(path: Path) -> int:
    try:
        size = 0 if path.is_symlink() else path.stat().st_size
    except OSError:
        return 0
    return size if size > MAX_TEXT else 0


def reading(docs: list[Document]) -> list[dict]:
    """The `briefing` event: which documents Claude was shown, and how much of each. A README is only an introduction,
    so shortening one is normal and not worth a warning."""
    return [{"path": d.path, "kind": d.kind, "size": d.size, "shown": min(d.limit, len(d.text)), "cut": d.cut}
            for d in docs if d.kind != "readme"]


def cut_files(events: list[dict]) -> list[dict]:
    """Rules and goals Claude saw only a part of in this task."""
    return [f for e in events if e["phase"] == "briefing" for f in e["payload"]["files"] if f["cut"]]


def overview(cwd: str | Path | None, seen: list[Document] | None = None) -> str:
    """The working folder as Claude should know it before planning. Empty without a folder.
    The documents it shows are added to `seen`."""
    if not cwd:
        return ""
    snap = snapshot(cwd)
    if not snap:
        return "WORKING FOLDER: it is empty (or holds only folders the harness skips, such as .git)."
    files = sorted(snap, key=lambda p: (p.count("/"), p))  # top level first
    more = "+" if len(files) >= MAX_FILES else ""
    lines = [f"WORKING FOLDER ({len(files)}{more} files, sizes in bytes). You see names here, not contents; the executor "
             "can open every file, so have it read what the work depends on:"]
    lines += [f"- {p} ({snap[p][0]})" for p in files[:MAX_LISTED]]
    rest = Counter(p.split("/")[0] + "/" if "/" in p else "(top level)" for p in files[MAX_LISTED:])
    if rest:
        lines.append("- not listed: " + ", ".join(f"{n} more in {d}" for d, n in rest.most_common(20)))
    docs = documents(cwd, snap)
    if seen is not None:
        seen += docs
    for d in docs:
        lines += ["", f"{_WHAT[d.kind]}, from {d.path}:"]
        if d.cut and d.kind != "readme":
            lines.append("(You see only a part of this file. Have the executor read all of it before it starts.)")
        lines.append(clip(d.text, d.limit) if d.text else "(too large to show)")
    return "\n".join(lines)


def _step(store: Store, task_id: str, node: dict) -> tuple[str, list[str]]:
    """Antigravity's last report for a step, and the files the step (with its sub-steps) changed."""
    nodes = store.nodes(task_id)
    inside = {node["id"]}
    for n in nodes:  # parents come before their children
        if n["parent_id"] in inside:
            inside.add(n["id"])
    report, changed = "", {}
    for e in store.events(task_id):
        if e["node_id"] not in inside:
            continue
        p = e["payload"]
        if e["phase"] == "probe_result" and e["node_id"] == node["id"] and not p["is_error"]:
            report = p["output"].split("\n---\n[agy-bridge]")[0].strip()
        elif e["phase"] == "evidence":  # each one covers its step from the beginning
            changed[e["node_id"]] = [f"{f} ({what})" for what in ("added", "modified", "deleted") for f in p[what]]
    return report, list(dict.fromkeys(f for files in changed.values() for f in files))


def handover(store: Store, task_id: str, parent_id: str, children: list) -> str:
    """Earlier sub-goals of `parent_id`, for planning the next one: result, changed files and report."""
    nodes = [n for n in store.nodes(task_id) if n["parent_id"] == parent_id and n["kind"] != "repair"]
    left, parts = HANDOVER, []
    for c, node in reversed(list(zip(children, nodes))):
        report, files = _step(store, task_id, node)
        lines = [f"### {'passed' if c.passed else 'FAILED'}: {c.goal}", clip(c.result, RESULT)]
        if files:
            more = f" and {len(files) - FILES} more" if len(files) > FILES else ""
            lines.append(f"Files changed: {', '.join(files[:FILES])}{more}")
        if report and report != c.result.strip():
            if left >= 500:
                report = clip(report, min(REPORT, left))
                left -= len(report)
                lines.append(f"The executor's own report:\n{report}")
            else:
                lines.append("(The executor's own report is left out for length.)")
        parts.append("\n".join(lines))
    return "\n\n".join(reversed(parts))


def criteria(items: list[str]) -> str:
    """The success criteria as Antigravity reads them, after its instructions. Empty if there are none."""
    items = [i.strip() for i in items if i.strip()]
    return "\n\nThe result will be checked against these criteria:\n" + "\n".join(f"- {i}" for i in items) if items else ""
