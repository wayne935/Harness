"""The rules every command follows (docs/RULES.md): checking, keys, dry runs, time, audit, batches."""

import json

from . import fields as f
from .fields import CommandError, invalid

COMMANDS = {}
COMMON = {"op", "at", "by", "key", "dry_run"}


class Command:
    def __init__(self, fn, changes, manager, required, optional):
        self.fn, self.changes, self.manager = fn, changes, manager
        self.required, self.optional = required, optional

    def clean(self, args: dict) -> dict:
        unknown = set(args) - set(self.required) - set(self.optional)
        missing = set(self.required) - set(args)
        if unknown or missing:
            raise invalid(f"unknown fields {sorted(unknown)}, missing fields {sorted(missing)}")
        checks = {**self.required, **self.optional}
        return {name: checks[name](value) for name, value in args.items()}


def command(op, *, changes=True, manager=False, optional=None, **required):
    """Register a command. `required` and `optional` map field names to checkers from fields.py.

    A command that changes data returns (result, audit ref); a query returns just its result."""
    def add(fn):
        COMMANDS[op] = Command(fn, changes, manager, required, optional or {})
        return fn
    return add


class Context:
    """What a command function gets: the database, and who runs it when."""

    def __init__(self, db, at, by):
        self.db, self.at, self.by = db, at, by

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def run(self, sql, *args):
        self.db.execute(sql, args)

    def next_seq(self, table):
        return self.one(f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {table}")[0]


def execute(db, request) -> dict:
    """Run one command and return its response. Never raises for bad input."""
    db.execute("BEGIN IMMEDIATE")
    try:
        result, keep = _execute(db, request)
        db.execute("COMMIT" if keep else "ROLLBACK")
        return {"ok": True, "result": result}
    except CommandError as e:
        db.execute("ROLLBACK")
        error = {"code": e.code, "message": e.message}
        if hasattr(e, "index"):
            error["index"] = e.index
        return {"ok": False, "error": error}
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _execute(db, request):
    if not isinstance(request, dict):
        raise invalid("a command must be a JSON object")
    op = request.get("op")
    if not isinstance(op, str):
        raise invalid("op is missing")
    ctx = Context(db, f.timestamp(request.get("at")), f.ident(request.get("by")))
    dry_run, key = request.get("dry_run", False), request.get("key")
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be true or false")
    if "key" in request and not (isinstance(key, str) and 1 <= len(key) <= 80 and f.encodable(key)):
        raise invalid("key must be text of 1 to 80 characters")
    args = {k: v for k, v in request.items() if k not in COMMON}

    if op == "batch":
        commands = _batch_commands(args)
        changes, manager = True, False
    elif op in COMMANDS:
        cmd = COMMANDS[op]
        clean = cmd.clean(args)
        changes, manager = cmd.changes, cmd.manager
    else:
        raise CommandError("unknown_op", f"no command {op!r}")
    _allow(ctx, manager)

    if not changes:
        return cmd.fn(ctx, **clean), False

    content = json.dumps({k: v for k, v in request.items() if k != "dry_run"}, sort_keys=True)
    if key is not None:
        seen = ctx.one("SELECT request, result FROM keys WHERE key = ?", key)
        if seen:
            if seen["request"] != content:
                raise CommandError("key_conflict", f"key {key!r} was used for something else")
            return json.loads(seen["result"]), False
    last = ctx.one("SELECT value FROM meta WHERE key = 'last_at'")
    if last and ctx.at < last["value"]:
        raise CommandError("time_conflict", f"at is before the last change ({last['value']})")

    if op == "batch":
        result = {"results": [_inner(ctx, i, c) for i, c in enumerate(commands)]}
    else:
        result = _change(ctx, op, cmd, clean)
    ctx.run("INSERT OR REPLACE INTO meta VALUES ('last_at', ?)", ctx.at)
    if key is not None:
        ctx.run("INSERT INTO keys VALUES (?, ?, ?)", key, content, json.dumps(result))
    return result, not dry_run


def _change(ctx, op, cmd, clean):
    result, ref = cmd.fn(ctx, **clean)
    ctx.run("INSERT INTO audit VALUES (?, ?, ?, ?, ?)", ctx.next_seq("audit"), ctx.at, ctx.by, op, ref)
    return result


def _batch_commands(args) -> list:
    commands = args.get("commands")
    if set(args) != {"commands"} or not isinstance(commands, list) or not commands:
        raise invalid("batch needs a list of commands")
    for c in commands:
        if not isinstance(c, dict) or not isinstance(c.get("op"), str) or c["op"] == "batch" or set(c) & (COMMON - {"op"}):
            raise invalid("not allowed inside a batch")
    return commands


def _inner(ctx, index, request):
    try:
        cmd = COMMANDS.get(request["op"])
        if not cmd:
            raise CommandError("unknown_op", f"no command {request['op']!r}")
        clean = cmd.clean({k: v for k, v in request.items() if k != "op"})
        _allow(ctx, cmd.manager)
        return _change(ctx, request["op"], cmd, clean) if cmd.changes else cmd.fn(ctx, **clean)
    except CommandError as e:
        e.index = index
        raise


def _allow(ctx, manager: bool) -> None:
    user = ctx.one("SELECT role FROM users WHERE name = ?", ctx.by)
    if not user or (manager and user["role"] != "manager"):
        raise CommandError("forbidden", f"{ctx.by} may not do this")
