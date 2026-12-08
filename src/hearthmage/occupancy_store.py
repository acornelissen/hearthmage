"""Local persistence for each room's occupancy (when it is in use).

Shape on disk: ``{"<zone>": {"<day>": [[start, end], ...]}}`` where day is
0..6 (Mon..Sun) and start/end are minutes of the day. Entered by the owner,
used only for advice; nothing here is sent to the hub or anywhere else. The
file says when the house is empty, so it is private like every other data
file (``write_json_atomic``) and is left out of backup exports.
"""

from __future__ import annotations

import json
import logging
import os
import threading

from hearthmage.atomicio import write_json_atomic
from hearthmage.backups import rotate_backup
from hearthmage.occupancy import Span, validate_day, validate_spans

_MAX_ZONE = 255  # the hub's own limit; it also bounds the file
# 255 zones of full weeks are about 505 KiB as written (indented JSON), so
# everything set_pattern accepts loads again; a bigger file is not ours.
_MAX_BYTES = 1024 * 1024
_log = logging.getLogger("hearthmage.occupancy")


def _zone_key(zone_id: str) -> str:
    key = str(zone_id)
    if not (key.isascii() and key.isdigit() and len(key) <= 3 and 1 <= int(key) <= _MAX_ZONE and key == str(int(key))):
        raise ValueError(f"invalid zone id: {zone_id!r}")
    return key


def _clean_data(data: object) -> dict[str, dict[str, list[list[int]]]]:
    """Lenient load: keep every valid zone and day, drop (and log) the rest."""
    if not isinstance(data, dict):
        return {}
    clean: dict[str, dict[str, list[list[int]]]] = {}
    for key, value in data.items():
        try:
            zone = _zone_key(key)
            if not isinstance(value, dict):
                raise ValueError("not an object")
        except ValueError as exc:
            _log.warning("dropping occupancy zone %r: %s", str(key)[:20], exc)
            continue
        days: dict[str, list[list[int]]] = {}
        for day, raw in value.items():
            try:
                if not (isinstance(day, str) and day.isascii() and day.isdigit() and len(day) == 1):
                    raise ValueError("invalid weekday")
                if not isinstance(raw, list):
                    raise ValueError("not a list")
                spans = validate_spans(raw)
                if spans:
                    days[str(validate_day(int(day)))] = [list(s) for s in spans]
            except ValueError as exc:
                _log.warning("dropping occupancy zone %s day %r: %s", zone, str(day)[:20], exc)
        clean[zone] = days
    return clean


class OccupancyStore:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, list[list[int]]]] = {}
        self._load()

    def _load(self) -> None:
        try:
            if os.path.getsize(self._path) > _MAX_BYTES:
                _log.warning("occupancy file is too large; ignoring it")
                return
            with open(self._path, encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (OSError, ValueError, RecursionError):
            return  # missing, unreadable or corrupt: start empty rather than crash
        self._data = _clean_data(loaded)

    def _save(self) -> None:
        write_json_atomic(self._path, self._data)
        try:
            rotate_backup(self._path)
        except OSError:
            pass  # a failed snapshot must not fail the save

    def get_zone(self, zone_id: str) -> dict[int, list[Span]]:
        """The zone's week: weekday -> sorted spans. Days without any are absent."""
        with self._lock:
            days = self._data.get(str(zone_id), {})
            return {int(day): [(s, e) for s, e in spans] for day, spans in days.items()}

    def set_pattern(self, zone_id: str, spans, days) -> None:
        """Store ``spans`` as the times in use for every day in ``days``."""
        key = _zone_key(zone_id)
        days = sorted({validate_day(d) for d in days})
        if not days:
            raise ValueError("a pattern needs at least one day")
        clean = validate_spans(spans)
        if not clean:
            raise ValueError("a pattern needs at least one time")
        with self._lock:
            zone = self._data.setdefault(key, {})
            for day in days:
                zone[str(day)] = [list(s) for s in clean]
            self._save()

    def clear_day(self, zone_id: str, day: int) -> None:
        key = _zone_key(zone_id)
        day = validate_day(day)
        with self._lock:
            zone = self._data.get(key)
            if zone is None or str(day) not in zone:
                return
            del zone[str(day)]
            if not zone:
                del self._data[key]
            self._save()
