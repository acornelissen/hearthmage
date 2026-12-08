import json
import os
import stat

import pytest

from hearthmage.occupancy_store import OccupancyStore


def test_set_get_clear_round_trip(tmp_path):
    path = tmp_path / "occupancy.json"
    store = OccupancyStore(str(path))
    store.set_pattern("1", [(1080, 1320), (420, 540)], [0, 1])
    assert store.get_zone("1") == {0: [(420, 540), (1080, 1320)], 1: [(420, 540), (1080, 1320)]}
    assert OccupancyStore(str(path)).get_zone("1") == store.get_zone("1")
    store.clear_day("1", 0)
    store.clear_day("1", 0)  # twice is fine
    assert store.get_zone("1") == {1: [(420, 540), (1080, 1320)]}
    store.clear_day("1", 1)
    assert json.loads(path.read_text()) == {}  # an emptied zone leaves no key


def test_file_is_owner_only(tmp_path):
    path = tmp_path / "occupancy.json"
    OccupancyStore(str(path)).set_pattern("1", [(0, 60)], [0])
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize("zone, spans, days", [
    ("x", [(0, 60)], [0]), ("1234", [(0, 60)], [0]), ("256", [(0, 60)], [0]), ("0", [(0, 60)], [0]),
    ("01", [(0, 60)], [0]), ("__active__", [(0, 60)], [0]),
    ("1", [(60, 0)], [0]), ("1", [(0, 60)], [7]), ("1", [(0, 60)], []), ("1", [], [0]),
    ("1", [(0, 60)], ["0"]),
])
def test_bad_input_is_refused_and_nothing_written(tmp_path, zone, spans, days):
    path = tmp_path / "occupancy.json"
    store = OccupancyStore(str(path))
    with pytest.raises(ValueError):
        store.set_pattern(zone, spans, days)
    assert not path.exists()


def test_load_keeps_the_valid_parts_of_a_damaged_file(tmp_path):
    path = tmp_path / "occupancy.json"
    path.write_text(json.dumps({
        "1": {"0": [[420, 540]], "9": [[0, 60]], "1": [[600, 500]], "2": "x", "3": [[1e400, 5]]},
        "evil": {"0": [[0, 60]]},
        "2": [1, 2],
        "3": {"00": [[0, 60]]},
    }))
    store = OccupancyStore(str(path))
    assert store.get_zone("1") == {0: [(420, 540)]}
    assert store.get_zone("evil") == {} and store.get_zone("2") == {} and store.get_zone("3") == {}


@pytest.mark.parametrize("content", ["", "{", "[]", "null", "[" * 100000])
def test_load_survives_garbage(tmp_path, content):
    path = tmp_path / "occupancy.json"
    path.write_text(content)
    assert OccupancyStore(str(path)).get_zone("1") == {}


def test_oversized_file_is_ignored(tmp_path):
    path = tmp_path / "occupancy.json"
    path.write_text(json.dumps({"1": {"0": [[0, 60]]}}) + " " * 1100000)
    assert OccupancyStore(str(path)).get_zone("1") == {}


def test_a_full_store_survives_a_reload(tmp_path):
    # Everything the store accepts must be something it reads back.
    path = tmp_path / "occupancy.json"
    store = OccupancyStore(str(path))
    spans = [(i * 200, i * 200 + 100) for i in range(6)]
    for zone in range(1, 256):
        store._data[str(zone)] = {str(d): [list(s) for s in spans] for d in range(7)}
    store.set_pattern("255", spans, list(range(7)))
    again = OccupancyStore(str(path))
    assert len(again._data) == 255 and again.get_zone("133")[6] == spans
