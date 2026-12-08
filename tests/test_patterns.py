from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from hearthmage import patterns
from hearthmage.patterns import HOUR, find_patterns

DAY = 86400
START = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())  # midnight UTC
NOW = START + 15 * DAY  # whole days 1..14 are inside the window


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc)


def row(hour, **kw):
    base = dict(
        hour=hour, n=225, current_avg=20.0, current_min=19.8, current_max=20.2,
        setpoint_avg=20.0, heat_seconds=0,
    )
    base.update(kw)
    return base


def at(day, hr):
    return START + day * DAY + hr * HOUR


def kinds(rows, local_time=utc, now=NOW):
    return [p.kind for p in find_patterns(rows, now, local_time)]


# --- never_reached ---------------------------------------------------------

def short_day(day, hours=3, gap=2.0):
    return [
        row(at(day, 8 + i), setpoint_avg=20.0, current_avg=20 - gap,
            current_min=20 - gap - 0.2, current_max=20 - gap, heat_seconds=3600)
        for i in range(hours)
    ]


def test_never_reached_fires():
    rows = [r for d in (2, 4, 6) for r in short_day(d)]
    [p] = find_patterns(rows, NOW, utc)
    assert (p.kind, p.severity, p.days, p.shortfall) == ("never_reached", "warn", 3, 2.0)
    assert p.dates == tuple(
        utc(at(d, 0)).date().isoformat() for d in (2, 4, 6)
    )


def test_never_reached_needs_three_days():
    rows = [r for d in (2, 4) for r in short_day(d)]
    assert kinds(rows) == []


def test_never_reached_needs_three_hours():
    rows = [r for d in (2, 4, 6) for r in short_day(d, hours=2)]
    assert kinds(rows) == []


def test_never_reached_needs_more_than_one_degree_under():
    rows = [r for d in (2, 4, 6) for r in short_day(d, gap=1.0)]
    assert kinds(rows) == []


def test_never_reached_gap_in_hours_breaks_the_stretch():
    rows = []
    for d in (2, 4, 6):
        rows += short_day(d, hours=4)
        del rows[-3]  # hole in the middle: 1 hour, gap, 2 hours
    assert kinds(rows) == []


def warm_up_day(day, peaks, target=17.0):
    """From 07:00 one hour per peak, all at ``target``."""
    return [
        row(at(day, 7 + i), setpoint_avg=target, current_avg=p - 0.5,
            current_min=p - 1.0, current_max=p, heat_seconds=3600)
        for i, p in enumerate(peaks)
    ]


def test_a_slow_warm_up_that_reaches_the_target_is_not_never_reached():
    # A cold start after a setback takes several hours but gets there.
    peaks = [9.5, 11.4, 12.6, 13.7, 15.4, 16.5, 17.1, 17.2, 17.1]
    rows = [r for d in (2, 4, 6) for r in warm_up_day(d, peaks)]
    assert "never_reached" not in kinds(rows)


def test_a_warm_up_that_reaches_the_target_after_a_missing_hour_still_counts_as_reached():
    peaks = [9.5, 11.4, 12.6, 13.7, 15.4, 16.5, 17.1]
    rows = []
    for d in (2, 4, 6):
        day = warm_up_day(d, peaks)
        day[5]["current_max"] = None  # one hour without a reading
        rows += day
    assert "never_reached" not in kinds(rows)


def test_a_stretch_cut_short_by_a_new_target_still_counts():
    # The target changed before the room got there: that is a real shortfall.
    rows = []
    for d in (2, 4, 6):
        rows += warm_up_day(d, [11.0, 12.0, 13.0])
        rows.append(row(at(d, 10), setpoint_avg=14.0, current_avg=13.6,
                        current_min=13.2, current_max=13.8))
    assert "never_reached" in kinds(rows)


def test_never_reached_ignores_off_target_and_missing_values():
    rows = []
    for d in (2, 4, 6):
        rows += short_day(d)
        rows[-1]["setpoint_avg"] = 4.0  # off
    assert kinds(rows) == []
    rows = []
    for d in (2, 4, 6):
        rows += short_day(d)
        rows[-1]["current_max"] = None
    assert kinds(rows) == []


# --- overnight_heating -----------------------------------------------------

def night(day, secs_per_hour=1000, hours=(0, 1, 2)):
    return [row(at(day, h), heat_seconds=secs_per_hour) for h in hours]


def test_overnight_fires():
    rows = [r for d in (1, 2, 3) for r in night(d, 1500)]  # 4500 s = 1.25 h
    [p] = find_patterns(rows, NOW, utc)
    assert (p.kind, p.severity, p.days, p.hours) == ("overnight_heating", "warn", 3, 1.2)
    # The hours are time below the target, not time the radiator ran.
    assert "was below its target for about 1.2 hours between midnight and 5 am" in p.detail
    assert "heated for" not in p.detail


def test_overnight_needs_over_an_hour_per_night():
    rows = [r for d in (1, 2, 3) for r in night(d, 1200)]  # exactly 3600 s
    assert kinds(rows) == []


def test_overnight_needs_three_nights():
    rows = [r for d in (1, 2) for r in night(d, 3000)]
    assert kinds(rows) == []


def test_overnight_ignores_daytime_and_hour_five():
    rows = [r for d in (1, 2, 3) for r in night(d, 3000, hours=(5, 6, 7))]
    assert kinds(rows) == []


def test_overnight_skips_off_target_and_none_heat():
    rows = [r for d in (1, 2, 3) for r in night(d, 3000)]
    for r in rows:
        r["setpoint_avg"] = 4.0
    assert kinds(rows) == []
    rows = [r for d in (1, 2, 3) for r in night(d, None)]
    assert kinds(rows) == []


def test_overnight_uses_the_local_time_function():
    # 23:00 and 03:00 UTC are 00:00 and 04:00 in Amsterdam in January (UTC+1)
    tz = ZoneInfo("Europe/Amsterdam")
    local = lambda ts: datetime.fromtimestamp(ts, tz)
    rows = [row(ts, heat_seconds=2000) for d in (1, 2, 3) for ts in (at(d, 23), at(d + 1, 3))]
    assert kinds(rows, utc) == []  # in UTC only the 03:00 hour is night: 2000 s
    assert kinds(rows, local) == ["overnight_heating"]  # both: 4000 s
    # 04:00 UTC is 05:00 local: not night
    late = [row(ts, heat_seconds=2000) for d in (1, 2, 3) for ts in (at(d, 4), at(d, 5))]
    assert kinds(late, local) == []


def test_overnight_dst_night_counts_by_local_hour():
    tz = ZoneInfo("Europe/Amsterdam")
    local = lambda ts: datetime.fromtimestamp(ts, tz)
    # 2026-03-29: clocks jump 02:00 -> 03:00 local. Three such nights in a row
    # cannot occur, so use every local-night hour present on three nights.
    now = int(datetime(2026, 4, 5, tzinfo=timezone.utc).timestamp())
    rows = []
    for day in (28, 29, 30):
        base = int(datetime(2026, 3, day, 0, tzinfo=tz).timestamp())
        for i in range(5):  # 5 hour-starts from local midnight
            ts = base + i * HOUR
            rows.append(row(ts, heat_seconds=1000))
    found = find_patterns(rows, now, local)
    # night of the 29th has only 4 local night hours (one is skipped): 4000 s
    assert [p.kind for p in found] == ["overnight_heating"]
    assert found[0].dates == ("2026-03-28", "2026-03-29", "2026-03-30")


# --- idle_target -----------------------------------------------------------

def idle_day(day, hours=24, target=18.0, room=21.0):
    return [
        row(at(day, h), setpoint_avg=target, current_avg=room,
            current_min=room - 0.2, current_max=room + 0.2)
        for h in range(hours)
    ]


def idle_rows(days):
    return [r for d in days for r in idle_day(d)]


def test_idle_fires_after_seven_days():
    [p] = find_patterns(idle_rows(range(7, 15)), NOW, utc)  # 8 days, ends yesterday
    assert (p.kind, p.severity, p.days) == ("idle_target", "info", 8)


def test_idle_exactly_seven_days_fires_six_does_not():
    assert kinds(idle_rows(range(8, 15))) == ["idle_target"]
    assert kinds(idle_rows(range(9, 15))) == []


def test_idle_margin_must_be_two_degrees():
    rows = [r for d in range(8, 15) for r in idle_day(d, target=19.0)]  # room_min 20.8
    assert kinds(rows) == []  # only 1.8 C under


def test_idle_off_target_does_not_count():
    rows = [r for d in range(8, 15) for r in idle_day(d, target=4.0)]
    assert kinds(rows) == []


def test_idle_missing_day_breaks_the_run():
    rows = idle_rows([8, 9, 10, 12, 13, 14])  # day 11 missing
    assert kinds(rows) == []


def test_idle_thin_finished_day_breaks_the_run():
    rows = idle_rows(range(8, 14)) + idle_day(14, hours=5)
    assert kinds(rows) == []


def test_idle_partial_current_day_counts():
    now = at(15, 6)  # 06:00 today, six idle hours so far
    rows = idle_rows(range(9, 15)) + idle_day(15, hours=5)
    assert kinds(rows, now=now) == ["idle_target"]


def test_idle_no_data_yet_today_starts_from_yesterday():
    now = at(15, 1)
    assert kinds(idle_rows(range(8, 15)), now=now) == ["idle_target"]


def test_idle_heating_today_ends_the_run():
    rows = idle_rows(range(8, 15)) + [row(at(15, 0), setpoint_avg=20, current_min=18)]
    assert kinds(rows, now=at(15, 3)) == []


# --- long_hold -------------------------------------------------------------

def hold_day(day, hours=10, target=20.0, off=0.2):
    return [
        row(at(day, 8 + i), setpoint_avg=target, current_avg=target - off)
        for i in range(hours)
    ]


def test_long_hold_fires():
    rows = [r for d in (2, 3, 4) for r in hold_day(d, hours=11)]
    [p] = find_patterns(rows, NOW, utc)
    assert (p.kind, p.severity, p.days, p.hours) == ("long_hold", "info", 3, 11.0)


def test_long_hold_just_under_thresholds():
    assert kinds([r for d in (2, 3, 4) for r in hold_day(d, hours=9)]) == []
    assert kinds([r for d in (2, 3) for r in hold_day(d, hours=12)]) == []
    assert kinds([r for d in (2, 3, 4) for r in hold_day(d, target=14.5)]) == []
    assert kinds([r for d in (2, 3, 4) for r in hold_day(d, off=0.6)]) == []


def test_long_hold_target_change_splits_the_hold():
    rows = []
    for d in (2, 3, 4):
        rows += hold_day(d, hours=6)
        later = hold_day(d, hours=6, target=21.0)
        for i, r in enumerate(later):
            r["hour"] += 6 * HOUR
        rows += later
    assert kinds(rows) == []


def test_long_hold_gap_splits_the_hold():
    rows = []
    for d in (2, 3, 4):
        day = hold_day(d, hours=11)
        del day[5]
        rows += day
    assert kinds(rows) == []


def test_long_hold_does_not_span_local_midnight():
    # 5 hours before and 6 after local midnight: no single day has 10
    rows = [
        row(at(d, h), setpoint_avg=20.0, current_avg=20.0)
        for d in (2, 3, 4, 5) for h in range(0, 24)
    ]
    assert kinds(rows) == ["long_hold"]  # whole days are held
    split = [r for r in rows if not (r["hour"] - START) // HOUR % 24 in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19)]
    # leaves hours 0-3 and 20-23 only: 4 hours per run
    assert kinds(split) == []


# --- shared edge cases and ordering ----------------------------------------

def test_empty_and_unusable_rows():
    assert find_patterns([], NOW, utc) == []
    junk = [
        row(at(2, 0), n=0, current_avg=None, current_min=None, current_max=None,
            setpoint_avg=None, heat_seconds=None),
        row(at(2, 1), n=None),
        row(at(2, 2), setpoint_avg=None, current_avg=None, current_min=None,
            current_max=None, heat_seconds=None),
    ]
    assert find_patterns(junk, NOW, utc) == []


def test_rows_outside_the_window_and_the_hour_in_progress_are_ignored():
    old = [r for d in (-20, -19, -18) for r in short_day(d)]
    assert kinds(old) == []
    # three short days, but the last stretch ends after "now"
    rows = [r for d in (12, 13, 14) for r in short_day(d)]
    assert kinds(rows, now=at(14, 10)) == []  # day 14 hour 10 not finished
    assert kinds(rows, now=at(14, 12)) == ["never_reached"]


def test_input_order_does_not_matter():
    rows = [r for d in (2, 4, 6) for r in short_day(d)]
    assert kinds(list(reversed(rows))) == ["never_reached"]


def test_ordering_warn_first_then_kind():
    rows = (
        [r for d in (2, 3, 4) for r in hold_day(d, hours=11)]  # long_hold
        + [r for d in (6, 8, 10) for r in short_day(d)]  # never_reached
        + [r for d in (1, 5, 9) for r in night(d, 1500)]  # overnight_heating
    )
    # the hold rows of days 2-4 have no heat; night rows on other days
    assert kinds(rows) == ["never_reached", "overnight_heating", "long_hold"]


def test_text_fields_are_plain():
    rows = [r for d in (2, 4, 6) for r in short_day(d)]
    [p] = find_patterns(rows, NOW, utc)
    assert p.title and p.detail.endswith(".")
    assert "2.0" in p.detail and "C " in p.detail


def test_does_not_read_the_clock(monkeypatch):
    # now is only a parameter: same input, same output
    rows = [r for d in (2, 4, 6) for r in short_day(d)]
    assert find_patterns(rows, NOW, utc) == find_patterns(rows, NOW, utc)
    assert patterns.WINDOW_DAYS == 14


def test_never_reached_waits_for_a_stretch_still_going_on():
    # Days 2 and 4 are finished stretches; the third runs into the hour in
    # progress, so the room may yet get there: two days are not enough.
    now = at(6, 11) + 600
    rows = [r for d in (2, 4, 6) for r in short_day(d)]  # day 6: hours 8, 9, 10
    assert "never_reached" not in kinds(rows, now=now)
    # Later the target has changed with the room still short, and a finished
    # hour follows the stretch: now it counts.
    later = at(6, 13) + 600
    rows.append(row(at(6, 11), setpoint_avg=16.0, current_avg=18.0, current_min=18.0, current_max=18.0))
    assert "never_reached" in kinds(rows, now=later)
