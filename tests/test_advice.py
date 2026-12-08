import math

from hearthmage.advice import room_advice
from hearthmage.thermal import NO_MODEL, RoomModel

NOW = 10 * 86400.0
HOUR = 3600

# Full power holds the room 8 C above its baseline (2 C/h * 4 h); baseline 10 C.
GOOD = RoomModel(2.0, 4.0, "good", 8, 8, 10.0)
ROUGH = RoomModel(2.0, 4.0, "rough", 4, 4, 10.0)


def held_rows(count=168, target=16.0, end=NOW):
    """Rows where the room sits at its target (so the element is holding it)."""
    return [
        {
            "hour": end - (count - i) * HOUR,
            "n": 225,
            "current_avg": target,
            "current_min": target - 0.2,
            "current_max": target + 0.2,
            "setpoint_avg": target,
            "heat_seconds": 1800,
        }
        for i in range(count)
    ]


def by_kind(items):
    return {item.kind: item for item in items}


def test_all_three_items_with_numbers():
    items = by_kind(room_advice(GOOD, held_rows(), 1000, 0.30, now=NOW))
    assert set(items) == {"degree_lower", "preheat", "coast"}
    lower = items["degree_lower"]
    # A week of held hours, one degree is 1/8 of full power: 21 kWh at 1000 W.
    assert lower.kwh_per_week == 21.0
    assert lower.cost_per_week == 6.3
    assert lower.percent is None
    assert lower.target == 16.0
    # 240 min * ln(8/2) = 332.7, rounded to 5 minutes.
    assert items["preheat"].minutes == 335
    # 240 min * ln(6/5) = 43.8, rounded to 5 minutes.
    assert items["coast"].minutes == 45
    assert all(not item.rough for item in items.values())


def test_rough_model_sets_flag():
    items = room_advice(ROUGH, held_rows(), 1000, 0.30, now=NOW)
    assert len(items) == 3
    assert all(item.rough for item in items)


def test_confidence_none_gives_nothing():
    assert room_advice(NO_MODEL, held_rows(), 1000, 0.30, now=NOW) == []


def test_no_watts_gives_percent_of_heating():
    items = by_kind(room_advice(GOOD, held_rows(), None, 0.30, now=NOW))
    lower = items["degree_lower"]
    # Holding at 16 C is a duty of 0.75; a degree is 0.125 of that: 17%.
    assert lower.percent == 17
    assert lower.kwh_per_week is None
    assert lower.cost_per_week is None


def test_watts_without_price_gives_kwh_only():
    lower = by_kind(room_advice(GOOD, held_rows(), 1000, None, now=NOW))["degree_lower"]
    assert lower.kwh_per_week == 21.0
    assert lower.cost_per_week is None


def test_rows_older_than_a_week_are_ignored():
    old = held_rows(count=24, end=NOW - 8 * 86400)
    assert room_advice(GOOD, old, 1000, 0.30, now=NOW) == []
    for row in old:  # not held: had they counted, they would water the figure down
        row["current_avg"], row["current_min"], row["current_max"] = 12.0, 11.8, 12.2
    mixed = old + held_rows(count=96)
    lower = by_kind(room_advice(GOOD, mixed, 1000, 0.30, now=NOW))["degree_lower"]
    assert lower.kwh_per_week == 21.0


def test_room_not_held_gets_nothing():
    rows = held_rows()
    for row in rows:
        row["current_avg"], row["current_min"], row["current_max"] = 12.0, 11.8, 12.2
    assert room_advice(GOOD, rows, 1000, 0.30, now=NOW) == []


def test_target_below_minimum_is_not_held():
    rows = held_rows(target=4.0)
    assert room_advice(GOOD, rows, 1000, 0.30, now=NOW) == []


def test_target_above_what_full_power_reaches_has_no_preheat():
    # Ceiling is 18 C; a 19 C target cannot be reached, and a degree off saves nothing.
    items = by_kind(room_advice(GOOD, held_rows(target=19.0), 1000, 0.30, now=NOW))
    assert "preheat" not in items
    assert "degree_lower" not in items


def test_target_at_baseline_has_no_coast_or_preheat():
    model = RoomModel(2.0, 4.0, "good", 8, 8, 16.0)
    items = by_kind(room_advice(model, held_rows(target=16.0), 1000, 0.30, now=NOW))
    assert "coast" not in items
    assert "preheat" not in items


def test_coast_is_left_out_when_the_baseline_sits_just_under_the_drop():
    # tau*ln((T-b)/(T-1-b)) blows up as b nears T-1: a few tenths in the
    # week's baseline would swing the advice by hours. Too sensitive to give.
    for baseline in (14.91, 14.5, 14.1):
        model = RoomModel(2.0, 4.0, "good", 8, 8, baseline)
        items = by_kind(room_advice(model, held_rows(target=16.0), 1000, 0.30, now=NOW))
        assert "coast" not in items, baseline


def test_coast_is_given_with_a_degree_of_margin_under_the_drop():
    model = RoomModel(2.0, 4.0, "good", 8, 8, 14.0)
    items = by_kind(room_advice(model, held_rows(target=16.0), 1000, 0.30, now=NOW))
    # 240 min * ln(2/1) = 166.4, rounded to 5 minutes.
    assert items["coast"].minutes == 165


def test_no_rows_gives_nothing():
    assert room_advice(GOOD, [], 1000, 0.30, now=NOW) == []


def test_bad_watts_and_price_are_not_used():
    for watts in (math.nan, math.inf, -5, 0, True):
        lower = by_kind(room_advice(GOOD, held_rows(), watts, 0.30, now=NOW))["degree_lower"]
        assert lower.kwh_per_week is None
        assert lower.percent == 17
    lower = by_kind(room_advice(GOOD, held_rows(), 1000, math.nan, now=NOW))["degree_lower"]
    assert lower.cost_per_week is None


def test_numbers_are_finite_and_not_negative():
    for item in room_advice(GOOD, held_rows(), 1500, 0.25, now=NOW):
        for value in (item.minutes, item.kwh_per_week, item.cost_per_week, item.percent):
            assert value is None or (math.isfinite(value) and value >= 0)


def test_to_dict_has_the_fields():
    item = room_advice(GOOD, held_rows(), 1000, 0.30, now=NOW)[0]
    data = item.to_dict()
    assert data["kind"] == "degree_lower"
    assert data["rough"] is False
    assert data["kwh_per_week"] == 21.0


def test_a_log_shorter_than_a_week_is_scaled_to_a_week():
    # Four days held: 12 kWh saved in those days is 21 kWh a week.
    lower = by_kind(room_advice(GOOD, held_rows(count=96), 1000, 0.30, now=NOW))["degree_lower"]
    assert lower.kwh_per_week == 21.0
    assert "21 kWh a week" in lower.detail


def test_hours_the_log_only_partly_covers_count_for_their_logged_part():
    rows = held_rows()
    for row in rows:
        row["covered_seconds"] = 1800.0  # half of every hour logged: 3.5 days
    lower = by_kind(room_advice(GOOD, rows, 1000, 0.30, now=NOW))["degree_lower"]
    assert lower.kwh_per_week == 21.0


def test_under_three_days_of_log_gives_no_weekly_figure():
    items = by_kind(room_advice(GOOD, held_rows(count=48), 1000, 0.30, now=NOW))
    assert "degree_lower" not in items
    assert {"preheat", "coast"} <= set(items)  # these do not depend on how long the log is
    assert "degree_lower" not in by_kind(room_advice(GOOD, held_rows(count=48), None, None, now=NOW))


def test_preheat_starts_from_the_coldest_unheated_level_of_the_week():
    # With an outdoor fit the baseline follows the weather: 10 C outside for
    # most of the week, 8 C on one cold night. The lead time must cover the
    # cold night (baseline 9 C), not the usual one (10 C).
    from dataclasses import replace

    model = replace(GOOD, outdoor_offset=5.0, outdoor_gain=0.5)
    rows = held_rows(target=15.0)
    outdoor = {int(r["hour"]): 10.0 for r in rows}
    usual = by_kind(room_advice(model, rows, 1000, 0.30, outdoor, now=NOW))["preheat"].minutes
    for r in rows[:6]:
        outdoor[int(r["hour"])] = 8.0
    cold = by_kind(room_advice(model, rows, 1000, 0.30, outdoor, now=NOW))["preheat"].minutes
    assert cold > usual


def test_a_room_that_barely_gets_there_on_the_coldest_night_gets_words_not_minutes():
    # Coldest baseline 9 C: full power tops out at 17 C, one degree above the
    # 16 C target. The warm-up time there swings by hours for a small model
    # error, so the advice says the room struggles and gives no minutes.
    from dataclasses import replace

    model = replace(GOOD, outdoor_offset=5.0, outdoor_gain=0.5)
    rows = held_rows()
    outdoor = {int(r["hour"]): 10.0 for r in rows}
    for r in rows[:6]:
        outdoor[int(r["hour"])] = 8.0
    items = by_kind(room_advice(model, rows, 1000, 0.30, outdoor, now=NOW))
    assert "preheat" not in items
    assert items["preheat_struggles"].minutes is None
    assert items["preheat_struggles"].target == 16.0
