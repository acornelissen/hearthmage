"""Flag heating patterns that cost money without helping.

Works on one zone's hourly history rows (``HistoryStore`` ``temp_hourly``:
hour, n, current_avg, current_min, current_max, setpoint_avg, heat_seconds),
oldest first. The radiators do not report consumption, so this only looks at
what the room did against its target.

Patterns, over the last ``WINDOW_DAYS`` days:

- never_reached: the room stayed well under its target for hours, on several
  days, and did not get there before the target changed (a slow warm-up that
  gets there does not count, nor does a stretch still going on at the newest
  hour: it may yet get there)
- overnight_heating: the room sat below its target for a good while between
  00:00 and 05:00 (so the radiator was heating)
- idle_target: the target sat far below the room for a week (information only)
- long_hold: a warm target was held for most of a day, on several days

``waste.py`` already catches heating nobody asked for; this does not.

Pure logic: no clock, no environment. The caller passes "now" and a function
that turns an hour's epoch seconds into local time (``datetime.fromtimestamp``
in the app). Hours are compared in epoch seconds, so a DST change never makes
two hours look adjacent or apart wrongly; only the day and "overnight" labels
use local time.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from .domain import MIN_TEMP

HOUR = 3600
WINDOW_DAYS = 14  # how far back to look

# never_reached: a target the room never got near (radiator too small, window
# open, or an unrealistic target)
SHORT_MARGIN = 1.0  # C the hour's peak must stay under the target
SHORT_STRETCH_HOURS = 3  # consecutive hours like that
SHORT_MIN_DAYS = 3

# overnight_heating: heat before dawn is rarely needed
NIGHT_START_HOUR = 0  # local, inclusive
NIGHT_END_HOUR = 5  # local, exclusive
NIGHT_MIN_SECONDS = HOUR  # more than this per night counts
NIGHT_MIN_NIGHTS = 3

# idle_target: the target is so low it has done nothing
IDLE_MARGIN = 2.0  # C the target sits under the room's coldest point
IDLE_MIN_DAYS = 7
IDLE_MIN_HOURS = 12  # hours of data for a finished day to count

# long_hold: a warm target held all day is a candidate for a schedule
HOLD_MIN_TARGET = 15.0
HOLD_BAND = 0.5  # C the room must be within of the target
HOLD_MIN_HOURS = 10
HOLD_MIN_DAYS = 3
_SAME_TARGET = 0.01  # C: hourly averages this close are the same target

_SEVERITY_ORDER = {"warn": 0, "info": 1}


@dataclass(frozen=True)
class Pattern:
    kind: str  # never_reached | overnight_heating | idle_target | long_hold
    severity: str  # "warn" | "info"
    title: str
    detail: str
    days: int  # how many days (or nights) showed it
    dates: tuple[str, ...]  # those days as local ISO dates, oldest first
    shortfall: float | None = None  # C under target (never_reached)
    hours: float | None = None  # average hours per day (overnight, long_hold)


LocalTime = Callable[[float], datetime]


def find_patterns(
    rows: list[dict], now: float, local_time: LocalTime
) -> list[Pattern]:
    """Return the patterns found in one zone's hourly rows, warn first.

    ``now`` is epoch seconds. Only whole hours that ended within the last
    ``WINDOW_DAYS`` days are used, so the hour in progress never counts.
    """
    usable = _window(rows, now)
    found = [
        _never_reached(usable, now, local_time),
        _overnight_heating(usable, local_time),
        _idle_target(usable, now, local_time),
        _long_hold(usable, local_time),
    ]
    out = [p for p in found if p is not None]
    out.sort(key=lambda p: (_SEVERITY_ORDER[p.severity], p.kind))
    return out


def _window(rows: list[dict], now: float) -> list[dict]:
    """Rows with data, finished, inside the window, sorted by hour."""
    start = now - WINDOW_DAYS * 86400
    keep = [
        r
        for r in rows
        if r.get("n")
        and r.get("hour") is not None
        and r["hour"] >= start
        and r["hour"] + HOUR <= now
    ]
    return sorted(keep, key=lambda r: r["hour"])


def _day(row: dict, local_time: LocalTime) -> date:
    return local_time(row["hour"]).date()


def _is_target(row: dict) -> bool:
    """The row has a target that means "heat", not "off"."""
    s = row.get("setpoint_avg")
    return s is not None and s >= MIN_TEMP


def _iso(days: list[date]) -> tuple[str, ...]:
    return tuple(d.isoformat() for d in sorted(days))


def _runs(rows: list[dict], fits) -> list[list[dict]]:
    """Runs of consecutive hours (exactly one hour apart) where fits(row)."""
    runs: list[list[dict]] = []
    run: list[dict] = []
    for r in rows:
        if fits(r) and (not run or r["hour"] - run[-1]["hour"] == HOUR):
            run.append(r)
            continue
        if run:
            runs.append(run)
        run = [r] if fits(r) else []
    if run:
        runs.append(run)
    return runs


def _never_reached(rows: list[dict], now: float, local_time: LocalTime) -> Pattern | None:
    def far_below(r: dict) -> bool:
        return (
            _is_target(r)
            and r.get("current_max") is not None
            and r["current_max"] < r["setpoint_avg"] - SHORT_MARGIN
        )

    by_hour = {r["hour"]: r for r in rows}

    def reached_later(run: list[dict]) -> bool:
        """The room got within the margin before its target changed or the
        log broke off: a slow warm-up, not a shortfall."""
        target = run[-1]["setpoint_avg"]
        hour = run[-1]["hour"] + HOUR
        while (r := by_hour.get(hour)) is not None:
            if not _is_target(r) or abs(r["setpoint_avg"] - target) > _SAME_TARGET:
                return False
            if r.get("current_max") is not None and r["current_max"] >= target - SHORT_MARGIN:
                return True
            hour += HOUR
        return False

    days: set[date] = set()
    gaps: list[float] = []
    for run in _runs(rows, far_below):
        if run[-1]["hour"] + 2 * HOUR > now:
            continue  # runs into the hour in progress: wait for it to end
        if len(run) < SHORT_STRETCH_HOURS or reached_later(run):
            continue
        days.add(_day(run[0], local_time))
        gaps += [r["setpoint_avg"] - r["current_max"] for r in run]
    if len(days) < SHORT_MIN_DAYS:
        return None
    shortfall = round(sum(gaps) / len(gaps), 1)
    return Pattern(
        kind="never_reached",
        severity="warn",
        title="Room does not reach its target",
        detail=(
            f"On {len(days)} days the room stayed about {shortfall} C below "
            f"its target for {SHORT_STRETCH_HOURS} hours or more. The radiator "
            "may be too small, a window may be open, or the target may be "
            "too high."
        ),
        days=len(days),
        dates=_iso(list(days)),
        shortfall=shortfall,
    )


def _overnight_heating(rows: list[dict], local_time: LocalTime) -> Pattern | None:
    seconds: dict[date, float] = defaultdict(float)
    for r in rows:
        local = local_time(r["hour"])
        if not NIGHT_START_HOUR <= local.hour < NIGHT_END_HOUR:
            continue
        if r.get("setpoint_avg") is not None and not _is_target(r):
            continue  # target off: nothing was asked for
        seconds[local.date()] += r.get("heat_seconds") or 0
    nights = {d: s for d, s in seconds.items() if s > NIGHT_MIN_SECONDS}
    if len(nights) < NIGHT_MIN_NIGHTS:
        return None
    avg_hours = round(sum(nights.values()) / len(nights) / HOUR, 1)
    return Pattern(
        kind="overnight_heating",
        severity="warn",
        title="Heating runs overnight",
        detail=(
            f"On {len(nights)} nights the room was below its target for about "
            f"{avg_hours} hours between midnight and 5 am. A lower night "
            "target could save energy."
        ),
        days=len(nights),
        dates=_iso(list(nights)),
        hours=avg_hours,
    )


def _idle_target(
    rows: list[dict], now: float, local_time: LocalTime
) -> Pattern | None:
    by_day: dict[date, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[_day(r, local_time)].append(r)

    def idle_hour(r: dict) -> bool:
        return (
            _is_target(r)
            and r.get("current_min") is not None
            and r["setpoint_avg"] <= r["current_min"] - IDLE_MARGIN
        )

    today = local_time(now).date()
    day = today
    if today not in by_day:
        day = today - timedelta(days=1)  # nothing yet today: start from yesterday
    run: list[date] = []
    while day in by_day:
        hours = by_day[day]
        if not all(idle_hour(r) for r in hours):
            break
        if day != today and len(hours) < IDLE_MIN_HOURS:
            break
        run.append(day)
        day -= timedelta(days=1)
    if len(run) < IDLE_MIN_DAYS:
        return None
    return Pattern(
        kind="idle_target",
        severity="info",
        title="Target has not been needed",
        detail=(
            f"For {len(run)} days the room stayed at least {IDLE_MARGIN:g} C "
            "warmer than its target, so the radiator has not had to heat."
        ),
        days=len(run),
        dates=_iso(run),
    )


def _long_hold(rows: list[dict], local_time: LocalTime) -> Pattern | None:
    def holding(r: dict) -> bool:
        return (
            r["setpoint_avg"] is not None
            and r["setpoint_avg"] >= HOLD_MIN_TARGET
            and r.get("current_avg") is not None
            and abs(r["current_avg"] - r["setpoint_avg"]) <= HOLD_BAND
        )

    # A run stops at a change of target, a gap, or midnight (local).
    longest: dict[date, int] = {}
    run: list[dict] = []

    def close() -> None:
        if run:
            d = _day(run[0], local_time)
            longest[d] = max(longest.get(d, 0), len(run))
        run.clear()

    for r in rows:
        if not holding(r):
            close()
            continue
        if run and (
            r["hour"] - run[-1]["hour"] != HOUR
            or abs(r["setpoint_avg"] - run[-1]["setpoint_avg"]) > _SAME_TARGET
            or _day(r, local_time) != _day(run[0], local_time)
        ):
            close()
        run.append(r)
    close()

    days = {d: n for d, n in longest.items() if n >= HOLD_MIN_HOURS}
    if len(days) < HOLD_MIN_DAYS:
        return None
    avg_hours = round(sum(days.values()) / len(days), 1)
    return Pattern(
        kind="long_hold",
        severity="info",
        title="Warm target held for most of the day",
        detail=(
            f"On {len(days)} days the same warm target was held for about "
            f"{avg_hours} hours. A schedule with a lower setting while you "
            "are out or asleep could save energy."
        ),
        days=len(days),
        dates=_iso(list(days)),
        hours=avg_hours,
    )
