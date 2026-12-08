"""Money-saving advice for one room, from its thermal model and the last
week of hourly rows.

Three kinds of advice (``Advice.kind``):

- ``degree_lower``: what holding the room one degree lower would save per week.
  A log shorter than the week is scaled up to one; under ``MIN_LOG_DAYS`` of
  log there is too little to go on and this item is left out.
- ``preheat``: how long the room needs to warm from its coldest unheated level
  of the week to its usual target, so a schedule starts that long before it
  is needed and the room is warm in time on a cold morning too.
- ``preheat_struggles``: given in its place, without minutes, when full power
  tops out less than ``PREHEAT_MIN_HEADROOM`` above the target on the coldest
  night: the warm-up time is then hours long and swings with any model error.
- ``coast``: how long the room stays within 1 C of its target once heating
  stops, so heating can stop that long before the room is vacated. Left out
  when the room's usual unheated level sits within ``COAST_MIN_MARGIN`` of
  that 1 C drop, where the figure is too sensitive to mean anything.

A room whose model has confidence ``"none"`` gets no advice. A ``"rough"``
model gives advice with ``rough=True`` so the page can say "roughly".

Pure logic: no clock and no I/O. ``now`` comes from the caller, prices are
per kWh in the owner's own unit and the cost numbers carry no currency.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from .domain import MIN_TEMP
from .thermal import (
    HOLD_BAND,
    RoomModel,
    coast_minutes,
    covered_seconds,
    heating_hours,
    hold_cost_per_degree,
    hourly_baselines,
    preheat_minutes,
)

WINDOW_DAYS = 7
MIN_LOG_DAYS = 3  # degree_lower needs this much logged time in the window
COAST_DROP = 1.0  # C: "within 1 C of the target"
# Coast is left out unless the usual baseline sits at least this far under
# target - COAST_DROP. Closer, tau*ln((T-b)/(T-1-b)) swings by hours for a
# few tenths of a degree in the week's baseline; at this margin it is at
# most tau*ln(2) and moves about tau/2 per degree.
COAST_MIN_MARGIN = 1.0
# Preheat minutes are given only when full power can hold the room at least
# this far above the target from its coldest baseline. Closer, the time
# tau*ln((c-from)/(c-to)) moves by hours per degree of error in the ceiling c.
PREHEAT_MIN_HEADROOM = 2.0
MINUTE_STEP = 5  # minutes are rounded to this
_HOUR = 3600


@dataclass(frozen=True)
class Advice:
    kind: str  # "degree_lower" | "preheat" | "preheat_struggles" | "coast"
    title: str
    detail: str
    rough: bool
    target: float  # the room's usual held target, C (to 0.5)
    minutes: int | None = None  # preheat and coast
    kwh_per_week: float | None = None  # degree_lower, with watts
    cost_per_week: float | None = None  # degree_lower, with watts and a price
    percent: int | None = None  # degree_lower: share of the room's heating

    def to_dict(self) -> dict:
        return asdict(self)


def room_advice(
    model: RoomModel,
    hourly_rows: list[dict],
    watts: float | None,
    price: float | None,
    outdoor: dict | None = None,
    *,
    now: float,
) -> list[Advice]:
    """Advice for one room from the rows of the last seven days before
    ``now`` (hourly rows as ``HistoryStore.hourly_series``, oldest first).
    ``watts`` is the rated power, ``price`` the unit price per kWh; either
    may be None. Items that cannot be worked out are left out."""
    if model.confidence == "none":
        return []
    since = now - WINDOW_DAYS * 24 * _HOUR
    rows = [r for r in hourly_rows if since <= r["hour"] <= now]
    if not rows:
        return []
    baselines = hourly_baselines(model, rows, outdoor)
    held = [(r, b) for r, b in zip(rows, baselines) if b is not None and _is_held(r)]
    known = [b for b in baselines if b is not None]
    if not held or not known:
        return []
    target = _round_to(_median([r["setpoint_avg"] for r, _ in held]), 0.5)
    usual_baseline = _median(known)
    rough = model.confidence == "rough"

    items = [
        _degree_lower(model, rows, held, outdoor, target, watts, price, rough),
        _preheat(model, target, min(known), rough),
        _coast(model, target, usual_baseline, rough),
    ]
    return [item for item in items if item is not None]


def _is_held(row: dict) -> bool:
    """The room sat at its target all hour (the element was holding it)."""
    target, temp = row.get("setpoint_avg"), row.get("current_avg")
    if target is None or temp is None or target < MIN_TEMP:
        return False
    low = row.get("current_min")
    low = temp if low is None else low
    return low >= target - HOLD_BAND and temp <= target + HOLD_BAND


def _degree_lower(model, rows, held, outdoor, target, watts, price, rough) -> Advice | None:
    # The log may cover less than the week (the app is new, or it or the hub
    # was down): scale what it does cover up to a week, if there is enough.
    logged = sum(covered_seconds(row) for row in rows)
    week = WINDOW_DAYS * 24 * _HOUR
    if logged < MIN_LOG_DAYS * 24 * _HOUR:
        return None
    # Duty saved by one degree less, summed over the logged time the room was held.
    saved_seconds = 0.0
    for row, baseline in held:
        per_degree = hold_cost_per_degree(model, row["setpoint_avg"], baseline)
        if per_degree is not None:
            saved_seconds += per_degree * covered_seconds(row)
    if not _ok(saved_seconds) or saved_seconds <= 0:
        return None
    week_seconds = saved_seconds * week / logged

    kwh = cost = percent = None
    if _ok(watts) and watts > 0:
        kwh = round(week_seconds / _HOUR * watts / 1000.0, 1)
        if kwh <= 0:
            return None
        if _ok(price):
            cost = round(kwh * price, 2)
    else:
        total = sum(h["seconds"] for h in heating_hours(model, rows, outdoor))
        if not _ok(total) or total <= 0:
            return None
        percent = round(100.0 * min(1.0, saved_seconds / total))
        if percent <= 0:
            return None

    if kwh is not None:
        detail = f"One degree lower than {target:g} C saves about {kwh:g} kWh a week"
        detail += f", about {cost:g}." if cost is not None else "."
    else:
        detail = f"One degree lower than {target:g} C cuts this room's heating by about {percent}%."
    return Advice(
        kind="degree_lower",
        title="Turn it down one degree",
        detail=detail,
        rough=rough,
        target=target,
        kwh_per_week=kwh,
        cost_per_week=cost,
        percent=percent,
    )


def _preheat(model, target, baseline, rough) -> Advice | None:
    rise = model.full_power_rise
    if rise is not None and target > baseline and baseline + rise - target < PREHEAT_MIN_HEADROOM:
        return Advice(
            kind="preheat_struggles",
            title="Slow to warm on cold nights",
            detail=f"On the coldest nights this week the room could barely reach {target:g} C at full power. "
            "Letting it cool right down overnight means a very long warm-up; a higher night setting "
            "may serve better.",
            rough=rough,
            target=target,
        )
    minutes = _round_minutes(preheat_minutes(model, baseline, target, baseline))
    if minutes is None or minutes <= 0:
        return None
    return Advice(
        kind="preheat",
        title="Start heating later",
        detail=f"From its coldest unheated level this week the room needs about {minutes} minutes to reach "
        f"{target:g} C. Start the schedule that long before the room is needed, not earlier.",
        rough=rough,
        target=target,
        minutes=minutes,
    )


def _coast(model, target, baseline, rough) -> Advice | None:
    if target - COAST_DROP - baseline < COAST_MIN_MARGIN:
        return None  # too sensitive to the baseline to be worth saying
    minutes = _round_minutes(coast_minutes(model, target, COAST_DROP, baseline))
    if minutes is None or minutes <= 0:
        return None
    return Advice(
        kind="coast",
        title="Stop heating earlier",
        detail=f"After heating stops the room stays within 1 C of {target:g} C for about {minutes} minutes. "
        "Stop heating that long before the room is empty.",
        rough=rough,
        target=target,
        minutes=minutes,
    )


def _ok(value) -> bool:
    """A real, finite, non-negative number (not a bool)."""
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _round_minutes(minutes: float | None) -> int | None:
    if not _ok(minutes):
        return None
    return int(round(minutes / MINUTE_STEP)) * MINUTE_STEP


def _round_to(value: float, step: float) -> float:
    return round(value / step) * step


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
