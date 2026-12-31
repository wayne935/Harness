"""Settings the dashboard can change.

They are written to harness.toml, so `harness run`, Claude Desktop and the dashboard all use the
same ones and there is no second place to look. Only the lines that change are touched: comments
and everything else stay. A setting given by an environment variable wins over the file, so the
dashboard shows it as fixed instead of pretending to change it.

`agy_bridge_command` and `claude_command` are not here on purpose: they are programs the harness
starts, and a web page should not be able to choose those.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .config import Settings

EFFORTS = ("low", "medium", "high", "xhigh", "max")
EDITABLE = ("model", "effort", "agy_model", "learn", "check_sources", "restore_points", "direct_first", "tryout")
SWITCHES = ("learn", "check_sources", "restore_points", "direct_first", "tryout")


class PreferenceError(ValueError):
    """The setting can't be saved. The message says why."""


def config_path(settings: Settings) -> Path:
    return settings.config_file or Path(os.environ.get("HARNESS_CONFIG", "harness.toml")).resolve()


def locked(settings: Settings) -> dict[str, str]:
    """Settings fixed by an environment variable: {setting: variable}."""
    return {attr: env for attr, env, _, _ in settings._FIELDS if attr in EDITABLE and os.environ.get(env)}


def current(settings: Settings) -> dict:
    return {**{k: getattr(settings, k) for k in EDITABLE}, "backend": settings.backend, "efforts": EFFORTS,
            "agy_configured": bool(settings.agy_command), "file": str(config_path(settings)), "locked": locked(settings)}


def _valid(name: str, value):
    if name in SWITCHES:
        if isinstance(value, bool):
            return value
    elif name == "effort":
        if value in EFFORTS:
            return value
    elif name == "agy_model":
        value = (value or "").strip()
        if len(value) <= 100 and value.isprintable() and not value.startswith("-"):
            return value
    elif name == "model":  # goes on the claude command line
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,99}", value.strip()):
            return value.strip()
    raise PreferenceError(f"This value can't be used for {name}.")


_TABLE = re.compile(r"^\s*\[{1,2}[^\[\]=,]+\]{1,2}\s*(#.*)?$")


def with_setting(text: str, key: str, value) -> str:
    """TOML text with one top-level setting changed, or added if it isn't there."""
    line = f"{key} = {json.dumps(value, ensure_ascii=False)}"  # JSON strings and booleans are valid TOML
    lines = text.splitlines()
    top = next((i for i, x in enumerate(lines) if _TABLE.match(x)), len(lines))
    simple = re.compile(rf"""^\s*{re.escape(key)}\s*=\s*(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\s#"']+)(\s*(?:\#.*)?)$""")
    for i in range(top):
        if m := simple.match(lines[i]):
            lines[i] = line + m[1]
            return "\n".join(lines) + "\n"
    # next to its commented-out example, if the file still has it
    at = next((i + 1 for i in range(top) if re.match(rf"^\s*#\s*{re.escape(key)}\s*=", lines[i])), top)
    lines.insert(at, line)
    return "\n".join(lines) + "\n"


def save(settings: Settings, changes: dict) -> None:
    """Write the changes to harness.toml and use them from now on. All of them, or none."""
    changes = {k: _valid(k, v) for k, v in changes.items()}
    fixed = locked(settings)
    for k in changes:
        if k in fixed:
            raise PreferenceError(f"{k} is set by the environment variable {fixed[k]}, which wins over harness.toml.")
    path = config_path(settings)
    try:
        text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        before = tomllib.loads(text)
        for k, v in changes.items():
            text = with_setting(text, k, v)
        if tomllib.loads(text) != {**before, **changes}:
            raise ValueError("unexpected layout")
    except ValueError as e:  # includes TOMLDecodeError
        raise PreferenceError(f"harness.toml couldn't be changed safely ({e}). Edit it by hand: {path}")
    except OSError as e:
        raise PreferenceError(f"harness.toml couldn't be read: {e.strerror or e}")
    temp = path.with_name(path.name + ".new")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    except OSError as e:
        temp.unlink(missing_ok=True)
        raise PreferenceError(f"harness.toml couldn't be saved: {e.strerror or e}")
    settings.config_file = path
    for k, v in changes.items():
        setattr(settings, k, (v or None) if k == "agy_model" else v)


def agy_models() -> list[str]:
    """The models Antigravity offers this account, from `agy models`. Empty if it can't be asked."""
    exe = shutil.which(os.environ.get("AGY_PATH") or "agy")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "models"], capture_output=True, stdin=subprocess.DEVNULL, timeout=30,
                           encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_models(r.stdout) if r.returncode == 0 else []


def parse_models(output: str) -> list[str]:
    """One model per line, as a name or as id<TAB>name. Read the way agy-bridge reads it, which checks names against it."""
    lines = [re.sub(r"\s*\(current\)$", "", x.strip()) for x in output.splitlines()]
    lines = [x for x in lines if x]
    if any("\t" in x for x in lines):  # then lines without a tab are headings
        lines = [" ".join(x.split("\t")[1:]).strip() for x in lines if "\t" in x]
    return list(dict.fromkeys(x for x in lines if x))
