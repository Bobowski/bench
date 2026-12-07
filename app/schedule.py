"""Times for timers: a five-field cron line in local time, or a one-off follow-up.

`next_time("30 8 * * 1-5", now)` is the next weekday at 08:30. A follow-up is `in 2h`,
`at 2026-12-08 09:00`, or `tomorrow 9:00`. Times are stored as local ISO text, minute precision.
"""

import re
from datetime import datetime, timedelta

FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))
ALIASES = {
    "@hourly": "0 * * * *",
    "@daily": "0 9 * * *",
    "@weekdays": "0 9 * * 1-5",
    "@weekly": "0 9 * * 1",
}


class ScheduleError(ValueError):
    """The text is not a cron line or a follow-up time."""


def _field(text: str, lo: int, hi: int, name: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            if not raw_step.isdecimal() or int(raw_step) == 0:
                raise ScheduleError(f"bad step in the {name} field: {text}")
            step = int(raw_step)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            if not (a.isdecimal() and b.isdecimal()):
                raise ScheduleError(f"bad range in the {name} field: {text}")
            start, end = int(a), int(b)
        elif part.isdecimal():
            start = end = int(part)
        else:
            raise ScheduleError(f"bad {name} field: {text}")
        if not (lo <= start <= hi and lo <= end <= hi and start <= end):
            raise ScheduleError(f"{name} out of range {lo}-{hi}: {text}")
        values.update(range(start, end + 1, step))
    return {v % 7 for v in values} if name == "weekday" else values


def parse_cron(line: str) -> list[set[int]]:
    line = ALIASES.get(line.strip(), line.strip())
    parts = line.split()
    if len(parts) != 5:
        raise ScheduleError(
            f"a cron line has five fields (minute hour day month weekday): {line!r}"
        )
    return [_field(p, lo, hi, name) for p, (name, lo, hi) in zip(parts, FIELDS)]


def next_time(line: str, after: datetime) -> datetime:
    """The first minute after `after` that matches the cron line (weekday 0 = Sunday)."""
    minutes, hours, days, months, weekdays = parse_cron(line)
    any_day = days == set(range(1, 32))
    any_weekday = weekdays == set(range(0, 7))
    t = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        weekday = (t.weekday() + 1) % 7
        day_ok = (
            (t.day in days and weekday in weekdays)
            if any_day or any_weekday
            else (t.day in days or weekday in weekdays)
        )
        if t.month in months and day_ok and t.hour in hours and t.minute in minutes:
            return t
        if t.month not in months or not day_ok:
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
        elif t.hour not in hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
        else:
            t += timedelta(minutes=1)
    raise ScheduleError(f"the cron line never matches: {line!r}")


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def parse_when(text: str, now: datetime) -> datetime:
    """A follow-up time: `in 90m`, `in 2h`, `in 3d`, `at 2026-12-08 09:00`, `tomorrow 9:00`,
    `today 17:00` (tomorrow when that has passed), `monday 9:00` (the next Monday)."""
    try:
        return _when(text.strip().lower(), now)
    except ScheduleError:
        raise
    except (ValueError, OverflowError) as e:  # 'tomorrow 25:00', '2026-13-01 09:00'
        raise ScheduleError(f"not a time: {text!r} ({e})") from e


def _when(text: str, now: datetime) -> datetime:
    if m := re.fullmatch(r"today(?:\s+(\d{1,2}):(\d{2}))?", text):
        hour, minute = (int(m[1]), int(m[2])) if m[1] else (17, 0)
        t = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    if m := re.fullmatch(rf"({'|'.join(WEEKDAYS)})(?:\s+(\d{{1,2}}):(\d{{2}}))?", text):
        hour, minute = (int(m[2]), int(m[3])) if m[2] else (9, 0)
        ahead = (WEEKDAYS.index(m[1]) - now.weekday()) % 7 or 7
        return (now + timedelta(days=ahead)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
    if m := re.fullmatch(r"in\s+(\d+)\s*(m|min|h|d)", text):
        unit = {"m": "minutes", "min": "minutes", "h": "hours", "d": "days"}[m[2]]
        return (now + timedelta(**{unit: int(m[1])})).replace(second=0, microsecond=0)
    if m := re.fullmatch(r"tomorrow(?:\s+(\d{1,2}):(\d{2}))?", text):
        hour, minute = (int(m[1]), int(m[2])) if m[1] else (9, 0)
        return (now + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if m := re.fullmatch(r"(?:at\s+)?(\d{4}-\d{2}-\d{2})[ t](\d{1,2}):(\d{2})", text):
        return datetime.fromisoformat(f"{m[1]}T{int(m[2]):02d}:{m[3]}")
    raise ScheduleError(f"not a time: {text!r} (use 'in 2h', 'tomorrow 9:00', '2026-12-08 09:00')")


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M")


DAYS = ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays")
PRESETS = (
    ("cron:30 8 * * 1-5", "Weekdays 08:30"),
    ("cron:0 9 * * *", "Every day 09:00"),
    ("cron:0 9 * * 1", "Mondays 09:00"),
    ("cron:0 * * * *", "Every hour"),
    ("cron:*/30 9-17 * * 1-5", "Every 30 min, weekdays 09-18"),
    ("when:in 1h", "Once, in 1 hour"),
    ("when:tomorrow 9:00", "Once, tomorrow 09:00"),
    ("custom", "Custom…"),
)


def describe(line: str) -> str:
    """A cron line in words when it is a common shape; else the line itself."""
    line = ALIASES.get(line.strip(), line.strip())
    parts = line.split()
    if len(parts) != 5:
        return line
    minute, hour, day, month, weekday = parts
    if minute.isdecimal() and hour == "*" and day == month == weekday == "*":
        return "Every hour" if minute == "0" else f"Every hour at :{int(minute):02d}"
    if minute.startswith("*/") and hour == day == month == weekday == "*":
        return f"Every {minute[2:]} min"
    if not (minute.isdecimal() and hour.isdecimal() and day == "*" and month == "*"):
        return line
    clock = f"{int(hour):02d}:{int(minute):02d}"
    if weekday == "*":
        return f"Every day {clock}"
    if weekday == "1-5":
        return f"Weekdays {clock}"
    if weekday in ("0,6", "6,0"):
        return f"Weekends {clock}"
    if weekday.isdecimal() and int(weekday) <= 7:
        return f"{DAYS[int(weekday) % 7]} {clock}"
    return line
