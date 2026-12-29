"""When a Claude usage limit is over, so a paused task can carry on by itself.

Claude Code names the time in its message: "You've hit your session limit · resets 3:45pm",
"You've hit your weekly limit · resets Mon 12:00am". Times are local unless a time zone follows.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MARGIN = timedelta(minutes=2)       # start a little after the reset
JUST_PAST = timedelta(minutes=30)   # a reset this recent is the one meant, not tomorrow's
AGAIN = timedelta(minutes=10)       # still refused right after the reset: wait this long

# Claude errors where trying again in a few seconds can't help
NO_RETRY = re.compile(r"usage limit|limit reached|hit your .*limit|not logged in|invalid api key|authentication|oauth|/login|declined",
                      re.IGNORECASE)

_LIMIT = re.compile(r"limit", re.IGNORECASE)
_RESETS = re.compile(
    r"\bresets?(?:\s+at)?\s+"
    r"(?:(?P<weekday>mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+(?:at\s+)?"
    r"|(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>am|pm)\b"
    r"(?:\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+\-0-9]+)*)\))?", re.IGNORECASE)
_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def resume_at(error: str, now: float) -> float | None:
    """The moment to try again, or None if this isn't a limit with a known end."""
    m = _RESETS.search(error)
    if not m or not _LIMIT.search(error) or not 1 <= int(m["hour"]) <= 12 or int(m["minute"] or 0) > 59:
        return None
    here = datetime.fromtimestamp(now).astimezone()
    if m["zone"]:
        try:
            here = datetime.fromtimestamp(now, ZoneInfo(m["zone"]))
        except (KeyError, ValueError, OSError):  # unknown zone: take it as local
            pass
    hour = int(m["hour"]) % 12 + (12 if m["half"].lower() == "pm" else 0)
    at = here.replace(hour=hour, minute=int(m["minute"] or 0), second=0, microsecond=0)
    if m["weekday"]:
        at += timedelta(days=(_DAYS.index(m["weekday"].lower()) - here.weekday()) % 7)
        step = timedelta(days=7)
    elif m["month"]:
        try:
            at = at.replace(month=_MONTHS.index(m["month"].lower()) + 1, day=int(m["day"]))
            if at < here - timedelta(days=180):  # "resets Jan 2", said in December
                at = at.replace(year=at.year + 1)
        except ValueError:
            return None
        step = None
    else:
        step = timedelta(days=1)
    if at + JUST_PAST < here:
        if step is None:
            return None
        at += step
    return max(at + MARGIN, here + (AGAIN if at <= here else MARGIN)).timestamp()
