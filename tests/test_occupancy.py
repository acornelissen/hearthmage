from datetime import datetime, timezone

import pytest

from hearthmage.occupancy import (
    clamp_lead,
    days_text,
    history_findings,
    schedule_findings,
    validate_spans,
)

MON = 1_799_625_600  # Monday 2027-01-11 00:00 UTC
HOUR = 3600


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def test_monday_constant_is_a_monday():
    assert utc(MON).weekday() == 0 and utc(MON).hour == 0


def row(day, hour, heat=0.0, temp=20.0, target=20.0):
    return {"hour": MON + day * 86400 + hour * HOUR, "heat_seconds": heat,
            "current_avg": temp, "setpoint_avg": target}


def findings(week, rows, lead=60, watts=None, price=None, **kw):
    return history_findings(week, rows, lead, watts, price, now=MON + 7 * 86400, local_time=utc, **kw)


WEEKDAYS_EVENING = {d: [(18 * 60, 22 * 60)] for d in range(5)}


def test_validate_spans_sorts_and_accepts_touching_and_midnight():
    assert validate_spans([[600, 720], [0, 600], [720, 1440]]) == [(0, 600), (600, 720), (720, 1440)]


@pytest.mark.parametrize("spans", [
    [[600, 600]], [[700, 600]], [[-1, 5]], [[0, 1441]], [[0, 100], [99, 200]],
    [[0.0, 10]], [[True, 10]], [[1, 2, 3]], ["ab"], [[i * 10, i * 10 + 5] for i in range(7)],
])
def test_validate_spans_refuses(spans):
    with pytest.raises(ValueError):
        validate_spans(spans)


def test_days_text():
    assert days_text([0, 1, 2, 3, 4]) == "Mon to Fri"
    assert days_text([5, 6]) == "Sat, Sun"
    assert days_text([0, 2, 3, 4, 6]) == "Mon, Wed to Fri, Sun"
    assert days_text(range(7)) == "every day"


def test_clamp_lead():
    assert clamp_lead(475) == 240 and clamp_lead(-5) == 0 and clamp_lead(70.4) == 70
    assert clamp_lead(None) == 60 and clamp_lead(float("nan")) == 60 and clamp_lead(True) == 60


def test_no_spans_no_findings():
    assert findings({}, [row(0, 3, heat=3600)]) == []


def test_heating_at_night_in_a_room_used_in_the_evening_is_flagged():
    rows = [row(d, h, heat=1800) for d in range(5) for h in (2, 3)]  # 5 h outside use
    rows += [row(d, 19, heat=3600) for d in range(5)]  # 5 h in use
    (found,) = findings(WEEKDAYS_EVENING, rows, watts=1500, price=0.25)
    assert found.kind == "heated_while_empty" and found.severity == "warn"
    assert found.hours == 5.0 and found.kwh == 7.5 and found.cost == 1.88
    assert "About 5 hours" in found.detail and "(50% of this room's heating)" in found.detail
    assert "allowing 60 minutes" in found.detail and "about 7.5 kWh, about 1.88." in found.detail


def test_the_warm_up_before_use_is_not_counted_as_empty():
    # Use begins 18:00; with 90 minutes of warm-up 16:30 on is allowed.
    rows = [row(d, 17, heat=3600) for d in range(5)] + [row(d, 16, heat=3600) for d in range(5)]
    (found,) = findings(WEEKDAYS_EVENING, rows, lead=90)
    assert found.hours == 2.5  # only 16:00 to 16:30 on five days
    assert found.kwh is None and "kWh" not in found.detail


def test_little_empty_heating_is_not_worth_saying():
    assert findings(WEEKDAYS_EVENING, [row(0, 3, heat=3600), row(1, 3, heat=3000)]) == []


def test_sunday_night_warms_up_for_monday_morning():
    week = {0: [(0, 6 * 60)]}  # in use from Monday 00:00
    rows = [row(6, 23, heat=3600), row(6, 22, heat=3600), row(6, 21, heat=3600), row(6, 20, heat=3600)]
    (found,) = findings(week, rows, lead=60)
    assert found.hours == 3.0  # 23:00 to 24:00 on Sunday is the warm-up


def test_cold_on_arrival_needs_three_days():
    cold = [row(d, 18, temp=17.5, target=20.0) for d in range(3)]
    assert findings(WEEKDAYS_EVENING, cold[:2]) == []
    (found,) = findings(WEEKDAYS_EVENING, cold, lead=75)
    assert found.kind == "cold_on_arrival" and found.days == 3
    assert "On 3 of the last 7 days" in found.detail and "about 75 minutes before" in found.detail
    (vague,) = findings(WEEKDAYS_EVENING, cold, lead_known=False)
    assert vague.detail.endswith("Start heating earlier.")


def test_cold_later_in_use_or_with_no_heat_target_is_not_an_arrival():
    later = [row(d, 20, temp=17.0) for d in range(5)]  # two hours in
    off = [row(d, 18, temp=12.0, target=0.0) for d in range(5)]
    warm = [row(d, 18, temp=19.5) for d in range(5)]
    assert findings(WEEKDAYS_EVENING, later + off + warm) == []


def test_use_running_on_past_midnight_is_one_arrival():
    week = {0: [(22 * 60, 1440)], 1: [(0, 60)]}
    rows = [row(1, 0, temp=15.0)] * 3  # Tuesday 00:00 is a continuation, not a start
    assert findings(week, rows) == []


def test_rows_outside_the_last_week_are_ignored():
    old = [row(-3, 3, heat=3600) for _ in range(4)]
    assert findings(WEEKDAYS_EVENING, old) == []


# --- against the stored schedule ---

def test_schedule_starting_hours_before_use_is_flagged_with_the_stretch():
    schedule = {d: [(20, 14 * 60, 22 * 60)] for d in range(5)}
    (found,) = schedule_findings(WEEKDAYS_EVENING, schedule, 60)
    assert found.kind == "schedule_outside_use" and found.hours == 15.0
    assert "about 15 hours a week" in found.detail
    assert "Mon to Fri 14:00 to 17:00" in found.detail and "allows 60 minutes" in found.detail


def test_a_setback_time_frame_is_not_heating_an_empty_room():
    schedule = {d: [(16, 0, 17 * 60), (20, 17 * 60, 22 * 60)] for d in range(5)}
    assert schedule_findings(WEEKDAYS_EVENING, schedule, 60) == []


def test_schedule_on_a_day_the_room_is_not_used_and_use_with_no_time_frame():
    schedule = {0: [(20, 17 * 60, 22 * 60)], 5: [(20, 8 * 60, 1440)]}
    week = {0: [(18 * 60, 22 * 60)], 1: [(18 * 60, 22 * 60)]}
    outside, without = schedule_findings(week, schedule, 60)
    assert outside.kind == "schedule_outside_use" and "Sat 08:00 to 24:00" in outside.detail
    assert without.kind == "use_without_heating" and without.severity == "info"
    assert "Tue 18:00 to 22:00" in without.detail


def test_short_stretches_and_empty_inputs_give_nothing():
    schedule = {d: [(20, 16 * 60 + 50, 22 * 60)] for d in range(5)}  # 10 minutes early
    assert schedule_findings(WEEKDAYS_EVENING, schedule, 60) == []
    assert schedule_findings({}, schedule, 60) == []
    assert schedule_findings(WEEKDAYS_EVENING, {}, 60) == []


def test_many_stretches_are_cut_to_three_and_counted():
    schedule = {0: [(20, 0, 60), (20, 120, 200), (20, 300, 400), (20, 500, 620)]}
    week = {0: [(18 * 60, 22 * 60)]}
    found, _in_use_unheated = schedule_findings(week, schedule, 0)
    assert found.detail.count("Mon ") == 3 and "and 1 more" in found.detail
    assert "warm up" not in found.detail  # no allowance to mention


def test_cold_days_are_never_more_than_the_seven_looked_at():
    # The last 7 days from midday touch 8 calendar dates.
    week = {d: [(7 * 60, 9 * 60), (18 * 60, 22 * 60)] for d in range(7)}
    rows = [row(d, h, temp=15.0) for d in range(-1, 8) for h in (7, 18)]
    found = history_findings(week, rows, 60, None, None, now=MON + 7 * 86400 + 12 * HOUR + 1800, local_time=utc)
    assert found[0].kind == "cold_on_arrival" and found[0].days == 7
    assert "On 7 of the last 7 days" in found[0].detail


def test_a_short_time_frame_across_midnight_is_counted_whole():
    schedule = {d: [(20, 0, 10), (20, 1430, 1440)] for d in range(7)}  # 23:50 to 00:10 every night
    week = {d: [(12 * 60, 13 * 60)] for d in range(7)}
    found = schedule_findings(week, schedule, 0)
    outside = [f for f in found if f.kind == "schedule_outside_use"]
    assert outside and outside[0].hours == 2.3
    assert "every day 23:50 to 24:00" in outside[0].detail and "every day 00:00 to 00:10" in outside[0].detail
