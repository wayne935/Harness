"""Checking the fields of a command. Every checker returns the cleaned value or raises Invalid."""

import re
from datetime import datetime


class CommandError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def invalid(message: str) -> CommandError:
    return CommandError("invalid", message)


MAX_QTY = 1_000_000


def ident(v):
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", v):
        raise invalid(f"not a valid id: {v!r}")
    return v


def encodable(v: str) -> bool:
    """False for text with half of a surrogate pair, which JSON allows but UTF-8 can't store."""
    try:
        v.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def text(v):
    if not isinstance(v, str) or not v.strip() or not encodable(v):
        raise invalid("text must not be empty")
    return v.strip()


def qty(v):
    if type(v) is not int or not 1 <= v <= MAX_QTY:
        raise invalid(f"not a valid quantity: {v!r}")
    return v


def delta(v):
    if type(v) is not int or v == 0 or abs(v) > MAX_QTY:
        raise invalid(f"not a valid change: {v!r}")
    return v


def money(v):
    """Text like "12.5" to cents."""
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]+(\.[0-9]{1,2})?", v):
        raise invalid(f"not a valid amount: {v!r}")
    whole, _, frac = v.partition(".")
    cents = int(whole) * 100 + int((frac + "00")[:2])
    if not 0 < cents <= 100_000_000:
        raise invalid("amount must be more than 0 and at most 1000000")
    return cents


def timestamp(v):
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", v):
        raise invalid(f"not a valid time: {v!r}")
    try:
        datetime.fromisoformat(v)
    except ValueError:
        raise invalid(f"not a valid time: {v!r}") from None
    return v


def role(v):
    if v not in ("clerk", "manager"):
        raise invalid(f"not a role: {v!r}")
    return v


def lines(v):
    if not isinstance(v, list) or not v:
        raise invalid("an order needs at least one line")
    out = []
    for line in v:
        if not isinstance(line, dict) or set(line) != {"sku", "qty"}:
            raise invalid("each line needs exactly sku and qty")
        out.append((ident(line["sku"]), qty(line["qty"])))
    if len({sku for sku, _ in out}) != len(out):
        raise invalid("a sku appears twice")
    return out


def show_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"
