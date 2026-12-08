"""When a room is in use, and what that says about its heating.

A room's occupancy is a week of spans the owner entered: for each weekday
(0 = Monday .. 6 = Sunday) up to ``MAX_SPANS`` ``(start, end)`` pairs in
minutes of the day, ``0 <= start < end <= 1440``, not overlapping.

Two kinds of findings come out of it, both advice only (nothing here changes
a schedule or a target):

- from the last week of hourly history rows (``history_findings``):
  ``heated_while_empty`` (heating at times the room is not in use, beyond the
  warm-up before each use) and ``cold_on_arrival`` (the room was well under
  its target when its use began, on several days);
- from the room's stored weekly schedule (``schedule_findings``):
  ``schedule_outside_use`` (comfort-level time frames outside use and its
  warm-up) and ``use_without_heating`` (in use with no time frame at all).

The comfort level is whatever the schedule asks for while the room is in
use; a time frame more than ``SETBACK_GAP`` below it is a setback and is not
counted as heating an empty room.

Pure logic: no clock and no I/O. The caller passes "now" and a function that
turns epoch seconds into local time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .domain import MIN_TEMP

DAY_MINUTES = 1440
WEEK_MINUTES = 7 * DAY_MINUTES
MAX_SPANS = 6  # per day, like the schedule's time frames
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

WINDOW_DAYS = 7  # history looked at
DEFAULT_LEAD = 60  # minutes of warm-up allowed when the room has no model
MAX_LEAD = 240  # a longer warm-up is not allowed for: it would excuse everything
EMPTY_MIN_HOURS = 2.0  # heated_while_empty: less than this a week is not worth saying
ARRIVAL_MARGIN = 1.0  # C under target that counts as cold when use begins
ARRIVAL_MIN_DAYS = 3
SETBACK_GAP = 1  # C below the comfort level a time frame may be and still count as comfort
SCHEDULE_MIN_STRETCH = 15  # minutes: shorter stretches are not listed
SCHEDULE_MIN_WASTE = 60  # minutes a week before schedule_outside_use is said
SCHEDULE_MIN_UNHEATED = 30  # minutes a week before use_without_heating is said
MAX_LISTED = 3  # stretches named in one finding
_HOUR = 3600

Span = tuple[int, int]
Week = dict[int, list[Span]]
LocalTime = Callable[[float], datetime]


@dataclass(frozen=True)
class Finding:
    kind: str  # heated_while_empty | cold_on_arrival | schedule_outside_use | use_without_heating
    severity: str  # "warn" | "info"
    title: str
    detail: str
    hours: float | None = None  # per week
    kwh: float | None = None  # heated_while_empty, with watts
    cost: float | None = None  # heated_while_empty, with watts and a price
    days: int | None = None  # cold_on_arrival


def validate_spans(spans) -> list[Span]:
    """Return the spans sorted by start, or raise ValueError: too many, not
    whole minutes of one day, empty or backwards, or overlapping (touching is
    fine)."""
    spans = list(spans)
    if len(spans) > MAX_SPANS:
        raise ValueError(f"a day can hold at most {MAX_SPANS} times")
    clean: list[Span] = []
    for span in spans:
        if not (isinstance(span, (list, tuple)) and len(span) == 2 and all(type(v) is int for v in span)):
            raise ValueError("a time needs a start and an end in whole minutes")
        start, end = span
        if not (0 <= start < end <= DAY_MINUTES):
            raise ValueError(f"invalid times: start={start} end={end}")
        clean.append((start, end))
    clean.sort()
    for prev, nxt in zip(clean, clean[1:]):
        if nxt[0] < prev[1]:
            raise ValueError("times overlap")
    return clean


def validate_day(day) -> int:
    if type(day) is not int or not 0 <= day <= 6:
        raise ValueError(f"invalid weekday: {day!r}")
    return day


def _minute_flags(week: Week) -> list[bool]:
    """One flag per minute of the week (Monday 00:00 first): in use or not."""
    flags = [False] * WEEK_MINUTES
    for day, spans in week.items():
        for start, end in spans:
            base = day * DAY_MINUTES
            flags[base + start : base + end] = [True] * (end - start)
    return flags


def _with_lead(in_use: list[bool], lead: int) -> list[bool]:
    """In use, or within ``lead`` minutes before a use begins (the warm-up).
    The week wraps: Sunday night warms up for Monday morning."""
    allowed = list(in_use)
    for minute in range(WEEK_MINUTES):
        if in_use[minute] and not in_use[minute - 1]:
            for back in range(1, lead + 1):
                allowed[(minute - back) % WEEK_MINUTES] = True
    return allowed


def clamp_lead(minutes) -> int:
    """A warm-up allowance in whole minutes, 0..MAX_LEAD; DEFAULT_LEAD for
    anything that is not a real number."""
    if type(minutes) not in (int, float) or minutes != minutes:
        return DEFAULT_LEAD
    return int(max(0, min(MAX_LEAD, minutes)))


def _week_minute(moment: datetime) -> int:
    return moment.weekday() * DAY_MINUTES + moment.hour * 60 + moment.minute


def history_findings(
    week: Week,
    hourly_rows: list[dict],
    lead_minutes: int,
    watts: float | None,
    price: float | None,
    *,
    now: float,
    local_time: LocalTime,
    lead_known: bool = True,
) -> list[Finding]:
    """Findings from the hourly rows of the last seven days before ``now``
    (as ``HistoryStore.hourly_series``; ``heat_seconds`` is the heating in
    that hour). No spans entered: nothing."""
    in_use = _minute_flags(week)
    if not any(in_use):
        return []
    lead = clamp_lead(lead_minutes)
    allowed = _with_lead(in_use, lead)
    since = now - WINDOW_DAYS * 24 * _HOUR
    rows = [r for r in hourly_rows if since <= r["hour"] <= now]
    found = [
        _cold_on_arrival(in_use, rows, lead, lead_known, local_time),
        _heated_while_empty(allowed, rows, lead, watts, price, local_time),
    ]
    return [f for f in found if f is not None]


def _heated_while_empty(allowed, rows, lead, watts, price, local_time) -> Finding | None:
    empty = total = 0.0
    for row in rows:
        seconds = row.get("heat_seconds") or 0.0
        if not _number(seconds) or seconds <= 0:
            continue
        first = _week_minute(local_time(row["hour"]))
        covered = sum(allowed[(first + m) % WEEK_MINUTES] for m in range(60))
        total += seconds
        empty += seconds * (60 - covered) / 60
    hours = empty / _HOUR
    if hours < EMPTY_MIN_HOURS:
        return None
    share = round(100 * empty / total)
    detail = (
        f"About {_hours_text(hours)} hours of heating in the last 7 days ({share}% of this room's heating) "
        "came at times the room is not in use"
    )
    if lead:
        detail += f", allowing {lead} minutes to warm up before each use"
    kwh = cost = None
    if _number(watts) and watts > 0:
        kwh = round(hours * watts / 1000.0, 1)
        detail += f": about {kwh:g} kWh"
        if _number(price) and price > 0:
            cost = round(kwh * price, 2)
            detail += f", about {cost:.2f}"
    detail += ". A lower target at those times would save most of it."
    return Finding(
        kind="heated_while_empty",
        severity="warn",
        title="Heated while empty",
        detail=detail,
        hours=round(hours, 1),
        kwh=kwh,
        cost=cost,
    )


def _cold_on_arrival(in_use, rows, lead, lead_known, local_time) -> Finding | None:
    cold_days = set()
    for row in rows:
        target, temp = row.get("setpoint_avg"), row.get("current_avg")
        if not (_number(target) and _number(temp)) or target < MIN_TEMP:
            continue
        moment = local_time(row["hour"])
        first = _week_minute(moment)
        # A use that begins in the first half of this hour, or the last half
        # of the one before: this hour is the room as its user found it.
        begins = any(
            in_use[m % WEEK_MINUTES] and not in_use[(m - 1) % WEEK_MINUTES] for m in range(first - 29, first + 31)
        )
        if begins and temp < target - ARRIVAL_MARGIN:
            cold_days.add(moment.date())
    if len(cold_days) < ARRIVAL_MIN_DAYS:
        return None
    days = min(len(cold_days), WINDOW_DAYS)  # seven days back from midday touch eight dates
    detail = (
        f"On {days} of the last 7 days the room was more than {ARRIVAL_MARGIN:g} C under its target "
        "when its use began. "
    )
    detail += f"Start heating about {lead} minutes before then." if lead_known else "Start heating earlier."
    return Finding(
        kind="cold_on_arrival",
        severity="warn",
        title="Cold when its use begins",
        detail=detail,
        days=days,
    )


def schedule_findings(week: Week, schedule: dict[int, list[tuple[int, int, int]]], lead_minutes: int) -> list[Finding]:
    """Findings from the stored weekly schedule: ``schedule`` maps a weekday
    to ``(target, start, end)`` time frames. Call it only for a schedule that
    is running. No spans or no time frames: nothing."""
    in_use = _minute_flags(week)
    targets = [0] * WEEK_MINUTES
    for day, blocks in schedule.items():
        for target, start, end in blocks:
            base = day * DAY_MINUTES
            targets[base + start : base + end] = [target] * (end - start)
    if not any(in_use) or not any(targets):
        return []
    lead = clamp_lead(lead_minutes)
    allowed = _with_lead(in_use, lead)
    used_targets = [t for t, used in zip(targets, in_use) if used and t]
    comfort = max(used_targets) if used_targets else max(targets)
    waste = [t >= comfort - SETBACK_GAP and t > 0 and not ok for t, ok in zip(targets, allowed)]
    unheated = [used and not t for t, used in zip(targets, in_use)]

    found = []
    stretches, minutes = _stretches(waste)
    if minutes >= SCHEDULE_MIN_WASTE:
        found.append(Finding(
            kind="schedule_outside_use",
            severity="warn",
            title="The schedule heats an empty room",
            detail=f"The schedule heats for about {_hours_text(minutes / 60)} hours a week when the room is "
            f"not in use: {_listed(stretches)}."
            + (f" That already allows {lead} minutes to warm up before each use." if lead else ""),
            hours=round(minutes / 60, 1),
        ))
    stretches, minutes = _stretches(unheated)
    if minutes >= SCHEDULE_MIN_UNHEATED:
        found.append(Finding(
            kind="use_without_heating",
            severity="info",
            title="In use with no heating scheduled",
            detail=f"The room is in use but the schedule has no time frame then: {_listed(stretches)}.",
            hours=round(minutes / 60, 1),
        ))
    return found


def _stretches(flags: list[bool]) -> tuple[list[tuple[int, int, list[int]]], int]:
    """Runs of set minutes, cut at midnight, as (start, end, days) with the
    days that share a run together, biggest weekly total first; and the total
    minutes in them. A run counts when it is long enough as a whole: one
    across midnight is measured before it is cut."""
    flags = _long_runs(flags)
    by_span: dict[Span, list[int]] = {}
    for day in range(7):
        base, minute = day * DAY_MINUTES, 0
        while minute < DAY_MINUTES:
            if not flags[base + minute]:
                minute += 1
                continue
            start = minute
            while minute < DAY_MINUTES and flags[base + minute]:
                minute += 1
            by_span.setdefault((start, minute), []).append(day)
    runs = [(start, end, days) for (start, end), days in by_span.items()]
    runs.sort(key=lambda r: (-(r[1] - r[0]) * len(r[2]), r[2][0], r[0]))
    return runs, sum((end - start) * len(days) for start, end, days in runs)


def _long_runs(flags: list[bool]) -> list[bool]:
    """``flags`` with every run shorter than SCHEDULE_MIN_STRETCH cleared.
    The week is a circle: a run may pass Sunday midnight."""
    if all(flags):
        return list(flags)
    kept = [False] * WEEK_MINUTES
    origin = flags.index(False)  # no run crosses this point
    start = None
    for step in range(1, WEEK_MINUTES + 1):
        minute = (origin + step) % WEEK_MINUTES
        if flags[minute] and start is None:
            start = step
        elif not flags[minute] and start is not None:
            if step - start >= SCHEDULE_MIN_STRETCH:
                for inside in range(start, step):
                    kept[(origin + inside) % WEEK_MINUTES] = True
            start = None
    return kept


def _listed(runs: list[tuple[int, int, list[int]]]) -> str:
    parts = [f"{days_text(days)} {_hhmm(start)} to {_hhmm(end)}" for start, end, days in runs[:MAX_LISTED]]
    more = len(runs) - MAX_LISTED
    if more > 0:
        parts.append(f"and {more} more")
    return "; ".join(parts)


def days_text(days: list[int]) -> str:
    """"Mon to Fri", "Sat, Sun", "every day": weekday indexes as words."""
    days = sorted(set(days))
    if len(days) == 7:
        return "every day"
    groups: list[list[int]] = []
    for day in days:
        if groups and day == groups[-1][-1] + 1:
            groups[-1].append(day)
        else:
            groups.append([day])
    parts = []
    for group in groups:
        if len(group) >= 3:
            parts.append(f"{DAY_NAMES[group[0]]} to {DAY_NAMES[group[-1]]}")
        else:
            parts.extend(DAY_NAMES[d] for d in group)
    return ", ".join(parts)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _hours_text(hours: float) -> str:
    return f"{hours:.0f}" if hours >= 10 else f"{hours:.1f}".rstrip("0").rstrip(".")


def _number(value) -> bool:
    """A real, finite number (not a bool)."""
    return type(value) in (int, float) and value == value and abs(value) != float("inf")
