"""Time-series history for room temperature and daily energy.

The poller already reads each zone's temperature every few seconds and throws it
away; this keeps it. A tiny SQLite database records temperature readings and
per-day energy totals so the app can draw trend charts and, for energy,
retain history past the hub's own short window (~8 days / ~6 months). Readings
are kept in full for a month (the caller's retention) and as hourly summaries,
including the time the room spent below its target, for good. It also
keeps "heating nobody asked for" events (see waste.py) and the raw radiator
status (``*?F``) captured during them and at rest, for diagnosis, and the
hourly outdoor temperature (weather.py), for good.

It is derived data, not a source of truth: deleting the database just loses the
history. Writes come from the poller thread and the energy refresh thread, so
every operation opens its own short-lived connection under a lock.
"""

from __future__ import annotations

import math
import os
import sqlite3
import threading
import time
from typing import Mapping

_PRUNE_EVERY = 3600.0  # seconds between retention sweeps
# A reading counts as heating for the time until the next one, but never for
# longer than this: a gap in the log (app or hub down) is not heating time.
HEAT_GAP_CAP = 300.0
_HOUR = 3600
_monotonic = time.monotonic  # indirection so tests can move the clock


class HistoryStore:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        self._last_prune: float | None = None
        self._create_private()
        self._restrict_files()  # before SQLite builds an index and a journal
        self._init_db()
        self._restrict_files()  # the file may have just been created by SQLite

    def _create_private(self) -> None:
        """Create the file owner-only before SQLite does (it would use 0644)."""
        try:
            os.close(os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600))
        except OSError:
            pass  # SQLite will report a real problem when it connects

    def _restrict_files(self) -> None:
        """Best effort: owner-only on the database and any sidecar files."""
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.chmod(self._path + suffix, 0o600)
            except OSError:
                pass  # missing sidecar, or a filesystem that refuses chmod

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS temp_readings ("
                "zone TEXT NOT NULL, ts REAL NOT NULL, current REAL, setpoint REAL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_temp_zone_ts ON temp_readings(zone, ts)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_temp_ts ON temp_readings(ts)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS temp_hourly ("
                "zone TEXT NOT NULL, hour INTEGER NOT NULL, n INTEGER NOT NULL, "
                "current_avg REAL, current_min REAL, current_max REAL, "
                "setpoint_avg REAL, heat_seconds REAL NOT NULL DEFAULT 0, "
                "covered_seconds REAL, PRIMARY KEY (zone, hour))"
            )
            self._add_coverage(conn)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS outdoor_hourly ("
                "hour INTEGER PRIMARY KEY, temp REAL NOT NULL)"
            )
            conn.execute(  # the one place the outdoor temperatures are for
                "CREATE TABLE IF NOT EXISTS outdoor_place ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), "
                "latitude REAL NOT NULL, longitude REAL NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS energy_daily ("
                "zone TEXT NOT NULL, day TEXT NOT NULL, kwh REAL, "
                "PRIMARY KEY (zone, day))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS waste_events ("
                "id INTEGER PRIMARY KEY, zone TEXT NOT NULL, start_ts REAL NOT NULL, "
                "start_temp REAL, setpoint REAL, peak_ts REAL, peak_temp REAL, "
                "open INTEGER NOT NULL DEFAULT 1)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_waste_zone_ts ON waste_events(zone, start_ts)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS wire_capture ("
                "id INTEGER PRIMARY KEY, ts REAL NOT NULL, cmd TEXT NOT NULL, reply TEXT)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_wire_capture_ts ON wire_capture(ts)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS status_snapshots ("
                "id INTEGER PRIMARY KEY, zone TEXT NOT NULL, ts REAL NOT NULL, "
                "kind TEXT NOT NULL, raw TEXT NOT NULL, event_id INTEGER)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_status_zone_kind_ts "
                "ON status_snapshots(zone, kind, ts)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS ix_status_event ON status_snapshots(event_id)")

    # ---- temperature -----------------------------------------------------

    def record_temp(self, zone: str, current: float | None, setpoint: float | None, ts: float) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO temp_readings (zone, ts, current, setpoint) VALUES (?, ?, ?, ?)",
                (str(zone), float(ts), current, setpoint),
            )

    def temp_series(self, zone: str, limit: int = 2000) -> list[dict]:
        """Temperature readings for a zone, oldest first (up to the newest ``limit``)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, current, setpoint FROM temp_readings WHERE zone = ? "
                "ORDER BY ts DESC LIMIT ?",
                (str(zone), limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def temp_buckets(self, zone: str, since_ts: float, bucket_seconds: int) -> list[dict]:
        """Readings since ``since_ts`` in ``bucket_seconds`` steps, oldest first:
        ``ts`` (bucket start), the average room temperature and the last target
        in the bucket. Buckets with no room temperature are left out."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                # A bare column beside MAX() comes from the row that holds the
                # maximum (SQLite): the target of the bucket's newest reading.
                "SELECT CAST(ts / :b AS INTEGER) * :b AS bucket, AVG(current) AS current, "
                "setpoint, MAX(ts) FROM temp_readings "
                "WHERE zone = :z AND ts >= :s AND current IS NOT NULL "
                "GROUP BY bucket ORDER BY bucket",
                {"b": int(bucket_seconds), "z": str(zone), "s": float(since_ts)},
            ).fetchall()
        return [{"ts": r["bucket"], "current": r["current"], "setpoint": r["setpoint"]} for r in rows]

    # ---- hourly roll-up (long-term history) ------------------------------

    def roll_up(self) -> None:
        """Bring the hourly table up to date with the readings."""
        with self._lock, self._connect() as conn:
            self._roll_up(conn)

    def _add_coverage(self, conn: sqlite3.Connection) -> None:
        """Add ``covered_seconds`` to an hourly table made before it existed,
        and fill it in for every hour whose readings are all still kept.
        Older hours keep NULL (unknown)."""
        columns = [r["name"] for r in conn.execute("PRAGMA table_info(temp_hourly)")]
        if "covered_seconds" in columns:
            return
        conn.execute("ALTER TABLE temp_hourly ADD COLUMN covered_seconds REAL")
        oldest = conn.execute("SELECT MIN(ts) FROM temp_readings").fetchone()[0]
        if oldest is not None:
            # The hour holding the oldest reading may have lost its first
            # readings to pruning: start at the next whole hour.
            self._roll_up(conn, start=-(-int(oldest) // _HOUR) * _HOUR)

    def _roll_up(self, conn: sqlite3.Connection, start: float | None = None) -> None:
        """Summarise readings into ``temp_hourly``, from ``start`` or else the
        newest hour already there (it may have been part-way through) to the
        newest reading.

        Each reading counts until the next one, capped at ``HEAT_GAP_CAP`` and
        at the end of its hour. ``covered_seconds`` adds that up for all
        readings: how much of the hour the log covers (less than the hour for
        the hour in progress or when the app or hub was down).
        ``heat_seconds`` adds it up for readings below the target.
        """
        if start is None:
            start = conn.execute("SELECT MAX(hour) FROM temp_hourly").fetchone()[0]
        conn.execute(
            "INSERT OR REPLACE INTO temp_hourly "
            "(zone, hour, n, current_avg, current_min, current_max, setpoint_avg, heat_seconds, "
            "covered_seconds) "
            "SELECT zone, hour, COUNT(current), AVG(current), MIN(current), MAX(current), "
            "AVG(setpoint), "
            "COALESCE(SUM(CASE WHEN current < setpoint THEN span END), 0), "
            "COALESCE(SUM(span), 0) "
            "FROM (SELECT zone, ts, current, setpoint, hour, MIN(gap, :cap, hour + :h - ts) AS span "
            "FROM (SELECT zone, ts, current, setpoint, CAST(ts / :h AS INTEGER) * :h AS hour, "
            "LEAD(ts) OVER (PARTITION BY zone ORDER BY ts) - ts AS gap "
            "FROM temp_readings WHERE ts >= :start)) "
            "GROUP BY zone, hour",
            {"cap": HEAT_GAP_CAP, "h": _HOUR, "start": start if start is not None else 0},
        )

    def hourly_series(self, zone: str, since_ts: float = 0.0) -> list[dict]:
        """A zone's hourly rows from ``since_ts``, oldest first. Call
        ``roll_up`` first for figures that include the current hour.
        ``covered_seconds`` is None for an hour rolled up before it was
        recorded."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT hour, n, current_avg, current_min, current_max, setpoint_avg, "
                "heat_seconds, covered_seconds FROM temp_hourly WHERE zone = ? AND hour >= ? ORDER BY hour",
                (str(zone), float(since_ts)),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- outdoor temperature (weather.py) ----------------------------------

    def record_outdoor(self, temps: Mapping[int, float], place: tuple[float, float] | None = None) -> None:
        """Store hourly outdoor temperatures (hour start -> C) in one
        transaction; an hour already stored is overwritten. ``place``
        (latitude, longitude) records which place they are for; hours stored
        for a different place are dropped first."""
        rows = [(int(hour), float(temp)) for hour, temp in temps.items()]
        if not all(math.isfinite(temp) for _, temp in rows):
            raise ValueError("outdoor temperature must be a finite number")
        if place is not None:
            place = (float(place[0]), float(place[1]))
            if not all(math.isfinite(v) for v in place):
                raise ValueError("outdoor place must be finite numbers")
        with self._lock, self._connect() as conn:
            if place is not None:
                # Same transaction: hours stored for another place go first,
                # so the table never holds two places' temperatures.
                stored = conn.execute("SELECT latitude, longitude FROM outdoor_place WHERE id = 1").fetchone()
                if stored is not None and (stored[0], stored[1]) != place:
                    conn.execute("DELETE FROM outdoor_hourly")
            conn.executemany(
                "INSERT INTO outdoor_hourly (hour, temp) VALUES (?, ?) "
                "ON CONFLICT(hour) DO UPDATE SET temp = excluded.temp",
                rows,
            )
            if place is not None:
                conn.execute(
                    "INSERT INTO outdoor_place (id, latitude, longitude) VALUES (1, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET latitude = excluded.latitude, "
                    "longitude = excluded.longitude",
                    place,
                )

    def outdoor_place(self) -> tuple[float, float] | None:
        """(latitude, longitude) the stored outdoor temperatures are for, or
        None when that is not known (none stored, or stored before it was)."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT latitude, longitude FROM outdoor_place WHERE id = 1").fetchone()
        return None if row is None else (row["latitude"], row["longitude"])

    def outdoor_series(self, since_ts: float = 0.0) -> dict[int, float]:
        """Outdoor temperature by hour start from ``since_ts``, oldest first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT hour, temp FROM outdoor_hourly WHERE hour >= ? ORDER BY hour",
                (float(since_ts),),
            ).fetchall()
        return {r["hour"]: r["temp"] for r in rows}

    def clear_outdoor(self) -> None:
        """Drop every outdoor temperature (they were for another place)."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM outdoor_hourly")
            conn.execute("DELETE FROM outdoor_place")

    def latest_outdoor_hour(self) -> int | None:
        """The newest hour with an outdoor temperature, or None if there is none."""
        with self._lock, self._connect() as conn:
            return conn.execute("SELECT MAX(hour) FROM outdoor_hourly").fetchone()[0]

    def prune_old(self, now: float, retain_seconds: float) -> bool:
        """Apply retention to temperature, waste events and status snapshots.

        Runs at most once an hour (monotonic time; ``now`` only sets the cutoff); returns whether it ran. Open waste
        events, and snapshots of events still inside the window, are kept.
        Readings are rolled into the hourly table before they go. The hourly
        table, outdoor temperature and daily energy are long-term history and
        are never pruned.
        """
        with self._lock:
            tick = _monotonic()  # not the wall clock: it can jump back
            if self._last_prune is not None and tick - self._last_prune < _PRUNE_EVERY:
                return False
            self._last_prune = tick
        cutoff = float(now) - float(retain_seconds)
        with self._lock, self._connect() as conn:
            self._roll_up(conn)  # same transaction: nothing is deleted unsummarised
            conn.execute("DELETE FROM temp_readings WHERE ts < ?", (cutoff,))
            # Keep: snapshots of open or in-window events, plus the newest resting
            # snapshot at or before each kept heating one (the event's baseline).
            live = "(SELECT id FROM waste_events WHERE open = 1 OR start_ts >= :c)"
            conn.execute(
                # Closure may be newer than the cutoff even when its event expires.
                # Remove it too, before SQLite can reuse the event id.
                f"DELETE FROM status_snapshots WHERE event_id NOT IN {live} AND event_id IS NOT NULL "
                "OR (event_id IS NULL AND ts < :c "
                # One indexed lookup per kept heating snapshot. NULLs are filtered
                # out: a NULL inside NOT IN would make the delete remove nothing.
                "AND id NOT IN (SELECT baseline FROM (SELECT (SELECT r.id FROM status_snapshots r "
                "WHERE r.zone = h.zone AND r.kind = 'rest' AND r.ts <= h.ts "
                "ORDER BY r.ts DESC LIMIT 1) AS baseline "
                "FROM status_snapshots h WHERE h.kind = 'heating' "
                f"AND (h.ts >= :c OR h.event_id IN {live})) WHERE baseline IS NOT NULL))",
                {"c": cutoff},
            )
            conn.execute("DELETE FROM waste_events WHERE open = 0 AND start_ts < ?", (cutoff,))
            conn.execute("DELETE FROM wire_capture WHERE ts < ?", (cutoff,))
        return True

    # ---- energy ----------------------------------------------------------

    def record_energy_day(self, zone: str, day: str, kwh: float) -> None:
        """Record (or update) a zone's energy total for one calendar day."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO energy_daily (zone, day, kwh) VALUES (?, ?, ?) "
                "ON CONFLICT(zone, day) DO UPDATE SET kwh = excluded.kwh",
                (str(zone), str(day), float(kwh)),
            )

    def energy_series(self, zone: str, limit: int = 400) -> list[dict]:
        """Per-day energy for a zone, oldest first (up to the newest ``limit`` days)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT day, kwh FROM energy_daily WHERE zone = ? ORDER BY day DESC LIMIT ?",
                (str(zone), limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---- heating nobody asked for -----------------------------------------

    def start_waste_event(
        self, zone: str, start_ts: float, start_temp: float, setpoint: float,
        peak_ts: float, peak_temp: float,
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO waste_events (zone, start_ts, start_temp, setpoint, peak_ts, peak_temp) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (str(zone), start_ts, start_temp, setpoint, peak_ts, peak_temp),
            )
            return int(cur.lastrowid)

    def update_waste_event(self, event_id: int, peak_ts: float, peak_temp: float, open_: bool) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE waste_events SET peak_ts = ?, peak_temp = ?, open = ? WHERE id = ?",
                (peak_ts, peak_temp, int(open_), int(event_id)),
            )

    def close_open_waste_events(self) -> None:
        """Mark every event closed (after a restart nothing tracks them any more)."""
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE waste_events SET open = 0 WHERE open = 1")

    def waste_events(self, zone: str, since_ts: float = 0.0, limit: int = 50) -> list[dict]:
        """A zone's events, newest first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM waste_events WHERE zone = ? AND start_ts >= ? "
                "ORDER BY start_ts DESC LIMIT ?",
                (str(zone), since_ts, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def zones_with_waste(self, since_ts: float) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT zone FROM waste_events WHERE start_ts >= ? ORDER BY zone",
                (since_ts,),
            ).fetchall()
        return [r["zone"] for r in rows]

    def record_status(
        self, zone: str, ts: float, kind: str, raw: str, event_id: int | None = None
    ) -> None:
        """Store a raw status or holiday reply with its actual capture time."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO status_snapshots (zone, ts, kind, raw, event_id) VALUES (?, ?, ?, ?, ?)",
                (str(zone), ts, kind, raw, event_id),
            )

    def record_wire(self, exchanges: list[tuple[float, str, str | None]]) -> None:
        """Store captured hub exchanges: (time, command sent, reply or None
        for a timeout). A diagnostic log, pruned with the readings."""
        with self._lock, self._connect() as conn:
            conn.executemany("INSERT INTO wire_capture (ts, cmd, reply) VALUES (?, ?, ?)", exchanges)

    def wire_series(self, since_ts: float = 0.0, until_ts: float | None = None) -> list[dict]:
        """Captured exchanges from ``since_ts`` (to ``until_ts``), oldest first."""
        until = float("inf") if until_ts is None else float(until_ts)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, cmd, reply FROM wire_capture WHERE ts >= ? AND ts <= ? ORDER BY ts, id",
                (float(since_ts), until),
            ).fetchall()
        return [dict(r) for r in rows]

    def latest_status(self, zone: str, kind: str) -> dict | None:
        return self._one(
            "SELECT * FROM status_snapshots WHERE zone = ? AND kind = ? ORDER BY ts DESC LIMIT 1",
            (str(zone), kind),
        )

    def rest_status_before(self, zone: str, ts: float) -> dict | None:
        """The resting snapshot taken closest before ``ts`` (to compare an event with)."""
        return self._one(
            "SELECT * FROM status_snapshots WHERE zone = ? AND kind = 'rest' AND ts <= ? "
            "ORDER BY ts DESC LIMIT 1",
            (str(zone), ts),
        )

    def status_for_event(self, event_id: int) -> dict | None:
        return self._one(
            "SELECT * FROM status_snapshots WHERE event_id = ? AND kind = 'heating' "
            "ORDER BY ts LIMIT 1", (int(event_id),)
        )

    def event_snapshots(self, event_ids: list[int]) -> dict[int, dict[str, dict]]:
        """Group the displayed events' replies by event and capture kind."""
        if not event_ids:
            return {}
        marks = ",".join("?" for _ in event_ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM status_snapshots WHERE event_id IN ({marks})", event_ids
            ).fetchall()
        grouped: dict[int, dict[str, dict]] = {}
        for row in rows:
            grouped.setdefault(row["event_id"], {})[row["kind"]] = dict(row)
        return grouped

    def _one(self, sql: str, params: tuple) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None
