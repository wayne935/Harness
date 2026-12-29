"""Folders on this computer, for the dashboard's folder chooser.

A web page can't learn the path of a folder picked in the browser's own dialog, so the
dashboard asks the harness what is there. Only names of folders are listed, never files.
"""

from __future__ import annotations

import os
import re
import stat
import string
from pathlib import Path

from .config import clean_path

MAX_LISTED = 1000


class FolderError(ValueError):
    """The folder can't be listed or created. The message says why."""


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith((".", "$")):
        return True
    attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)  # Windows only
    return bool(attrs & (getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0) | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0)))


def drives() -> list[str]:
    """C:\\, D:\\ ... on Windows; the root elsewhere."""
    if os.name != "nt":
        return ["/"]
    return [f"{c}:\\" for c in string.ascii_uppercase if os.path.isdir(f"{c}:\\")]


def listing(path: str = "") -> dict:
    """The folders inside `path` (your home folder if empty): {path, parent, folders: [{name, path}], ...}."""
    here = clean_path(path) if path.strip() else str(Path.home())
    if not os.path.isdir(here):
        raise FolderError(f"Working directory does not exist: {here}")
    found = []
    try:
        with os.scandir(here) as entries:
            for e in entries:
                try:
                    if e.is_dir() and not _hidden(e):
                        found.append({"name": e.name, "path": os.path.join(here, e.name)})
                except OSError:  # a broken link, or a folder that isn't ours to look at
                    continue
    except OSError as e:
        raise FolderError(f"This folder can't be opened: {e.strerror or e}")
    found.sort(key=lambda f: f["name"].casefold())
    parent = os.path.dirname(here)
    return {"path": here, "parent": parent if parent != here else None, "folders": found[:MAX_LISTED],
            "more": max(0, len(found) - MAX_LISTED), "home": str(Path.home()), "drives": drives()}


def create(parent: str, name: str) -> str:
    """Make a new folder inside `parent` and return its path."""
    name, parent = name.strip(), clean_path(parent)
    if not name or name in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name.endswith("."):
        raise FolderError("This name can't be used for a folder.")
    if not os.path.isdir(parent):
        raise FolderError(f"Working directory does not exist: {parent}")
    path = os.path.join(parent, name)
    try:
        os.mkdir(path)
    except FileExistsError:
        raise FolderError("There is already a folder or file with this name.")
    except OSError as e:
        raise FolderError(f"The folder couldn't be created: {e.strerror or e}")
    return path
