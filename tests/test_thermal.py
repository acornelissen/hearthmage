import math
import random
import time

import pytest

from hearthmage.thermal import (
    NO_MODEL,
    RoomModel,
    coast_minutes,
    estimate_hour_seconds,
    fit_room,
    heating_hours,
    hold_cost_per_degree,
    hold_duty,
    hourly_baselines,
    preheat_minutes,
)

HOUR = 3600
DAY = 24 * HOUR
OFF = 4.5  # a target below MIN_TEMP: heating off

# Two heating periods a day, off in between: two warm-ups and two cool-downs.
SCHEDULE = [(6, 12, 18.0), (17, 22, 19.0)]


def _target(ts):
    hour = (ts % DAY) / HOUR
    for start, end, target in SCHEDULE:
        if start <= hour < end:
            return target
    return OFF


def _weather(ts, mean=8.0, swing=1.5):
    """A baseline that drifts with the time of day, warmest mid-afternoon."""
    return mean + swing * math.sin(2 * math.pi * ((ts % DAY) / DAY - 0.375))


def simulate(
    days=14,
    warm_rate=4.0,
    tau=4.0,
    target=_target,
    baseline=_weather,
    noise=0.05,
    seed=1,
    start_temp=10.0,
):
    """Room readings from the physics, one a minute, with a thermostat
    (0.2 C either side of the target), sensor noise and 0.1 C steps, averaged
    into 10-minute buckets: ``[(ts, current, setpoint)]``."""
    rng = random.Random(seed)
    temp = start_temp
    on = False
    buckets = []
    readings = []
    for minute in range(days * 24 * 60):
        ts = minute * 60
        sp = target(ts)
        if sp < 5 or temp > sp + 0.2:
            on = False
        elif temp < sp - 0.2:
            on = True
        rate = (warm_rate if on else 0.0) - (temp - baseline(ts)) / tau
        temp += rate / 60
        readings.append(round(temp + rng.gauss(0, noise), 1))
        if len(readings) == 10:
            buckets.append((ts - 9 * 60, sum(readings) / 10, sp))
            readings = []
    return buckets


def hourly_rows(points):
    """Hourly rows shaped like ``HistoryStore.hourly_series`` from buckets."""
    rows = {}
    for ts, cur, sp in points:
        hour = int(ts // HOUR) * HOUR
        row = rows.setdefault(hour, {"hour": hour, "temps": [], "sps": [], "heat": 0.0})
        row["temps"].append(cur)
        row["sps"].append(sp)
        if cur < sp:
            row["heat"] += 600
    return [
        {
            "hour": hour,
            "n": len(r["temps"]),
            "current_avg": sum(r["temps"]) / len(r["temps"]),
            "current_min": min(r["temps"]),
            "current_max": max(r["temps"]),
            "setpoint_avg": sum(r["sps"]) / len(r["sps"]),
            "heat_seconds": r["heat"],
        }
        for hour, r in sorted(rows.items())
    ]


def model(warm_rate=4.0, tau=4.0, confidence="good", baseline=8.0):
    return RoomModel(warm_rate, tau, confidence, 10, 10, baseline)


# ---- fitting ---------------------------------------------------------------


def test_recovers_warm_rate_and_tau_from_noisy_quantised_readings():
    fitted = fit_room(simulate())
    assert fitted.confidence == "good"
    assert fitted.warm_rate == pytest.approx(4.0, rel=0.15)
    assert fitted.tau_hours == pytest.approx(4.0, rel=0.15)
    # The median over the unheated hours seen, which lean towards the night.
    assert 6.5 <= fitted.baseline <= 9.5
    assert fitted.warm_episodes >= 20
    assert fitted.cool_episodes >= 20


def test_recovers_a_slow_room_with_a_short_tau():
    fitted = fit_room(simulate(warm_rate=6.0, tau=2.0, seed=7))
    assert fitted.confidence != "none"
    assert fitted.warm_rate == pytest.approx(6.0, rel=0.2)
    assert fitted.tau_hours == pytest.approx(2.0, rel=0.2)


def test_weather_drift_without_heating_is_not_read_as_heating():
    # Off all the time while the room swings 6 C a day with the weather.
    points = simulate(target=lambda ts: OFF, baseline=lambda ts: _weather(ts, swing=3.0))
    fitted = fit_room(points)
    assert fitted.confidence == "none"
    assert fitted.warm_episodes == 0
    assert fitted.cool_episodes == 0
    # The room keeps a low target that it stays above: rising is not heating.
    points = simulate(target=lambda ts: 5.0, baseline=lambda ts: _weather(ts, mean=12.0, swing=3.0))
    assert fit_room(points).warm_episodes == 0


def test_unheated_rises_do_not_inflate_the_warm_rate():
    # Sunny afternoons warm the room by several degrees while it is off.
    points = simulate(baseline=lambda ts: _weather(ts, swing=4.0))
    assert fit_room(points).warm_rate == pytest.approx(4.0, rel=0.2)


def test_too_little_data_gives_no_model():
    assert fit_room([]) == NO_MODEL
    assert fit_room([(0, 15.0, 18.0)]) == NO_MODEL
    one_day = simulate(days=1)
    assert fit_room(one_day).confidence == "none"


def test_gappy_data_gives_no_model():
    # One bucket an hour: no warm-up or cool-down is ever seen whole.
    points = simulate()[::6]
    fitted = fit_room(points)
    assert fitted.confidence == "none"
    assert fitted.warm_rate is None


def test_missing_temperatures_are_skipped():
    points = [(ts, None if i % 7 == 0 else cur, sp) for i, (ts, cur, sp) in enumerate(simulate())]
    assert fit_room(points).confidence != "none"


def test_learns_the_baseline_from_the_outdoor_temperature():
    def outdoor_at(ts):
        day = int(ts // DAY)
        return 2.0 + 3.0 * (day % 4) + 2.0 * math.sin(2 * math.pi * (ts % DAY) / DAY)

    def baseline(ts):
        return 6.0 + 0.5 * outdoor_at(ts)

    points = simulate(baseline=baseline)
    outdoor = {h: outdoor_at(h) for h in range(0, 14 * DAY, HOUR)}
    fitted = fit_room(points, outdoor)
    assert fitted.outdoor_gain == pytest.approx(0.5, abs=0.15)
    assert fitted.outdoor_offset == pytest.approx(6.0, abs=1.0)
    assert fitted.warm_rate == pytest.approx(4.0, rel=0.2)


def test_outdoor_without_enough_spread_is_not_used():
    outdoor = {h: 5.0 for h in range(0, 14 * DAY, HOUR)}
    fitted = fit_room(simulate(), outdoor)
    assert fitted.outdoor_gain is None
    assert fitted.outdoor_offset is None


def test_fits_thirty_days_well_under_a_second():
    points = simulate(days=30)
    start = time.perf_counter()
    fit_room(points)
    assert time.perf_counter() - start < 0.5


# ---- cache -------------------------------------------------------------------


def test_round_trips_through_a_dict():
    original = RoomModel(3.2, 4.5, "rough", 7, 5, 9.1, 4.0, 0.4)
    assert RoomModel.from_dict(original.to_dict()) == original
    assert RoomModel.from_dict(NO_MODEL.to_dict()) == NO_MODEL


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"confidence": "great"},
        {"warm_rate": "3.2"},
        {"warm_rate": float("nan")},
        {"warm_rate": float("inf")},
        {"warm_rate": 0.0},
        {"warm_rate": 500.0},
        {"tau_hours": -1.0},
        {"tau_hours": True},
        {"warm_rate": None},  # a usable confidence needs both numbers
        {"warm_episodes": -1},
        {"warm_episodes": 2.0},
        {"cool_episodes": True},
        {"cool_episodes": "5"},
        {"baseline": 1e9},
        {"outdoor_gain": 2.0},
        {"outdoor_gain": None},  # an offset without its gain
    ],
)
def test_from_dict_rejects_malformed_input(change):
    data = RoomModel(3.2, 4.5, "rough", 7, 5, 9.1, 4.0, 0.4).to_dict()
    data.update(change)
    assert RoomModel.from_dict(data) is None


@pytest.mark.parametrize("data", [None, [], "model", 3, {}, {"version": 1}])
def test_from_dict_rejects_what_is_not_a_model(data):
    assert RoomModel.from_dict(data) is None


def test_from_dict_rejects_a_missing_field():
    data = model().to_dict()
    del data["tau_hours"]
    assert RoomModel.from_dict(data) is None


# ---- advice ------------------------------------------------------------------


def test_hold_duty_is_the_loss_over_full_power():
    room = model(warm_rate=4.0, tau=4.0)  # full power holds the room 16 C above baseline
    assert hold_duty(room, 16.0, 8.0) == pytest.approx(0.5)
    assert hold_duty(room, 8.0, 8.0) == 0.0
    assert hold_duty(room, 5.0, 8.0) == 0.0  # below the baseline: no heat needed
    assert hold_duty(room, 30.0, 8.0) == 1.0  # beyond full power
    assert hold_cost_per_degree(room, 16.0, 8.0) == pytest.approx(1 / 16)
    assert hold_cost_per_degree(room, 8.5, 8.0) == pytest.approx(0.5 / 16)


def test_advice_refuses_without_a_model():
    room = model(confidence="none")
    assert hold_duty(room, 16.0, 8.0) is None
    assert hold_cost_per_degree(room, 16.0, 8.0) is None
    assert preheat_minutes(room, 10.0, 18.0, 8.0) is None
    assert coast_minutes(room, 18.0, 2.0, 8.0) is None


def test_preheat_matches_the_physics():
    room = model(warm_rate=4.0, tau=4.0)
    temp, minutes = 10.0, 0
    while temp < 18.0:
        temp += (4.0 - (temp - 8.0) / 4.0) / 600
        minutes += 0.1
    assert preheat_minutes(room, 10.0, 18.0, 8.0) == pytest.approx(minutes, abs=1)
    assert preheat_minutes(room, 18.0, 17.0, 8.0) == 0.0
    assert preheat_minutes(room, 10.0, 24.0, 8.0) is None  # full power tops out at 24


def test_coast_matches_the_physics():
    room = model(tau=4.0)
    # 10 C above baseline to 8 C above: tau * ln(10 / 8)
    assert coast_minutes(room, 18.0, 2.0, 8.0) == pytest.approx(240 * math.log(10 / 8))
    assert coast_minutes(room, 18.0, 0.0, 8.0) == 0.0
    assert coast_minutes(room, 18.0, 10.0, 8.0) is None  # never quite reaches the baseline


# ---- hourly estimates --------------------------------------------------------


def _row(**kw):
    row = {
        "hour": 0,
        "n": 200,
        "current_avg": 16.0,
        "current_min": 15.9,
        "current_max": 16.1,
        "setpoint_avg": 16.0,
        "heat_seconds": 1800.0,
    }
    row.update(kw)
    return row


def test_a_held_hour_costs_the_hold_duty():
    # At its target, the room is below it about half the time whatever the
    # duty: the model replaces that guess.
    assert estimate_hour_seconds(model(), _row(), 8.0) == pytest.approx(0.5 * HOUR)


def test_a_warm_up_hour_counts_full_power_then_the_hold():
    row = _row(current_avg=15.0, current_min=13.0, heat_seconds=2400.0)
    assert estimate_hour_seconds(model(), row, 8.0) == pytest.approx(2400 + 0.4375 * 1200)


def test_an_hour_spent_below_target_counts_full_power():
    row = _row(current_avg=12.0, current_min=11.0, current_max=13.0, heat_seconds=3600.0)
    assert estimate_hour_seconds(model(), row, 8.0) == 3600.0


def test_a_held_hour_counts_only_the_part_the_log_covers():
    # The hour still in progress, five minutes in.
    row = _row(heat_seconds=150.0, covered_seconds=300.0)
    assert estimate_hour_seconds(model(), row, 8.0) == pytest.approx(0.5 * 300)
    # One reading in the hour (the app or hub was down): nothing is known.
    row = _row(n=1, heat_seconds=0.0, covered_seconds=0.0)
    assert estimate_hour_seconds(model(), row, 8.0) == 0.0


def test_a_part_logged_warm_up_hour_adds_the_hold_for_the_logged_rest_only():
    row = _row(current_avg=15.0, current_min=13.0, heat_seconds=600.0, covered_seconds=1200.0)
    assert estimate_hour_seconds(model(), row, 8.0) == pytest.approx(600 + 0.4375 * 600)


def test_a_row_from_before_coverage_was_recorded_counts_the_whole_hour():
    row = _row(covered_seconds=None)
    assert estimate_hour_seconds(model(), row, 8.0) == pytest.approx(0.5 * HOUR)


def test_off_and_cooling_hours_keep_heat_seconds():
    assert estimate_hour_seconds(model(), _row(setpoint_avg=OFF, heat_seconds=0.0), 8.0) == 0.0
    cooling = _row(setpoint_avg=10.0, heat_seconds=0.0)
    assert estimate_hour_seconds(model(), cooling, 8.0) == 0.0


def test_estimates_stay_within_the_hour():
    room = model(warm_rate=0.5, tau=4.0)  # weak radiator: holding needs full power
    for row in (
        _row(heat_seconds=5000.0),
        _row(heat_seconds=-30.0),
        _row(current_min=10.0, current_max=16.0, heat_seconds=3599.0),
        _row(heat_seconds=None),
        _row(setpoint_avg=None),
    ):
        seconds = estimate_hour_seconds(room, row, -10.0)
        assert 0.0 <= seconds <= 3600.0


def test_without_a_model_the_estimate_is_heat_seconds():
    rows = hourly_rows(simulate(days=3))
    assert [r["seconds"] for r in heating_hours(NO_MODEL, rows)] == [r["heat_seconds"] for r in rows]


def test_heating_hours_on_simulated_days_are_sane():
    points = simulate()
    rows = hourly_rows(points)
    result = heating_hours(fit_room(points), rows)
    assert [r["hour"] for r in result] == [r["hour"] for r in rows]
    per_day = {}
    for r in result:
        assert 0.0 <= r["seconds"] <= 3600.0
        per_day[r["hour"] // DAY] = per_day.get(r["hour"] // DAY, 0.0) + r["seconds"]
    assert all(0 < total <= DAY for total in per_day.values())


def test_hourly_baselines_follow_settled_unheated_hours():
    points = simulate()
    rows = hourly_rows(points)
    baselines = hourly_baselines(fit_room(points), rows)
    assert len(baselines) == len(rows)
    errors = [abs(tb - _weather(row["hour"] + HOUR / 2)) for tb, row in zip(baselines, rows)]
    assert sorted(errors)[len(errors) // 2] < 1.0  # median error


def test_hourly_baselines_use_the_outdoor_temperature_when_learned():
    room = RoomModel(4.0, 4.0, "good", 10, 10, 8.0, 6.0, 0.5)
    rows = [_row(hour=0), _row(hour=HOUR)]
    assert hourly_baselines(room, rows, {0: 4.0}) == [8.0, 8.0]  # second hour: no outdoor, overall baseline
    assert hourly_baselines(room, rows, {0: float("nan")}) == [8.0, 8.0]


def test_hourly_baselines_without_anything_to_go_on():
    assert hourly_baselines(NO_MODEL, [_row()]) == [None]


def _hour_row(hour, covered=3600.0, target=20.0):
    return {"hour": hour * 3600.0, "n": 200, "current_avg": 19.0, "current_min": 18.8, "current_max": 19.2,
            "setpoint_avg": target, "heat_seconds": 1800.0, "covered_seconds": covered}


def test_gap_hours_counts_missing_and_thinly_covered_hours():
    from hearthmage.thermal import gap_hours

    rows = [_hour_row(10), _hour_row(11, covered=1200.0), _hour_row(14), _hour_row(15)]  # 12 and 13 missing
    assert gap_hours(rows, 10 * 3600.0, 16 * 3600.0) == 3


def test_gap_hours_ignores_the_hour_in_progress_off_hours_and_old_rows():
    from hearthmage.thermal import gap_hours

    rows = [
        _hour_row(5, covered=600.0),  # before the window
        _hour_row(10),
        _hour_row(11, covered=600.0, target=0.0),  # target off: nothing was heating
        _hour_row(12, covered=None),  # rolled up before coverage was recorded
        _hour_row(13, covered=600.0),  # the hour in progress
    ]
    assert gap_hours(rows, 10 * 3600.0, 13 * 3600.0 + 900) == 0
    assert gap_hours([], 0.0, 1e9) == 0


def test_a_huge_int_in_a_stored_model_is_refused():
    from hearthmage.thermal import RoomModel

    assert RoomModel.from_dict({"version": 1, "confidence": "none", "warm_episodes": 0,
                                "cool_episodes": 0, "warm_rate": 10**400}) is None


def test_gap_hours_counts_an_outage_at_the_start_of_the_window():
    from hearthmage.thermal import gap_hours

    # A month of log, but nothing for the first three days of the week.
    now = 500_000 * 3600
    since = now - 7 * 86400
    rows = [_hour_row(h) for h in range(500_000 - 30 * 24, 500_000)
            if not since <= h * 3600 < since + 3 * 86400]
    assert gap_hours(rows, since, now) == 72
    # Older history but none at all this week: every finished hour is missing.
    old = [r for r in rows if r["hour"] < since]
    assert gap_hours(old, since, now) == 7 * 24


def test_gap_hours_does_not_count_missing_hours_while_the_room_was_off():
    from hearthmage.thermal import gap_hours

    rows = [_hour_row(10, target=0.0), _hour_row(14, target=0.0), _hour_row(15)]  # 11-13 missing, off before
    assert gap_hours(rows, 10 * 3600.0, 16 * 3600.0) == 0
