"""A per-room thermal model learned from logged temperatures.

The radiators are electric and thermostatic, and they do not report their
consumption, so the heat they use has to be estimated from how the room
behaves. Each room is treated as one lump of heat::

    dT/dt = a * u - (T - Tb) / tau

``T`` is the room temperature, ``u`` (0..1) the share of the time the element
is on, ``a`` (``warm_rate``) how fast full power would warm the room if it
lost no heat (C/h), ``tau`` (``tau_hours``) how quickly the room cools towards
``Tb``, and ``Tb`` (the baseline) the temperature the room settles at with no
heating. The baseline is not fixed: it follows the weather, the sun and the
rest of the house, so it is estimated per hour.

Holding a room at ``T`` needs a duty of ``(T - Tb) / (a * tau)``: the heat lost
at ``T`` over what full power gives. ``a * tau`` is how far above the baseline
full power can hold the room.

What is learned, and from what:

- ``tau`` from cool-downs: heating stops (the target drops below the room) and
  the room falls towards a level it never reaches; each cool-down is fitted
  with ``Tb + A * exp(-t / tau)`` and the median ``tau`` kept.
- the baseline from settled unheated periods: with no heating
  ``Tb = T + tau * dT/dt``. A rising room with a low target is the baseline
  rising (sun, weather, another room), never the element.
- ``warm_rate`` from warm-ups: the target sits well above the room, so the
  element runs at full power. The whole warm-up is fitted with ``tau`` and the
  baseline known, which makes ``warm_rate`` the gross gain (the net rise plus
  the loss at the temperature where it was measured). The real rooms warm
  fast for the first hour and slower after (air first, walls later); fitting
  the whole warm-up instead of its first slope keeps the hold duty and the
  preheat times from coming out too optimistic.

Pure logic: points and hourly rows in, numbers out.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass

from .domain import MIN_TEMP

ON_MARGIN = 0.5  # C: a room this far below its target has the element at full power
OFF_MARGIN = 0.5  # C: a room this far above its target has the element off
HOLD_BAND = 0.5  # C: a room this close to its target is being held there
SETTLE_HOURS = 3.0  # unheated this long before the room tells the baseline
SLOPE_HOURS = 0.5  # each side of a point, for the baseline's rate of change
BASELINE_WINDOW_HOURS = 6.0  # the baseline at a time is the median of samples this close
BASELINE_FAR_HOURS = 36.0  # ... or, failing that, this close
MAX_GAP_SECONDS = 30 * 60  # missing readings up to this long do not break an episode

MIN_WARM_RISE = 0.5  # C: a warm-up must show the room rising
MAX_WARM_HOURS = 8.0
MIN_COOL_HOURS = 2.0
MIN_COOL_DROP = 1.0  # C
MAX_COOL_HOURS = 12.0
COOL_REBOUND = 0.3  # C above the lowest point so far ends a cool-down (something else heats)
MAX_COOL_RMS = 0.2  # C: worse fits are not cool-downs

TAU_MIN, TAU_MAX = 0.5, 48.0  # hours
WARM_RATE_MIN, WARM_RATE_MAX = 0.1, 20.0  # C/h at full power
ROUGH_EPISODES = 3  # of each kind, for any model at all
GOOD_EPISODES = 6  # of each kind, for a "good" model
GOOD_SPREAD = 0.5  # interquartile range over median, at most, for "good"

CONFIDENCES = ("good", "rough", "none")
_MODEL_VERSION = 1
_HOUR = 3600
_TAU_GRID = [TAU_MIN * (TAU_MAX / TAU_MIN) ** (i / 79) for i in range(80)]


@dataclass(frozen=True)
class RoomModel:
    """What a room's history says about it. With confidence ``"none"`` the
    numbers may be missing or unreliable and the advice functions refuse."""

    warm_rate: float | None  # C/h at full power with the room at its baseline
    tau_hours: float | None
    confidence: str  # "good" | "rough" | "none"
    warm_episodes: int  # warm-ups used for warm_rate
    cool_episodes: int  # cool-downs used for tau_hours
    baseline: float | None  # median unheated baseline over the data, C
    outdoor_offset: float | None = None  # baseline = offset + gain * outdoor, when learned
    outdoor_gain: float | None = None

    @property
    def full_power_rise(self) -> float | None:
        """How far above its baseline full power can hold the room (C)."""
        if self.warm_rate is None or self.tau_hours is None:
            return None
        return self.warm_rate * self.tau_hours

    def to_dict(self) -> dict:
        data = asdict(self)
        data["version"] = _MODEL_VERSION
        return data

    @classmethod
    def from_dict(cls, data) -> RoomModel | None:
        """The model from ``to_dict`` output, or None for anything malformed
        (the cache file is untrusted)."""
        if not isinstance(data, dict) or data.get("version") != _MODEL_VERSION:
            return None
        confidence = data.get("confidence")
        if confidence not in CONFIDENCES:
            return None
        counts = [data.get("warm_episodes"), data.get("cool_episodes")]
        if not all(type(n) is int and 0 <= n <= 100_000 for n in counts):
            return None
        bounds = {
            "warm_rate": (WARM_RATE_MIN, WARM_RATE_MAX),
            "tau_hours": (TAU_MIN, TAU_MAX),
            "baseline": (-50.0, 50.0),
            "outdoor_offset": (-50.0, 50.0),
            "outdoor_gain": (0.0, 1.0),
        }
        values = {}
        for key, (low, high) in bounds.items():
            value = data.get(key)
            if value is not None:
                # The range check comes first: it refuses NaN, infinity and an
                # int too big for a float, which math.isfinite would raise on.
                if type(value) not in (int, float) or not low <= value <= high:
                    return None
                value = float(value)
            values[key] = value
        if confidence != "none" and (values["warm_rate"] is None or values["tau_hours"] is None):
            return None
        if (values["outdoor_offset"] is None) != (values["outdoor_gain"] is None):
            return None
        return cls(
            confidence=confidence,
            warm_episodes=counts[0],
            cool_episodes=counts[1],
            **values,
        )


NO_MODEL = RoomModel(None, None, "none", 0, 0, None)


# ---- fitting ------------------------------------------------------------


def fit_room(points, outdoor: dict | None = None) -> RoomModel:
    """Learn a room's model from ``points``: ``(ts, current, setpoint)``
    buckets at a fixed step (10 minutes, say), oldest first, gaps allowed;
    ``current`` or ``setpoint`` may be None. ``outdoor`` maps hour-start
    timestamps to the outdoor temperature (C); when it covers enough unheated
    time, the baseline is learned as ``offset + gain * outdoor``."""
    pts = [
        (float(ts), float(cur), None if sp is None else float(sp))
        for ts, cur, sp in points
        if cur is not None and math.isfinite(cur)
    ]
    pts.sort(key=lambda p: p[0])
    if len(pts) < 2:
        return NO_MODEL
    step = _median([b[0] - a[0] for a, b in zip(pts, pts[1:]) if b[0] > a[0]] or [0.0])
    if step <= 0:
        return NO_MODEL
    max_gap = max(1.5 * step, MAX_GAP_SECONDS)

    cools = _cool_downs(pts, max_gap)
    taus = [tau for tau, _, _ in cools]
    tau = _median(taus) if len(taus) >= ROUGH_EPISODES else None

    samples = _baseline_samples(
        [(ts, cur, _unheated(cur, sp)) for ts, cur, sp in pts], step, max_gap, tau
    )
    samples += [(ts, tb) for _, tb, ts in cools]
    samples.sort()
    times = [s[0] for s in samples]
    baseline = _median([tb for _, tb in samples]) if samples else None
    offset, gain = _outdoor_fit(samples, outdoor)

    def baseline_at(ts: float) -> float | None:
        out = _outdoor_at(outdoor, ts) if gain is not None else None
        if out is not None:
            return offset + gain * out
        return _nearby_median(times, samples, ts, baseline)

    rates = []
    if tau is not None:
        for episode in _warm_ups(pts, max_gap):
            tb = baseline_at(episode[0][0])
            if tb is not None:
                rate = _fit_warm_rate(episode, tau, tb)
                if rate is not None:
                    rates.append(rate)
    warm_rate = _median(rates) if len(rates) >= ROUGH_EPISODES else None

    if warm_rate is None or tau is None:
        confidence = "none"
    elif (
        min(len(rates), len(taus)) >= GOOD_EPISODES
        and _spread(rates) <= GOOD_SPREAD
        and _spread(taus) <= GOOD_SPREAD
    ):
        confidence = "good"
    else:
        confidence = "rough"
    return RoomModel(
        warm_rate=warm_rate,
        tau_hours=tau,
        confidence=confidence,
        warm_episodes=len(rates),
        cool_episodes=len(taus),
        baseline=baseline,
        outdoor_offset=offset,
        outdoor_gain=gain,
    )


def _full_power(cur: float, sp: float | None) -> bool:
    return sp is not None and sp >= MIN_TEMP and cur < sp - ON_MARGIN


def _unheated(cur: float, sp: float | None) -> bool:
    return sp is not None and (sp < MIN_TEMP or cur > sp + OFF_MARGIN)


def _runs(pts, max_gap: float, keep):
    """Maximal stretches of consecutive points (no gap) for which ``keep(i)``."""
    run = []
    for i, p in enumerate(pts):
        if run and p[0] - run[-1][0] > max_gap:
            yield run, i
            run = []
        if keep(i):
            run.append(p)
        elif run:
            yield run, i
            run = []
    if run:
        yield run, len(pts)


def _warm_ups(pts, max_gap: float):
    """Stretches at full power, without their first point (the element and
    the bucket average lag behind the switch-on)."""
    for run, _ in _runs(pts, max_gap, lambda i: _full_power(pts[i][1], pts[i][2])):
        run = run[1:]
        if len(run) < 4:
            continue
        run = [p for p in run if p[0] - run[0][0] <= MAX_WARM_HOURS * _HOUR]
        if max(p[1] for p in run) - run[0][1] >= MIN_WARM_RISE:
            yield run


def _fit_warm_rate(run, tau: float, tb: float) -> float | None:
    """The gross warm rate that best explains a warm-up from its first point,
    with ``tau`` and the baseline ``tb`` known (least squares, closed form)."""
    t0, temp0 = run[0][0], run[0][1]
    sxy = sxx = 0.0
    for ts, cur, _ in run[1:]:
        decay = math.exp(-(ts - t0) / _HOUR / tau)
        x = 1.0 - decay
        y = cur - tb - (temp0 - tb) * decay
        sxy += x * y
        sxx += x * x
    if sxx <= 0:
        return None
    rate = sxy / sxx / tau
    return rate if WARM_RATE_MIN <= rate <= WARM_RATE_MAX else None


def _cool_downs(pts, max_gap: float) -> list[tuple[float, float, float]]:
    """``(tau_hours, baseline, start_ts)`` for each clean cool-down: the
    element was plausibly on (room at or below its target), then the target
    dropped below the room and stayed there."""
    found = []
    i = 1
    while i < len(pts):
        prev, here = pts[i - 1], pts[i]
        heating_before = prev[2] is not None and prev[2] >= MIN_TEMP and prev[1] < prev[2] + OFF_MARGIN
        if not (heating_before and here[0] - prev[0] <= max_gap and _unheated(here[1], here[2])):
            i += 1
            continue
        run = [here]
        lowest = here[1]
        j = i + 1
        while j < len(pts):
            p = pts[j]
            if p[0] - run[-1][0] > max_gap or not _unheated(p[1], p[2]):
                break
            if p[0] - here[0] > MAX_COOL_HOURS * _HOUR:
                break
            if p[1] > lowest + COOL_REBOUND:
                break
            run.append(p)
            lowest = min(lowest, p[1])
            j += 1
        i = j
        run = run[1:]  # the element and the radiator body still give heat
        if len(run) < 2 or run[-1][0] - run[0][0] < MIN_COOL_HOURS * _HOUR:
            continue
        if run[0][1] - min(p[1] for p in run) < MIN_COOL_DROP:
            continue
        fit = _fit_decay(run)
        if fit is not None:
            found.append((fit[0], fit[1], run[0][0]))
    return found


def _fit_decay(run) -> tuple[float, float] | None:
    """Best ``(tau_hours, baseline)`` for ``T = Tb + A * exp(-t / tau)``:
    a grid over tau, with Tb and A by least squares at each step."""
    t0 = run[0][0]
    hours = [(p[0] - t0) / _HOUR for p in run]
    temps = [p[1] for p in run]
    n = len(run)
    mean_t = sum(temps) / n
    best = None
    for tau in _TAU_GRID:
        xs = [math.exp(-h / tau) for h in hours]
        mean_x = sum(xs) / n
        sxx = sum((x - mean_x) ** 2 for x in xs)
        if sxx <= 0:
            continue
        amp = sum((x - mean_x) * (t - mean_t) for x, t in zip(xs, temps)) / sxx
        tb = mean_t - amp * mean_x
        sse = sum((t - tb - amp * x) ** 2 for x, t in zip(xs, temps))
        if best is None or sse < best[0]:
            best = (sse, tau, tb, amp)
    if best is None:
        return None
    sse, tau, tb, amp = best
    duration = hours[-1]
    if tau in (_TAU_GRID[0], _TAU_GRID[-1]) or amp <= 0 or tb > min(temps):
        return None
    if tau > 3 * duration:  # barely curved: tau and the baseline trade off
        return None
    if math.sqrt(sse / n) > MAX_COOL_RMS:
        return None
    return tau, tb


# ---- baseline -------------------------------------------------------------


def _baseline_samples(series, step: float, max_gap: float, tau: float | None):
    """``(ts, baseline)`` from ``(ts, temp, unheated)`` points that have been
    unheated for ``SETTLE_HOURS``: ``T + tau * dT/dt`` (just ``T`` without
    a ``tau``)."""
    samples = []
    reach = max(1, round(SLOPE_HOURS * _HOUR / step))
    settled_since = None
    for i, (ts, temp, unheated) in enumerate(series):
        if not unheated:
            settled_since = None
            continue
        if settled_since is None or (i and ts - series[i - 1][0] > max_gap):
            settled_since = ts
        if ts - settled_since < SETTLE_HOURS * _HOUR:
            continue
        if tau is None:
            samples.append((ts, temp))
            continue
        lo, hi = i - reach, i + reach
        if lo < 0 or hi >= len(series):
            continue
        window = series[lo : hi + 1]
        if not all(p[2] for p in window):
            continue
        if any(b[0] - a[0] > max_gap for a, b in zip(window, window[1:])):
            continue
        slope = (window[-1][1] - window[0][1]) / ((window[-1][0] - window[0][0]) / _HOUR)
        samples.append((ts, temp + tau * slope))
    return samples


def _nearby_median(times: list[float], samples, ts: float, fallback: float | None) -> float | None:
    """Median baseline of the samples (sorted by time, ``times`` beside them)
    near ``ts``, else ``fallback``."""
    for reach in (BASELINE_WINDOW_HOURS, BASELINE_FAR_HOURS):
        lo = bisect_left(times, ts - reach * _HOUR)
        hi = bisect_right(times, ts + reach * _HOUR)
        if hi > lo:
            return _median([s[1] for s in samples[lo:hi]])
    return fallback


def _outdoor_fit(samples, outdoor: dict | None) -> tuple[float | None, float | None]:
    """``(offset, gain)`` of baseline on outdoor temperature, or Nones when
    the data cannot carry it (too few samples, too little outdoor range, or a
    gain outside 0..1)."""
    if not outdoor:
        return None, None
    pairs = []
    for ts, tb in samples:
        out = _outdoor_at(outdoor, ts)
        if out is not None:
            pairs.append((out, tb))
    if len(pairs) < 24:
        return None, None
    mean_x = sum(x for x, _ in pairs) / len(pairs)
    mean_y = sum(y for _, y in pairs) / len(pairs)
    sxx = sum((x - mean_x) ** 2 for x, _ in pairs)
    if sxx / len(pairs) < 1.0:  # under 1 C of outdoor spread
        return None, None
    gain = sum((x - mean_x) * (y - mean_y) for x, y in pairs) / sxx
    if not 0.0 <= gain <= 1.0:
        return None, None
    offset = mean_y - gain * mean_x
    if not -50.0 <= offset <= 50.0:
        return None, None
    return offset, gain


def _outdoor_at(outdoor: dict | None, ts: float) -> float | None:
    """The outdoor temperature for the hour holding ``ts``, if known."""
    if not outdoor:
        return None
    out = outdoor.get(int(ts // _HOUR) * _HOUR)
    if type(out) not in (int, float) or not math.isfinite(out):
        return None
    return float(out)


def hourly_baselines(model: RoomModel, rows: list[dict], outdoor: dict | None = None) -> list[float | None]:
    """The unheated baseline for each hourly row (oldest first; ``hour``,
    ``current_avg``, ``current_min``, ``setpoint_avg``, ``heat_seconds``),
    in the same order. Uses the outdoor temperature where the model learned
    how the room follows it, else the room's own settled unheated hours
    nearby, else the model's overall baseline (None if it has none)."""
    series = []
    for row in rows:
        temp = row.get("current_avg")
        if temp is None:
            continue
        sp = row.get("setpoint_avg")
        low = row.get("current_min", temp)
        unheated = (row.get("heat_seconds") or 0) == 0 and _unheated(low if low is not None else temp, sp)
        series.append((float(row["hour"]), float(temp), unheated))
    samples = _baseline_samples(series, _HOUR, 1.5 * _HOUR, model.tau_hours)
    times = [s[0] for s in samples]
    result = []
    for row in rows:
        out = _outdoor_at(outdoor, row["hour"]) if model.outdoor_gain is not None else None
        if out is not None:
            result.append(model.outdoor_offset + model.outdoor_gain * out)
        else:
            result.append(_nearby_median(times, samples, float(row["hour"]), model.baseline))
    return result


# ---- estimates and advice -----------------------------------------------


def hold_duty(model: RoomModel, target: float, baseline: float) -> float | None:
    """Share of the time (0..1) the element runs to hold the room at
    ``target`` with the baseline at ``baseline``; None without a model."""
    if model.confidence == "none" or model.full_power_rise is None:
        return None
    return min(1.0, max(0.0, (target - baseline) / model.full_power_rise))


def hold_cost_per_degree(model: RoomModel, target: float, baseline: float) -> float | None:
    """How much less duty (0..1) holding one degree below ``target`` needs."""
    high = hold_duty(model, target, baseline)
    if high is None:
        return None
    return high - hold_duty(model, target - 1.0, baseline)


def preheat_minutes(model: RoomModel, from_temp: float, to_temp: float, baseline: float) -> float | None:
    """Minutes at full power to warm the room from ``from_temp`` to
    ``to_temp``; None without a model or when full power cannot get there."""
    if model.confidence == "none" or model.full_power_rise is None:
        return None
    if to_temp <= from_temp:
        return 0.0
    ceiling = baseline + model.full_power_rise
    if to_temp >= ceiling:
        return None
    return 60.0 * model.tau_hours * math.log((ceiling - from_temp) / (ceiling - to_temp))


def coast_minutes(model: RoomModel, from_temp: float, drop: float, baseline: float) -> float | None:
    """Minutes after heating stops until the room has cooled by ``drop``
    degrees from ``from_temp``; None without a model or when the baseline
    is too high for it ever to get there."""
    if model.confidence == "none" or model.tau_hours is None:
        return None
    if drop <= 0:
        return 0.0
    if from_temp - drop <= baseline:
        return None
    return 60.0 * model.tau_hours * math.log((from_temp - baseline) / (from_temp - drop - baseline))


def covered_seconds(row: dict) -> float:
    """How much of an hourly row's hour the log covers (0..3600). Less than
    the hour for the hour in progress or when the app or hub was down; the
    whole hour for a row rolled up before this was recorded."""
    covered = row.get("covered_seconds")
    if covered is None:
        return float(_HOUR)
    return min(float(_HOUR), max(0.0, float(covered)))


GAP_MIN_COVERED = 3000.0  # s: an hour the log covers less than this has a gap


def gap_hours(rows: list[dict], since: float, now: float) -> int:
    """How many finished hours from ``since`` to ``now`` have missing readings
    (hourly rows, oldest first; rows before ``since`` are welcome): hours
    with no row at all, and rows the log covers for less than
    ``GAP_MIN_COVERED`` seconds. Heating in those hours is under-counted.
    Counting starts at ``since`` when the log is older than that, else at its
    first row. Hours with the target off do not count (nothing was heating);
    an hour with no row goes by the target of the row before it."""
    if not rows:
        return 0
    by_hour = {int(r["hour"] // _HOUR): r for r in rows}
    first = -(-int(since) // _HOUR)  # the first whole hour from ``since``
    earlier = [h for h in by_hour if h < first]
    last = max(earlier) if earlier else None  # the newest row so far
    if last is None:
        inside = [h for h in by_hour if h >= first]
        if not inside:
            return 0
        first = min(inside)
    count = 0
    for hour in range(first, int(now // _HOUR)):
        row = by_hour.get(hour)
        target = (row if row is not None else by_hour[last]).get("setpoint_avg")
        heating = target is None or target >= MIN_TEMP
        if row is None:
            count += heating
            continue
        last = hour
        covered = row.get("covered_seconds")
        if heating and covered is not None and covered < GAP_MIN_COVERED:
            count += 1
    return count


def estimate_hour_seconds(model: RoomModel, row: dict, baseline: float | None) -> float:
    """Equivalent full-power seconds the element ran in one hourly row.

    ``heat_seconds`` (time below target) counts at full power while the room
    warms up. An hour spent at its target is a hold: the model's hold duty
    over the logged part of the hour (``covered_seconds``) replaces
    ``heat_seconds`` there, since a room sitting at its target is below it
    about half the time whatever it costs to hold. A warm-up hour that
    reached the target adds the hold duty for the rest of the logged part.
    Time the log does not cover is not counted, as for ``heat_seconds``.
    Without a model, or without a baseline, it is just ``heat_seconds``.
    Always 0..3600.
    """
    heat = min(float(_HOUR), max(0.0, float(row.get("heat_seconds") or 0.0)))
    covered = covered_seconds(row)
    target = row.get("setpoint_avg")
    temp = row.get("current_avg")
    if baseline is None or target is None or temp is None or target < MIN_TEMP:
        return heat
    duty = hold_duty(model, temp, baseline)  # the loss is set by the room, not the target
    if duty is None:
        return heat
    low = row.get("current_min", temp)
    high = row.get("current_max", temp)
    low = temp if low is None else low
    high = temp if high is None else high
    if temp > target + HOLD_BAND:
        return heat  # cooling towards a lower target
    if low >= target - HOLD_BAND:
        return duty * covered  # held at the target all hour
    if high >= target - HOLD_BAND:
        return min(float(_HOUR), heat + duty * max(0.0, covered - heat))  # warmed up, then held
    return heat


def heating_hours(model: RoomModel, rows: list[dict], outdoor: dict | None = None) -> list[dict]:
    """``{"hour": hour, "seconds": s}`` per hourly row, in order: the
    equivalent full-power seconds the element ran (0..3600). Multiply by the
    rated watts for energy. With confidence ``"none"`` this is
    ``heat_seconds``."""
    if model.confidence == "none":
        baselines = [None] * len(rows)
    else:
        baselines = hourly_baselines(model, rows, outdoor)
    return [
        {"hour": row["hour"], "seconds": estimate_hour_seconds(model, row, tb)}
        for row, tb in zip(rows, baselines)
    ]


# ---- small statistics ---------------------------------------------------


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _quartiles(values: list[float]) -> tuple[float, float]:
    ordered = sorted(values)
    half = len(ordered) // 2
    return _median(ordered[: max(1, half)]), _median(ordered[-max(1, half) :])


def _spread(values: list[float]) -> float:
    """Interquartile range over the median."""
    q1, q3 = _quartiles(values)
    mid = _median(values)
    return (q3 - q1) / mid if mid > 0 else math.inf
